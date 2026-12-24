"""Things the camera keeps seeing in the same place that aren't visitors.

Looking down at the floor, the stock detector calls the bright projected picture a TV or a laptop
in nearly every frame, with one box round the whole picture. Every so often, for a frame or two,
it calls that same box a cat or a person instead - and those came and went as visitors: pictures
taken of nobody, the alignment check giving up, the glare shield blacking out the middle of the
picture. A bag left on the floor does the same on a smaller scale.

Fixtures learns those places: a box the camera has reported in the same spot for most of the last
half minute, and has mostly called something that isn't a visitor. A pet or toy box on top of one
(by overlap) is that fixture seen differently, unless it's much surer than the fixture's own label.

People are never left out this way. An adult close to a camera mounted on the projector fills
most of its view, much like the picture does, and the glare shield must still see them. And a box
that's mostly "person" never becomes a fixture, so someone standing still for a long time still
counts in every way.
"""
from __future__ import annotations

import math

TAU = 20.0        # s: how quickly presence and scores follow what the camera sees
SETTLE = 15.0     # s: a new fixture counts only after this long
MATCH = 0.6       # overlap (IoU) for "the same box"
MARGIN = 0.25     # a visitor box this much surer than the fixture's own label still counts
MIN_SCORE = 0.15  # weaker boxes are ignored altogether (clutter)
MOST = 24


def shared(a, b):
    """Area two (cx, cy, w, h) boxes have in common."""
    w = min(a[0] + a[2] / 2, b[0] + b[2] / 2) - max(a[0] - a[2] / 2, b[0] - b[2] / 2)
    h = min(a[1] + a[3] / 2, b[1] + b[3] / 2) - max(a[1] - a[3] / 2, b[1] - b[3] / 2)
    return w * h if w > 0 and h > 0 else 0.0


def iou(a, b):
    """Overlap of two (cx, cy, w, h) boxes: shared area / combined area."""
    s = shared(a, b)
    whole = a[2] * a[3] + b[2] * b[3] - s
    return s / whole if s and whole > 0 else 0.0


def same_thing(a, f):
    """Is box a fixture f's box seen differently? The same box, or most of it inside f and at least
    half its size (the detector's box round the picture changes with what's shown)."""
    if iou(a, f) >= MATCH:
        return True
    area = a[2] * a[3]
    return area >= 0.5 * f[2] * f[3] and shared(a, f) >= 0.85 * area


class Fixture:
    __slots__ = ("box", "born", "seen", "vis", "non", "cls", "told", "ready", "hits")

    def __init__(self, box, now, cls):
        self.box = list(box)
        self.born = now
        self.seen = 0.0    # how much of the time it's there (0..1, smoothed)
        self.vis = 0.0     # its best visitor-class score (smoothed; 0 when there's none)
        self.non = 0.0     # its best other-class score
        self.cls = cls     # what it was first called (for the log)
        self.told = False
        self.ready = False  # learned (see Fixtures.settled)
        self.hits = 0       # frames it's been seen in

    def summary(self):
        return {"box": [round(v) for v in self.box], "cls": self.cls, "seen": round(self.seen, 2),
                "non": round(self.non, 2), "vis": round(self.vis, 2)}


class Fixtures:
    def __init__(self, wanted, keep=(0,), tau=None, settle=None):
        """wanted: the visitor classes (None or empty: every class is a visitor - nothing learned).
        keep: visitor classes never left out (people)."""
        self.wanted = set(wanted) if wanted else set()
        self.keep = set(keep)
        self.tau = float(TAU if tau is None else tau)
        self.settle = float(SETTLE if settle is None else settle)
        self.items: list[Fixture] = []
        self.last = None
        self.new: list[Fixture] = []   # settled since the last take_new()

    def settled(self, f, now):
        return f.ready

    def _learn(self, f, now):
        """Learned once it's been there half the time for SETTLE seconds; forgotten only once it's
        there less than 30% (about 25 s away: the alignment check's black screen is shorter)."""
        if f.non <= f.vis:
            f.ready = False
        elif f.ready:
            f.ready = f.seen >= 0.3
        else:
            f.ready = now - f.born >= self.settle and f.seen >= 0.5

    def update(self, dets, now):
        """dets: [(cx, cy, w, h, cls, score)] from one inference, in camera pixels. Returns the
        indices of the visitor-class boxes that are a fixture seen differently."""
        if not self.wanted:
            return set()
        dt = 0.0 if self.last is None else min(5.0, max(0.0, now - self.last))
        self.last = now
        a = 1.0 - math.exp(-dt / self.tau)
        match = {}
        for i, (cx, cy, w, h, cls, s) in enumerate(dets):
            if not (s >= MIN_SCORE and w > 0 and h > 0 and math.isfinite(cx + cy + w + h)):
                continue
            box = (cx, cy, w, h)
            j, top = None, MATCH
            for k, f in enumerate(self.items):
                v = iou(box, f.box)
                if v >= top:
                    j, top = k, v
            if j is None and cls not in self.wanted:
                self.items.append(Fixture(box, now, cls))
                j = len(self.items) - 1
            if j is not None:
                match[i] = j
        # (decided on what was known before this frame)
        hide = set()
        ready = [f for f in self.items if self.settled(f, now)]
        for i, (cx, cy, w, h, cls, s) in enumerate(dets):
            if cls in self.wanted and cls not in self.keep and w > 0 and h > 0 and any(
                    s < f.non + MARGIN and same_thing((cx, cy, w, h), f.box) for f in ready):
                hide.add(i)
        hits = {}
        for i, j in match.items():
            hits.setdefault(j, []).append(dets[i])
        for k, f in enumerate(self.items):
            got = hits.get(k, ())
            vis = max((d[5] for d in got if d[4] in self.wanted), default=0.0)
            others = [d for d in got if d[4] not in self.wanted]
            non = max((d[5] for d in others), default=0.0)
            f.seen += a * ((1.0 if got else 0.0) - f.seen)
            if got:     # (what it's called while it's there: a dark spell mustn't wear that down)
                f.hits += 1
                w = max(a, 1.0 / f.hits)    # (a plain average at first: from 0, it'd take a minute)
                f.vis += w * (vis - f.vis)
                f.non += w * (non - f.non)
            if others:
                top = max(others, key=lambda d: d[5])
                for n in range(4):
                    f.box[n] += a * (top[n] - f.box[n])
            self._learn(f, now)
            if not f.told and self.settled(f, now):
                f.told = True
                self.new.append(f)
        self.items = [f for f in self.items if f.seen >= 0.05 or now - f.born < self.tau]
        if len(self.items) > MOST:
            # (by how much of its life each has been there: ranked by `seen` alone, a new one -
            # the picture after a scene change - would lose to every old bit of clutter each frame,
            # and never be learned)
            def share(f):
                return f.seen / max(a, 1.0 - math.exp(-(now - f.born) / self.tau), 1e-9)
            self.items.sort(key=lambda f: -share(f))
            del self.items[MOST:]
        return hide

    def covers(self, box, now):
        """Is a (cx, cy, w, h) box on something learned to stay put?"""
        return any(self.settled(f, now) and same_thing(box, f.box) for f in self.items)

    def take_new(self):
        out, self.new = self.new, []
        return out
