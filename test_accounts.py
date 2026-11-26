"""Tests for accounts and saved reports (database.py, accounts.py). No camera, and
each test uses its own temporary database: python -m pytest test_accounts.py"""
import sqlite3

import pytest
from flask import Flask

from accounts import FAILS_PER_MIN, register_routes
from database import Database

PASSWORD = "test-only-password"


@pytest.fixture()
def db(tmp_path):
    return Database(str(tmp_path / "cuore.db"))


def make_client(db, secure=False):
    web = Flask(__name__)
    web.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024
    register_routes(web, db, secure_cookie=secure)
    return web.test_client()


def register(client, name, password=PASSWORD):
    return client.post("/api/account/register", json={"username": name, "password": password})


def report(user_id, client_id="session-0001", rows=3):
    row = {"t": 1, "face": True, "hr": 70.5, "hrState": "reliable", "inAvg": True, "elapsed": 11,
           "q": 0.4, "br": None, "brState": "collecting", "blink": None, "blinkFull": False,
           "state": "calibrating"}
    return {"user_id": user_id, "client_id": client_id, "started_at": 1000.0, "ended_at": 1060.0,
            "quick": False,
            "summary": {"hr_avg": 70.5, "br_avg": None, "blink_avg": None, "calm_pct": None,
                        "findings": [["ok", ["Heart rate", "was reliable."]]]},
            "session": {"history": [dict(row, t=i) for i in range(rows)], "events": [], "exercises": [],
                        "baseline": None, "signal_quality_threshold": 0.22}}


def test_register_signs_in_and_survives_a_restart(db):
    client = make_client(db)
    r = register(client, "alex")
    assert r.status_code == 201
    cookie = r.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert client.get("/api/account").get_json()["user"]["username"] == "alex"
    reopened = Database(db.path)                                  # the server was restarted
    assert reopened.check_password("alex", PASSWORD)


def test_lan_cookie_is_secure(db):
    assert "Secure" in register(make_client(db, secure=True), "alex").headers["Set-Cookie"]


def test_password_and_token_are_not_stored_as_typed(db):
    client = make_client(db)
    register(client, "alex")
    token = client.get_cookie("cuore_login").value
    con = sqlite3.connect(db.path)
    dump = "\n".join(con.iterdump())
    con.close()
    assert PASSWORD not in dump and token not in dump


@pytest.mark.parametrize("name, password", [
    ("ab", PASSWORD), ("has space", PASSWORD), ("x" * 33, PASSWORD), ("alex", "short"), ("alex", "x" * 129),
])
def test_bad_sign_up_is_refused(db, name, password):
    assert register(make_client(db), name, password).status_code == 400


def test_username_is_unique_ignoring_case(db):
    assert register(make_client(db), "Alex").status_code == 201
    assert register(make_client(db), "alex").status_code == 409


def test_wrong_password_is_refused_and_rate_limited(db):
    register(make_client(db), "alex")
    client = make_client(db)
    body = {"username": "alex", "password": "not-the-password"}
    for _ in range(FAILS_PER_MIN):
        assert client.post("/api/account/login", json=body).status_code == 403
    assert client.post("/api/account/login", json=dict(body, password=PASSWORD)).status_code == 429


def test_logout_ends_the_sign_in(db):
    client = make_client(db)
    register(client, "alex")
    token = client.get_cookie("cuore_login").value
    client.post("/api/account/logout", json={})
    assert db.user_for_login(token) is None
    assert client.get("/api/reports").status_code == 403


def test_reports_need_a_sign_in(db):
    client = make_client(db)
    assert client.get("/api/reports").status_code == 403
    assert client.get("/api/reports/1").status_code == 403
    assert client.post("/api/reports", json=report(1)).status_code == 403


def test_save_list_and_reopen(db):
    client = make_client(db)
    uid = register(client, "alex").get_json()["user"]["id"]
    sent = report(uid)
    r = client.post("/api/reports", json=sent)
    assert r.status_code == 201
    [listed] = client.get("/api/reports").get_json()["reports"]
    assert listed["hr_avg"] == 70.5 and listed["br_avg"] is None and listed["quick"] is False
    full = client.get(f"/api/reports/{listed['id']}").get_json()["report"]
    assert full["session"] == sent["session"] and full["findings"] == sent["summary"]["findings"]


def test_saving_twice_stores_one_report(db):
    client = make_client(db)
    uid = register(client, "alex").get_json()["user"]["id"]
    first = client.post("/api/reports", json=report(uid)).get_json()["id"]
    assert client.post("/api/reports", json=report(uid)).get_json()["id"] == first
    assert len(db.list_reports(uid)) == 1


def test_accounts_cannot_read_or_write_each_others_reports(db):
    alex, sam = make_client(db), make_client(db)
    alex_id = register(alex, "alex").get_json()["user"]["id"]
    register(sam, "sam")
    report_id = alex.post("/api/reports", json=report(alex_id)).get_json()["id"]
    assert sam.get("/api/reports").get_json()["reports"] == []
    assert sam.get(f"/api/reports/{report_id}").status_code == 404
    assert sam.post("/api/reports", json=report(alex_id, "session-0002")).status_code == 409
    assert len(db.list_reports(alex_id)) == 1


@pytest.mark.parametrize("change", [
    lambda r: r["session"].update(history=[]),
    lambda r: r["session"]["history"][0].update(hr="fast"),
    lambda r: r["session"]["history"][0].update(t=float("nan")),
    lambda r: r.update(ended_at=1.0),
    lambda r: r.update(client_id="x"),
    lambda r: r.pop("summary"),
])
def test_malformed_report_is_refused(db, change):
    client = make_client(db)
    uid = register(client, "alex").get_json()["user"]["id"]
    bad = report(uid)
    change(bad)
    assert client.post("/api/reports", json=bad).status_code == 400
    assert db.list_reports(uid) == []


def test_unknown_fields_are_not_stored(db):
    client = make_client(db)
    uid = register(client, "alex").get_json()["user"]["id"]
    sent = report(uid)
    sent["session"]["history"][0]["image"] = "data:..."
    rid = client.post("/api/reports", json=sent).get_json()["id"]
    assert "image" not in db.get_report(uid, rid)["session"]["history"][0]


def test_a_long_session_fits_past_the_frame_size_limit(db):
    client = make_client(db)
    uid = register(client, "alex").get_json()["user"]["id"]
    assert client.post("/api/reports", json=report(uid, rows=21_000)).status_code == 201   # about 5.8 hours


def test_deleting_a_user_deletes_their_reports(db):
    client = make_client(db)
    uid = register(client, "alex").get_json()["user"]["id"]
    client.post("/api/reports", json=report(uid))
    with db._connect() as con:
        con.execute("DELETE FROM users WHERE id = ?", (uid,))
    assert db.list_reports(uid) == []


def test_delete_erases_the_data_but_leaves_a_dated_marker(db):
    client = make_client(db)
    uid = register(client, "alex").get_json()["user"]["id"]
    sent = report(uid)
    sent["summary"]["findings"] = [["ok", ["Heart rate", "marker-7f3a91"]]]
    rid = client.post("/api/reports", json=sent).get_json()["id"]
    assert client.post(f"/api/reports/{rid}/delete", json={}).status_code == 200
    [left] = client.get("/api/reports").get_json()["reports"]
    assert left["deleted_at"] and left["started_at"] == sent["started_at"]
    assert left["hr_avg"] is None and left["ended_at"] == left["started_at"]
    assert client.get(f"/api/reports/{rid}").status_code == 404
    assert client.post(f"/api/reports/{rid}/delete", json={}).status_code == 404
    with open(db.path, "rb") as f:
        assert b"marker-7f3a91" not in f.read()            # gone from the file, not just hidden
    client.post("/api/reports", json=sent)                   # a late retry of the same save
    assert client.get(f"/api/reports/{rid}").status_code == 404


def test_only_the_owner_can_delete(db):
    alex, sam = make_client(db), make_client(db)
    alex_id = register(alex, "alex").get_json()["user"]["id"]
    register(sam, "sam")
    rid = alex.post("/api/reports", json=report(alex_id)).get_json()["id"]
    assert sam.post(f"/api/reports/{rid}/delete", json={}).status_code == 404
    assert make_client(db).post(f"/api/reports/{rid}/delete", json={}).status_code == 403
    assert alex.get(f"/api/reports/{rid}").status_code == 200


def test_a_version_1_database_is_upgraded_and_keeps_its_reports(tmp_path):
    path = str(tmp_path / "old.db")
    old = Database(path)
    uid = old.create_user("alex", PASSWORD)["id"]
    saved = report(uid)
    rid = old.save_report(uid, {**saved, **saved["summary"]})
    con = sqlite3.connect(path)                              # turn it back into version 1
    con.executescript("ALTER TABLE reports DROP COLUMN deleted_at; PRAGMA user_version = 1;")
    con.close()
    upgraded = Database(path)
    assert upgraded.get_report(uid, rid)["session"] == saved["session"]
    assert upgraded.delete_report(uid, rid)
