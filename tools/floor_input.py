"""Brio / NoIR sidecar. Only coordinates and health leave this process.

Runs next to the pond, alongside the AI Camera (which stays the pond's own overhead camera):

  Brio (USB) on the pond Pi, high on a wall or shelf, for hands and feet:
      python3 tools/floor_input.py --camera brio --map ~/brio.npy --setup      (once)
      nice -n 10 python3 tools/floor_input.py --camera brio --map ~/brio.npy --line 0 --pose ~/pose_landmarker_lite.task
  NoIR on its own Pi (a Pi 4 has one camera port, and the AI Camera uses it), low, for touches:
      python3 floor_input.py --noir --map noir.npy --setup                     (once)
      python3 floor_input.py --noir --map noir.npy --pipe | ssh pi@koipond.local 'cd /opt/koi-pond && python3 -m koipond.sensors'

See docs/ROOM.md for where each camera goes.

--setup: tap the floor test's four numbered corners (`koi-pond scene test`), 1 to 4. On a desktop
it opens a window; on a Pi without a screen it prints an address to open on a phone instead.
"""
import argparse
import glob
import json
import os
import socket
from pathlib import Path
import subprocess
import sys
import time

import cv2
import numpy as np

SIZE = (640, 480)
# Where the floor test's numbered corner brackets sit: 16 px in from each edge at 960x540, i.e.
# 16/540 of the picture's shorter side (koipond/scenes/test.py)
CORNER_INSET = 16 / 540
CSI_NAMES = ("unicam", "rp1-cfe", "bcm2835", "pispbe")   # the Pi's own camera port and its ISP


def corner_targets(aspect):
    """The four numbered brackets, as fractions of the floor (1 top left, then clockwise)."""
    ix, iy = (CORNER_INSET / aspect, CORNER_INSET) if aspect >= 1 else (CORNER_INSET, CORNER_INSET * aspect)
    return np.float32([[ix, iy], [1 - ix, iy], [1 - ix, 1 - iy], [ix, 1 - iy]])


def emit(data):
    raw = json.dumps(data).encode()
    if args.pipe:
        print(raw.decode(), flush=True)
    else:
        sock.sendto(raw, ("127.0.0.1", 8766))


# ------------------------------------------------------------------ cameras
def find_usb_camera(want="brio"):
    """A USB webcam's stable device path (/dev/v4l/by-id/...), the Brio first."""
    found = sorted(glob.glob("/dev/v4l/by-id/usb-*-video-index0"),
                   key=lambda p: ("brio" not in p.lower(), p))
    for path in found:
        if want == "usb" or want.lower() in os.path.basename(path).lower():
            return path
    raise SystemExit(f"No {'USB' if want == 'usb' else want.title()} camera found (looked in /dev/v4l/by-id). "
                     "Is it plugged in? `ls /dev/v4l/by-id` lists the cameras.")


def v4l2_name(node):
    try:
        return Path(f"/sys/class/video4linux/{Path(os.path.realpath(node)).name}/name").read_text().strip()
    except OSError:
        return ""


def open_capture(spec):
    """--camera: an index (0), a device path, "brio" or "usb". Never the Pi's own camera port: on
    the pond Pi that's the AI Camera, which the pond is using (and /dev/video0 is that port)."""
    if spec in ("brio", "usb"):
        node = find_usb_camera(spec)
    elif spec.isdigit():
        node = f"/dev/video{spec}"
    else:
        node = spec
    if os.path.exists(node) and any(n in v4l2_name(node) for n in CSI_NAMES):
        raise SystemExit(f"{node} is the Pi's camera port (the AI Camera on the pond Pi), not a USB camera. "
                         "Use --camera brio (or --noir for a Pi camera on its own Pi).")
    if node.startswith("/dev/") and os.path.exists(node):
        cap = cv2.VideoCapture(node, cv2.CAP_V4L2)
    else:                      # (not Linux: by index; or a recorded video file, for testing)
        cap = cv2.VideoCapture(int(spec) if spec.isdigit() else spec)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, SIZE[0])
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, SIZE[1])
    if not cap.isOpened():
        raise SystemExit(f"Couldn't open the camera {node}")
    return cap


def open_noir(index):
    from picamera2 import Picamera2
    camera = Picamera2(index)
    camera.configure(camera.create_preview_configuration(main={"size": SIZE, "format": "RGB888"}))
    camera.start()

    class PiCapture:
        def read(self):
            return True, camera.capture_array()

    return PiCapture()


def read_frame(cap):
    ok, frame = cap.read()
    if not ok:
        raise SystemExit("No camera frame")
    if frame.shape[1] != SIZE[0]:     # (a webcam that ignored the size asked for)
        frame = cv2.resize(frame, SIZE)
    return frame


# ------------------------------------------------------------------ setup: the four corners
def transform_from(points, aspect):
    pts = np.float32(points)
    if len(pts) != 4 or not cv2.isContourConvex(pts) or cv2.contourArea(pts) < 500:
        raise ValueError("Corners too close together or out of order: tap 1, 2, 3, 4 going round")
    return cv2.getPerspectiveTransform(pts, corner_targets(aspect))


def corners_window(cap, aspect):
    points = []
    window = "Mark the floor test's corners"
    cv2.namedWindow(window)

    def click(event, x, y, flags, param):
        if event == cv2.EVENT_LBUTTONDOWN and len(points) < 4:
            points.append((x, y))

    cv2.setMouseCallback(window, click)
    while len(points) < 4:
        frame = read_frame(cap)
        cv2.putText(frame, f"Click corner {len(points) + 1}", (10, 40), 0, .8, (50, 255, 255), 2)
        for i, p in enumerate(points):
            cv2.circle(frame, p, 6, (0, 255, 0), 2)
            cv2.putText(frame, str(i + 1), (p[0] + 8, p[1] - 8), 0, .7, (0, 255, 0), 2)
        cv2.imshow(window, frame)
        if cv2.waitKey(20) == 27:
            raise SystemExit()
    cv2.destroyAllWindows()
    try:
        return transform_from(points, aspect)
    except ValueError as e:
        raise SystemExit(str(e))


PAGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>Floor corners</title><body style="background:#062834;color:#f2fffa;font:17px system-ui;margin:1rem">
<p id=say>Tap corner 1 of the floor test, then 2, 3 and 4.</p>
<div style="position:relative;display:inline-block;max-width:100%">
<img id=img src="frame.jpg" style="max-width:100%;display:block">
<svg id=marks style="position:absolute;left:0;top:0;width:100%;height:100%;pointer-events:none"></svg></div>
<p><button id=again>Start again</button> <button id=fresh>New picture</button> <button id=save disabled>Save</button></p>
<script>
const img=document.querySelector('#img'), say=document.querySelector('#say'), marks=document.querySelector('#marks');
let pts=[];
function draw(){marks.setAttribute('viewBox',`0 0 ${img.naturalWidth} ${img.naturalHeight}`);
 marks.innerHTML=pts.map((p,i)=>`<circle cx="${p[0]}" cy="${p[1]}" r="9" fill="none" stroke="#4f4" stroke-width="3"/>`+
  `<text x="${p[0]+12}" y="${p[1]-10}" fill="#4f4" font-size="26">${i+1}</text>`).join('');
 say.textContent=pts.length<4?`Tap corner ${pts.length+1}`:'Got all four. Save?';
 document.querySelector('#save').disabled=pts.length<4;}
img.onclick=e=>{if(pts.length>=4)return;const r=img.getBoundingClientRect();
 pts.push([(e.clientX-r.left)*img.naturalWidth/r.width,(e.clientY-r.top)*img.naturalHeight/r.height]);draw();};
document.querySelector('#again').onclick=()=>{pts=[];draw();};
document.querySelector('#fresh').onclick=()=>{img.src='frame.jpg?'+Date.now();};
document.querySelector('#save').onclick=async()=>{const r=await fetch('corners',{method:'POST',body:JSON.stringify(pts)});
 say.textContent=await r.text();if(r.ok)document.querySelector('#save').disabled=true;};
img.onload=draw;
</script>"""


def setup_server(cap, aspect, port=8768):
    """The phone setup page: (server, secret path, result dict that gets "transform")."""
    import secrets
    from http.server import BaseHTTPRequestHandler, HTTPServer

    key = "/" + secrets.token_urlsafe(12)
    done = {}

    class Setup(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code, body, kind="text/plain; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in (key, key + "/"):
                self.reply(200, PAGE.replace('src="frame.jpg"', f'src="{key}/frame.jpg"')
                           .replace("fetch('corners'", f"fetch('{key}/corners'")
                           .replace("img.src='frame.jpg?'", f"img.src='{key}/frame.jpg?'").encode(),
                           "text/html; charset=utf-8")
            elif path == key + "/frame.jpg":
                ok, jpg = cv2.imencode(".jpg", read_frame(cap))
                self.reply(200, jpg.tobytes(), "image/jpeg")
            else:
                self.reply(404, b"Not found")

        def do_POST(self):
            n = self.headers.get("Content-Length", "")
            if self.path != key + "/corners" or not n.isdigit() or int(n) > 1000:
                return self.reply(400, b"Bad request")
            try:
                pts = [(float(x), float(y)) for x, y in json.loads(self.rfile.read(int(n)))]
                done["transform"] = transform_from(pts, aspect)
            except (ValueError, TypeError) as e:
                return self.reply(400, f"Not saved: {e}".encode())
            self.reply(200, b"Saved. You can close this page.")

    server = HTTPServer(("0.0.0.0", port), Setup)
    server.timeout = 1.0
    return server, key, done


def corners_web(cap, aspect, port=8768):
    """Setup on a Pi without a screen: serve the camera's picture, tap the corners on a phone."""
    server, key, done = setup_server(cap, aspect, port)
    print(f"Open http://{socket.gethostname()}.local:{server.server_address[1]}{key} on your phone (same Wi-Fi), "
          "with the floor test showing (koi-pond scene test). Ctrl+C to give up.", file=sys.stderr, flush=True)
    try:
        while "transform" not in done:
            server.handle_request()
    finally:
        server.server_close()
    return done["transform"]


def has_screen():
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


# ------------------------------------------------------------------ running
def run():
    if args.capture:
        args.capture.mkdir(mode=0o700, parents=True, exist_ok=True)
    saved = 0
    cap = open_noir(int(args.camera) if args.camera.isdigit() else 0) if args.noir else open_capture(args.camera)
    if args.setup:
        aspect = args.aspect
        transform = corners_window(cap, aspect) if has_screen() and not args.web else corners_web(cap, aspect)
        np.save(args.map, transform)
        print(f"Saved {args.map}. Run again without --setup.", file=sys.stderr)
        return
    transform = np.load(args.map)
    if args.pose:
        import mediapipe as mp
        pose = mp.tasks.vision.PoseLandmarker.create_from_options(
            mp.tasks.vision.PoseLandmarkerOptions(base_options=mp.tasks.BaseOptions(
                model_asset_path=args.pose), num_poses=3))
    bg = cv2.createBackgroundSubtractorMOG2(history=300, detectShadows=True)
    last = time.time()
    warm = []       # the first 60 frames (2-3 s): the background model settles, and the room's light
    active = False
    frames = 0
    throttled = False
    src = args.name or ("noir" if args.noir else "brio" if args.camera == "brio" else "camera")
    while True:
        frame = read_frame(cap)
        stamp = time.time()
        frames += 1
        h, w = frame.shape[:2]
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        light = float(gray.mean())
        mask = bg.apply(gray) == 255
        if len(warm) < 60:
            warm.append(light)
            continue
        drift = abs(light - np.median(warm)) > 35
        if stamp-last >= 3:
            if args.noir:
                try:
                    flags = subprocess.check_output(["vcgencmd", "get_throttled"], text=True)
                    throttled = bool(int(flags.split("=")[1], 16) & 4)
                except (OSError, ValueError, IndexError, subprocess.CalledProcessError):
                    throttled = False
            print(f"{frames/(stamp-last):.1f} fps, light {light:.0f}, throttled {throttled}",
                  "recalibrate lighting" if drift else "", file=sys.stderr)
            frames, last = 0, stamp

        def send(kind, points):
            mapped = cv2.perspectiveTransform(np.float32([points]), transform)[0].tolist() if points else []
            emit(dict(kind=kind, src=src, time=stamp, points=mapped, light=light,
                      drift=bool(drift), throttled=throttled))

        if args.pose:
            result = pose.detect(mp.Image(image_format=mp.ImageFormat.SRGB,
                                          data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)))
            for kind, indices in (("hand", (19, 20)), ("foot", (31, 32))):
                send(kind, [(ls[i].x*w, ls[i].y*h) for ls in result.pose_landmarks
                            for i in indices if ls[i].visibility > .6])
        if args.noir:
            send("noir", [])
        if args.line > 0:
            # A low side view with the floor at the configured scan line.
            row = int(h * args.line)
            xs = np.where(mask[max(0, row-4):row+5].sum(axis=0) >= 5)[0]
            contact = 6 <= len(xs) < w*.45 and not drift
            send("touch", [(float(np.median(xs)), row)] if contact and not active else [])
            if args.capture and contact and not active and saved < 100:
                # Preserve coarse shape and contact pixels without retaining the image.
                binary = mask.astype(np.uint8)*255
                silhouette = cv2.resize(binary, (80, 60), interpolation=cv2.INTER_AREA)
                floor = np.zeros_like(binary)
                floor[max(0, row-4):row+5] = binary[max(0, row-4):row+5]
                np.savez_compressed(args.capture / f"event-{time.time_ns()}.npz",
                                    silhouette=silhouette, floor=floor, light=light)
                saved += 1
            active = contact


def aspect_ratio(text):
    a, _, b = text.partition(":")
    value = float(a) / float(b) if b else float(a)
    if not 0.2 < value < 5:
        raise argparse.ArgumentTypeError("like 16:9")
    return value


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--camera", default="0",
                        help='"brio", "usb", a /dev/v4l/by-id path or an index (default 0); with --noir, the Pi camera number')
    parser.add_argument("--name", help="what this camera is called in the pond's health log (default: noir/brio/camera)")
    parser.add_argument("--line", type=float, default=.9,
                        help="the touch strip's height in the picture (0..1); 0 = no touch strip (pose only)")
    parser.add_argument("--map", default="floor.npy")
    parser.add_argument("--setup", action="store_true", help="tap the floor test's four corners")
    parser.add_argument("--web", action="store_true", help="set up from a phone even if there's a screen")
    parser.add_argument("--aspect", type=aspect_ratio, default=16 / 9, help="the projection's shape (default 16:9)")
    parser.add_argument("--pose", help="MediaPipe pose_landmarker_lite.task")
    parser.add_argument("--pipe", action="store_true", help="send JSON lines over SSH")
    parser.add_argument("--capture", type=Path, help="opt in to saving up to 100 silhouette and touch masks")
    parser.add_argument("--noir", action="store_true", help="a Raspberry Pi camera (NoIR) through Picamera2")
    args = parser.parse_args()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        run()
    except KeyboardInterrupt:
        pass
