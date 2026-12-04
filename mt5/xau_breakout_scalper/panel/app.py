"""XauBot panel: control the MT5 gold bot from your phone.

Run on the Windows machine (or VPS) where MT5 is installed:
    start_panel.bat            (creates .venv, installs requirements, starts the panel)
Then reach it from your phone through Tailscale (see README.md). The panel only
listens on 127.0.0.1 by default; do not expose it to the internet directly.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sys
import time
from datetime import timedelta
from functools import wraps
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, abort, jsonify, request, send_from_directory, session

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
load_dotenv(HERE / ".env")

from bot import BotController, CredentialStore, InputError  # noqa: E402
import winplatform  # noqa: E402

STATIC = HERE / "static"
SIMULATE = os.environ.get("PANEL_SIMULATE", "0") == "1"
PASSWORD = os.environ.get("PANEL_PASSWORD", "")
HOST = os.environ.get("PANEL_HOST", "127.0.0.1")
PORT = int(os.environ.get("PANEL_PORT", "8710"))
_default_data = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / ("XauBotPanel" if os.name == "nt" else ".xaubotpanel")
DATA_DIR = Path(os.environ.get("PANEL_DATA_DIR", str(_default_data))).expanduser()
TERMINAL_DIR = os.environ.get("MT5_TERMINAL_DIR", "")

MAX_FAILS, LOCK_SECONDS = 5, 15 * 60


def _fail(msg: str) -> None:
    print(f"\nERROR: {msg}\n", file=sys.stderr)
    sys.exit(1)


if len(PASSWORD) < 12:
    _fail("Set PANEL_PASSWORD in panel\\.env to at least 12 characters. It protects your broker login.")
DATA_DIR.mkdir(parents=True, exist_ok=True)

if SIMULATE:
    from simulator import SimTerminal

    tdir = DATA_DIR / "sim_terminal"
    terminal = SimTerminal(tdir)
    # simulation only: obviously NOT secure, just lets you try the "remember" option
    store = CredentialStore(DATA_DIR / "credentials.bin", lambda b: b"SIM" + b[::-1], lambda b: b[3:][::-1])
else:
    if not winplatform.IS_WINDOWS:
        _fail("The panel controls MetaTrader 5, which runs on Windows. Use PANEL_SIMULATE=1 to try it elsewhere.")
    if not TERMINAL_DIR or not (Path(TERMINAL_DIR) / "terminal64.exe").exists():
        _fail("Set MT5_TERMINAL_DIR in panel\\.env to the folder that contains terminal64.exe (e.g. C:\\MT5Bot).")
    tdir = Path(TERMINAL_DIR)
    terminal = winplatform.WindowsTerminal(tdir)
    store = CredentialStore(DATA_DIR / "credentials.bin", winplatform.dpapi_protect, winplatform.dpapi_unprotect)

bot = BotController(terminal, tdir, DATA_DIR, store, simulate=SIMULATE)

# --------------------------------------------------------------------------- Flask
app = Flask(__name__, static_folder=None)
key_file = DATA_DIR / "session_key"
if not key_file.exists():
    key_file.write_bytes(secrets.token_bytes(32))
app.secret_key = key_file.read_bytes()
app.config.update(
    MAX_CONTENT_LENGTH=64 * 1024,
    SESSION_COOKIE_NAME="xaubot",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Strict",
    SESSION_COOKIE_SECURE=os.environ.get("PANEL_COOKIE_SECURE", "1") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
)
# changing PANEL_PASSWORD logs out every existing session
PW_TAG = hashlib.sha256(b"xaubot:" + PASSWORD.encode()).hexdigest()[:16]
_fails: list[float] = []


def _locked_for() -> int:
    now = time.time()
    _fails[:] = [t for t in _fails if now - t < LOCK_SECONDS]
    return int(LOCK_SECONDS - (now - _fails[0])) if len(_fails) >= MAX_FAILS else 0


def authed() -> bool:
    return session.get("auth") is True and session.get("pw") == PW_TAG


def api(fn):
    """Login required; state-changing requests also need the CSRF token header."""
    @wraps(fn)
    def wrapper(*a, **kw):
        if not authed():
            return jsonify(error="Please log in"), 401
        if request.method != "GET":
            token = request.headers.get("X-CSRF-Token", "")
            if not token or not hmac.compare_digest(token, session.get("csrf", "")):
                return jsonify(error="Session expired, reload the page"), 403
        try:
            return fn(*a, **kw)
        except InputError as e:
            return jsonify(error=str(e)), 400
    return wrapper


@app.after_request
def headers(resp):
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if request.path.startswith("/api/") or request.path == "/":
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.errorhandler(404)
@app.errorhandler(405)
@app.errorhandler(413)
@app.errorhandler(500)
def err(e):
    code = getattr(e, "code", 500)
    return jsonify(error={404: "Not found", 405: "Not allowed", 413: "Too large"}.get(code, "Server error")), code


# --------------------------------------------------------------------------- pages
@app.get("/")
def index():
    return send_from_directory(STATIC, "index.html")


@app.get("/static/<path:name>")
def static_file(name):
    return send_from_directory(STATIC, name)


@app.get("/manifest.webmanifest")
def manifest():
    return send_from_directory(STATIC, "manifest.webmanifest", mimetype="application/manifest+json")


@app.get("/sw.js")
def sw():
    resp = send_from_directory(STATIC, "sw.js", mimetype="text/javascript")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


# --------------------------------------------------------------------------- auth
@app.get("/api/session")
def get_session():
    return jsonify(authenticated=authed(), csrf=session.get("csrf") if authed() else None,
                   locked_for=_locked_for(), simulate=SIMULATE)


@app.post("/api/login")
def login():
    if not request.is_json:
        abort(400)
    wait = _locked_for()
    if wait:
        return jsonify(error=f"Too many wrong passwords. Try again in {wait // 60 + 1} min."), 429
    pw = str((request.get_json(silent=True) or {}).get("password", ""))
    if not hmac.compare_digest(pw.encode(), PASSWORD.encode()):
        _fails.append(time.time())
        time.sleep(1)
        left = MAX_FAILS - len(_fails)
        return jsonify(error="Wrong password" + (f" ({left} tries left)" if 0 < left <= 3 else "")), 401
    _fails.clear()
    session.clear()
    session.permanent = True
    session.update(auth=True, pw=PW_TAG, csrf=secrets.token_urlsafe(24))
    return jsonify(ok=True, csrf=session["csrf"])


@app.post("/api/logout")
@api
def logout():
    session.clear()
    return jsonify(ok=True)


# --------------------------------------------------------------------------- bot
@app.get("/api/state")
@api
def state():
    return jsonify(bot.view())


@app.post("/api/connect")
@api
def connect():
    b = request.get_json(silent=True) or {}
    bot.connect(login=b.get("login", ""), password=str(b.get("password", "")), server=b.get("server", ""),
                live=b.get("mode") == "live", live_phrase=str(b.get("live_phrase", "")),
                remember=bool(b.get("remember")), settings=b.get("settings") or {})
    return jsonify(ok=True)


@app.post("/api/stop")
@api
def stop():
    bot.stop(close_positions=bool((request.get_json(silent=True) or {}).get("close_positions", True)))
    return jsonify(ok=True)


@app.post("/api/command")
@api
def command():
    b = request.get_json(silent=True) or {}
    cmd = str(b.get("command", ""))
    if cmd == "reset_dd" and str(b.get("confirm", "")).strip().upper() != "RESET":
        raise InputError("Type RESET to confirm")
    return jsonify(ok=True, id=bot.command(cmd))


@app.post("/api/forget")
@api
def forget():
    bot.forget()
    return jsonify(ok=True)


def main() -> None:
    if HOST not in ("127.0.0.1", "localhost", "::1"):
        print(f"WARNING: listening on {HOST}. Anyone who can reach this address sees the login page. "
              "Prefer 127.0.0.1 + 'tailscale serve'.")
    print(f"XauBot panel{' (SIMULATION)' if SIMULATE else ''} on http://{HOST}:{PORT}  data: {DATA_DIR}")
    try:
        from waitress import serve
        serve(app, host=HOST, port=PORT, threads=8, ident="XauBot")
    except ImportError:
        app.run(host=HOST, port=PORT, threaded=True)


if __name__ == "__main__":
    main()
