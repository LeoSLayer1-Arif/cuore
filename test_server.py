"""Tests for server.py: independent baselines, composure rules, and the opt-in
home Wi-Fi (--lan) security model. No camera is opened and no network is used."""
import pytest

import server
from server import Baseline, MetricBaseline, Pairing, create_app, evaluate_composure


# ---------------------------------------------------------------- baselines + composure

def test_elapsed_time_alone_never_makes_a_baseline_ready():
    m = MetricBaseline()
    m.add(0.0, 70.0)
    for i in range(1, 200):
        m.add(i * 0.5, None)
    assert not m.ready


def test_ready_after_60_s_with_30_s_valid():
    m = MetricBaseline()
    for i in range(0, 121):
        m.add(i * 0.5, 70.0)
    assert m.ready and m.mean() == 70.0


def test_half_coverage_over_60_s_is_ready():
    m = MetricBaseline()
    for i in range(0, 121):
        m.add(i * 0.5, 72.0 if i % 2 == 0 else None)
    assert m.ready


def test_mean_hidden_until_ready():
    m = MetricBaseline()
    for i in range(0, 50):
        m.add(i * 0.5, 70.0)
    assert m.mean() is None


def test_weak_heart_does_not_block_other_baselines():
    b = Baseline()
    for i in range(0, 130):
        b.add(i * 0.5, heart=None, breath=12.0, blink=17.0)
    assert b.metrics["breath"].ready and b.metrics["blink"].ready
    assert not b.metrics["heart"].ready and not b.ready


def test_composure_states():
    assert evaluate_composure(None, None, None, 15, 12, 70)["state"] == "calibrating"
    assert evaluate_composure(None, None, 68.0, None, None, 70.0)["state"] == "insufficient"
    assert evaluate_composure(None, 12.0, 68.0, None, 12.5, 70.0)["state"] == "calm"
    c = evaluate_composure(None, 12.0, 68.0, None, 15.5, 80.0)
    assert c["state"] == "elevated" and c["breath_high"] and c["hr_high"]
    assert evaluate_composure(17.0, None, None, 8.0, None, None)["state"] == "elevated"
    c = evaluate_composure(2.0, 12.0, 68.0, 0.0, 12.0, 70.0)
    assert c["blink_baseline_too_low"] and "blink" not in c["used"]


# ---------------------------------------------------------------- home Wi-Fi mode

class FakeShared:
    source = "browser"

    def get_readings(self):
        return {"running": True}

    def start_session(self):
        return 1

    def current_session(self):
        return 1


LAN_IP = "192.168.1.20"
PORT = 5001
ORIGIN = f"https://{LAN_IP}:{PORT}"


@pytest.fixture()
def lan_client():
    lan = {"ip": LAN_IP, "pairing": Pairing()}
    web = create_app(FakeShared(), PORT, None, lan)
    web.testing = True
    client = web.test_client()
    return client, lan["pairing"]


def post_pair(client, code, ip="192.168.1.30"):
    return client.post("/api/pair", json={"code": code}, base_url=ORIGIN,
                       headers={"Origin": ORIGIN, "X-Cuore-Client": "1"},
                       environ_base={"REMOTE_ADDR": ip})


def test_pages_load_but_data_needs_pairing(lan_client):
    client, _ = lan_client
    assert client.get("/app", base_url=ORIGIN).status_code == 200
    assert client.get("/api/readings", base_url=ORIGIN).status_code == 401
    assert client.get("/video", base_url=ORIGIN).status_code == 401


def test_wrong_code_is_refused(lan_client):
    client, _ = lan_client
    r = post_pair(client, "AAAA-AAAA")
    assert r.status_code == 403 and "Set-Cookie" not in r.headers


def test_right_code_pairs_with_a_strict_cookie(lan_client):
    client, pairing = lan_client
    r = post_pair(client, pairing.display.lower())          # case and dash don't matter
    assert r.status_code == 200
    cookie = r.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=Strict" in cookie
    assert pairing.code not in cookie                      # the cookie is a token, not the code
    assert client.get("/api/readings", base_url=ORIGIN).status_code == 200


def test_pairing_is_rate_limited(lan_client):
    client, pairing = lan_client
    for _ in range(server.PAIR_FAILS_PER_MIN):
        assert post_pair(client, "WRONGCODE").status_code == 403
    assert post_pair(client, pairing.code).status_code == 429   # even the right code, once locked


def test_pairing_needs_same_origin_and_client_header(lan_client):
    client, pairing = lan_client
    r = client.post("/api/pair", json={"code": pairing.code}, base_url=ORIGIN, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/pair", json={"code": pairing.code}, base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert r.status_code == 403


def test_other_hosts_are_refused_in_lan_mode(lan_client):
    client, _ = lan_client
    assert client.get("/app", base_url=f"https://evil.example:{PORT}").status_code == 403
    assert client.get("/app", base_url=f"http://127.0.0.1:{PORT}").status_code == 403


def test_default_mode_is_unchanged():
    web = create_app(FakeShared(), PORT, None)
    web.testing = True
    client = web.test_client()
    base = f"http://127.0.0.1:{PORT}"
    assert client.get("/api/readings", base_url=base).status_code == 200      # no pairing needed
    assert client.post("/api/pair", json={}, base_url=base,
                       headers={"Origin": base, "X-Cuore-Client": "1"}).status_code == 404
    assert client.get("/app", base_url=f"http://{LAN_IP}:{PORT}").status_code == 403   # loopback only


def test_pairing_codes_are_random_and_unambiguous():
    codes = {Pairing().code for _ in range(200)}
    assert len(codes) == 200
    assert all(len(c) == server.PAIR_LEN and not set(c) & set("01OIL") for c in codes)


# ---------------------------------------------------------------- heart signal quality threshold

class FakeRppg:
    def __init__(self, sqi):
        self.sqi = sqi


def test_good_sqi_is_exactly_0_22():
    assert server.vs.RppgHeartRate.GOOD_SQI == 0.22


@pytest.mark.parametrize("sqi, expected", [
    (0.10, "weak"), (0.15, "weak"), (0.219, "weak"), (0.220, "weak"),   # SQI <= 0.22: not good
    (0.221, "good"), (0.30, "good"), (0.50, "good"),                   # SQI > 0.22: good
    (None, "weak"),                                       # no quality reported: not good
])
def test_heart_signal_classification_boundary(sqi, expected):
    code, _ = server.signal_status(True, 72.0, FakeRppg(sqi), None)
    assert code == expected


def test_status_text_keeps_the_real_sqi():
    _, (text, _) = server.signal_status(True, 72.0, FakeRppg(0.221), None)
    assert "0.22" in text                                  # reported as measured, never raised


def test_no_face_and_measuring_are_unchanged():
    assert server.signal_status(False, 72.0, FakeRppg(0.9), None)[0] == "no_face"
    assert server.signal_status(True, None, FakeRppg(0.9), None)[0] == "measuring"


def test_heart_baseline_collects_only_good_seconds():
    # mirrors the processing loop: heart=live_bpm if status_code == "good" else None
    def run(sqi):
        b = MetricBaseline()
        for i in range(0, 121):
            code, _ = server.signal_status(True, 70.0, FakeRppg(sqi), None)
            b.add(i * 0.5, 70.0 if code == "good" else None)
        return b
    assert not run(0.220).ready and run(0.220).valid_sec() == 0
    assert run(0.221).ready and run(0.221).mean() == 70.0


def test_readings_publish_the_threshold():
    readings = server.SharedState("browser").get_readings()
    assert readings["signal_quality_threshold"] == 0.22


# ---------------------------------------------------------------- 10 s calibration excluded from Average BPM

@pytest.mark.parametrize("elapsed, status, counts", [
    (0.0, "good", False), (5.0, "good", False), (9.9, "good", False),   # calibration
    (10.0, "good", True),                                                # boundary: post-calibration
    (11.0, "good", True), (300.0, "good", True),
    (11.0, "weak", False), (11.0, "measuring", False), (11.0, "no_face", False),   # invalid quality
    (None, "good", False),                                               # no session clock yet
])
def test_counts_toward_average(elapsed, status, counts):
    assert server.counts_toward_average(elapsed, status) is counts


def test_calibration_is_exactly_10_s():
    assert server.CALIBRATION_SEC == 10.0


def test_average_accumulates_only_eligible_samples():
    # one sample per second, signal good throughout except a weak patch at 20–24 s
    samples = [(t, 60.0 + t, "weak" if 20 <= t < 25 else "good") for t in range(0, 40)]
    used = [bpm for t, bpm, st in samples if server.counts_toward_average(float(t), st)]
    assert len(used) == 40 - 10 - 5                       # 10 s calibration and 5 weak seconds left out
    assert min(used) == 70.0                              # first counted sample is the one at 10 s
    assert sum(used) / len(used) == pytest.approx(sum(60.0 + t for t in range(10, 40) if not 20 <= t < 25) / 25)
    # the average grows as eligible samples arrive and ignores everything before 10 s
    running = [sum(used[:k]) / k for k in range(1, len(used) + 1)]
    assert running[0] == 70.0 and running[-1] > running[0]


def test_new_session_resets_the_calibration_clock():
    shared = server.SharedState("browser")
    shared.start_session()
    assert shared.get_readings()["session"]["elapsed"] is None
    assert shared.get_readings()["heart_in_average"] is False


def test_processing_loop_times_samples_from_the_first_frame():
    import inspect
    src = inspect.getsource(server.processing_loop)
    # the clock starts with the session's first frame and every published sample carries its elapsed time
    assert "s.started = now" in src
    assert "elapsed = now - s.started" in src
    assert "counts_toward_average(elapsed, status_code)" in src
    assert server.Session.__init__.__code__.co_names.count("started") == 1   # reset per Session object


# ----- heart-rate jump check -----

def test_a_one_off_heart_spike_is_flagged_but_steady_readings_are_not():
    check = server.HeartJumpCheck()
    for bpm in (70.0, 71.0, 72.0, 70.5, 71.5, 72.5):
        assert check.check(bpm, good=True) is False
    assert check.check(151.0, good=True) is True          # the spike from a real session
    assert check.check(151.0, good=True) is True          # same reading on the next frame: still flagged
    assert check.check(71.0, good=True) is False          # back to normal straight away


def test_a_lasting_heart_rate_change_is_accepted_within_a_few_seconds():
    check = server.HeartJumpCheck()
    for i in range(10):
        check.check(70.0 + i % 3 * 0.5, good=True)
    flagged = [check.check(95.0 + i % 3 * 0.5, good=True) for i in range(10)]
    assert flagged[0] is True and flagged[-1] is False      # never held back for good
    assert sum(flagged) <= check.MIN_HISTORY + 1


def test_weak_or_missing_heart_readings_are_never_flagged_as_jumps():
    check = server.HeartJumpCheck()
    for bpm in (70.0, 71.0, 72.0, 70.5, 71.5):
        check.check(bpm, good=True)
    assert check.check(140.0, good=False) is False         # already provisional for its quality
    assert check.check(None, good=True) is False
    assert len(check.recent) == 5                           # and they don't move the comparison level
