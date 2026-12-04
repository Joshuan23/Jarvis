"""The Linux (MT5 under Wine) platform of the panel, with a stand-in `wine` command (fakewine.py)
that runs the panel's simulated terminal as a separate process. No Windows program runs here,
so this tests process control, retries, credential storage and the panel flow, not MT5 itself."""
import importlib.util
import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("cryptography")
if not Path("/proc/self/environ").exists():
    pytest.skip("needs Linux /proc", allow_module_level=True)

from wineplatform import FileKeyCipher, WineTerminal, windows_path  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PW = "correct horse battery"


@pytest.fixture()
def fake(tmp_path, monkeypatch):
    """A Wine prefix, an MT5 folder and fake wine/wineserver commands first on PATH."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    src = (HERE / "fakewine.py").read_text()
    for name in ("wine", "wineserver"):
        p = bindir / name
        p.write_text(f"#!{sys.executable}\nFAKEWINE_PANEL = {str(ROOT / 'panel')!r}\n{src}")
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
    prefix = tmp_path / "prefix"
    tdir = prefix / "drive_c" / "Program Files" / "MetaTrader 5"
    (tdir / "MQL5" / "Experts").mkdir(parents=True)
    (tdir / "terminal64.exe").write_bytes(b"MZ")
    (tdir / "MQL5" / "Experts" / "XauBreakoutScalper.ex5").write_bytes(b"EX5")
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    yield prefix, tdir
    WineTerminal(tdir, prefix).stop(timeout=2)


def write_launch(tdir, ini_dir, login="5012345", password="pw", server="SimBroker-Demo"):
    """What BotController writes before a start (enough for the simulated EA)."""
    from bot import LAUNCH_FILE, SET_FILE, build_ini, build_set, validate_settings
    (tdir / "MQL5" / "Presets").mkdir(parents=True, exist_ok=True)
    (tdir / "MQL5" / "Files").mkdir(parents=True, exist_ok=True)
    (tdir / "MQL5" / "Presets" / SET_FILE).write_text(build_set(validate_settings({}), False, "abc"))
    (tdir / "MQL5" / "Files" / LAUNCH_FILE).write_text("abc\r\n")
    ini = ini_dir / "start.ini"
    ini.write_text(build_ini(int(login), password, server, "XAUUSD"))
    return ini


def status(tdir):
    try:
        return json.loads((tdir / "MQL5" / "Files" / "XauBreakoutScalper_status.json").read_text())
    except (OSError, ValueError):
        return {}


def wait(cond, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(0.2)
    return False


def test_windows_path():
    assert windows_path(Path("/home/xaubot/data/launch/start_1.ini")) == "Z:\\home\\xaubot\\data\\launch\\start_1.ini"


def test_cipher_roundtrip_key_file_and_tamper(tmp_path):
    key = tmp_path / "cfg" / "credentials.key"
    c = FileKeyCipher(key)
    blob = c.protect(b'{"password": "s3cret"}')
    assert b"s3cret" not in blob and blob.startswith(b"XB1")
    assert c.unprotect(blob) == b'{"password": "s3cret"}'
    assert stat.S_IMODE(key.stat().st_mode) == 0o600 and len(key.read_bytes()) == 32
    assert FileKeyCipher(key).unprotect(blob) == b'{"password": "s3cret"}'      # same key file, new object
    with pytest.raises(Exception):
        c.unprotect(blob[:-1] + bytes([blob[-1] ^ 1]))
    with pytest.raises(Exception):
        FileKeyCipher(tmp_path / "other.key").unprotect(blob)                 # a different key


def test_start_stop_and_ownership(fake, tmp_path):
    prefix, tdir = fake
    t = WineTerminal(tdir, prefix)
    other = WineTerminal(tdir, tmp_path / "another-prefix")
    assert not t.is_alive()
    ini = write_launch(tdir, tmp_path)
    pid = t.start(ini)
    assert pid and t.is_alive() and t.running_pids()
    assert not other.is_alive()                     # only processes of OUR Wine prefix count
    assert wait(lambda: status(tdir).get("state") == "running")
    calls = (prefix / "calls.log").read_text()
    assert "/portable /config:Z:\\" in calls
    t.stop(timeout=10)
    assert not t.is_alive()
    assert status(tdir)["state"] == "stopped"       # closed gracefully: the EA wrote its last status
    assert "taskkill /IM terminal64.exe" in (prefix / "calls.log").read_text()


def test_forced_stop_when_close_is_ignored(fake, tmp_path):
    prefix, tdir = fake
    (prefix / "ignore_close").write_text("1")
    t = WineTerminal(tdir, prefix)
    t.start(write_launch(tdir, tmp_path))
    assert t.is_alive()
    t0 = time.time()
    t.stop(timeout=2)
    assert not t.is_alive() and time.time() - t0 < 15
    assert "wineserver -k" in (prefix / "calls.log").read_text()


def test_start_retries_when_wine_aborts(fake, tmp_path):
    prefix, tdir = fake
    (prefix / "crash_next").write_text("2")
    t = WineTerminal(tdir, prefix, log_path=tmp_path / "wine.log")
    t.start(write_launch(tdir, tmp_path))
    assert t.is_alive()
    assert "free(): invalid pointer" in (tmp_path / "wine.log").read_text()
    (prefix / "crash_next").write_text("5")
    t.stop(timeout=5)
    with pytest.raises(RuntimeError, match="could not start MT5"):
        t.start(write_launch(tdir, tmp_path))


# --------------------------------------------------------------------------- the panel, end to end
@pytest.fixture()
def panel(fake, tmp_path, monkeypatch):
    prefix, tdir = fake
    data = tmp_path / "data"
    env = {"PANEL_BACKEND": "terminal", "PANEL_SIMULATE": "0", "PANEL_PASSWORD": PW, "PANEL_DATA_DIR": str(data),
           "MT5_TERMINAL_DIR": str(tdir), "WINEPREFIX": str(prefix), "DISPLAY": ":99",
           "PANEL_KEY_FILE": str(tmp_path / "keys" / "credentials.key"), "PANEL_START_TIMEOUT": "20"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    spec = importlib.util.spec_from_file_location(f"xaubot_wine_app_{time.time_ns()}", ROOT / "panel" / "app.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    c = mod.app.test_client()
    c.mod = mod
    r = c.post("/api/login", json={"password": PW}, base_url="https://localhost")
    assert r.status_code == 200
    c.csrf = r.get_json()["csrf"]
    yield c, prefix, tdir, data
    mod.bot.term.stop(timeout=2)


def api(c, method, path, body=None):
    kw = {"base_url": "https://localhost", "headers": {"X-CSRF-Token": c.csrf}}
    return c.get(path, **kw) if method == "GET" else c.post(path, json=body or {}, **kw)


def wait_view(c, cond, timeout=30):
    deadline = time.time() + timeout
    v = {}
    while time.time() < deadline:
        v = api(c, "GET", "/api/state").get_json()
        if cond(v):
            return v
        time.sleep(0.3)
    raise AssertionError(f"timed out: {v.get('label')} {v.get('last_error')} {v.get('events', [])[-4:]}")


def test_panel_runs_mt5_under_wine(panel):
    c, prefix, tdir, data = panel
    assert c.mod.bot.start_timeout == 20 and type(c.mod.bot.term).__name__ == "WineTerminal"
    v = api(c, "GET", "/api/state").get_json()
    assert v["can_remember"] is True and v["phase"] == "stopped"
    r = api(c, "POST", "/api/connect", {"login": "5012345", "password": "demo-Pass!9", "server": "SimBroker-Demo",
                                        "mode": "demo", "remember": True, "settings": {"risk_percent": 0.5}})
    assert r.status_code == 200, r.get_json()
    v = wait_view(c, lambda v: v["phase"] == "good")
    assert v["status"]["risk_pct"] == 0.5 and v["remembered"] and v["terminal_running"]
    assert not list((data / "launch").glob("*.ini"))                     # the password file is gone
    blob = (data / "credentials.bin").read_bytes()
    assert b"demo-Pass!9" not in blob and b"demo-Pass!9" not in (data / "credentials_meta.json").read_bytes()

    cid = api(c, "POST", "/api/command", {"command": "pause"}).get_json()["id"]
    wait_view(c, lambda v: v["status"] and v["status"].get("last_cmd_id") == cid and v["label"] == "Paused")

    # the terminal dies (crash, out of memory...): the watchdog restarts it with the remembered login
    first = v["status"]["launch_id"]
    c.mod.bot.term.stop(timeout=1)
    c.mod.bot._check_terminal()
    v = wait_view(c, lambda v: v["status"] and v["status"]["launch_id"] != first and v["phase"] in ("good", "warning"))
    assert any("restarting" in e for e in v["events"])

    assert api(c, "POST", "/api/stop", {"close_positions": True}).status_code == 200
    v = wait_view(c, lambda v: v["phase"] == "stopped" and not v["busy"])
    assert not v["terminal_running"] and not c.mod.bot.term.is_alive()


def test_panel_reports_wrong_password(panel):
    c, *_ = panel
    r = api(c, "POST", "/api/connect", {"login": "5012345", "password": "wrong", "server": "SimBroker-Demo",
                                        "mode": "demo", "remember": False, "settings": {}})
    assert r.status_code == 200
    v = wait_view(c, lambda v: v["label"] == "Not connected")
    assert any("authorization" in line and "failed" in line for line in v["terminal_log"])
    api(c, "POST", "/api/stop", {"close_positions": False})
    wait_view(c, lambda v: v["phase"] == "stopped" and not v["busy"])
