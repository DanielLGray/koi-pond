"""Brio / NoIR sidecar. Only coordinates and health leave this process.

Runs next to the pond, alongside the AI Camera (which stays the pond's own overhead camera):

  Brio (USB) on the pond Pi, high on a wall or shelf, for hands and feet:
      python3 tools/floor_input.py --camera brio --map ~/brio.npy --setup      (once)
      nice -n 10 python3 tools/floor_input.py --camera brio --map ~/brio.npy --line 0 --pose ~/pose_landmarker_lite.task
  NoIR on its own Pi (a Pi 4 has one camera port, and the AI Camera uses it), low, for touches:
      python3 floor_input.py --noir --map noir.npy --setup                     (once)
      python3 floor_input.py --noir --map noir.npy --pipe | ssh pi@koipond.local 'cd /opt/koi-pond && python3 -m koipond.sensors'

See docs/ROOM.md for where each camera goes.

With a touch strip (--line), every leg on it goes to the pond as a line of sight across the floor,
and each touch with its own: the pond puts the AI Camera's people on them, and each touch under
the person who made it (koipond/fusion.py).

--setup: tap the floor test's four numbered corners (`koi-pond scene test`), 1 to 4. On a desktop
it opens a window; on a Pi without a screen it prints an address to open on a phone instead.
"""
import argparse
from collections import deque
import glob
import hashlib
import json
import os
import socket
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import cv2
import numpy as np

SIZE = (640, 480)
STEADY = 45     # frames (2-3 s on a 3A+): the room's light changed and stayed changed, so learn it again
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


# ------------------------------------------------------------------ this Pi's own health
LENS_EVERY = 30.0       # s between lens samples (taken only with nobody on the strip)
SYNC_EVERY = 60.0


def lens_sample(gray):
    """[detail, contrast] of the picture, as koipond/care.py's lens_measure: the finest scale's
    share of the edges, and the grey levels' spread. A smudge blurs the first, a cover kills the
    second. The pond compares them with this camera's own usual picture."""
    g = np.asarray(gray, dtype=np.float32)
    h, w = g.shape[:2]
    s = max(1, w // 320)
    if s > 1:
        h2, w2 = h // s * s, w // s * s
        g = g[:h2, :w2].reshape(h2 // s, s, w2 // s, s).mean(axis=(1, 3))

    def lap(a):
        return float(np.abs(4 * a[1:-1, 1:-1] - a[:-2, 1:-1] - a[2:, 1:-1] - a[1:-1, :-2] - a[1:-1, 2:]).mean())

    h3, w3 = g.shape[0] // 2 * 2, g.shape[1] // 2 * 2
    half = g[:h3, :w3].reshape(h3 // 2, 2, w3 // 2, 2).mean(axis=(1, 3))
    return [round(lap(g) / (lap(half) + 0.5), 4), round(float(g.std()), 2)]


def pi_health(synced=None):
    """This Pi's temperature, power and heat flags (vcgencmd), for the pond's care.py."""
    out = {}
    try:
        out["temp"] = round(int(Path("/sys/class/thermal/thermal_zone0/temp").read_text().strip()) / 1000, 1)
    except (OSError, ValueError):
        pass
    try:
        bits = int(subprocess.check_output(["vcgencmd", "get_throttled"], text=True, timeout=5).split("=")[1], 16)
        out["volt"] = bool(bits & 1)              # under-voltage now
        out["hot"] = bool(bits & 0xC)             # throttled or at the soft temperature limit now
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        pass
    if synced is not None:
        out["synced"] = synced
    return out


def clock_synced():
    """True/False: this Pi has the time from the internet; None if it can't tell."""
    try:
        v = subprocess.check_output(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                                    text=True, timeout=5).strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return {"yes": True, "no": False}.get(v)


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
    device = v4l2_name(node).lower() if os.path.exists(node) else ""
    if any(n in device for n in CSI_NAMES):
        raise SystemExit(f"{node} is the Pi's camera port (the AI Camera on the pond Pi), not a USB camera. "
                         "Use --camera brio (or --noir for a Pi camera on its own Pi).")
    if node.startswith("/dev/") and os.path.exists(node):
        cap = cv2.VideoCapture(node, cv2.CAP_V4L2)
    else:                      # (not Linux: by index; or a recorded video file, for testing)
        cap = cv2.VideoCapture(int(spec) if spec.isdigit() else spec)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, SIZE[0])
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, SIZE[1])
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # best effort, avoid stale USB frames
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
    if frame.shape[:2] != SIZE[::-1]:     # a webcam can honour the width but ignore the height
        frame = cv2.resize(frame, SIZE)
    return frame


# ------------------------------------------------------------------ setup: the four corners
def transform_from(points, aspect):
    pts = np.asarray(points, dtype=float)
    if pts.shape != (4, 2) or not np.all((0 <= pts) & (pts <= SIZE)):
        raise ValueError("Tap four corners inside the picture")
    pts = pts.astype(np.float32)
    if not cv2.isContourConvex(pts) or cv2.contourArea(pts) < 500:
        raise ValueError("Corners too close together or out of order: tap 1, 2, 3, 4 going round")
    return cv2.getPerspectiveTransform(pts, corner_targets(aspect))


def save_map(path, transform):
    """Replace a working map only after the new one is complete, using the exact --map path."""
    path = Path(path)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            np.save(tmp, transform)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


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
img.onclick=e=>{if(!img.complete||!img.naturalWidth||pts.length>=4)return;const r=img.getBoundingClientRect();
 pts.push([(e.clientX-r.left)*img.naturalWidth/r.width,(e.clientY-r.top)*img.naturalHeight/r.height]);draw();};
document.querySelector('#again').onclick=()=>{pts=[];draw();};
document.querySelector('#fresh').onclick=()=>{pts=[];draw();img.src='frame.jpg?'+Date.now();};
document.querySelector('#save').onclick=async()=>{const r=await fetch('corners',{method:'POST',body:JSON.stringify(pts)});
 say.textContent=await r.text();if(r.ok)document.querySelector('#save').disabled=true;};
img.onload=draw;
</script>"""


def setup_server(cap, aspect, port=8768, *, map_path):
    """The phone setup page: (server, secret path, result dict that gets "transform")."""
    import secrets
    from http.server import BaseHTTPRequestHandler, HTTPServer

    key = "/" + secrets.token_urlsafe(12)
    done = {}

    class Setup(BaseHTTPRequestHandler):
        timeout = 3   # an idle browser connection must not hold up other requests indefinitely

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
            if self.path != key + "/corners" or len(n) > 4 or not n.isdecimal() or int(n) > 1000:
                return self.reply(400, b"Bad request")
            try:
                transform = transform_from(json.loads(self.rfile.read(int(n))), aspect)
            except (ValueError, TypeError, OverflowError):
                return self.reply(400, b"Check the four corners and tap them in order.")
            try:
                save_map(map_path, transform)
            except OSError:
                return self.reply(500, b"Could not save the map. Check storage and permissions, then retry.")
            done["transform"] = transform
            self.reply(200, b"Saved. You can close this page.")

    server = HTTPServer(("0.0.0.0", port), Setup)
    server.timeout = 1.0
    return server, key, done


def corners_web(cap, aspect, map_path, port=8768):
    """Setup on a Pi without a screen: serve the camera's picture, tap the corners on a phone."""
    server, key, done = setup_server(cap, aspect, port, map_path=map_path)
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
def strip_contacts(mask, row, previous, min_width=6):
    """Find separate feet along the strip. A moving foot keeps its contact across frames."""
    columns = mask[max(0, row-4):row+5].sum(axis=0) >= 5
    if columns.sum() >= mask.shape[1] * .45:   # broad background change (a flash of light)
        return [], previous   # (keep who was already down: they aren't new touches when it passes)
    edges = np.flatnonzero(np.diff(columns, prepend=False, append=False))
    runs = [(int(a), int(b)) for a, b in edges.reshape(-1, 2) if b - a >= min_width]
    new = [((a+b-1)/2, row) for a, b in runs
           if not any(a <= end + 6 and b >= start - 6 for start, end in previous)]
    return new[:6], runs


def noise_width(mask, row):
    """Longest narrow false contact on a clear floor. Ignore whole-scene changes."""
    columns = mask[max(0, row-4):row+5].sum(axis=0) >= 5
    if columns.mean() > .2:
        return 0
    edges = np.flatnonzero(np.diff(columns, prepend=False, append=False))
    return max([0] + [int(b-a) for a, b in edges.reshape(-1, 2)])


def contact_rows(mask, row, runs, toward):
    """Where each leg on the strip meets the floor, as a picture row: following its columns from
    the strip towards the camera (down the picture, the right way up) until the floor shows again
    for three rows running. -1 when the leg goes off the edge of the picture (too near to tell)."""
    h = mask.shape[0]
    rows = np.arange(row, h) if toward > 0 else np.arange(row, -1, -1)
    out = []
    for a, b in runs:
        filled = mask[rows, a:b].mean(axis=1) >= 0.3
        clear = np.flatnonzero(~filled[:-2] & ~filled[1:-1] & ~filled[2:]) if len(filled) > 2 else []
        out.append(int(rows[max(0, clear[0] - 1)]) if len(clear) else -1)
    return out


def toward_camera(transform, row):
    """Which way along the picture's columns the floor gets nearer the camera: +1 down the
    picture (a camera the right way up), -1 up it. Nearer floor looks bigger: a pixel covers less."""
    c = SIZE[0] / 2
    a, b, d = cv2.perspectiveTransform(np.float32([[(c, row - 1), (c, row), (c, row + 1)]]), transform)[0]
    return 1 if np.linalg.norm(d - b) < np.linalg.norm(b - a) else -1


def sights(transform, columns, row, toward):
    """Each column's line of sight across the floor, as two floor points: P on the touch line, and
    Q nearer the camera on the same line. A leg that hides P stands somewhere between the camera
    and P, on the line through Q and P: the pond's AI Camera works out how far along."""
    if not columns:
        return []
    h = SIZE[1]
    step = 12 * toward
    near = row + step if 0 <= row + step < h else row - step     # (at the picture's edge: go the other way)
    pts = np.float32([[(c, row) for c in columns] + [(c, near) for c in columns]])
    mapped = cv2.perspectiveTransform(pts, transform)[0]
    n = len(columns)
    out = []
    for i in range(n):
        p, q = mapped[i], mapped[n + i]
        if near != row + step:
            q = 2 * p - q                                          # (the same line, on the camera's side)
        out.append((tuple(round(float(v), 4) for v in p), tuple(round(float(v), 4) for v in q)))
    return out


def run():
    if args.capture:
        args.capture.mkdir(mode=0o700, parents=True, exist_ok=True)
    saved = 0
    cap = open_noir(int(args.camera) if args.camera.isdigit() else 0) if args.noir else open_capture(args.camera)
    if args.setup:
        if has_screen() and not args.web:
            save_map(args.map, corners_window(cap, args.aspect))
        else:
            corners_web(cap, args.aspect, args.map)
        print(f"Saved {args.map}. Run again without --setup.", file=sys.stderr)
        return
    if Path(args.map).is_file():
        transform = np.load(args.map)
        map_id = hashlib.sha256(transform.tobytes()).hexdigest()[:16]
    else:
        # No corners tapped: the pond learns where the floor is from what its AI Camera sees
        # (koipond/noirmap.py), from the raw picture positions below
        transform, map_id = None, "auto"
        print(f"No {args.map}: the pond will learn where the floor is from its AI Camera "
              "(a grown-up walking about, or koi-pond walk). --setup taps the corners instead.", file=sys.stderr)
    if args.pose:
        import mediapipe as mp
        pose = mp.tasks.vision.PoseLandmarker.create_from_options(
            mp.tasks.vision.PoseLandmarkerOptions(base_options=mp.tasks.BaseOptions(
                model_asset_path=args.pose), num_poses=3))
    bg = cv2.createBackgroundSubtractorMOG2(history=300, detectShadows=True)
    last = time.time()
    warm = []       # the first 60 frames (2-3 s): the background model settles, and the room's light
    active = []
    widths = []
    min_width = args.touch_width
    frames = 0
    throttled = False
    src = args.name or ("noir" if args.noir else "brio" if args.camera == "brio" else "camera")
    baseline = None
    recent = deque(maxlen=STEADY)
    relearning = False
    drift = False
    toward = None
    view_sent = -1e9
    lens_at = synced_at = -1e9
    synced = None
    while True:
        frame = read_frame(cap)
        stamp = time.time()
        frames += 1
        h, w = frame.shape[:2]
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        light = float(gray.mean())
        # MOG2's 127 is a shadow. Reject it and remove isolated foreground specks.
        if args.line > 0:
            row = min(h - 1, int(h * args.line))
            mask = cv2.medianBlur(bg.apply(gray), 3) == 255

        def send(kind, points, **extra):
            mapped = (cv2.perspectiveTransform(np.float32([points]), transform)[0].tolist()
                      if points and transform is not None else [])
            emit(dict(kind=kind, src=src, map_id=map_id, time=stamp, points=mapped, light=light,
                      drift=bool(drift), throttled=throttled, **extra))

        if len(warm) < 60:
            warm.append(light)
            if args.line > 0 and not args.touch_width and len(warm) >= 20:
                widths.append(noise_width(mask, row))
                if len(warm) == 60:
                    min_width = int(np.clip(np.percentile(widths, 95)+2, 6, 18))
                    print(f"Clear-floor touch width: {min_width} px", file=sys.stderr)
            if len(warm) == 60:
                baseline = float(np.median(warm))
            if relearning:      # (the pond keeps hearing from this camera while it learns the floor)
                drift = True
                if args.noir:
                    send("noir", [])
                send("touch", [])
                relearning = len(warm) < 60
            continue
        drift = abs(light - baseline) > 35
        recent.append(light)
        if drift and len(recent) == STEADY and max(recent) - min(recent) <= 10:
            # Day to night, a lamp, the blinds: it used to wait for the old light to come back, so
            # touches could stop for the whole evening. Learn the floor in the new light instead.
            print(f"The room's light changed ({baseline:.0f} to {light:.0f}) and stayed: "
                  "learning the floor again", file=sys.stderr)
            settled = float(np.median(recent))
            recent.clear()
            if args.line > 0:
                bg = cv2.createBackgroundSubtractorMOG2(history=300, detectShadows=True)
                warm, widths, active, relearning = [], [], [], True
                min_width = args.touch_width
                continue
            baseline, drift = settled, False      # (hands and feet only: nothing to learn but the light)
        if stamp-last >= 3:
            fps = frames / (stamp - last)
            if args.noir:
                # Its own Pi's health, for the pond to look after (koipond/care.py): power, heat,
                # the clock, how fast it runs, and now and then a lens sample with the strip clear
                if stamp - synced_at >= SYNC_EVERY:
                    synced_at, synced = stamp, clock_synced()
                health = pi_health(synced)
                throttled = bool(health.get("hot"))
                health["fps"] = round(fps, 1)
                clear = args.line <= 0 or (not drift and not active and float(mask.mean()) < 0.01)
                if stamp - lens_at >= LENS_EVERY and clear:
                    lens_at = stamp
                    health["lens"] = lens_sample(gray)
                emit(dict(kind="care", src=src, map_id=map_id, time=stamp, points=[], light=light, care=health))
            print(f"{fps:.1f} fps, light {light:.0f}, throttled {throttled}",
                  "recalibrate lighting" if drift else "", file=sys.stderr)
            frames, last = 0, stamp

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
            if drift:
                touches, legs = [], []
            else:
                before = active
                touches, active = strip_contacts(mask, row, active, min_width)
                legs = [] if active is before else active      # (a flash of light: nobody to place)
            if toward is None:
                toward = (toward_camera(transform, row) if transform is not None
                          else -1 if args.upside_down else 1)
            # The raw picture positions, always: each leg's column and the row where its foot meets
            # the floor, so the pond can learn (or check) where the floor is by itself (noirmap.py)
            legs = legs[:6]
            cam = {"row": round(row / h, 4), "to": toward,
                   "legs": [[round((a + b - 1) / 2 / w, 4), round(r / h, 4) if r >= 0 else -1]
                            for (a, b), r in zip(legs, contact_rows(mask, row, legs, toward))],
                   "touch": [round(x / w, 4) for x, _ in touches]}
            if transform is None:
                send("touch", [], cam=cam)
            else:
                # Every leg on the strip as a line of sight, and each new touch's own: the pond puts
                # the AI Camera's people on them (koipond/fusion.py)
                leg_sights = sights(transform, [(a + b - 1) / 2 for a, b in legs], row, toward)
                touch_sights = sights(transform, [x for x, _ in touches], row, toward)
                extra = {}
                if stamp - view_sent >= 2.0:      # (the edges of what it sees, now and then)
                    view_sent = stamp
                    extra["view"] = [[p, q] for p, q in sights(transform, [0, w - 1], row, toward)]
                send("touch", touches, near=[q for _, q in touch_sights], legs=[[p, q] for p, q in leg_sights],
                     cam=cam, **extra)
            if args.capture and touches and saved < 100:
                # Preserve coarse shape and contact pixels without retaining the image.
                binary = mask.astype(np.uint8)*255
                silhouette = cv2.resize(binary, (80, 60), interpolation=cv2.INTER_AREA)
                floor = np.zeros_like(binary)
                floor[max(0, row-4):row+5] = binary[max(0, row-4):row+5]
                np.savez_compressed(args.capture / f"event-{time.time_ns()}.npz",
                                    silhouette=silhouette, floor=floor, light=light)
                saved += 1


def aspect_ratio(text):
    a, sep, b = text.partition(":")
    try:
        value = float(a) / float(b) if sep else float(a)
    except (ValueError, ZeroDivisionError):
        raise argparse.ArgumentTypeError("like 16:9") from None
    if not 0.2 < value < 5:
        raise argparse.ArgumentTypeError("like 16:9")
    return value


def line_height(text):
    value = float(text)
    if not 0 <= value <= 1:
        raise argparse.ArgumentTypeError("choose a height from 0 to 1")
    return value


def source_name(text):
    if not text.strip() or len(text) > 24:
        raise argparse.ArgumentTypeError("choose a camera name of 1 to 24 characters")
    return text


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--camera", default="0",
                        help='"brio", "usb", a /dev/v4l/by-id path or an index (default 0); with --noir, the Pi camera number')
    parser.add_argument("--name", type=source_name, help="camera name in the pond's health log (default: noir/brio/camera)")
    parser.add_argument("--line", type=line_height, default=.9,
                        help="the touch strip's height in the picture (0..1); 0 = no touch strip (pose only)")
    parser.add_argument("--touch-width", type=int, default=0, choices=range(0, 65), metavar="PIXELS",
                        help="minimum contact width, 1-64 pixels, 0 learns noise on an empty floor at start")
    parser.add_argument("--map", default="floor.npy",
                        help="its floor map from --setup; without one the pond learns it from its AI Camera")
    parser.add_argument("--upside-down", action="store_true",
                        help="a camera mounted upside down, with no map yet (one from --setup knows)")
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
