"""A spinning 2D lidar at ankle height: exactly where feet are.

The camera sees people from above and has to guess where their feet are under them; a lidar lying
on the floor at the edge of the play area sweeps a flat laser fan a few centimetres up and sees the
legs themselves, to a centimetre or two, ten times a second. Commercial interactive floors use
exactly this ("a laser field at floor level"). Two cheap kinds are supported, on a USB serial adapter:

  rplidar   Slamtec RPLIDAR A1 / A2 / C1 (115200 or 460800 baud; the pond asks it to scan)
  ld06      LDROBOT LD06 / LD19 and the Waveshare/Youyeetoo copies (230400 baud; sends by itself)

What it does with the sweep:
  * learns the room: the walls and furniture it always sees (slowly, so a new chair fades in after
    a few minutes); anything nearer than that is something standing on the floor
  * groups those points into legs (a few centimetres to 40 cm across), and legs close together into
    people
  * maps them onto the picture: from lidar.floor (its coordinates of the floor test's four corners,
    like the radar's) or, by default, learned from the camera - while one person walks about alone,
    where the camera puts them and where the lidar sees them pair up, and after enough pairs from
    all over the floor the mapping is fitted (and saved in lidar.json; `koi-pond lidar relearn`
    starts again)

The pond then puts the camera's people on the legs the lidar sees (lidar.snap), gives the piano each
foot separately, counts anyone the lidar sees as someone there (no resting), and the floor test
shows the legs as green rings.
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time

import numpy as np

from .geometry import apply, find_homography

log = logging.getLogger("koipond.lidar")

# ---------------------------------------------------------------------------- RPLIDAR
RP_SYNC = 0xA5
RP_STOP, RP_RESET, RP_SCAN, RP_INFO, RP_HEALTH, RP_MOTOR = 0x25, 0x40, 0x20, 0x50, 0x52, 0xF0
RP_SCAN_DESCRIPTOR = bytes([0xA5, 0x5A, 0x05, 0x00, 0x00, 0x40, 0x81])


def rp_command(cmd, payload=b""):
    if not payload:
        return bytes([RP_SYNC, cmd])
    pkt = bytes([RP_SYNC, cmd, len(payload)]) + payload
    check = 0
    for b in pkt:
        check ^= b
    return pkt + bytes([check])


def rp_node(b):
    """One 5-byte scan sample -> (new_scan, quality, angle_deg, distance_mm), or None if it isn't one."""
    s, ns = b[0] & 1, (b[0] >> 1) & 1
    if s == ns or not (b[1] & 1):
        return None
    quality = b[0] >> 2
    angle = ((b[2] << 7) | (b[1] >> 1)) / 64.0
    dist = (b[3] | (b[4] << 8)) / 4.0
    if angle >= 360.0:
        return None
    return bool(s), quality, angle, dist


class RPReader:
    """Pulls scan samples from an RPLIDAR byte stream (after the scan descriptor)."""

    def __init__(self):
        self.buf = bytearray()
        self.synced = False
        self.bad = 0

    def feed(self, data):
        self.buf += data
        out = []
        if not self.synced:
            i = self.buf.find(RP_SCAN_DESCRIPTOR)
            if i < 0:
                del self.buf[:max(0, len(self.buf) - 6)]
                return out
            del self.buf[:i + len(RP_SCAN_DESCRIPTOR)]
            self.synced = True
        while len(self.buf) >= 5:
            n = rp_node(self.buf[:5])
            if n is None:                  # out of step: slide a byte until samples parse again
                self.bad += 1
                del self.buf[:1]
                continue
            out.append(n)
            del self.buf[:5]
        return out


# ---------------------------------------------------------------------------- LD06 / LD19
LD_HEADER, LD_VERLEN, LD_PACKET = 0x54, 0x2C, 47

_CRC = []
for _i in range(256):
    _c = _i
    for _ in range(8):
        _c = ((_c << 1) ^ 0x4D) & 0xFF if _c & 0x80 else (_c << 1) & 0xFF
    _CRC.append(_c)


def ld_crc(data):
    c = 0
    for b in data:
        c = _CRC[(c ^ b) & 0xFF]
    return c


def ld_packet(p):
    """47 bytes -> [(angle_deg, distance_mm, confidence)] x 12, or None if it doesn't check out."""
    if len(p) != LD_PACKET or p[0] != LD_HEADER or p[1] != LD_VERLEN or ld_crc(p[:46]) != p[46]:
        return None
    start = (p[4] | (p[5] << 8)) / 100.0
    end = (p[42] | (p[43] << 8)) / 100.0
    span = (end - start) % 360.0
    out = []
    for i in range(12):
        o = 6 + 3 * i
        dist = p[o] | (p[o + 1] << 8)
        out.append(((start + span * i / 11.0) % 360.0, float(dist), p[o + 2]))
    return out


class LDReader:
    def __init__(self):
        self.buf = bytearray()
        self.bad = 0

    def feed(self, data):
        self.buf += data
        out = []
        while True:
            i = self.buf.find(bytes([LD_HEADER, LD_VERLEN]))
            if i < 0:
                del self.buf[:max(0, len(self.buf) - 1)]
                return out
            if i:
                del self.buf[:i]
            if len(self.buf) < LD_PACKET:
                return out
            pts = ld_packet(bytes(self.buf[:LD_PACKET]))
            if pts is None:
                self.bad += 1
                del self.buf[:1]
                continue
            out.extend(pts)
            del self.buf[:LD_PACKET]


# ---------------------------------------------------------------------------- one sweep at a time
BINS = 720                  # half a degree


class Room:
    """What the lidar always sees (walls, furniture), and what's in front of it now: legs."""

    NEAR_MM = 120.0         # this much nearer than the room counts as something there
    FADE = 1.0 / 3000.0     # per sweep: something that stays put becomes part of the room in ~5 min
    LEG_MM = (15.0, 400.0)  # a leg (or a pair of small legs together) is this wide
    GAP_MM = 110.0          # points further apart than this are different things
    PERSON_MM = 450.0       # legs this close are one person

    def __init__(self, max_range_mm=6000.0):
        self.bg = np.full(BINS, np.nan)
        self.max_mm = float(max_range_mm)
        self.sweeps = 0

    def sweep(self, points):
        """points: [(angle_deg, distance_mm, quality)] for one turn. Returns the legs: [(x, y, width)] mm."""
        if not points:
            return []
        a = np.array([p[0] for p in points], dtype=np.float64)
        d = np.array([p[1] for p in points], dtype=np.float64)
        q = np.array([p[2] for p in points], dtype=np.float64)
        ok = (d > 50) & (d < self.max_mm) & (q > 0)
        a, d = a[ok], d[ok]
        order = np.argsort(a)
        a, d = a[order], d[order]
        bins = (a * BINS / 360.0).astype(int) % BINS
        bg = self.bg[bins]
        near = np.isfinite(bg) & (d < bg - self.NEAR_MM)
        # the room: further than we knew -> that's the room (something moved away); otherwise drift
        # slowly toward what's seen, so furniture moved in fades into the room
        for b, dist in zip(bins, d):
            cur = self.bg[b]
            if not math.isfinite(cur) or dist > cur + 30.0:
                self.bg[b] = dist
            else:
                self.bg[b] = cur + (dist - cur) * self.FADE * (20.0 if self.sweeps < 50 else 1.0)
        self.sweeps += 1
        if self.sweeps < 20:            # still learning the room: nothing is "in front" yet
            return []
        idx = np.nonzero(near)[0]
        rad = np.radians(a[idx])
        xs, ys = d[idx] * np.sin(rad), d[idx] * np.cos(rad)
        return self._legs(xs, ys, idx, len(a))

    def _legs(self, xs, ys, idx=None, n=0):
        """Points in front of the room, in sweep order -> legs. Two points are the same thing when
        they're close and nothing of the room shows between them (idx: their places in the sweep)."""
        legs, cur = [], []
        idx = list(range(len(xs))) if idx is None else list(idx)

        def close():
            if not cur:
                return
            pts = np.array(cur)
            span = float(np.hypot(*(pts.max(0) - pts.min(0)))) if len(pts) > 1 else 0.0
            if span <= self.LEG_MM[1]:
                cx, cy = pts.mean(0)
                r = math.hypot(cx, cy)
                if r > 1e-6:          # the lidar sees the front of the leg: its middle is ~3 cm further
                    cx, cy = cx + cx / r * 30.0, cy + cy / r * 30.0
                legs.append((float(cx), float(cy), max(span, self.LEG_MM[0])))

        prev = None
        for i, x, y in zip(idx, xs, ys):
            if cur and (math.hypot(x - cur[-1][0], y - cur[-1][1]) > self.GAP_MM or i - prev > 1):
                close()
                cur = []
            cur.append((x, y))
            prev = i
        close()
        wraps = bool(idx) and n and idx[0] == 0 and idx[-1] == n - 1
        if len(legs) >= 2 and wraps and math.hypot(legs[0][0] - legs[-1][0], legs[0][1] - legs[-1][1]) < self.GAP_MM:
            # the first and last pieces are one thing that straddles 0 degrees
            (x0, y0, w0), (x1, y1, w1) = legs[0], legs.pop()
            legs[0] = ((x0 + x1) / 2, (y0 + y1) / 2, w0 + w1)
        return legs

    @classmethod
    def people(cls, legs):
        """Legs close together -> one person each: [(x, y, [legs])]."""
        groups = []
        for x, y, w in legs:
            for g in groups:
                if any(math.hypot(x - lx, y - ly) < cls.PERSON_MM for lx, ly, _ in g):
                    g.append((x, y, w))
                    break
            else:
                groups.append([(x, y, w)])
        return [(sum(p[0] for p in g) / len(g), sum(p[1] for p in g) / len(g), g) for g in groups]


# ---------------------------------------------------------------------------- lidar -> picture
class FloorFit:
    """The mapping from lidar millimetres to the picture, from lidar.floor or learned from the camera."""

    CELLS = (6, 4)
    NEED_PAIRS = 40        # a first mapping from this many pairs...
    NEED_CELLS = 10        # ...from this many parts of the floor
    MAX_PAIRS = 200        # then better and better ones, up to this many
    TOL = 0.06             # (share of the short side) a pair this far off doesn't agree with a mapping
    RMS = 0.05             # a mapping more than this far off on average isn't used
    MOVED = 0.12           # new pairs this far off, on the whole: it moved
    NAME = "Lidar"

    def __init__(self, size, path=None, corners=None):
        self.size = tuple(size)
        self.path = path
        self.H = None
        self.source = None
        self.keystone = None
        self.reference = None
        self.pairs = []            # [(lidar x, y), (pond x, y)]
        self.checks = []           # new pairs' errors (px) once fitted: a moved lidar shows up here
        if corners and len(corners) == 4:
            from .scenes.test import corner_points
            try:
                self.H = find_homography([tuple(map(float, c)) for c in corners], corner_points(self.size))
                self.config_corners = corners
                self.source = "config"
            except ValueError as e:
                log.warning("Lidar: lidar.floor doesn't describe the floor (%s) - learning it from the camera", e)
        if self.H is None and path is not None:
            self.load()

    def load(self):
        try:
            data = json.loads(self.path.read_text())
            H = np.asarray(data["H"], dtype=np.float64)
            if H.shape != (3, 3) or not np.all(np.isfinite(H)) or tuple(data.get("size", ())) != self.size:
                raise ValueError("not for this picture")
            self.H, self.source = H, "learned"
            self.reference = data.get("corners")
            self._loaded(data)
            log.info("%s: using the floor mapping learned %s (%d pairs, %.0f px)", self.NAME, data.get("made", "?"),
                     data.get("pairs", 0), data.get("rms_px", -1))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("%s: couldn't use %s (%s) - learning again", self.NAME, self.path, e)

    def _loaded(self, data):
        """(more of the saved file, for a kind of fit that keeps more)"""

    def extra(self):
        """(more to save with the mapping)"""
        return {}

    def use_keystone(self, ks):
        """Restore the difference between the saved fit and the picture at startup."""
        from .keystone import valid
        self.keystone = ks
        if self.H is None:
            return
        if self.source == "config":
            # A change to lidar.floor means the operator measured the corners again.
            self.reference = ks.configured_corners("lidar", self.config_corners)
        if not valid(self.reference):
            self.reference = ks.original
        if self.reference != ks.corners:
            self.reshape(ks.from_corners(self.reference))

    def to_pond(self, x, y):
        return apply(self.H, x, y)

    def offer(self, lidar_xy, pond_xy):
        """One person alone: where the lidar and where the camera put them. Returns True when this
        made (or re-made) the mapping."""
        if self.source == "config":
            return False
        W, Hh = self.size
        if not (0 <= pond_xy[0] < W and 0 <= pond_xy[1] < Hh):
            return False
        if self.H is not None:
            px, py = self.to_pond(*lidar_xy)
            self.checks.append(math.hypot(px - pond_xy[0], py - pond_xy[1]))
            del self.checks[:-60]
            if len(self.checks) >= 60 and float(np.median(self.checks)) > self.MOVED * min(W, Hh):
                log.warning("%s: it no longer lines up with the camera (moved?) - learning again", self.NAME)
                self.H, self.source, self.pairs, self.checks = None, None, [], []
                return False
            if len(self.pairs) >= self.MAX_PAIRS or not self.pairs:
                return False       # (learned well enough, or loaded from lidar.json: just keep checking)
        cell = (int(pond_xy[0] * self.CELLS[0] / W), int(pond_xy[1] * self.CELLS[1] / Hh))
        same = [i for i, (_, p) in enumerate(self.pairs)
                if (int(p[0] * self.CELLS[0] / W), int(p[1] * self.CELLS[1] / Hh)) == cell]
        if len(same) >= 12:              # plenty here already: replace the oldest
            del self.pairs[same[0]]
        self.pairs.append((tuple(lidar_xy), tuple(pond_xy)))
        cells = {(int(p[0] * self.CELLS[0] / W), int(p[1] * self.CELLS[1] / Hh)) for _, p in self.pairs}
        if len(self.pairs) >= self.NEED_PAIRS and len(cells) >= self.NEED_CELLS and len(self.pairs) % 10 == 0:
            return self.fit()
        return False

    def fit(self, rng=None):
        """RANSAC: the mapping most pairs agree with (a pair can be wrong: a second child the camera
        missed, a moment of lag), then refitted on those."""
        rng = rng or np.random.default_rng(7)
        src = np.array([p[0] for p in self.pairs], dtype=np.float64)
        dst = np.array([p[1] for p in self.pairs], dtype=np.float64)
        W, Hh = self.size
        tol = self.TOL * min(W, Hh)
        best = None
        for _ in range(300):
            idx = rng.choice(len(src), 4, replace=False)
            try:
                H = find_homography(src[idx], dst[idx])
            except ValueError:
                continue
            proj = np.array([apply(H, *s) for s in src])
            err = np.hypot(*(proj - dst).T)
            inl = err < tol
            if best is None or inl.sum() > best[1].sum():
                best = (H, inl)
        if best is None or best[1].sum() < 0.6 * len(src):
            return False
        H = find_homography(src[best[1]], dst[best[1]])
        proj = np.array([apply(H, *s) for s in src[best[1]]])
        rms = float(np.sqrt(((proj - dst[best[1]]) ** 2).sum(1).mean()))
        if rms > self.RMS * min(W, Hh):
            return False
        self.H, self.source = H, "learned"
        self.reference = [list(c) for c in self.keystone.corners] if self.keystone else None
        self.rms = rms
        log.info("%s: learned where it is from %d pairs (%.0f px between it and the camera)",
                 self.NAME, int(best[1].sum()), rms)
        if self.path is not None:
            try:
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"H": H.tolist(), "size": list(self.size), "pairs": int(best[1].sum()),
                                           "corners": self.reference,
                                           "rms_px": round(rms, 1), "made": time.strftime("%Y-%m-%d %H:%M"),
                                           **self.extra()}))
                tmp.replace(self.path)
            except OSError as e:
                log.warning("%s: couldn't save the mapping (%s)", self.NAME, e)
        return True

    def reshape(self, M):
        """The picture moved on the projector (keystone): pond = M @ old pond."""
        if self.H is not None:
            self.H = np.asarray(M, dtype=np.float64) @ self.H
            self.H /= self.H[2, 2]
        self.pairs = [(lx, apply(M, *p)) for lx, p in self.pairs]
        self.checks.clear()


# ---------------------------------------------------------------------------- the device
class Lidar:
    """Reads the lidar in a thread; legs() / people() are cheap to call every frame."""
    retry_s = 5.0
    FRESH = 0.4

    def __init__(self, cfg, size, path=None, opener=None):
        self.cfg = cfg
        self.size = tuple(size)
        self.port = None
        self.model = None
        self.room = Room(float(cfg.get("max_range_m", 6.0)) * 1000.0)
        self.fit = FloorFit(size, path, cfg.get("floor") or None)
        self._legs = []                 # [(x, y, w)] mm, the last sweep
        self.last_sweep = 0.0
        self.sweeps = 0
        self.errors = 0
        self.error = ""
        self._opener = opener or self._open_serial
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.thread = threading.Thread(target=self._run, name="lidar", daemon=True)

    # ------------------------------------------------------------------ the serial side
    def _open_serial(self):
        import serial

        from .radar import find_port
        port = self.cfg.get("port", "auto")
        if port in ("", "auto"):
            port = find_port()
            if port is None:
                raise OSError("no USB serial adapter found (is the lidar plugged in?)")
        self.port = port
        model = self.cfg.get("model", "auto")
        tries = {"rplidar": [("rplidar", 115200), ("rplidar", 460800), ("rplidar", 256000)],
                 "ld06": [("ld06", 230400)]}.get(model) or [("ld06", 230400), ("rplidar", 115200),
                                                               ("rplidar", 460800), ("rplidar", 256000)]
        for kind, baud in tries:
            link = serial.Serial(port, baud, timeout=0.2)
            try:
                ok = self._handshake(link, kind)
            except BaseException:
                link.close()      # (unplugged mid-handshake: every 5 s, a leaked port would add up)
                raise
            if ok:
                self.model = f"{kind} at {baud}"
                return link, kind
            link.close()
        raise OSError(f"no lidar answered on {port} (lidar.model = \"rplidar\" or \"ld06\" to say which)")

    @staticmethod
    def _handshake(link, kind):
        if kind == "ld06":
            r = LDReader()
            end = time.monotonic() + 1.5
            while time.monotonic() < end:
                if r.feed(link.read(256)):
                    return True
            return False
        try:
            link.dtr = False               # A1: DTR low runs the motor
        except (OSError, AttributeError):
            pass
        link.write(rp_command(RP_STOP))
        time.sleep(0.05)
        link.reset_input_buffer()
        link.write(rp_command(RP_MOTOR, bytes([0x94, 0x02])))   # A2/A3/C1: motor speed (ignored by an A1)
        link.write(rp_command(RP_SCAN))
        r = RPReader()
        end = time.monotonic() + 2.0
        while time.monotonic() < end:
            if r.feed(link.read(256)):
                link._koi_reader = r
                return True
        return False

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self._stop.set()

    def _run(self):
        while not self._stop.is_set():
            try:
                link, kind = self._opener()
            except ImportError:
                self.error = "python3-serial isn't installed (sudo apt install python3-serial)"
                log.warning("Lidar: %s", self.error)
                return
            except Exception as e:  # noqa: BLE001 - unplugged, busy, no permission...
                self._fail(e)
                continue
            self.error = ""
            log.info("Lidar: %s on %s", self.model or kind, self.port or "its port")
            reader = getattr(link, "_koi_reader", None) or (LDReader() if kind == "ld06" else RPReader())
            sweep, last_angle = [], None
            try:
                while not self._stop.is_set():
                    data = link.read(512)
                    if not data:
                        continue
                    for s in reader.feed(data):
                        if kind == "rplidar":
                            new, quality, angle, dist = s
                        else:
                            angle, dist, quality = s
                            new = last_angle is not None and angle < last_angle - 180.0
                            last_angle = angle
                        if new and sweep:
                            self._sweep(sweep)
                            sweep = []
                        sweep.append((angle, dist, quality))
                        if len(sweep) > 5000:           # (no start marks: don't grow without end)
                            sweep = []
            except Exception as e:  # noqa: BLE001
                self._fail(e)
            finally:
                try:
                    if kind == "rplidar":
                        link.write(rp_command(RP_STOP))
                        link.dtr = True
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
            log.warning("Lidar: %s - retrying every 5 s", msg)
        self.error = msg
        self._stop.wait(self.retry_s)

    def _sweep(self, points, now=None):
        legs = self.room.sweep(points)
        with self._lock:
            self._legs = legs
            self.last_sweep = time.monotonic() if now is None else now
            self.sweeps += 1

    # ------------------------------------------------------------------ the pond's side
    def legs_mm(self, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            return list(self._legs) if now - self.last_sweep <= self.FRESH else []

    def people_mm(self, now=None):
        return Room.people(self.legs_mm(now))

    def _in_picture(self, x, y, margin=0.1):
        W, H = self.size
        return -margin * W <= x <= (1 + margin) * W and -margin * H <= y <= (1 + margin) * H

    def feet(self, now=None):
        """Each leg, on the picture (pond pixels), once the lidar knows where the picture is."""
        if self.fit.H is None:
            return []
        out = [self.fit.to_pond(x, y) for x, y, _ in self.legs_mm(now)]
        return [p for p in out if self._in_picture(*p)]

    def people(self, now=None):
        if self.fit.H is None:
            return []
        out = [self.fit.to_pond(x, y) for x, y, _ in self.people_mm(now)]
        return [p for p in out if self._in_picture(*p)]

    def present(self, now=None):
        """Someone on the floor (or, until it knows where the picture is, anywhere in front of it)."""
        if self.fit.H is None:
            return bool(self.legs_mm(now))
        return bool(self.people(now))

    def learn(self, person_xy, now=None):
        """The camera sees one person alone at person_xy (pond pixels): pair it with the lidar's one."""
        if self.fit.source == "config":
            return False
        ppl = self.people_mm(now)
        if len(ppl) != 1:
            return False
        return self.fit.offer(ppl[0][:2], person_xy)

    def snap(self, points, radius):
        """Camera detections (x, y, r, cls, ...) moved onto the lidar's people near them."""
        ppl = self.people()
        if not ppl:
            return points
        from .camera import BODY
        out = []
        for p in points:
            if len(p) > 3 and p[3] in BODY:
                best = min(ppl, key=lambda q: (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2)
                if math.hypot(best[0] - p[0], best[1] - p[1]) <= radius:
                    p = (best[0], best[1], *p[2:])
            out.append(p)
        return out

    def health(self, now=None):
        now = time.monotonic() if now is None else now
        h = {"sweeps": self.sweeps, "legs": len(self.legs_mm(now)), "errors": self.errors,
             "mapped": self.fit.source or ("learning" if self.fit.pairs else "not yet"),
             "pairs": len(self.fit.pairs),
             "silent_s": round(min(now - self.last_sweep, 86400), 1) if self.last_sweep else None}
        if self.error:
            h["error"] = self.error
        return h

    def status(self, now=None):
        now = time.monotonic() if now is None else now
        legs = [{"x_mm": round(x), "y_mm": round(y)} for x, y, _ in self.legs_mm(now)]
        return dict(self.health(now), port=self.port, model=self.model, legs=legs)
