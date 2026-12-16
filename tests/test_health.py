"""Health check and watchdog."""
import datetime as dt
import json
import time

import pytest

from kitchen import config as C
from kitchen import health, state, watchdog
from kitchen.db import connect, kv_set


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("KITCHEN_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(C, "ROOT", tmp_path)
    secrets_ = {}
    monkeypatch.setattr(C, "get_secret", lambda n: secrets_.get(n))
    monkeypatch.setattr(C, "set_secret", lambda n, v: secrets_.__setitem__(n, v))
    cfg = C.load()
    cfg["capture"]["active_hours"] = "00:00-23:59"
    return cfg, connect(cfg), secrets_


class Notes:
    def __init__(self):
        self.texts = []

    def send_text(self, title, body, kind="reminder"):
        self.texts.append((title, body))
        return True


def by_id(rep):
    return {r["id"]: r for r in rep["results"]}


def test_key_check_explains_missing_refused_and_working_keys(env):
    cfg, con, secrets_ = env
    r = health.check_key(cfg)
    assert r["status"] == "fail" and r["action"] == "setkey"
    secrets_["anthropic"] = "sk-ant-test"
    assert health.check_key(cfg)["status"] == "ok"

    class Refused(Exception):
        pass
    Refused.__name__ = "AuthenticationError"

    def refusing(key):
        class M:
            def list(self, limit=1):
                raise Refused("bad key")
        return type("Client", (), {"models": M()})()

    r = health.check_key(cfg, deep=True, client_factory=refusing)
    assert r["status"] == "fail" and "refused" in r["detail"]
    ok = lambda k: type("Client", (), {"models": type("M", (), {"list": lambda self, limit=1: []})()})()  # noqa: E731
    assert health.check_key(cfg, deep=True, client_factory=ok)["status"] == "ok"
    cfg["analysis"]["backend"] = cfg["fridge"]["backend"] = "ollama"
    secrets_.clear()
    assert health.check_key(cfg)["status"] == "skip"  # no Claude at all: no key needed


def test_listener_check_tells_running_paused_crashed_and_quiet_hours_apart(env):
    cfg, con, _ = env
    now = time.time()
    assert health.check_listener(cfg, con, now)["status"] == "fail"  # never started
    state.write_state(cfg, running=True, listening=True, reason="on")
    assert health.check_listener(cfg, con, time.time())["status"] == "ok"
    state.write_state(cfg, running=False, error="microphone problem: Error opening InputStream")
    r = health.check_listener(cfg, con, time.time())
    assert r["status"] == "fail" and r["action"] == "restart" and "Privacy > Microphone" in r["fix"]
    state.write_state(cfg, running=False)
    cfg["capture"]["active_hours"] = "03:00-03:01"
    later = dt.datetime.now().replace(hour=12, minute=0).timestamp()
    assert health.check_listener(cfg, con, later)["status"] == "warn"  # off, but nothing is being missed


def test_microphone_check_spots_missing_silent_and_working_mics(env):
    import numpy as np

    cfg, _, _ = env

    class SD:
        def __init__(self, devs, level):
            self.devs, self.level = devs, level

        def query_devices(self):
            return self.devs

        def rec(self, n, **kw):
            return np.full((n, 1), self.level, dtype="float32")

        def wait(self):
            pass

    mic = [{"name": "USB mic", "max_input_channels": 1}]
    assert health.check_microphone(cfg, SD([{"name": "Speakers", "max_input_channels": 0}], 0.1))["status"] == "fail"
    assert "silence" in health.check_microphone(cfg, SD(mic, 0.0))["detail"]
    assert health.check_microphone(cfg, SD(mic, 0.0005))["status"] == "warn"
    assert health.check_microphone(cfg, SD(mic, 0.02))["status"] == "ok"
    cfg["capture"]["device"] = "Blue Yeti"
    assert "isn't connected" in health.check_microphone(cfg, SD(mic, 0.02))["detail"]


def test_phone_tasks_analysis_and_packages_checks(env):
    cfg, con, _ = env
    now = time.time()
    assert health.check_phone(cfg, con, now)["status"] == "fail"  # nobody would hear about anything
    cfg["ntfy"]["topic"] = "kitchen-x"
    assert health.check_phone(cfg, con, now)["status"] == "ok"
    cfg["phone"]["enabled"] = True
    con.execute("INSERT INTO devices(id,name,person,token_hash,created,last_seen) VALUES('d1','Pixel','Sam','h',?,?)",
                (now - 86400, now - 7200))
    con.commit()
    assert health.check_phone(cfg, con, now)["status"] == "warn"  # paired, but quiet for 2 hours

    rows = [{"name": t, "state": "Ready", "result": 0} for t in health.TASKS]
    assert health.check_tasks(run=lambda: json.dumps(rows))["status"] == "ok"
    assert "Kitchen Watchdog" in health.check_tasks(run=lambda: json.dumps(rows[:-1]))["detail"]
    rows[0]["state"] = "Disabled"
    assert health.check_tasks(run=lambda: json.dumps(rows))["status"] == "fail"

    assert health.check_analysis(cfg, con, now)["status"] == "warn"  # none yet
    kv_set(con, "last_analyze", str(now - 3600))
    assert health.check_analysis(cfg, con, now)["status"] == "ok"
    kv_set(con, "last_analyze_error", "RateLimitError: out of credit")
    assert "out of credit" in health.check_analysis(cfg, con, now)["detail"]

    def importer(name):
        if name == "onnxruntime":
            raise OSError("DLL load failed")
        return object()
    r = health.check_packages(importer)
    assert r["status"] == "fail" and "onnxruntime" in r["detail"]


def test_full_report_is_saved_and_one_broken_check_never_hides_the_rest(env, monkeypatch):
    cfg, con, _ = env
    monkeypatch.setattr(health, "check_ollama", lambda cfg: 1 / 0)
    rep = health.run(cfg, con)
    ids = by_id(rep)
    assert {"python", "packages", "storage", "listener", "key"} <= set(ids)
    assert rep["overall"] == "fail" and any("ZeroDivisionError" in r["detail"] for r in rep["results"])
    s = health.summary(cfg)
    assert s["fail"] >= 1 and s["first"]


def test_watchdog_restarts_then_alerts_once_then_says_when_it_is_back(env, monkeypatch):
    cfg, con, _ = env
    monkeypatch.setattr(health, "check_dashboard", lambda cfg: health._r("dashboard", "Dashboard", "ok", ""))
    started, notes = [], Notes()
    start = lambda name: started.append(name) or True  # noqa: E731
    t0 = time.time()
    state.write_state(cfg, running=False, error="microphone problem: device unavailable")

    r = watchdog.tick(cfg, con, notes, t0, start)
    assert started == ["Kitchen Capture"] and not notes.texts and "restarted the listener" in r["actions"]
    watchdog.tick(cfg, con, notes, t0 + 300, start)
    assert not notes.texts  # 5 minutes: give the restart a chance
    watchdog.tick(cfg, con, notes, t0 + 600, start)
    assert len(notes.texts) == 1 and notes.texts[0][0] == "Kitchen stopped listening"
    assert "device unavailable" in notes.texts[0][1]
    for k in range(3, 8):
        watchdog.tick(cfg, con, notes, t0 + k * 300, start)
    assert len(notes.texts) == 1  # no nagging every 5 minutes
    assert started.count("Kitchen Capture") == watchdog.MAX_RESTARTS_PER_HOUR  # doesn't hammer a missing mic

    state.write_state(cfg, running=True, listening=True, reason="on")
    monkeypatch.setattr(time, "time", lambda: t0 + 2400)
    state.write_state(cfg, running=True, listening=True, reason="on")
    watchdog.tick(cfg, con, notes, t0 + 2400, start)
    assert notes.texts[-1][0] == "Kitchen is listening again" and len(notes.texts) == 2
    watchdog.tick(cfg, con, notes, t0 + 2700, start)
    assert len(notes.texts) == 2


def test_watchdog_leaves_paused_and_away_alone_and_restarts_the_dashboard(env, monkeypatch):
    cfg, con, _ = env
    from kitchen import capture

    started, notes = [], Notes()
    monkeypatch.setattr(capture, "is_paused", lambda cfg: True)
    monkeypatch.setattr(health, "check_dashboard", lambda cfg: health._r("dashboard", "Dashboard", "fail", "down"))
    t0 = time.time()
    for k in range(5):
        watchdog.tick(cfg, con, notes, t0 + k * 600, lambda n: started.append(n) or True)
    assert "Kitchen Capture" not in started and not notes.texts
    assert started.count("Kitchen Dashboard") == 5


def test_dashboard_health_page_endpoints(env):
    from kitchen.ui import api, server

    cfg, con, secrets_ = env
    rep = server.dispatch(cfg, con, "GET", "health", {}, {})
    assert by_id(rep)["key"]["action"] == "setkey"
    with pytest.raises(api.ApiError):
        server.dispatch(cfg, con, "POST", "setkey", {}, {"key": "hello"})
    out = server.dispatch(cfg, con, "POST", "setkey", {}, {"key": "sk-ant-" + "x" * 30})
    assert secrets_["anthropic"].startswith("sk-ant-") and out["id"] == "key"
    assert "health" in server.dispatch(cfg, con, "GET", "status", {}, {})
    cfg["_demo"] = True
    assert server.dispatch(cfg, con, "GET", "health", {}, {})["demo"]
