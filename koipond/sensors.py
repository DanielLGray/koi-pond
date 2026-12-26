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

KINDS = ("hand", "foot", "touch", "shake", "noir", "care")
FLOOR = ("touch", "noir", "care")    # kinds only a floor camera sends: it's expected from then on (care.py)
FRESH = 0.25      # hands and feet older than this are gone
SIGHT_HISTORY = 1.0   # s of a low camera's legs kept, to pair them with the AI Camera's older picture


def _num(v, lo, hi):
    return type(v) in (int, float) and math.isfinite(v) and lo <= v <= hi


def _care(data):
    """A floor camera's own health ("care" messages, every few seconds): its Pi's temperature, power
    and heat flags, whether its clock is synced, its frame rate, its picture's light, and now and
    then a lens sample [detail, contrast] (care.lens_measure)."""
    c = data.get("care")
    if not isinstance(c, dict):
        raise ValueError("care")
    out = {}
    if _num(c.get("temp"), 0, 150):
        out["temp"] = round(float(c["temp"]), 1)
    for k in ("volt", "hot", "synced"):
        if isinstance(c.get(k), bool):
            out[k] = c[k]
    if _num(c.get("fps"), 0, 240):
        out["fps"] = round(float(c["fps"]), 1)
    lens = c.get("lens")
    if isinstance(lens, list) and len(lens) == 2 and _num(lens[0], 0, 100) and _num(lens[1], 0, 255):
        out["lens"] = [float(lens[0]), float(lens[1])]
    if _num(data.get("light"), 0, 255):
        out["light"] = float(data["light"])
    return out


class ClockFix:
    """The SSH relay's correction for a floor camera's Pi whose clock is off. A Pi without a clock
    battery starts from the time it last saved until it reaches the internet, perhaps hours out;
    the pond drops everything more than 0.4 s old, so its touches would all go missing.

    Each line's age on arrival is the delay plus how far its clock is out. The smallest in the
    last 10 s is the clock (plus the smallest delay); over 0.15 s out, every line's time is moved
    by it (and says so: "clock_fix"), until it's back under 0.08 s. Smaller differences are left
    alone: fusion.Tuner learns those."""
    WINDOW = 10.0
    ON, OFF = 0.15, 0.08

    def __init__(self):
        self.samples = deque()
        self.fixing = False

    def __call__(self, line, now):
        try:
            data = json.loads(line)
            t = float(data["time"])
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return line
        if not math.isfinite(t):
            return line
        self.samples.append((now, now - t))
        while self.samples and now - self.samples[0][0] > self.WINDOW:
            self.samples.popleft()
        est = min(v for _, v in self.samples)
        if abs(est) > self.ON:
            self.fixing = True
        elif abs(est) < self.OFF:
            self.fixing = False
        if not self.fixing:
            return line
        data["time"] = t + est
        data["clock_fix"] = round(est, 3)
        out = json.dumps(data).encode()
        if len(out) > 2048:
            del data["clock_fix"]
            out = json.dumps(data).encode()
        return out


class Touch(tuple):
    """A touch's (x, y) on the floor, with the low camera's line of sight through it when it sent
    one (koipond/fusion.py places the touch along it)."""
    ray = None


def _pair(value, scene):
    """[[x, y], [x, y]] (fractions of the floor) in pond pixels. Rays reach off the floor (the
    low camera sits beyond its edge), but not absurdly far."""
    (a, b), (c, d) = value
    v = [float(a), float(b), float(c), float(d)]
    if not all(math.isfinite(x) and -4.0 <= x <= 5.0 for x in v):
        raise ValueError("ray")
    return (v[0] * scene.w, v[1] * scene.h), (v[2] * scene.w, v[3] * scene.h)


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
        self.legs = defaultdict(lambda: deque(maxlen=64))   # source -> (stamp, [ray, ...]) lately
        self.views = {}         # source -> the edges of what a low camera sees [(P, Q), (P, Q)]
        self.noir_maps = None   # noirmap.NoirMaps: the pond's own maps for low cameras
        self.heard = {}         # floor camera -> when it was last heard from (wall clock)
        self.care = {}          # floor camera -> its own health, latest (care.FloorCare reads it)
        self.lens = deque(maxlen=32)   # (floor camera, detail, contrast, light): lens samples to judge
        self.clock = {}         # source -> (when, seconds): the relay fixing its clock, or how far out
                                # the times of the messages it had to drop were

    def set_keystone(self, keystone):
        self.keystone = keystone
        self.maps.clear()
        self.hands.clear()
        self.feet.clear()
        self.recent.clear()
        self.actions.clear()
        self.pending.clear()
        self.legs.clear()
        self.views.clear()
        if self.noir_maps is not None:
            self.noir_maps.keystone = keystone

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

    def _sights(self, data, raw, points, scene):
        """(each touch's line of sight or None, the strip's legs or None) from a touch message.
        A helper from before lines of sight, or a broken one, still gives its touches."""
        sights, legs = [None] * len(points), None
        try:
            near = data.get("near")
            if isinstance(near, list) and len(near) == len(raw) == len(points):
                sights = [_pair(((x / scene.w, y / scene.h), q), scene) for (x, y), q in zip(points, near)]
            if "legs" in data:
                legs = [_pair(r, scene) for r in data["legs"][:6]]
        except (ValueError, TypeError, KeyError, OverflowError, AttributeError, RecursionError):
            return [None] * len(points), None
        return sights, legs

    def _raw(self, src, stamp, data, scene, points, sights, legs):
        """A touch message's raw picture positions (noirmap.py): kept for learning the pond's own
        map, and used through it instead of the helper's map when that's the one to use. Also the
        edges of what the camera sees."""
        maps = self.noir_maps
        cam = None
        if maps is not None and isinstance(data.get("cam"), dict):
            try:
                cam = maps.raw(src, stamp, data["cam"])
            except (ValueError, TypeError, KeyError, IndexError, OverflowError):
                cam = None
        auto = data.get("map_id") == "auto"
        H = maps.map_for(src, not auto) if cam is not None else None
        if H is not None:
            points, sights, legs = maps.rays(H, cam)
            self.views[src] = maps.view(H, cam)
        elif auto:
            points, sights, legs = [], [], None          # (nothing to place them by yet: learning)
        elif "view" in data:
            try:
                view = [_pair(r, scene) for r in data["view"][:2]]
                if len(view) == 2:
                    if self.keystone:
                        view = [self._project_ray(src, r) for r in view]
                    self.views[src] = view
            except (ValueError, TypeError, KeyError, OverflowError, AttributeError, RecursionError):
                pass
        return points, sights, legs

    def _project_ray(self, src, ray):
        p, q = self._project_points(src, list(ray))
        return p, q

    def _project_points(self, src, points):
        transform = self.maps.get(src, (None, None))[1]
        if transform is None:
            return points
        from .geometry import apply
        return [apply(transform, x, y) for x, y in points]

    def rays(self, at=None):
        """The legs the low cameras see, as lines of sight (pond pixels): from each camera, its
        frame nearest `at` (the wall clock's time of the AI Camera's picture), or its latest."""
        now = time.time()
        out = []
        for frames in self.legs.values():
            fresh = [f for f in frames if now - f[0] <= SIGHT_HISTORY]
            if not fresh:
                continue
            if at is None:
                stamp, legs = fresh[-1]
                if now - stamp > FRESH:
                    continue
            else:
                stamp, legs = min(fresh, key=lambda f: abs(f[0] - at))
                if abs(stamp - at) > .1:
                    continue
            out += legs
        return out

    def history(self):
        """Each low camera's frames of the last second: {source: [(stamp, [ray, ...]), ...]}
        (for koipond/fusion.py's Tuner, which tries other timings)."""
        now = time.time()
        return {src: [f for f in frames if now - f[0] <= SIGHT_HISTORY]
                for src, frames in self.legs.items() if frames and now - frames[-1][0] <= SIGHT_HISTORY}

    def place(self, people, fusion):
        """Touches moved from the touch line to where the person who made them stands."""
        for i, a in enumerate(self.actions):
            if isinstance(a, Touch) and a.ray is not None:
                self.actions[i] = Touch(fusion.place(a, a.ray, people))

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

    def care_report(self):
        """{floor camera: its health}, with its light from its touch messages if it sends no care
        messages (an older helper), and how far out its clock is when that's known lately."""
        now = time.time()
        out = {}
        for src in set(self.heard) | set(self.clock):
            h = dict(self.care.get(src, {}))
            if "light" not in h:
                light = self.metrics.get(f"touch@{src}", {}).get("light")
                if _num(light, 0, 255):
                    h["light"] = light
            fix = self.clock.get(src)
            if fix and now - fix[0] < 30:
                h["clock_fix"] = fix[1]
            out[src] = h
        return out

    def take_lens(self):
        out = list(self.lens)
        self.lens.clear()
        return out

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
                    if src and math.isfinite(age) and abs(age) >= 1.0:
                        self.clock[src] = (now, round(age, 1))     # (its clock is out: care.py says)
                    continue
                if stamp <= self.latest_stamp.get(key, -math.inf) <= now + .1:
                    continue  # duplicate or older frame from this camera
                if src and _num(data.get("clock_fix"), -1e7, 1e7):
                    self.clock[src] = (now, float(data["clock_fix"]))
                if kind in FLOOR and src:
                    self.heard[src] = now
                if kind == "care":
                    h = _care(data)
                    self.latest_stamp[key] = stamp
                    if "lens" in h:
                        self.lens.append((src, h["lens"][0], h["lens"][1], h.get("light")))
                    self.care[src] = h
                    continue
                # The helper tracks three poses with two hands and two feet each.
                raw = data.get("points", [])[:6]
                points = [(float(x)*scene.w, float(y)*scene.h) for x, y in raw
                          if math.isfinite(float(x)) and math.isfinite(float(y))]
                light = float(data.get("light", 0))
                if not math.isfinite(light):
                    continue
                # A low camera's lines of sight: each touch's own, and every leg on its strip
                sights, legs = [None] * len(points), None
                if kind == "touch":
                    sights, legs = self._sights(data, raw, points, scene)
                if self.keystone and kind != "shake":
                    map_id = data.get("map_id", "")
                    if not isinstance(map_id, str) or len(map_id) > 32:
                        continue
                    points = self._project(src, map_id, points)
                    sights = [r and self._project_ray(src, r) for r in sights]
                    if legs:
                        legs = [self._project_ray(src, r) for r in legs]
                if kind == "touch":
                    points, sights, legs = self._raw(src, stamp, data, scene, points, sights, legs)
                # A wider picture can bring points outside the old canvas back into view.
                kept = [i for i, (x, y) in enumerate(points) if 0 <= x <= scene.w and 0 <= y <= scene.h]
                points, sights = [points[i] for i in kept], [sights[i] for i in kept]
                if legs is not None:
                    self.legs[src].append((stamp, legs))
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
                    for point, sight in zip(points, sights):
                        if any(other != src and abs(stamp-t) < .13 and math.dist(point, q) < .06*min(scene.w, scene.h)
                               for other, t, q in self.recent):
                            continue
                        self.recent.append((src, stamp, point))
                        touch = Touch(point)
                        touch.ray = sight
                        self.actions.append(touch)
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
    fix = ClockFix()      # (a floor camera's Pi whose clock is out: put right here)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as relay:
        for line in sys.stdin.buffer:
            if len(line) <= 2048:
                relay.sendto(fix(line, time.time()), ("127.0.0.1", 8766))
