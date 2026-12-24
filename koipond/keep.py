"""Someone the camera was sure of stays, at a lower score.

The stock detector is rarely sure of people seen from above. Someone sitting still at the edge of
the picture scored 0.2 to 0.38 for minutes, and crossed the 0.4 threshold every couple of minutes.
Each crossing made a new visitor for under a second: a study picture of "someone arriving", a
visit in the log, a fresh start for the koi. One person sitting still kept arriving.

So a detection needs `camera.threshold` to start someone, but then a weaker one (from
`camera.keep_threshold`) of the same kind, close to where they were in the last moment, keeps
them. It can't start anyone, so it adds no phantoms on an empty floor; it never keeps someone on
something that stays put (fixtures.py: a bag that reads as 0.3 of a person mustn't hold the
place of someone who has left); and after `LONGEST` seconds with nothing sure, they must be seen
clearly again.
"""
from __future__ import annotations

import math

GAP = 0.8         # s: kept only while seen this recently (the tracker lets people go after 0.8 s)
LONGEST = 300.0   # s: with nothing sure for this long, a weak detection no longer keeps anyone


class Spot:
    __slots__ = ("x", "y", "group", "seen", "sure")

    def __init__(self, x, y, group, now):
        self.x, self.y, self.group = x, y, group
        self.seen = self.sure = now


class Keep:
    def __init__(self, threshold, near, people=(0,), gap=None, longest=None):
        """threshold: the weaker score that keeps someone; near: how close to their last place
        (pond pixels); people: the classes that are all people (one kind, as in the tracker)."""
        self.threshold = float(threshold)
        self.near_px = float(near)
        self.people = set(people)
        self.gap = float(GAP if gap is None else gap)
        self.longest = float(LONGEST if longest is None else longest)
        self.spots: list[Spot] = []

    def group(self, cls):
        return 0 if cls in self.people else cls

    def _live(self, s, now):
        return now - s.seen <= self.gap

    def holds(self, x, y, cls, now):
        """Would a weak detection of `cls` at (x, y) keep someone who's there?"""
        g = self.group(cls)
        return any(s.group == g and self._live(s, now) and now - s.sure <= self.longest
                   and math.hypot(s.x - x, s.y - y) <= self.near_px for s in self.spots)

    def pick(self, candidates, taken, now):
        """Which weak detections keep someone: candidates [(index, x, y, cls, score)]; taken: the
        points already counting this frame [(x, y, cls)]. Each must be close to someone who was
        there a moment ago, and not close to anything already counting - the detector often puts
        two boxes round one person, and a weak second one must not become a second person."""
        out, taken = set(), list(taken)
        for i, x, y, cls, _s in sorted(candidates, key=lambda c: -c[4]):
            g = self.group(cls)
            if not (math.isfinite(x) and math.isfinite(y)) or not self.holds(x, y, cls, now):
                continue
            if any(self.group(c) == g and math.hypot(tx - x, ty - y) <= self.near_px for tx, ty, c in taken):
                continue
            out.add(i)
            taken.append((x, y, cls))
        return out

    def update(self, used, now):
        """used: this frame's detections that counted, as (x, y, cls, sure) - sure when they
        scored the full threshold. Only sure ones start a spot."""
        for x, y, cls, sure in used:
            if not (math.isfinite(x) and math.isfinite(y)):
                continue
            g = self.group(cls)
            best, dist = None, self.near_px
            for s in self.spots:
                d = math.hypot(s.x - x, s.y - y)
                if s.group == g and self._live(s, now) and d <= dist:
                    best, dist = s, d
            if best is None:
                if sure:
                    self.spots.append(Spot(x, y, g, now))
                continue
            best.x, best.y, best.seen = x, y, now
            if sure:
                best.sure = now
        self.spots = [s for s in self.spots if self._live(s, now)]
