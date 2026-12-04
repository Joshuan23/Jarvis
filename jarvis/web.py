"""Web app: chat + voice in your browser (works on desktop and phone)."""

import json
import os
import secrets
from functools import wraps
from pathlib import Path

from flask import Flask, Response, abort, jsonify, request, send_from_directory

from .brain import Jarvis
from .charts import ChartAnalyst
from .crypto.paper import BotRunner, PaperBot, load_research

STATIC = Path(__file__).parent / "static"
PASSWORD = os.environ.get("JARVIS_PASSWORD", "")
if os.environ.get("JARVIS_REQUIRE_PASSWORD") and not PASSWORD:
    raise RuntimeError("JARVIS_PASSWORD must be set when Jarvis is hosted online.")

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024  # room for several screenshots
jarvis = Jarvis()
analyst = ChartAnalyst()

# Crypto paper-trading bot: runs in the background while the web app is up.
# Set JARVIS_CRYPTO_BOT=off in .env to keep it stopped.
CRYPTO_ON = os.environ.get("JARVIS_CRYPTO_BOT", "on").strip().lower() not in ("0", "off", "false", "no")
crypto_runner = BotRunner().start() if CRYPTO_ON else None


def require_password(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if PASSWORD and not secrets.compare_digest(request.headers.get("X-Jarvis-Password", ""), PASSWORD):
            abort(401)
        return fn(*args, **kwargs)

    return wrapper


@app.get("/")
def index():
    return send_from_directory(STATIC, "index.html")


@app.get("/charts")
def charts_page():
    return send_from_directory(STATIC, "charts.html")


@app.get("/crypto")
def crypto_page():
    return send_from_directory(STATIC, "crypto.html")


@app.get("/manifest.webmanifest")
def manifest():
    return send_from_directory(STATIC, "manifest.webmanifest", mimetype="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    resp = send_from_directory(STATIC, "sw.js", mimetype="text/javascript")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/static/<path:name>")
def static_file(name):
    return send_from_directory(STATIC, name)


@app.get("/api/config")
def config():
    return jsonify(needsPassword=bool(PASSWORD))


@app.get("/api/history")
@require_password
def history():
    return jsonify(jarvis.memory.history()[-100:])


@app.post("/api/history/clear")
@require_password
def clear_history():
    jarvis.memory.clear_history()
    return jsonify(ok=True)


@app.get("/api/memory")
@require_password
def memory():
    return jsonify(jarvis.memory.facts())


@app.post("/api/chat")
@require_password
def chat():
    body = request.get_json(silent=True) or {}
    text = str(body.get("message", "")).strip()
    voice = bool(body.get("voice", False))
    if not text:
        abort(400)

    def events():
        try:
            for chunk in jarvis.ask(text, voice=voice):
                yield f"data: {json.dumps({'text': chunk})}\n\n"
        except Exception:
            app.logger.exception("chat failed")
            yield f"data: {json.dumps({'text': 'Sorry, something went wrong on my end.'})}\n\n"
        yield "data: [DONE]\n\n"

    return Response(events(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.post("/api/charts/analyze")
@require_password
def analyze_chart():
    body = request.get_json(silent=True) or {}
    images = body.get("images")
    followups = body.get("followups") or []
    if not isinstance(images, list) or not isinstance(followups, list):
        abort(400)

    def events():
        try:
            for kind, chunk in analyst.analyze(images, str(body.get("notes", "")), followups, bool(body.get("web"))):
                yield f"data: {json.dumps({'type': kind, 'text': chunk})}\n\n"
        except Exception:
            app.logger.exception("chart analysis failed")
            yield f"data: {json.dumps({'type': 'text', 'text': 'Sorry, something went wrong analyzing that chart.'})}\n\n"
        yield "data: [DONE]\n\n"

    return Response(events(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache"})


def _crypto_bot() -> PaperBot:
    return crypto_runner.bot if crypto_runner else PaperBot()


@app.get("/api/crypto/status")
@require_password
def crypto_status():
    bot = _crypto_bot()
    data = bot.status(live_prices=True)
    data["running"] = bool(crypto_runner) and not crypto_runner.blocked
    data["mode"] = "off" if not crypto_runner else ("elsewhere" if crypto_runner.blocked else "on")
    return jsonify(data)


@app.get("/api/crypto/research")
@require_password
def crypto_research():
    return jsonify(load_research() or {})


@app.post("/api/crypto/control")
@require_password
def crypto_control():
    action = str((request.get_json(silent=True) or {}).get("action", ""))
    if not crypto_runner:
        return jsonify(error="The crypto bot is turned off (JARVIS_CRYPTO_BOT=off)."), 409
    bot = crypto_runner.bot
    if action == "pause":
        bot.set_paused(True)
    elif action == "resume":
        bot.set_paused(False)
    elif action == "reset":
        bot.reset()
    else:
        abort(400)
    return jsonify(ok=True)


def run(host: str = "127.0.0.1", port: int = 8000) -> None:
    if host not in ("127.0.0.1", "localhost") and not PASSWORD:
        print("WARNING: Jarvis is reachable from other devices with no password. "
              "Set JARVIS_PASSWORD in your .env file.")
    print(f"Jarvis is online at http://{'localhost' if host == '127.0.0.1' else host}:{port}")
    app.run(host=host, port=port, threaded=True)
