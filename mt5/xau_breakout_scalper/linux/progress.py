"""Install progress page for the XauBot free server (stdlib only).

Served on 127.0.0.1:8710 while linux/install.sh runs; Tailscale publishes it to your phone at the
same address the panel uses later. It shows the current step and the end of the install log.
The installer never writes passwords or keys to that log.
"""
import html
import http.server
import sys
from pathlib import Path

STATE = Path("/var/lib/xaubot-install")
LOG = Path("/var/log/xaubot-install.log")
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8710


def read(path: Path, default: str = "") -> str:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return default


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path == "/healthz":
            body, ctype = b'{"ok": true, "installing": true}', "application/json"
        else:
            step = read(STATE / "step", "Starting...").strip()
            error = read(STATE / "error").strip()
            tail = "\n".join(read(LOG).splitlines()[-40:])
            box = (f'<p class="err"><b>The install stopped:</b> {html.escape(error)}<br>It retries by itself '
                   'every few minutes. If this stays, see "Problems" in FREE_SETUP.md.</p>') if error else ""
            body = f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="refresh" content="10">
<title>XauBot: installing</title><style>
body{{font:16px system-ui,sans-serif;background:#111;color:#eee;margin:0;padding:16px}}
.card{{background:#1c1c1e;border-radius:14px;padding:16px;margin-bottom:12px}}
.err{{background:#3a1212;border-radius:10px;padding:12px}}
pre{{white-space:pre-wrap;word-break:break-all;font-size:11px;color:#aaa}}</style></head><body>
<div class="card"><h2>XauBot is installing</h2><p><b>{html.escape(step)}</b></p>
<p>The whole install takes about 20–40 minutes on the free server. This page refreshes by itself.
When it finishes, this address shows the XauBot login instead.</p>{box}</div>
<div class="card"><b>Install log</b><pre>{html.escape(tail)}</pre></div></body></html>""".encode()
            ctype = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
