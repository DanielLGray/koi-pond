"""Local, short-lived adult console. Use over SSH forwarding."""
import html
import secrets
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from .scenes import SCENES

TOKEN = secrets.token_urlsafe(32)
GROUPS = {
    "Sound": ["audio on", "audio off"],
    "Orientation": ["orientation normal", "orientation inverted"],
    "Projection": ["start", "stop", "restart"],
    "Scene": ["scene " + name for name in (*SCENES, "test")],
    "Audience": ["mode auto", "mode adult", "mode kid"],
    "Night hours": ["night skip", "night resume"],
    "Troubleshooting": ["diagnostics"],
    "Data collection": ["study off"],
}
ACTIONS = {action for group in GROUPS.values() for action in group}


class Controls(BaseHTTPRequestHandler):
    def log_request(self, *args):
        pass

    def page(self, message=""):
        body = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
        <title>Pond controls</title><style>body{background:#062834;color:#f2fffa;font:17px system-ui;
        margin:5vh auto;padding:1rem;max-width:42rem}button{padding:.8rem;margin:.2rem;border:0;
        background:#abedd7;border-radius:1rem;font:inherit}button:hover{background:white}</style>
        <h1>Pond controls</h1>"""
        body += f'<p>{html.escape(message)}</p><form method=post><input type=hidden name=key value="{TOKEN}">'
        for title, actions in GROUPS.items():
            body += f"<h2>{title}</h2>"
            for action in actions:
                label = "Download diagnostics JSON" if action == "diagnostics" else action.split()[-1].title()
                body += f'<button name=action value="{action}">{label}</button>'
        self.send_response(200)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write((body + "</form>").encode())

    def do_GET(self):
        if self.path != "/" + TOKEN or self.headers.get("Host") not in ("localhost:8765", "127.0.0.1:8765"):
            return self.send_error(403)
        self.page()

    def do_POST(self):
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or not 0 < int(length) <= 512:
            return self.send_error(400)
        form = parse_qs(self.rfile.read(int(length)).decode("ascii", "ignore"))
        action = form.get("action", [""])[0]
        if form.get("key") != [TOKEN] or action not in ACTIONS:
            return self.send_error(403)
        try:
            if action == "diagnostics":
                from .diagnostics import export
                data = export(Path("/var/lib/koi-pond/logs"), 7).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Disposition", 'attachment; filename="koi-diagnostics.json"')
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return
            result = subprocess.run(["koi-pond", *action.split()], stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, timeout=20)
            if result.returncode:
                self.page(result.stderr or result.stdout or "Command failed")
            else:
                self.page(result.stdout or action)
        except (OSError, subprocess.TimeoutExpired):
            self.page("Check koi-pond status in the terminal.")


if __name__ == "__main__":
    print(f"Open http://127.0.0.1:8765/{TOKEN}", flush=True)
    HTTPServer(("127.0.0.1", 8765), Controls).serve_forever()
