"""Pond controls on a phone, over your home Wi-Fi.

`koi-pond phone on` turns it on and shows the link (and a QR code to scan). The link has a long
secret in it: anyone with the link on your Wi-Fi can use it, nobody without. `koi-pond phone new-link`
makes a new secret (the old link stops working); `koi-pond phone off` turns the page off.

What it can do: show what's on, pick a scene, calm mode, who's playing (kids / grown-ups), quiet,
night hours tonight, check the alignment, and square up the picture (keystone.py) while you stand
on the floor and watch it change. It can't change settings, see the camera, or run commands.

The page is plain HTTP on the local network (no internet needed). It lives inside the pond's own
process, on its own thread: requests are queued, and the pond carries them out between frames.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import queue
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("koipond.phone")

KEY_FILE = "phone-key"

ACTIONS = {"scene", "next", "calm", "mode", "night", "quiet", "wake", "align", "keystone", "walk", "route"}
ARGS = {
    "calm": {"on", "off", "auto"},
    "mode": {"auto", "kid", "adult"},
    "night": {"skip", "resume"},
    "quiet": {"on", "off"},
    "keystone": {"start", "1", "2", "3", "4", "up", "down", "left", "right", "reset", "done", "cancel"},
    "walk": {"start", "stop"},
    "route": {f"{k}:{w}" for k in ("background", "voice", "touch") for w in ("wired", "speaker", "both")},
}


def key(state, new=False):
    """The secret in the link (made the first time, and by `koi-pond phone new-link`)."""
    path = state / KEY_FILE
    if not new:
        try:
            k = path.read_text().strip()
            if len(k) >= 16:
                return k
        except OSError:
            pass
    k = secrets.token_urlsafe(18)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(k + "\n")
    tmp.replace(path)
    return k


def valid(action, arg, scenes=()):
    if action not in ACTIONS:
        return False
    if action == "scene":
        return arg in scenes
    if action in ARGS:
        return arg in ARGS[action]
    return arg in ("", None)


PAGE = """<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Koi pond</title>
<style nonce="{nonce}">
body{{background:#062834;color:#effffa;font:17px system-ui,sans-serif;margin:0 auto;padding:1rem;max-width:34rem}}
h1{{font-size:1.4rem;margin:.2rem 0 .6rem}}h2{{font-size:1rem;margin:1.3rem 0 .4rem;color:#9fe3cf;text-transform:uppercase;
letter-spacing:.05em}}#now{{background:#0b3d4b;border-radius:.8rem;padding:.7rem .9rem;line-height:1.5}}
.g{{display:grid;grid-template-columns:repeat(auto-fill,minmax(9.5rem,1fr));gap:.45rem}}
button{{font:inherit;padding:.85rem .5rem;border:0;border-radius:.8rem;background:#abedd7;color:#04222b}}
button.on{{background:#ffd76a}}button:active{{background:#fff}}
.pad{{display:grid;grid-template-columns:repeat(3,1fr);gap:.45rem;max-width:16rem;margin:.5rem auto}}
#msg{{min-height:1.4em;color:#ffd76a;margin:.5rem 0}}small{{color:#9fb9c0}}
</style>
<h1>Koi pond</h1><div id=now>…</div><div id=msg></div>
<h2>Scene</h2><div class=g id=scenes></div>
<h2>Calm</h2><div class=g>
<button data-a=calm data-v=on>Calm on</button><button data-a=calm data-v=off>Calm off</button>
<button data-a=calm data-v=auto>As set up</button></div>
<h2>Who's playing</h2><div class=g>
<button data-a=mode data-v=kid>Kids</button><button data-a=mode data-v=adult>Grown-ups</button>
<button data-a=mode data-v=auto>Camera decides</button></div>
<h2>Floor</h2><div class=g>
<button data-a=wake>Wake up</button><button data-a=night data-v=skip>No night hours tonight</button>
<button data-a=night data-v=resume>Night hours back on</button>
<button data-a=quiet data-v=on>Quiet</button><button data-a=quiet data-v=off>Sound on</button></div>
<div id=snd hidden><h2>Sound</h2><p><small>Where each kind of sound plays. The Bluetooth speaker is a
moment late: fine for the background and the voice, late for splashes and notes.</small></p>
<p>Background</p><div class=g><button data-a=route data-v=background:wired>Wired</button>
<button data-a=route data-v=background:speaker>Bluetooth</button><button data-a=route data-v=background:both>Both</button></div>
<p>Voice</p><div class=g><button data-a=route data-v=voice:wired>Wired</button>
<button data-a=route data-v=voice:speaker>Bluetooth</button><button data-a=route data-v=voice:both>Both</button></div>
<p>Splashes and notes</p><div class=g><button data-a=route data-v=touch:wired>Wired</button>
<button data-a=route data-v=touch:speaker>Bluetooth</button><button data-a=route data-v=touch:both>Both</button></div></div>
<h2>Picture</h2><div class=g>
<button data-a=walk data-v=start>Set up the cameras (a 2-minute walk)</button><button data-a=align>Check the alignment</button><button data-a=keystone data-v=start>Square up the picture</button></div>
<div id=ks hidden><p><small>Stand where you can see the whole picture. Pick a corner, then move it
until the grid looks square on the floor.</small></p>
<div class=g><button data-a=keystone data-v=1>Corner 1</button><button data-a=keystone data-v=2>Corner 2</button>
<button data-a=keystone data-v=3>Corner 3</button><button data-a=keystone data-v=4>Corner 4</button></div>
<div class=pad><span></span><button data-a=keystone data-v=up>&#9650;</button><span></span>
<button data-a=keystone data-v=left>&#9664;</button><span></span><button data-a=keystone data-v=right>&#9654;</button>
<span></span><button data-a=keystone data-v=down>&#9660;</button><span></span></div>
<div class=g><button data-a=keystone data-v=done>Keep it</button><button data-a=keystone data-v=cancel>Undo</button>
<button data-a=keystone data-v=reset>All corners back</button></div></div>
<h2>Looking after itself</h2><div id=care><small>The first checkup is made this evening.</small></div>
<p><small>Only people with this link can use it. A new link: koi-pond phone new-link</small></p>
<script nonce="{nonce}">
const base=location.pathname.replace(/\\/$/,'');
const titles={titles};
function esc(s){{return String(s).replace(/[&<>"]/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}})[c])}}
async function act(a,v){{
 try{{const r=await fetch(base+'/do',{{method:'POST',headers:{{'Content-Type':'application/json'}},
   body:JSON.stringify({{action:a,arg:v||''}})}});
  const j=await r.json();document.getElementById('msg').textContent=j.message||'';setTimeout(poll,400)}}
 catch(e){{document.getElementById('msg').textContent='Can\\'t reach the pond'}}}}
document.addEventListener('click',e=>{{const b=e.target.closest('button');if(b)act(b.dataset.a,b.dataset.v)}});
async function poll(){{
 try{{const s=await (await fetch(base+'/status',{{cache:'no-store'}})).json();
  document.getElementById('now').innerHTML=
   '<b>'+esc(titles[s.scene]||s.scene)+'</b> &middot; '+esc(s.rest)+(s.calm?' &middot; calm':'')+
   '<br>'+esc(s.people)+' on the floor &middot; '+esc(s.mode)+' mode &middot; '+esc(s.fps)+' fps'+
   '<br><small>camera: '+esc(s.camera)+(s.lag_ms?' &middot; projector lag '+esc(s.lag_ms)+' ms':'')+
   (s.alignment?' &middot; alignment: '+esc(s.alignment):'')+
   (s.speaker?' &middot; Bluetooth speaker: '+esc(s.speaker):'')+
   (s.mic?' &middot; microphone: '+esc(s.mic):'')+'</small>';
  const sc=document.getElementById('scenes');
  if(!sc.children.length){{for(const n of s.scenes){{const b=document.createElement('button');
   b.dataset.a='scene';b.dataset.v=n;b.textContent=titles[n]||n;sc.appendChild(b)}}}}
  for(const b of sc.children)b.classList.toggle('on',b.dataset.v===s.scene);
  const now={{calm:s.calm?'on':'off',mode:s.mode,quiet:s.quiet?'on':'off'}};
  for(const b of document.querySelectorAll('button[data-a=calm],button[data-a=mode],button[data-a=quiet]'))
   b.classList.toggle('on',now[b.dataset.a]===b.dataset.v);
  document.getElementById('ks').hidden=!s.keystone_editing;
  document.getElementById('snd').hidden=!s.routes;
  for(const b of document.querySelectorAll('button[data-a=route]')){{const kw=b.dataset.v.split(':');
   b.classList.toggle('on',!!s.routes&&s.routes[kw[0]]===kw[1])}}
  let h='';const c=s.checkup;
  if(c){{h+='<b>Last checkup</b> ('+esc(c.date)+'): '+(c.ok?'all good':esc(c.lines.length)+' to look at');
   for(const l of c.lines)h+='<br>&middot; '+esc(l);}}
  if(s.learned&&s.learned.length){{h+=(h?'<br><br>':'')+'<b>What it has learned</b>';
   for(const l of s.learned)h+='<br>&middot; '+esc(l);}}
  if(h)document.getElementById('care').innerHTML='<small>'+h+'</small>';
 }}catch(e){{document.getElementById('now').textContent='Can\\'t reach the pond'}}}}
poll();setInterval(poll,2500);
</script></html>"""


class _Server(ThreadingHTTPServer):
    """At most MAX requests at once: each is a thread in the pond's own process, so a flood of
    connections (or ones left open, sending nothing) mustn't be able to pile them up."""
    daemon_threads = True
    MAX = 16

    def server_activate(self):
        self._slots = threading.BoundedSemaphore(self.MAX)
        super().server_activate()

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class PhoneServer:
    """The page and its two calls (status, do). The pond reads `requests` and sets `status`."""

    MAX_BODY = 512
    RATE = 8              # actions a second, at most
    TIMEOUT = 10.0        # s: a connection that sends nothing is closed

    def __init__(self, state, port, scenes, titles, host="0.0.0.0"):
        self.state = state
        self.key = key(state)
        self.port = int(port)
        self.host = host
        self.scenes = tuple(scenes)
        self.titles = dict(titles)
        self.requests = queue.Queue()
        self.status = {}
        self.bad = []          # when wrong links were tried (the last minute's slow the next one down)
        self._key_seen = None
        self.recent = []
        self.httpd = None

    def current_key(self):
        """The secret, re-read when `koi-pond phone new-link` has made a new one."""
        path = self.state / KEY_FILE
        try:
            m = path.stat().st_mtime_ns
            if m != self._key_seen:
                self._key_seen = m
                k = path.read_text().strip()
                if len(k) >= 16:
                    self.key = k
        except OSError:
            pass
        return self.key

    def start(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "koi-pond"
            sys_version = ""
            timeout = server.TIMEOUT

            def log_message(self, *a):
                pass

            def _route(self):
                """"" (the page), "/status", "/do", or None for anything else (and guessing is slow)."""
                path = self.path.split("?")[0].rstrip("/").encode()
                k = "/" + server.current_key()
                found = None
                for suffix in ("", "/status", "/do"):
                    if hmac.compare_digest(path, (k + suffix).encode()):
                        found = suffix
                if found is None:
                    now = time.monotonic()
                    server.bad = [t for t in server.bad if now - t < 60.0][-100:] + [now]
                    time.sleep(min(2.0, 0.05 * len(server.bad)))
                return found

            def _send(self, code, body, ctype, extra=None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Content-Type-Options", "nosniff")
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                route = self._route()
                if route == "":
                    nonce = secrets.token_urlsafe(12)
                    body = PAGE.format(nonce=nonce, titles=json.dumps(server.titles)).encode()
                    csp = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                           "connect-src 'self'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'")
                    return self._send(200, body, "text/html; charset=utf-8", {"Content-Security-Policy": csp})
                if route == "/status":
                    return self._send(200, json.dumps(server.status).encode(), "application/json")
                self._send(404, b"Not found", "text/plain")

            def do_POST(self):
                if self._route() != "/do":
                    return self._send(404, b"Not found", "text/plain")
                n = self.headers.get("Content-Length", "")
                if not n.isdigit() or not 0 < int(n) <= server.MAX_BODY:
                    return self._send(400, b'{"message":"bad request"}', "application/json")
                try:
                    data = json.loads(self.rfile.read(int(n)).decode("utf-8"))
                    action, arg = str(data.get("action", "")), str(data.get("arg", "") or "")
                except (ValueError, AttributeError, UnicodeDecodeError):
                    return self._send(400, b'{"message":"bad request"}', "application/json")
                now = time.monotonic()
                server.recent = [t for t in server.recent if now - t < 1.0]
                if len(server.recent) >= server.RATE:
                    return self._send(429, b'{"message":"one thing at a time"}', "application/json")
                server.recent.append(now)
                if not valid(action, arg, server.scenes):
                    return self._send(400, b'{"message":"not something the pond can do"}', "application/json")
                server.requests.put((action, arg))
                msg = {"message": "OK"}
                self._send(202, json.dumps(msg).encode(), "application/json")

        try:
            self.httpd = _Server((self.host, self.port), Handler)
        except OSError as e:
            log.warning("Phone page: couldn't listen on port %d (%s)", self.port, e)
            return None
        threading.Thread(target=self.httpd.serve_forever, name="phone", daemon=True).start()
        log.info("Phone page on port %d (koi-pond phone shows the link)", self.port)
        return self

    def stop(self):
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None

    def take(self):
        """The queued requests: [(action, arg)]."""
        out = []
        while True:
            try:
                out.append(self.requests.get_nowait())
            except queue.Empty:
                return out


def addresses():
    """This Pi's addresses on the local network (for the link)."""
    import socket
    out = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))        # (no packet is sent: it just picks the outgoing address)
            out.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        name = socket.gethostname()
        if name and name != "localhost":
            out.append(name + ".local")
    except OSError:
        pass
    return out


def main(argv=None):
    """`koi-pond phone link|new-link`: print the link (and a QR code if qrencode is installed)."""
    import argparse
    import shutil
    import subprocess
    from pathlib import Path

    from . import config
    ap = argparse.ArgumentParser(prog="koi-pond phone")
    ap.add_argument("what", choices=("link", "new-link"), nargs="?", default="link")
    a = ap.parse_args(argv)
    state = Path(os.environ.get("STATE_DIRECTORY") or "/var/lib/koi-pond")
    cfg = config.load()
    k = key(state, new=a.what == "new-link")
    port = cfg["phone"]["port"]
    links = [f"http://{h}:{port}/{k}" for h in addresses()] or [f"http://<this Pi's address>:{port}/{k}"]
    if not cfg["phone"]["enabled"]:
        print("The phone page is off: koi-pond phone on")
    print("Open on a phone on the same Wi-Fi (bookmark it):")
    for link in links:
        print("  " + link)
    if shutil.which("qrencode"):
        subprocess.run(["qrencode", "-t", "ansiutf8", links[0]], check=False)
    if a.what == "new-link":
        print("(the old link has stopped working)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
