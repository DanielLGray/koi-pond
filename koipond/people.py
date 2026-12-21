"""Kids and grown-ups.

The camera looks straight down from the ceiling, so a grown-up's head and shoulders are much
nearer to it than a child's: under a 2.5 m ceiling an adult's head is ~0.8 m from the lens and
a 5-year-old's ~1.4 m. Add the wider shoulders and an adult looks roughly 2-3 times as big.
That's what we go on: the size of each person's box, as a fraction of the picture's height,
averaged over a couple of seconds (so bending down or waving an arm doesn't flip it).

The split point depends on the ceiling, the lens and the detector, so it can be taught:
`koi-pond teach adult` (a grown-up walks around for 20 s), then `koi-pond teach kid`.
`koi-pond mode kid|adult|auto` overrides it all.
"""
from __future__ import annotations

import json
import logging
import math
import time

log = logging.getLogger("koipond.people")

MODES = ("auto", "kid", "adult")
MODE_FILE = "mode"            # in the state folder; written by `koi-pond mode <m>`
TEACH_FILE = "teach"          # written by `koi-pond teach adult|kid`, removed once read
LEARNED_FILE = "people.json"  # what teaching learned, per detector
POINTER = -2                  # the "class" of the mouse when it takes part as a visitor
TITLES = {"auto": "Auto: the camera tells kids from grown-ups", "kid": "Kid mode", "adult": "Grown-up mode"}


def read_mode(state):
    try:
        m = (state / MODE_FILE).read_text().strip()
    except OSError:
        return None
    return m if m in MODES else None


def write_mode(state, mode):
    try:
        (state / MODE_FILE).write_text(mode + "\n")
    except OSError as e:
        log.warning("Couldn't save the mode: %s", e)


def take_teach_request(state):
    """'adult' / 'kid' if `koi-pond teach` asked for a lesson (and clears the request)."""
    p = state / TEACH_FILE
    try:
        what = p.read_text().strip()
        p.unlink()
    except OSError:
        return None
    return what if what in ("adult", "kid") else None


def load_learned(state):
    try:
        with open(state / LEARNED_FILE) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def threshold_for(learned, detector, default):
    """The size that splits kids from adults: between the two taught sizes if we have both."""
    d = learned.get(detector) or {}
    a, k = d.get("adult"), d.get("kid")
    if a and k and a > k * 1.15:
        return math.sqrt(a * k)
    if a:
        return a * 0.7
    if k:
        return k * 1.45
    return float(default)


def median(xs):
    s = sorted(xs)
    n = len(s)
    if not n:
        return 0.0
    return s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2])


class Kinds:
    """Labels each tracked person 'adult' or 'kid' (None until we've seen enough of them)."""

    MIN_SAMPLES = 6
    HYSTERESIS = 0.15

    def __init__(self, pc, state, detector):
        self.state = state
        self.detector = detector
        self.default = float(pc["adult_size"])
        self.mode = read_mode(state) or pc["mode"]
        self.learned = load_learned(state)
        self.threshold = threshold_for(self.learned, detector, self.default)

    def set_detector(self, detector):
        """The camera can fall back from AI to motion detection; sizes differ, so do thresholds."""
        if detector != self.detector:
            self.detector = detector
            self.threshold = threshold_for(self.learned, detector, self.default)

    def reload(self):
        self.learned = load_learned(self.state)
        self.threshold = threshold_for(self.learned, self.detector, self.default)

    def set_mode(self, mode):
        if mode in MODES and mode != self.mode:
            self.mode = mode
            return True
        return False

    def classify(self, people):
        thr = self.threshold
        for p in people:
            if p.cls in (101, 102):
                p.kind = self.mode if self.mode != "auto" else ("kid" if p.cls == 101 else "adult")
            elif p.cls > 0:
                p.kind = None
            elif self.mode != "auto":
                p.kind = self.mode
            elif p.cls == POINTER:
                p.kind = None
            elif len(p.sizes) >= self.MIN_SAMPLES:
                m = median(p.sizes)
                if p.kind == "adult":
                    if m < thr * (1 - self.HYSTERESIS):
                        p.kind = "kid"
                elif p.kind == "kid":
                    if m > thr * (1 + self.HYSTERESIS):
                        p.kind = "adult"
                else:
                    p.kind = "adult" if m >= thr else "kid"
            if p.kind:
                p.kinds_seen.add(p.kind)

    def audience(self):
        """For the scenes: 'adult'/'kid' when the mode is forced, else None (decide per person)."""
        return None if self.mode == "auto" else self.mode


class Lesson:
    """`koi-pond teach adult`: collect the sizes the camera sees for a while, then save the median."""

    SECONDS = 20.0
    MIN_SAMPLES = 15

    def __init__(self, what, detector):
        self.what = what
        self.detector = detector
        self.left = self.SECONDS
        self.samples = []

    def feed(self, points):
        for pt in points:
            if len(pt) > 4 and pt[4] and pt[3] in (0, -1):
                self.samples.append(float(pt[4]))

    def tick(self, dt):
        """True once the lesson is over."""
        self.left -= dt
        return self.left <= 0

    def finish(self, state, detector=None):
        """Save what we learned. Returns a result dict for the log and the screen. detector: the
        one in use at the end (the camera may have fallen back from AI to motion meanwhile)."""
        if detector and detector != "none":
            self.detector = detector
        res = {"what": self.what, "detector": self.detector, "samples": len(self.samples)}
        if len(self.samples) < self.MIN_SAMPLES:
            res.update(ok=False, error="hardly saw anyone - stand under the camera and walk around")
            return res
        size = round(median(self.samples), 4)
        learned = load_learned(state)
        d = learned.setdefault(self.detector, {})
        d[self.what] = size
        d[self.what + "_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        d[self.what + "_samples"] = len(self.samples)
        thr = threshold_for(learned, self.detector, 0.3)
        d["threshold"] = round(thr, 4)
        try:
            tmp = state / (LEARNED_FILE + ".tmp")
            tmp.write_text(json.dumps(learned, indent=1))
            tmp.replace(state / LEARNED_FILE)
        except OSError as e:
            res.update(ok=False, error=str(e))
            return res
        res.update(ok=True, size=size, threshold=round(thr, 4),
                   both=bool(d.get("adult") and d.get("kid")))
        if d.get("adult") and d.get("kid") and d["adult"] <= d["kid"] * 1.15:
            res["warning"] = "grown-ups and kids looked about the same size - teach again, one at a time"
        return res
