"""The AI Camera and a low floor camera (the NoIR, or a low Brio) working together.

The AI Camera, up by the projector, sees everyone on the floor, but works out where their feet
are from a box drawn around them: often a hand's width out sideways, more for someone half out
of its picture or bending over. It can't see a foot come down, and in a dark room it can lose a
small child altogether.

The low camera, at the side of the floor 10-20 cm up, sees legs against the far side. It can't
tell how far away a leg is - only the direction it's in, which it gets almost exactly - and it
sees the moment a foot lands on its touch line.

Together: the AI Camera says who and how far away, the low camera which way and when.

* correct(): the AI Camera's people near a leg's line of sight are moved sideways onto it (their
  distance stays the AI Camera's).
* support(): someone the AI Camera loses (the dark, a toddler crawling) stays on the floor while
  the low camera still sees their legs where they were - for a few seconds since the AI Camera
  last saw them, so a chair leg can't keep a ghost.
* place(): a touch lands under the person whose legs made it, not on the touch line.
* health(): how far apart the two cameras put the same people. Far apart for long means one of
  them needs calibrating again (koi-pond calibrate, or the helper's --setup).

A line of sight ("ray") is two floor points in pond pixels: P on the low camera's touch line,
and Q nearer the low camera on the same line. Whatever hides P from the low camera stands
somewhere between the camera and P, on the line through Q and P.
"""
import math
import statistics

from .camera import BODY
from .people import POINTER


def offset(x, y, ray):
    """(side, along) of the point (x, y) against a line of sight: how far out to the side of it
    (signed), and how far back from the touch line towards the camera (negative: past the
    line, where the low camera can't see legs). None for a broken ray."""
    (px, py), (qx, qy) = ray
    dx, dy = qx - px, qy - py
    n = math.hypot(dx, dy)
    if not n > 1e-6:
        return None
    ux, uy = dx / n, dy / n
    rx, ry = x - px, y - py
    return rx * uy - ry * ux, rx * ux + ry * uy


def along_ray(ray, along):
    """The point `along` pixels back from the touch line towards the camera."""
    (px, py), (qx, qy) = ray
    n = math.hypot(qx - px, qy - py)
    return px + (qx - px) / n * along, py + (qy - py) / n * along


class Fusion:
    HOLD = 6.0          # s since the AI Camera last saw someone that the low camera alone keeps them
    SIDE = 0.10         # how far to the side of a line of sight (share of the floor's short side) it's theirs
    PAIR = 0.07         # a second ray this close to the first: their other leg
    PAST = 0.04         # how far past the touch line a leg can still hide it (a toe, a heel)

    def __init__(self, size):
        unit = min(size)
        self.side = self.SIDE * unit
        self.pair = self.PAIR * unit
        self.past = self.PAST * unit
        self.unit = unit
        self.ai_seen = {}           # person -> when the AI Camera last had them (the scene's clock)
        self._reset()

    def _reset(self):
        self.sides = []             # sideways gaps between the two cameras, for health()
        self.corrected = self.held = self.touches = self.placed = 0

    # -- matching ----------------------------------------------------------------------------
    def _legs(self, x, y, rays):
        """The rays of the legs at (x, y), nearest first: [(side, along, ray)], or []."""
        found = []
        for ray in rays:
            o = offset(x, y, ray)
            if o and abs(o[0]) <= self.side and o[1] >= -self.past:
                found.append((o[0], o[1], ray))
        if not found:
            return []
        found.sort(key=lambda f: abs(f[0]))
        first = found[0][0]
        return [f for f in found if abs(f[0] - first) <= self.pair]

    def _onto(self, x, y, legs):
        """(x, y) moved sideways onto the middle of their legs' lines of sight."""
        spots = [along_ray(ray, along) for _, along, ray in legs]
        return (sum(p[0] for p in spots) / len(spots), sum(p[1] for p in spots) / len(spots))

    # -- the three uses ----------------------------------------------------------------------
    def correct(self, points, rays):
        """The AI Camera's detections (x, y, r, cls, ...) moved sideways onto the low camera's
        lines of sight through them. Pets and toys stay put: the rays are for legs."""
        if not rays:
            return points
        out = []
        for p in points:
            if len(p) > 3 and p[3] in BODY:
                legs = self._legs(p[0], p[1], rays)
                if legs:
                    x, y = self._onto(p[0], p[1], legs)
                    self.sides.append(math.hypot(x - p[0], y - p[1]))     # (to the middle of their legs)
                    self.corrected += 1
                    p = (x, y, *p[2:])
            out.append(p)
        return out

    def support(self, people, points, rays, now, near):
        """Points for people the AI Camera missed this time whose legs the low camera still sees
        where they were. near: how close a detection has to be to be theirs (the tracker's)."""
        live = set()
        extra = []
        for p in people:
            if p.cls not in BODY:
                continue
            live.add(p.pid)
            self.ai_seen.setdefault(p.pid, p.seen)     # (new to us: the tracker made them from the AI Camera)
            if any(len(q) > 3 and q[3] in BODY and math.hypot(q[0] - p.fx, q[1] - p.fy) < near + p.r
                   for q in points):
                self.ai_seen[p.pid] = now
                continue
            if not rays or now - self.ai_seen[p.pid] > self.HOLD:
                continue
            legs = self._legs(p.fx, p.fy, rays)
            if legs:
                x, y = self._onto(p.fx, p.fy, legs)
                extra.append((x, y, p.r, p.cls, 0.0, 0.0))     # (no size: it mustn't teach kid or adult)
                self.held += 1
        for pid in list(self.ai_seen):
            if pid not in live:
                del self.ai_seen[pid]
        return extra

    def place(self, point, ray, people):
        """Where a touch really was: on its line of sight, as far along as the person (or pet)
        on it. The touch line itself when nobody the AI Camera sees is on it."""
        self.touches += 1
        best = None
        for p in people:
            if p.cls == POINTER:
                continue
            o = offset(p.x, p.y, ray)
            if o and abs(o[0]) <= self.side and o[1] >= -self.past:
                key = (abs(o[0]), max(0.0, o[1]))
                if best is None or key < best[0]:
                    best = (key, o[1])
        if best is None:
            return point
        self.placed += 1
        return along_ray(ray, max(0.0, best[1]))

    def health(self):
        """Since the last call: how often the two cameras met, and how far apart they put people
        (share of the floor's short side)."""
        h = {"pairs": len(self.sides), "corrected": self.corrected, "held": self.held,
             "touches": self.touches, "placed": self.placed}
        if self.sides:
            ordered = sorted(self.sides)
            h["side_med"] = round(statistics.median(ordered) / self.unit, 3)
            h["side_p90"] = round(ordered[math.ceil(0.9 * len(ordered)) - 1] / self.unit, 3)
        self._reset()
        return h
