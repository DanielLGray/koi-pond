"""Optional local sensor events in normalized projector coordinates.

Any number of helpers can send at once (tools/floor_input.py: the Brio on this Pi, the NoIR on
another Pi through the SSH relay below, a phone...). Each says who it is ("src"), so two cameras'
hands don't overwrite each other and one camera going quiet can't hide behind another.
"""
from collections import defaultdict, deque
import json
import statistics
import math
import socket
import time

KINDS = ("hand", "foot", "touch", "shake", "noir")
FRESH = 0.25      # hands and feet older than this are gone


def fuse(primary, secondary, radius):
    """Prefer the first camera where two views overlap. Preserve separate fingers in one view."""
    return list(primary) + [p for p in secondary if all(math.dist(p, q) > radius for q in primary)]


def smooth(points, previous, dt, weight, lead, limit):
    """Match nearest landmarks one-to-one, with capped extrapolation for camera latency."""
    if not previous or not .005 <= dt < FRESH:
        return points
    free = list(previous)
    out = []
    for point in points:
        closest = min(free, key=lambda p: math.dist(p, point), default=None)
        if closest is None or math.dist(closest, point) > limit:
            out.append(point)
            continue
        free.remove(closest)
        distance = math.dist(closest, point)
        gain = weight if distance < limit*.12 else min(1.25, weight + lead/dt)
        out.append(tuple(a + (b-a)*gain for a, b in zip(closest, point)))
    return out


class Sensors:
    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.sock.bind(("127.0.0.1", 8766))
        except OSError:
            self.sock.close()
            raise
        self.sock.setblocking(False)
        self.hands, self.feet = {}, {}      # source -> (points, when)
        self.last = {}
        self.latest_stamp = {}
        self.metrics = {}
        self.pending = {}
        self.actions = []
        self.latencies = defaultdict(lambda: deque(maxlen=512))
        self.accepted_shake = -math.inf
        self.smoothing, self.lead = 1., 0.
        self.recent = deque(maxlen=48)
        self.keystone = None
        self.maps = {}

    def set_keystone(self, keystone):
        self.keystone = keystone
        self.maps.clear()
        self.hands.clear()
        self.feet.clear()
        self.recent.clear()
        self.actions.clear()
        self.pending.clear()

    def _project(self, src, map_id, points):
        from .geometry import apply
        if src not in self.maps or self.maps[src][0] != map_id:
            ks = self.keystone
            reference = ks.input_corners("camera:" + src, map_id)
            transform = None if reference == ks.corners else ks.from_corners(reference)
            self.maps[src] = (map_id, transform)
            self.hands.pop(src, None)
            self.feet.pop(src, None)
        transform = self.maps[src][1]
        if transform is None:
            return points
        return [apply(transform, x, y) for x, y in points]

    def presented(self):
        now = time.time()
        for key, sent in self.pending.items():
            if now >= sent:
                self.latencies[key].append(round(1000*(now-sent)))
        self.pending.clear()

    def health(self):
        """Per kind of event, and per source when a helper names itself ("touch@noir")."""
        now = time.time()
        result = {key: dict(info, silent_s=round(now-self.last[key], 2))
                  for key, info in self.metrics.items()}
        for key, samples in self.latencies.items():
            if samples and key in result:
                result[key]["present_ms"] = statistics.median(samples)
                result[key]["present_p95_ms"] = sorted(samples)[math.ceil(.95*len(samples))-1]
                result[key]["timed"] = True
        self.latencies.clear()
        return result

    def poll(self, scene, *, defer=False):
        """Read one frame of input. The app decides whether to wake before playing any effects."""
        now = time.time()
        self.actions.clear()
        self.pending.clear()
        for _ in range(64):
            try:
                raw = self.sock.recv(2048)
            except BlockingIOError:
                break
            try:
                data = json.loads(raw)
                kind = data["kind"]
                if kind not in KINDS:
                    continue
                src = data.get("src") or ""
                if not isinstance(src, str) or len(src) > 24:
                    continue
                key = f"{kind}@{src}" if src else kind
                stamp = float(data["time"])
                age = now - stamp
                if not -.1 <= age < .4:
                    continue
                if stamp <= self.latest_stamp.get(key, -math.inf) <= now + .1:
                    continue  # duplicate or older frame from this camera
                # The helper tracks three poses with two hands and two feet each.
                points = [(float(x)*scene.w, float(y)*scene.h) for x, y in data.get("points", [])[:6]
                          if math.isfinite(float(x)) and math.isfinite(float(y))]
                light = float(data.get("light", 0))
                if not math.isfinite(light):
                    continue
                if self.keystone and kind != "shake":
                    map_id = data.get("map_id", "")
                    if not isinstance(map_id, str) or len(map_id) > 32:
                        continue
                    points = self._project(src, map_id, points)
                # A wider picture can bring points outside the old canvas back into view.
                points = [(x, y) for x, y in points if 0 <= x <= scene.w and 0 <= y <= scene.h]
                self.latest_stamp[key] = stamp
                self.metrics[key] = dict(age_ms=round(age*1000), light=light, drift=bool(data.get("drift")),
                                         throttled=bool(data.get("throttled")))
                if kind in ("hand", "foot"):
                    poses = self.hands if kind == "hand" else self.feet
                    if points and age < FRESH:
                        old, at = poses.get(src, ([], 0))
                        filtered = smooth(points, old, stamp-at, self.smoothing, self.lead, min(scene.w, scene.h)*.17)
                        poses[src] = (filtered, min(stamp, now))
                        self.pending[key] = stamp
                    else:
                        poses.pop(src, None)
                        self.pending.pop(key, None)
                elif kind == "touch" and points:
                    # An empty heartbeat must not erase a touch that will be shown this frame.
                    for point in points:
                        if any(other != src and abs(stamp-t) < .13 and math.dist(point, q) < .06*min(scene.w, scene.h)
                               for other, t, q in self.recent):
                            continue
                        self.recent.append((src, stamp, point))
                        self.actions.append(point)
                        self.pending[key] = stamp
                elif kind == "shake" and now-self.accepted_shake > .5:
                    self.accepted_shake = now
                    self.actions.append(None)
                    self.pending[key] = stamp
                self.last[key] = now
            except (ValueError, TypeError, KeyError, OverflowError, AttributeError, RecursionError):
                continue
        # Everyone's hands and feet, from every camera that has seen them just now
        for field, poses in (("hands", self.hands), ("feet", self.feet)):
            merged = []
            for pts, t in poses.values():
                if now - t < FRESH:
                    merged = fuse(merged, pts, .04 * min(scene.w, scene.h))
            setattr(scene, field, merged)
        active = bool(self.actions or scene.hands or scene.feet)
        if not defer:
            self.dispatch(scene)
        return active

    def dispatch(self, scene):
        for point in self.actions:
            if point is None:
                scene.mash()
            else:
                scene.poke(*point)
        self.actions.clear()


if __name__ == "__main__":
    # The relay: `floor_input.py --pipe | ssh <pond> 'cd /opt/koi-pond && python3 -m koipond.sensors'`
    import sys
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as relay:
        for line in sys.stdin.buffer:
            if len(line) <= 2048:
                relay.sendto(line, ("127.0.0.1", 8766))
