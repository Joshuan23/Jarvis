"""Web app: chat + voice in your browser (works on desktop and phone)."""

import json
import os
import secrets
from functools import wraps
from pathlib import Path

from flask import Flask, Response, abort, jsonify, request, send_from_directory

from .brain import Jarvis
from .charts import ChartAnalyst

STATIC = Path(__file__).parent / "static"
PASSWORD = os.environ.get("JARVIS_PASSWORD", "")
if os.environ.get("JARVIS_REQUIRE_PASSWORD") and not PASSWORD:
    raise RuntimeError("JARVIS_PASSWORD must be set when Jarvis is hosted online.")

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024  # room for several screenshots
jarvis = Jarvis()
analyst = ChartAnalyst()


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


def run(host: str = "127.0.0.1", port: int = 8000) -> None:
    if host not in ("127.0.0.1", "localhost") and not PASSWORD:
        print("WARNING: Jarvis is reachable from other devices with no password. "
              "Set JARVIS_PASSWORD in your .env file.")
    print(f"Jarvis is online at http://{'localhost' if host == '127.0.0.1' else host}:{port}")
    app.run(host=host, port=port, threaded=True)
