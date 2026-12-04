"""XauBot panel: control the MT5 gold bot from your phone.

Two backends:
  * terminal (default): runs on the Windows machine or VPS where MT5 is installed
        start_panel.bat            (creates .venv, installs requirements, starts the panel)
    and is reached from your phone through Tailscale (see README.md). It listens on
    127.0.0.1 by default; do not expose it to the internet directly.
  * cloud (PANEL_BACKEND=cloud): no computer needed. The bot runs on a cloud host such as
    Render and trades through MetaApi's hosted MT5 terminal (see ../cloud/CLOUD_SETUP.md).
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
BACKEND = os.environ.get("PANEL_BACKEND", "terminal").strip().lower()
PASSWORD = os.environ.get("PANEL_PASSWORD", "")
HOST = os.environ.get("PANEL_HOST", "127.0.0.1")
PORT = int(os.environ.get("PANEL_PORT") or os.environ.get("PORT") or "8710")   # Render sets PORT
_default_data = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / ("XauBotPanel" if os.name == "nt" else ".xaubotpanel")
DATA_DIR = Path(os.environ.get("PANEL_DATA_DIR", str(_default_data))).expanduser()
TERMINAL_DIR = os.environ.get("MT5_TERMINAL_DIR", "")

MAX_FAILS, LOCK_SECONDS = 5, 15 * 60


def _fail(msg: str) -> None:
    print(f"\nERROR: {msg}\n", file=sys.stderr)
    sys.exit(1)


if len(PASSWORD) < 12:
    _fail("Set PANEL_PASSWORD (panel\\.env, or the host's environment settings) to at least 12 characters. "
          "It protects your broker login.")
if BACKEND not in ("terminal", "cloud"):
    _fail("PANEL_BACKEND must be 'terminal' or 'cloud'")
DATA_DIR.mkdir(parents=True, exist_ok=True)

if BACKEND == "cloud":
    sys.path.insert(0, str(HERE.parent))
    from cloud.controller import CloudController, make_broker_factory  # noqa: E402

    if not SIMULATE:
        os.chdir(DATA_DIR)          # the MetaApi SDK keeps its history cache in ./.metaapi: keep it on the disk
    bot = CloudController(DATA_DIR, make_broker_factory(SIMULATE), simulate=SIMULATE,
                          token_set=SIMULATE or bool(os.environ.get("METAAPI_TOKEN", "").strip()))
elif SIMULATE:
    from simulator import SimTerminal

    tdir = DATA_DIR / "sim_terminal"
    terminal = SimTerminal(tdir)
    # simulation only: obviously NOT secure, just lets you try the "remember" option
    store = CredentialStore(DATA_DIR / "credentials.bin", lambda b: b"SIM" + b[::-1], lambda b: b[3:][::-1])
else:
    if not TERMINAL_DIR or not (Path(TERMINAL_DIR) / "terminal64.exe").exists():
        _fail("Set MT5_TERMINAL_DIR (panel\\.env on Windows, the service settings on Linux) to the folder that "
              "contains terminal64.exe, e.g. C:\\MT5Bot.")
    tdir = Path(TERMINAL_DIR)
    if winplatform.IS_WINDOWS:
        terminal = winplatform.WindowsTerminal(tdir)
        store = CredentialStore(DATA_DIR / "credentials.bin", winplatform.dpapi_protect, winplatform.dpapi_unprotect)
    else:                       # Linux: MT5 under Wine (free cloud server, see ../linux/FREE_SETUP.md)
        import wineplatform  # noqa: E402

        prefix = os.environ.get("WINEPREFIX", "")
        if not prefix:
            _fail("On Linux, set WINEPREFIX to the Wine folder that holds MT5 (see ../linux/FREE_SETUP.md).")
        terminal = wineplatform.WineTerminal(tdir, Path(prefix), display=os.environ.get("DISPLAY", ":99"),
                                             log_path=DATA_DIR / "wine.log")
        cipher = wineplatform.FileKeyCipher(Path(os.environ.get(
            "PANEL_KEY_FILE", str(Path.home() / ".config" / "xaubot" / "credentials.key"))))
        store = CredentialStore(DATA_DIR / "credentials.bin", cipher.protect, cipher.unprotect)

if BACKEND == "terminal":
    # MT5 under Wine on a small free server starts more slowly than on Windows
    slow = not SIMULATE and not winplatform.IS_WINDOWS
    bot = BotController(terminal, tdir, DATA_DIR, store, simulate=SIMULATE,
                        start_timeout=int(os.environ.get("PANEL_START_TIMEOUT", "300" if slow else "90")))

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
    if BACKEND == "cloud" and not SIMULATE:      # served over HTTPS by the cloud host
        resp.headers["Strict-Transport-Security"] = "max-age=31536000"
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


@app.get("/healthz")
def healthz():
    return jsonify(ok=True)


# --------------------------------------------------------------------------- auth
@app.get("/api/session")
def get_session():
    return jsonify(authenticated=authed(), csrf=session.get("csrf") if authed() else None,
                   locked_for=_locked_for(), simulate=SIMULATE, backend=BACKEND)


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
    if HOST not in ("127.0.0.1", "localhost", "::1") and BACKEND != "cloud":
        print(f"WARNING: listening on {HOST}. Anyone who can reach this address sees the login page. "
              "Prefer 127.0.0.1 + 'tailscale serve'.")
    print(f"XauBot panel ({BACKEND} backend{', SIMULATION' if SIMULATE else ''}) on http://{HOST}:{PORT}  "
          f"data: {DATA_DIR}")
    try:
        from waitress import serve
        serve(app, host=HOST, port=PORT, threads=8, ident="XauBot")
    except ImportError:
        app.run(host=HOST, port=PORT, threaded=True)


if __name__ == "__main__":
    main()
