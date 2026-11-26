"""Web routes for accounts and saved reports (the storage itself is database.py).

    GET  /api/account            who is signed in: {"user": {...}} or {"user": null}
    POST /api/account/register   {"username", "password"}: create an account and sign in
    POST /api/account/login      {"username", "password"}: sign in
    POST /api/account/logout     sign out this browser
    GET  /api/reports            the signed-in user's reports, newest first
    GET  /api/reports/<id>       one of them, in full
    POST /api/reports            save a finished session
    POST /api/reports/<id>/delete   erase one report's data (a dated marker stays)

These sit behind server.py's own checks (allowed host, same origin plus custom
header on every POST, and pairing in --lan mode). "Not signed in" answers 403;
401 stays what it already meant: this device isn't paired.
"""
import math
import re
import threading
import time

from flask import jsonify, request

from database import LOGIN_DAYS, UsernameTaken

LOGIN_COOKIE = "cuore_login"
USERNAME_RULE = re.compile(r"[A-Za-z0-9_.-]{3,32}")
PASSWORD_MIN, PASSWORD_MAX = 8, 128
FAILS_PER_MIN = 10              # wrong passwords per device and username
MAX_ACCOUNT_BYTES = 4096
MAX_REPORT_BYTES = 16 * 1024 * 1024
MAX_ROWS = 6 * 60 * 60          # one row per second: six hours
MAX_MOMENTS = 2000
MAX_TEXT = 500


class BadReport(ValueError):
    pass


# ----- checking a report sent by the page -----
# Only the fields listed here are stored, each with the expected type, so a saved
# report can always be drawn again.

def _need(ok, what):
    if not ok:
        raise BadReport(what)


def _number(v, what, optional=True):
    if v is None and optional:
        return None
    _need(isinstance(v, (int, float)) and not isinstance(v, bool), what)
    try:
        _need(math.isfinite(v), what)
    except OverflowError as e:
        raise BadReport(what) from e
    return v


def _flag(v, what):
    _need(isinstance(v, bool), what)
    return v


def _text(v, what, optional=False):
    if v is None and optional:
        return None
    _need(isinstance(v, str) and len(v) <= MAX_TEXT, what)
    return v


def _list(v, what, limit):
    _need(isinstance(v, list) and len(v) <= limit, what)
    return v


def _object(v, what):
    _need(isinstance(v, dict), what)
    return v


def _row(r):
    r = _object(r, "history row")
    return {
        "t": _number(r.get("t"), "t", optional=False),
        **{k: _flag(r.get(k), k) for k in ("face", "inAvg", "blinkFull")},
        **{k: _number(r.get(k), k) for k in ("hr", "elapsed", "q", "br", "blink")},
        **{k: _text(r.get(k), k, optional=True) for k in ("hrState", "brState", "state")},
    }


def _baseline(b):
    if b is None:
        return None
    b = _object(b, "baseline")
    metrics = _object(b.get("metrics") or {}, "baseline metrics")
    out = {k: _number(b.get(k), k) for k in ("heart_rate", "breathing_rate", "blink_rate")}
    out["metrics"] = {
        key: {k: _number(_object(metrics[key], key).get(k), k) for k in ("valid_sec", "need_valid_sec")}
        for key in ("heart", "breath", "blink") if key in metrics
    }
    return out


def _moment(e):
    e = _object(e, "moment")
    return {"t": _number(e.get("t"), "moment time", optional=False),
            "reasons": [_text(x, "reason") for x in _list(e.get("reasons"), "reasons", 10)]}


def _exercise(x):
    x = _object(x, "exercise")
    return {"t": _number(x.get("t"), "exercise time", optional=False),
            "hr": _text(x.get("hr"), "exercise heart"), "br": _text(x.get("br"), "exercise breathing")}


def _finding(f):
    _need(isinstance(f, list) and len(f) == 2 and isinstance(f[1], list) and len(f[1]) == 2, "finding")
    return [_text(f[0], "finding"), [_text(f[1][0], "finding"), _text(f[1][1], "finding")]]


def clean_report(body):
    """The report to store, rebuilt from the known fields. Raises BadReport."""
    body = _object(body, "report")
    session = _object(body.get("session"), "session")
    summary = _object(body.get("summary"), "summary")
    client_id = _text(body.get("client_id"), "client_id")
    _need(8 <= len(client_id) <= 64, "client_id")
    # 0 to the year 3000: anything else isn't a real clock time
    started, ended = (_number(body.get(k), k, optional=False) for k in ("started_at", "ended_at"))
    _need(0 < started <= ended < 32_503_680_000, "session times")
    history = [_row(r) for r in _list(session.get("history"), "history", MAX_ROWS)]
    _need(history, "history is empty")
    return {
        "client_id": client_id, "started_at": started, "ended_at": ended,
        "quick": _flag(body.get("quick"), "quick"),
        **{k: _number(summary.get(k), k) for k in ("hr_avg", "br_avg", "blink_avg", "calm_pct")},
        "findings": [_finding(f) for f in _list(summary.get("findings"), "findings", 50)],
        "session": {
            "history": history,
            "events": [_moment(e) for e in _list(session.get("events"), "events", MAX_MOMENTS)],
            "exercises": [_exercise(x) for x in _list(session.get("exercises"), "exercises", MAX_MOMENTS)],
            "baseline": _baseline(session.get("baseline")),
            "signal_quality_threshold": _number(session.get("signal_quality_threshold"), "threshold"),
        },
    }


# ----- routes -----

def register_routes(web, db, secure_cookie):
    """secure_cookie: True in --lan mode, where the pages are served over https."""
    fails = {}                  # (device, username) -> times of recent wrong passwords
    lock = threading.Lock()

    def answer(data, status=200):
        response = jsonify(data)
        response.status_code = status
        response.headers["Cache-Control"] = "no-store"
        return response

    def error(message, status):
        return answer({"error": message}, status)

    def current_user():
        return db.user_for_login(request.cookies.get(LOGIN_COOKIE))

    def signed_out():
        return error("Sign in to use your reports.", 403)

    def credentials():
        request.max_content_length = MAX_ACCOUNT_BYTES
        body = request.get_json(silent=True)
        body = body if isinstance(body, dict) else {}
        username, password = body.get("username"), body.get("password")
        if not isinstance(username, str) or not isinstance(password, str):
            return "", ""
        return username.strip(), password

    def sign_in(user, status=200):
        db.delete_login(request.cookies.get(LOGIN_COOKIE))      # replace this browser's old sign-in
        response = answer({"user": user}, status)
        response.set_cookie(LOGIN_COOKIE, db.create_login(user["id"]), max_age=LOGIN_DAYS * 86400,
                            httponly=True, secure=secure_cookie, samesite="Strict", path="/")
        return response

    @web.get("/api/account")
    def account():
        return answer({"user": current_user()})

    @web.post("/api/account/register")
    def register():
        username, password = credentials()
        if not USERNAME_RULE.fullmatch(username):
            return error("Usernames are 3–32 characters: letters, numbers, dot, dash or underscore.", 400)
        if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
            return error(f"Passwords are {PASSWORD_MIN}–{PASSWORD_MAX} characters.", 400)
        try:
            user = db.create_user(username, password)
        except UsernameTaken:
            return error("That username is taken.", 409)
        return sign_in(user, 201)

    @web.post("/api/account/login")
    def login():
        username, password = credentials()
        key, now = (request.remote_addr, username.lower()[:64]), time.monotonic()
        with lock:
            recent = [t for t in fails.get(key, []) if now - t < 60.0]
            if len(recent) >= FAILS_PER_MIN:
                return error("Too many attempts. Wait a minute and try again.", 429)
            fails[key] = recent + [now]             # counted up front; cleared on success
        user = None
        if USERNAME_RULE.fullmatch(username) and len(password) <= PASSWORD_MAX:
            user = db.check_password(username, password)
        if user is None:
            return error("Wrong username or password.", 403)
        with lock:
            fails.pop(key, None)
        return sign_in(user)

    @web.post("/api/account/logout")
    def logout():
        db.delete_login(request.cookies.get(LOGIN_COOKIE))
        response = answer({"user": None})
        response.delete_cookie(LOGIN_COOKIE, path="/")
        return response

    @web.get("/api/reports")
    def list_reports():
        user = current_user()
        if user is None:
            return signed_out()
        return answer({"reports": db.list_reports(user["id"])})

    @web.get("/api/reports/<int:report_id>")
    def get_report(report_id):
        user = current_user()
        if user is None:
            return signed_out()
        # SQLite ids are 64-bit; a bigger number can't be a report
        report = db.get_report(user["id"], report_id) if report_id < 2 ** 63 else None
        return answer({"report": report}) if report else error("Report not found.", 404)

    @web.post("/api/reports/<int:report_id>/delete")
    def delete_report(report_id):
        user = current_user()
        if user is None:
            return signed_out()
        done = report_id < 2 ** 63 and db.delete_report(user["id"], report_id)
        return answer({"deleted": report_id}) if done else error("Report not found.", 404)

    @web.post("/api/reports")
    def save_report():
        user = current_user()
        if user is None:
            return signed_out()
        request.max_content_length = MAX_REPORT_BYTES   # larger than the limit for camera frames
        body = request.get_json(silent=True)
        # The page names the account the session was measured under, so a report is
        # never saved to someone else who signed in on this browser afterwards.
        if isinstance(body, dict) and body.get("user_id") != user["id"]:
            return error("This session belongs to a different account.", 409)
        try:
            report = clean_report(body)
            report_id = db.save_report(user["id"], report)
        except (BadReport, UnicodeError) as e:
            return error(f"This report couldn't be saved ({e}).", 400)
        return answer({"id": report_id}, 201)
