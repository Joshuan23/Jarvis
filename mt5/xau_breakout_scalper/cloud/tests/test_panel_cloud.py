"""End-to-end: the real panel app (panel/app.py) with PANEL_BACKEND=cloud in simulation mode
(SimBroker instead of MetaApi), driven through its HTTP API like the phone does."""
import importlib.util
import json
import shutil
import time
from pathlib import Path

import pytest

from cloud.controller import CloudController, make_broker_factory

ROOT = Path(__file__).resolve().parents[2]
PW = "correct horse battery"
EA_KEYS = {"state", "connected", "algo_allowed", "login", "trade_mode", "currency", "balance", "equity",
           "free_margin", "bid", "ask", "spread", "halted_dd", "daily_paused", "remote_paused", "day_start_equity",
           "peak_equity", "daily_limit_pct", "peak_dd_limit_pct", "risk_pct", "position", "today", "recent_trades",
           "counters", "last_cmd_id", "last_cmd_result", "messages", "launch_id", "updated_unix"}


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    data = tmp_path_factory.mktemp("cloud_panel")
    env = {"PANEL_BACKEND": "cloud", "PANEL_SIMULATE": "1", "PANEL_PASSWORD": PW, "PANEL_DATA_DIR": str(data)}
    mp = pytest.MonkeyPatch()
    for k, v in env.items():
        mp.setenv(k, v)
    spec = importlib.util.spec_from_file_location("xaubot_cloud_app", ROOT / "panel" / "app.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    c = mod.app.test_client()
    c.base_url = "https://localhost"
    c.mod = mod
    yield c
    mp.undo()


def get(c, path):
    return c.get(path, base_url="https://localhost")


def post(c, path, body, csrf=None):
    return c.post(path, json=body, headers={"X-CSRF-Token": csrf} if csrf else {}, base_url="https://localhost")


def wait_for(c, cond, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        v = get(c, "/api/state").get_json()
        if cond(v):
            return v
        time.sleep(0.2)
    raise AssertionError(f"timed out; last state: phase={v.get('phase')} label={v.get('label')} "
                         f"error={v.get('last_error')} events={v.get('events')[-3:]}")


def login(c):
    r = post(c, "/api/login", {"password": PW})
    assert r.status_code == 200
    return r.get_json()["csrf"]


def connect(c, csrf, **kw):
    body = {"login": "5012345", "password": "pw-demo", "server": "SimBroker-Demo", "mode": "demo",
            "settings": {}, **kw}
    return post(c, "/api/connect", body, csrf)


def test_health_and_auth(client):
    assert get(client, "/healthz").get_json() == {"ok": True}
    assert get(client, "/api/state").status_code == 401
    assert post(client, "/api/login", {"password": "nope"}).status_code == 401
    s = get(client, "/api/session").get_json()
    assert s["backend"] == "cloud" and not s["authenticated"]
    csrf = login(client)
    v = get(client, "/api/state").get_json()
    assert v["backend"] == "cloud" and v["phase"] == "stopped" and v["can_remember"] is False
    assert connect(client, None).status_code == 403                    # CSRF token required
    r = get(client, "/")
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]
    assert "Strict-Transport-Security" not in r.headers                # simulation: plain http allowed
    assert csrf


def test_wrong_password_shows_login_failure(client):
    csrf = login(client)
    assert connect(client, csrf, password="wrong").status_code == 200
    v = wait_for(client, lambda v: not v["busy"] and v["last_error"])
    assert v["phase"] == "error" and "cannot log in" in v["last_error"]
    assert any("authorization failed" in l for l in v["terminal_log"])
    assert v["desired_running"] is False


def test_password_required_for_unknown_account(client):
    csrf = login(client)
    r = connect(client, csrf, password="")
    assert r.status_code == 400 and "password" in r.get_json()["error"]


def test_run_command_restart_stop_forget(client):
    csrf = login(client)
    assert connect(client, csrf, settings={"risk_percent": 0.5}).status_code == 200
    v = wait_for(client, lambda v: v["phase"] == "good")
    st = v["status"]
    assert EA_KEYS <= set(st) and st["trade_mode"] == "demo" and st["risk_pct"] == 0.5
    assert st["state"] == "running" and v["remembered"] is True and v["terminal_running"] is True
    first_launch = st["launch_id"]

    r = post(client, "/api/command", {"command": "pause"}, csrf)
    cid = r.get_json()["id"]
    v = wait_for(client, lambda v: v["status"] and v["status"]["last_cmd_id"] == cid)
    assert v["status"]["remote_paused"] and v["phase"] == "warning" and v["label"] == "Paused"
    assert post(client, "/api/command", {"command": "reset_dd"}, csrf).status_code == 400   # needs RESET
    assert post(client, "/api/command", {"command": "rm -rf"}, csrf).status_code == 400

    # change settings without re-entering the password: MetaApi keeps it
    assert connect(client, csrf, password="", settings={"risk_percent": 0.3}).status_code == 200
    v = wait_for(client, lambda v: v["status"] and v["status"]["launch_id"] != first_launch and v["phase"] in
                 ("good", "warning") and v["status"]["state"] == "running")
    assert v["status"]["risk_pct"] == 0.3
    assert v["status"]["remote_paused"] is True             # the manual pause survives the restart

    assert post(client, "/api/forget", {}, csrf).status_code == 400          # must stop first
    assert post(client, "/api/stop", {"close_positions": True}, csrf).status_code == 200
    v = wait_for(client, lambda v: v["phase"] == "stopped")
    assert v["terminal_running"] is False and v["status"]["state"] == "stopped"
    assert post(client, "/api/forget", {}, csrf).status_code == 200
    v = wait_for(client, lambda v: not v["busy"])
    assert v["remembered"] is False


def test_real_account_needs_live_opt_in(client):
    csrf = login(client)
    assert connect(client, csrf, server="SimBroker-Real").status_code == 200
    v = wait_for(client, lambda v: v["label"] == "Refused to start" and not v["desired_running"])
    assert "live trading was not enabled" in v["status"]["message"] and not v["terminal_running"]
    r = connect(client, csrf, server="SimBroker-Real", mode="live", live_phrase="yes")
    assert r.status_code == 400
    assert connect(client, csrf, server="SimBroker-Real", mode="live",
                   live_phrase="I ACCEPT LIVE TRADING RISK").status_code == 200
    v = wait_for(client, lambda v: v["phase"] == "good")
    assert v["status"]["trade_mode"] == "real" and v["status"]["live_enabled"] is True
    assert post(client, "/api/stop", {"close_positions": True}, csrf).status_code == 200
    wait_for(client, lambda v: v["phase"] == "stopped")


def test_missing_token_is_a_clear_error(tmp_path):
    c = CloudController(tmp_path, make_broker_factory(True), simulate=False, token_set=False)
    with pytest.raises(Exception, match="METAAPI_TOKEN"):
        c.connect("1", "pw", "Srv-Demo", False, "", False, {})
    assert c.view()["token_missing"] is True


def test_resumes_after_a_process_restart(tmp_path):
    a_dir, b_dir = tmp_path / "a", tmp_path / "b"
    a = CloudController(a_dir, make_broker_factory(True), simulate=True)
    a.connect("777", "s3cret-pass", "SimBroker-Demo", False, "", False, {})
    state_file = a_dir / "cloud_state.json"
    on_disk = lambda: json.loads(state_file.read_text()) if state_file.exists() else {}  # noqa: E731
    deadline = time.time() + 15
    while time.time() < deadline and not (a.view()["phase"] == "good" and on_disk().get("resume_ok")):
        time.sleep(0.2)
    assert a.view()["phase"] == "good" and on_disk()["resume_ok"]
    b_dir.mkdir()                                     # "new process" with the same saved state, no password
    shutil.copy(a_dir / "cloud_state.json", b_dir / "cloud_state.json")
    saved = json.loads((b_dir / "cloud_state.json").read_text())
    assert saved["desired_running"] and saved["account"]["metaapi_id"] and "s3cret-pass" not in json.dumps(saved)
    b = CloudController(b_dir, make_broker_factory(True), simulate=True)
    deadline = time.time() + 15
    while time.time() < deadline and b.view()["phase"] != "good":
        time.sleep(0.2)
    assert b.view()["phase"] == "good", (b.view()["label"], b.view()["last_error"], b.view()["events"])
    assert any("Reconnecting bot" in e for e in b.view()["events"])
    for c in (a, b):
        c.stop(False)
