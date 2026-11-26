"""CUORE's database: user accounts, sign-ins and saved session reports.

Everything is kept in one SQLite file on the computer running CUORE (by default
~/.cuore/cuore.db, outside the project so it can't be committed by accident).
SQLite is part of Python, so there is no database server to install or start.

Three tables:

    users    one row per account (the password is stored only as a salted hash)
    logins   one row per signed-in browser (only a hash of its cookie token)
    reports  one row per finished session, owned by one user

All SQL lives in this file. Values are always passed as ? parameters, never
pasted into the SQL text, so what someone types can't change a query. Every
report query filters on user_id, so one account can't read another's reports.

Deleting a report erases its measurements but keeps the row, with the session's
date and the deletion date, so a history can't be thinned out without a trace.
"""
import hashlib
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager

from werkzeug.security import check_password_hash, generate_password_hash

DEFAULT_PATH = os.path.join(os.path.expanduser("~"), ".cuore", "cuore.db")
LOGIN_DAYS = 30                 # a sign-in lasts this long
SCHEMA_VERSION = 2              # 2 added reports.deleted_at

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,   -- never reused
    username       TEXT    NOT NULL UNIQUE COLLATE NOCASE,   -- "Sam" and "sam" are one account
    password_hash  TEXT    NOT NULL,
    created_at     REAL    NOT NULL                      -- seconds since 1970 (UTC)
);

CREATE TABLE IF NOT EXISTS logins (
    token_hash     TEXT    PRIMARY KEY,
    user_id        INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at     REAL    NOT NULL
);

CREATE TABLE IF NOT EXISTS reports (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    client_id      TEXT    NOT NULL,     -- made by the page, so a retried save isn't stored twice
    started_at     REAL    NOT NULL,     -- seconds since 1970 (UTC)
    ended_at       REAL    NOT NULL,
    quick          INTEGER NOT NULL,     -- 1 = 45-second quick read
    -- headline numbers, as columns so the report list doesn't have to open the big JSON
    hr_avg         REAL,                 -- NULL = no reliable reading
    br_avg         REAL,
    blink_avg      REAL,
    calm_pct       REAL,
    findings       TEXT    NOT NULL,     -- JSON: the plain-language summary as it was shown
    session_data   TEXT    NOT NULL,     -- JSON: per-second readings, moments and baselines
    created_at     REAL    NOT NULL,
    deleted_at     REAL,                 -- NULL = not deleted; otherwise the data above is erased
    UNIQUE (user_id, client_id)
);

CREATE INDEX IF NOT EXISTS reports_by_user ON reports (user_id, started_at DESC);
"""

LIST_COLUMNS = "id, started_at, ended_at, quick, hr_avg, br_avg, blink_avg, calm_pct, deleted_at"


class UsernameTaken(Exception):
    pass


def _token_hash(token):
    # The token is long and random, so a plain fast hash is enough (unlike a password).
    return hashlib.sha256(token.encode()).hexdigest()


class Database:
    def __init__(self, path=DEFAULT_PATH):
        self.path = os.path.abspath(path)
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        with self._connect() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise SystemExit(f"{self.path} was made by a newer CUORE; update this copy to open it.")
            db.executescript(SCHEMA)
            # a database made by version 1 already has the table, without the new column
            if "deleted_at" not in [c["name"] for c in db.execute("PRAGMA table_info(reports)")]:
                db.execute("ALTER TABLE reports ADD COLUMN deleted_at REAL")
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        try:
            os.chmod(self.path, 0o600)      # macOS/Linux: only this user can read the file
        except OSError:
            pass
        # Checked when a username doesn't exist, so that takes as long as a wrong password.
        self._dummy_hash = generate_password_hash(secrets.token_hex(16))

    @contextmanager
    def _connect(self):
        """One connection per operation (the web server uses several threads).
        Commits if the block succeeds, rolls back if it raises, and always closes."""
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA secure_delete = ON")    # overwrite erased data in the file with zeros
        try:
            with db:
                yield db
        finally:
            db.close()

    # ----- accounts -----

    def create_user(self, username, password):
        password_hash = generate_password_hash(password)     # salted and deliberately slow
        try:
            with self._connect() as db:
                cursor = db.execute(
                    "INSERT INTO users (username, password_hash, created_at) VALUES (?, ?, ?)",
                    (username, password_hash, time.time()))
        except sqlite3.IntegrityError as e:
            raise UsernameTaken(username) from e
        return {"id": cursor.lastrowid, "username": username}

    def check_password(self, username, password):
        """The user, or None if the username or the password is wrong."""
        with self._connect() as db:
            row = db.execute("SELECT id, username, password_hash FROM users WHERE username = ?",
                             (username,)).fetchone()
        if row is None:
            check_password_hash(self._dummy_hash, password)
            return None
        if not check_password_hash(row["password_hash"], password):
            return None
        return {"id": row["id"], "username": row["username"]}

    # ----- sign-ins -----

    def create_login(self, user_id):
        """A new random token for the browser's cookie. Only its hash is stored."""
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._connect() as db:
            db.execute("DELETE FROM logins WHERE expires_at <= ?", (now,))
            db.execute("INSERT INTO logins (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                       (_token_hash(token), user_id, now + LOGIN_DAYS * 86400))
        return token

    def user_for_login(self, token):
        if not token:
            return None
        with self._connect() as db:
            row = db.execute(
                "SELECT users.id, users.username FROM logins JOIN users ON users.id = logins.user_id "
                "WHERE logins.token_hash = ? AND logins.expires_at > ?",
                (_token_hash(token), time.time())).fetchone()
        return dict(row) if row else None

    def delete_login(self, token):
        if token:
            with self._connect() as db:
                db.execute("DELETE FROM logins WHERE token_hash = ?", (_token_hash(token),))

    # ----- reports -----

    def save_report(self, user_id, report):
        """Store a finished session and return its id. Saving the same client_id
        again (a retry after a lost reply) returns the first row's id."""
        with self._connect() as db:
            db.execute(
                "INSERT INTO reports (user_id, client_id, started_at, ended_at, quick, hr_avg, br_avg,"
                " blink_avg, calm_pct, findings, session_data, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (user_id, client_id) DO NOTHING",
                (user_id, report["client_id"], report["started_at"], report["ended_at"],
                 int(report["quick"]), report["hr_avg"], report["br_avg"], report["blink_avg"],
                 report["calm_pct"], json.dumps(report["findings"], allow_nan=False),
                 json.dumps(report["session"], allow_nan=False), time.time()))
            row = db.execute("SELECT id FROM reports WHERE user_id = ? AND client_id = ?",
                             (user_id, report["client_id"])).fetchone()
        return row["id"]

    def list_reports(self, user_id):
        """This user's reports, newest first, without the per-second data."""
        with self._connect() as db:
            rows = db.execute(f"SELECT {LIST_COLUMNS} FROM reports WHERE user_id = ? "
                              "ORDER BY started_at DESC, id DESC", (user_id,)).fetchall()
        return [{**dict(row), "quick": bool(row["quick"])} for row in rows]

    def get_report(self, user_id, report_id):
        """One full report, or None if it doesn't exist, was deleted OR belongs to someone else."""
        with self._connect() as db:
            row = db.execute(f"SELECT {LIST_COLUMNS}, findings, session_data FROM reports "
                             "WHERE id = ? AND user_id = ? AND deleted_at IS NULL",
                             (report_id, user_id)).fetchone()
        if row is None:
            return None
        report = {**dict(row), "quick": bool(row["quick"])}
        report["findings"] = json.loads(report["findings"])
        report["session"] = json.loads(report.pop("session_data"))
        return report

    def delete_report(self, user_id, report_id):
        """Erase a report's measurements, keeping a dated marker. False if there is no
        such report, it was already deleted, or it belongs to someone else. client_id
        stays, so a late retry of the save can't bring the report back."""
        with self._connect() as db:
            cursor = db.execute(
                "UPDATE reports SET deleted_at = ?, ended_at = started_at, quick = 0, hr_avg = NULL,"
                " br_avg = NULL, blink_avg = NULL, calm_pct = NULL, findings = '[]', session_data = '{}'"
                " WHERE id = ? AND user_id = ? AND deleted_at IS NULL",
                (time.time(), report_id, user_id))
        return cursor.rowcount == 1
