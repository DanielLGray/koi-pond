"""Local, short-lived adult console. Use over SSH forwarding."""
import html
import json
import secrets
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from .scenes import SCENES, TITLES
from . import live

TOKEN = secrets.token_urlsafe(32)
TEMPLATE = Path(__file__).with_suffix(".html")
GROUPS = {
    "SOUND": {"audio on": "Sound on", "audio off": "Mute"},
    "CLICKS": {"clicks play": "Play", "clicks next": "Next scene"},
    "PROJECTION": {"start": "Start", "stop": "Stop", "restart": "Restart"},
    "SCENES": {"scene " + name: TITLES[name] for name in (*SCENES, "test")},
    "ALIGN": {"verify": "Check five points", "realign": "Realign now", "profile undo": "Undo"},
    "ARROWS": {"profile shift -4 0": "← Left", "profile shift 4 0": "Right →",
               "profile shift 0 -4": "↑ Up", "profile shift 0 4": "↓ Down"},
    "SETTINGS": {"mode auto": "Auto", "mode adult": "Adults", "mode kid": "Kids",
                 "night skip": "Skip tonight", "night resume": "Resume schedule",
                 "orientation normal": "Upright", "orientation inverted": "Inverted",
                 "calm on": "Calm on", "calm off": "Calm off", "calm auto": "Calm as set up"},
    "PRIVACY": {"diagnostics": "Download diagnostics JSON", "study off": "Stop study"},
}
ACTIONS = {action for group in GROUPS.values() for action in group} | {"scene next"}
ACTIONS.update("volume " + str(n) for n in range(101))
ACTIONS.update("sensitivity " + str(n) for n in range(10, 301))


def status():
    root = live.runtime()
    return {"pond": live.read(root / "live.json", 6),
            "gpu": live.gpu_fields(live.read(root / "gpu.json", 900))}


def render(nonce, message):
    body = TEMPLATE.read_text().replace("@TOKEN@", TOKEN).replace("@NONCE@", nonce)
    for group, choices in GROUPS.items():
        buttons = "".join(f'<button name="action" value="{action}">{html.escape(label)}</button>'
                          for action, label in choices.items())
        body = body.replace("@" + group + "@", '<div class="buttons">' + buttons + '</div>')
    return body.replace("@MESSAGE@", html.escape(message))


class Controls(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def page(self, message=""):
        nonce = secrets.token_urlsafe(20)
        body = render(nonce, message)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         f"default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-{nonce}'; "
                         "connect-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        if self.headers.get("Host") not in ("localhost:8765", "127.0.0.1:8765"):
            return self.send_error(403)
        if self.path == "/" + TOKEN + "/status":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(json.dumps(status()).encode())
            return
        if self.path != "/" + TOKEN:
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
