"""HTTPS motion button for iOS. No access to adult controls."""
import argparse
import json
import secrets
import socket
import ssl
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = "/" + secrets.token_urlsafe(24)
PAGE = b"""<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>Pond motion</title><body style="background:#06313c;color:white;font:24px system-ui">
<button style="font:inherit;padding:1em" id="enable">Enable motion</button>
<p id="status">Shake to splash. Keep this tab awake.</p>
<script>
let last=0;
document.querySelector('#enable').onclick=async function(){
 const label=document.querySelector('#status');
 try {
  if(DeviceMotionEvent.requestPermission && await DeviceMotionEvent.requestPermission()!=='granted')
    throw Error('Motion permission required');
  this.disabled=true;
  label.textContent='Listening for a shake';
  window.addEventListener('devicemotion', e=>{
    const a=e.acceleration;
    if(!a || Math.hypot(a.x,a.y,a.z)<9 || performance.now()-last<600) return;
    last=performance.now();
    fetch(location.pathname,{method:'POST',body:String(Date.now())})
      .then(r=>label.textContent=r.ok?'Splash sent':'Check connection')
      .catch(()=>label.textContent='Offline');
  });
 } catch(e){ label.textContent=e.message }
};
</script>"""


class Motion(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != KEY:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(PAGE)

    def do_POST(self):
        if self.path != KEY or self.headers.get("Content-Length") != "13":
            return self.send_error(400)
        stamp = self.rfile.read(13)
        if not stamp.isdigit() or abs(time.time()-int(stamp)/1000) > 1:
            return self.send_error(400)
        packet = json.dumps(dict(kind="shake", time=int(stamp)/1000)).encode()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(packet, ("127.0.0.1", 8766))
        self.send_response(204)
        self.end_headers()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("hostname")
    parser.add_argument("cert")
    parser.add_argument("key")
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.hostname, 8767), Motion)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(args.cert, args.key)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    print(f"Open https://{args.hostname}:8767{KEY} in Safari", flush=True)
    server.serve_forever()
