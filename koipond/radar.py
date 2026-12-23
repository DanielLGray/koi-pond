"""HLK-LD2450 24 GHz radar on a USB serial adapter: who's in the room, and where.

The radar sends ~10 frames a second, each with up to three people: their position in millimetres
from the radar (x to the side, y straight ahead) and speed. The pond uses it to know someone is
there when the camera can't tell (a dark room, a child sitting behind the light) - which keeps it
from going to rest, and can wake it. It is better at people moving than people sitting perfectly
still, so presence is held for a while after the last sighting.

With `floor` set (the radar's coordinates of the floor test's corners 1-4), positions also map onto
the floor: the floor test shows them as rings.

Frame (30 bytes): AA FF 03 00, three 8-byte targets (x, y, speed, resolution: little-endian, sign in
the top bit: set = positive), 55 CC. An empty slot is all zeros.
"""
from __future__ import annotations

import glob
import logging
import math
import threading
import time

from .geometry import apply, find_homography

log = logging.getLogger("koipond.radar")

HEADER = b"\xaa\xff\x03\x00"
FOOTER = b"\x55\xcc"
FRAME = 30
BAUD = 256000


def decode(lo, hi):
    """The LD2450's sign-magnitude 16-bit value: top bit set = positive."""
    v = ((hi & 0x7F) << 8) | lo
    return v if hi & 0x80 else -v


def parse_frame(frame):
    """30 bytes -> [(x_mm, y_mm, speed_cm_s)] for the targets present."""
    if len(frame) != FRAME or frame[:4] != HEADER or frame[-2:] != FOOTER:
        return None
    out = []
    for i in range(3):
        b = frame[4 + 8 * i: 12 + 8 * i]
        if not any(b):
            continue
        out.append((decode(b[0], b[1]), decode(b[2], b[3]), decode(b[4], b[5])))
    return out


class FrameReader:
    """Pulls whole frames out of a byte stream that may start mid-frame or drop bytes."""

    def __init__(self):
        self.buf = bytearray()
        self.bad = 0

    def feed(self, data):
        self.buf += data
        frames = []
        while True:
            i = self.buf.find(HEADER)
            if i < 0:
                del self.buf[:max(0, len(self.buf) - 3)]     # keep a possible partial header
                return frames
            if i:
                del self.buf[:i]
            if len(self.buf) < FRAME:
                return frames
            targets = parse_frame(bytes(self.buf[:FRAME]))
            if targets is None:                 # torn frame: look for the next header
                self.bad += 1
                del self.buf[:1]
                continue
            frames.append(targets)
            del self.buf[:FRAME]


def find_port():
    """A USB serial adapter: /dev/serial/by-id first (stable names), then ttyUSB / ttyACM."""
    for pattern in ("/dev/serial/by-id/*", "/dev/ttyUSB*", "/dev/ttyACM*"):
        found = sorted(glob.glob(pattern))
        if found:
            return found[0]
    return None


class Radar:
    """Reads the radar in a thread. present() and positions are cheap to call every frame."""
    retry_s = 5.0

    def __init__(self, cfg, opener=None):
        self.cfg = cfg
        self.port = None
        self.max_mm = float(cfg["max_range_m"]) * 1000.0
        self.hold = float(cfg["hold_seconds"])
        self.targets = []           # [(x_mm, y_mm, speed)] in the last frame
        self.last_frame = 0.0       # monotonic
        self.last_seen = -1e9       # someone within range
        self.last_on_floor = -1e9   # ...on the floor (with `floor` set)
        self.frames = 0
        self.errors = 0
        self.error = ""
        self.reader = FrameReader()
        self.floor = [tuple(map(float, c)) for c in (cfg.get("floor") or [])]
        self.H = None               # radar mm -> floor pixels, made when the floor's size is known
        self.correction = None
        self._opener = opener or self._open_serial
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.thread = threading.Thread(target=self._run, name="radar", daemon=True)

    # ------------------------------------------------------------------ the serial side
    def _open_serial(self):
        import serial   # python3-serial (the installer adds it)

        port = self.cfg["port"]
        if port in ("", "auto"):
            port = find_port()
            if port is None:
                raise OSError("no USB serial adapter found (is the radar plugged in?)")
        self.port = port
        return serial.Serial(port, BAUD, timeout=0.2)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self._stop.set()

    def _run(self):
        while not self._stop.is_set():
            try:
                link = self._opener()
            except ImportError:
                self.error = "python3-serial isn't installed (sudo apt install python3-serial)"
                log.warning("Radar: %s", self.error)
                return
            except Exception as e:  # noqa: BLE001 - unplugged, busy, no permission...
                self._fail(e)
                continue
            self.error = ""
            log.info("Radar on %s", self.port or "its port")
            try:
                while not self._stop.is_set():
                    data = link.read(256)
                    if data:
                        for targets in self.reader.feed(data):
                            self._frame(targets)
            except Exception as e:  # noqa: BLE001
                self._fail(e)
            finally:
                try:
                    link.close()
                except Exception:  # noqa: BLE001
                    pass

    def _fail(self, e):
        self.errors += 1
        if isinstance(e, PermissionError):
            msg = "no permission for the serial port (koi-pond update adds the dialout group; then reboot)"
        else:
            msg = str(e)[:160]
        if msg != self.error:
            log.warning("Radar: %s - retrying every 5 s", msg)
        self.error = msg
        self._stop.wait(self.retry_s)

    def _frame(self, targets, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            self.targets = targets
            self.last_frame = now
            self.frames += 1
            if any(math.hypot(x, y) <= self.max_mm for x, y, _ in targets):
                self.last_seen = now

    # ------------------------------------------------------------------ the pond's side
    def present(self, now=None, size=None):
        """Someone within range now, or in the last hold_seconds. With `floor` set (and the floor's
        size given), only someone on or right by the floor counts: not a grown-up on the sofa."""
        now = time.monotonic() if now is None else now
        if size is not None and len(self.floor) == 4:
            if self.on_floor(size, now, margin=0.15):
                self.last_on_floor = self.last_frame
                return True
            return now - self.last_on_floor <= self.hold
        # No hold means no grace period after an empty frame. The latest frame still counts
        # between serial reads, which run at a lower frequency than the projector.
        return now - self.last_seen <= self.hold or (self.last_seen == self.last_frame and now - self.last_frame <= 1)

    def use_keystone(self, ks):
        reference = ks.configured_corners("radar", self.floor)
        self.correction = ks.from_corners(reference) if reference != ks.corners else None
        self.H = None

    def on_floor(self, size, now=None, margin=0.1):
        """Targets mapped onto the floor (pixels), when `floor` is set; [] otherwise."""
        now = time.monotonic() if now is None else now
        if len(self.floor) != 4 or now - self.last_frame > 1.0:
            return []
        if self.H is None or self.H[1] != tuple(size):
            from .scenes.test import corner_points
            try:
                H = find_homography(self.floor, corner_points(size))
                self.H = (H if self.correction is None else self.correction @ H, tuple(size))
            except ValueError as e:
                log.warning("Radar: radar.floor doesn't describe the floor (%s) - not mapping positions", e)
                self.floor = []
                return []
        with self._lock:
            targets = list(self.targets)
        out = []
        for x, y, _ in targets:
            if math.hypot(x, y) > self.max_mm:
                continue
            px, py = apply(self.H[0], x, y)
            if (-margin * size[0] <= px <= (1 + margin) * size[0]
                    and -margin * size[1] <= py <= (1 + margin) * size[1]):
                out.append((px, py))
        return out

    def health(self, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            n = len(self.targets) if now - self.last_frame <= 1.0 else 0
        h = {"frames": self.frames, "people": n, "present": self.present(now, self.H[1] if self.H else None),
             "silent_s": round(min(now - self.last_frame, 86400), 1) if self.last_frame else None,
             "errors": self.errors}
        if self.error:
            h["error"] = self.error
        return h

    def status(self, now=None):
        """For `koi-pond devices`: the raw positions, to read off the floor's corners."""
        now = time.monotonic() if now is None else now
        with self._lock:
            fresh = now - self.last_frame <= 1.0
            targets = [{"x_mm": x, "y_mm": y, "speed_cm_s": s} for x, y, s in self.targets] if fresh else []
        return dict(self.health(now), port=self.port, targets=targets)
