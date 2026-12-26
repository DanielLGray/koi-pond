"""The NoIR's own map of the floor, learned by the pond: no corners to tap, and learned again when
the NoIR is knocked.

The floor helper always sends where it sees each leg in its own picture: the leg's column, and
the row where its foot meets the floor. Paired with where the AI Camera puts that person (one
child on their own, one pair of legs), or with where a grown-up stands during `koi-pond walk`
(a target on the floor: exact), those make the mapping from the NoIR's picture to the floor - the
way the floor lidar learns (lidar.FloorFit, which this reuses).

The helper's own map (from --setup, the floor test's corners) is used while it's trusted. The
pond's is used instead when the helper has none, when it came from a walk (a newer exact one), or
once the two cameras disagreed and the AI Camera checked out fine (fusion.Drift: the NoIR moved).
"""
from collections import deque
import logging
import math
import re

from .geometry import apply
from .lidar import FloorFit

log = logging.getLogger("koipond")


class NoirFit(FloorFit):
    """A low camera's picture (its pixels, as fractions x 1000) -> the floor (pond pixels)."""
    NEED_CELLS = 6          # (it sees a band of the floor, not all of it)
    MAX_PAIRS = 300
    TOL = 0.08              # (the AI Camera's people are a little off: the walk's targets aren't)
    RMS = 0.07
    NAME = "NoIR"

    def __init__(self, size, path=None):
        self.how = None         # "walk" (exact targets) or "people" (the AI Camera's)
        self.instead = False    # used instead of the helper's own map (that one stopped lining up)
        super().__init__(size, path)

    def _loaded(self, data):
        self.how = data.get("how") if data.get("how") in ("walk", "people") else "people"
        self.instead = data.get("instead") is True

    def extra(self):
        return {"how": self.how, "instead": self.instead}


def _safe(src):
    return re.sub(r"[^A-Za-z0-9_-]", "_", src)[:24] or "camera"


class NoirMaps:
    LONE = 0.08             # a pair of legs spans at most this much of the picture's width
    EVERY = 0.5             # s between pairs from the same camera (the next would be much the same)
    FRESH = 0.12            # s: the NoIR frame used for a pair is this near the AI Camera's picture

    def __init__(self, size, state=None):
        self.size = tuple(size)
        self.state = state
        self.fits = {}
        self.frames = {}        # source -> deque of (stamp, cam dict)
        self.last_offer = {}
        self.keystone = None
        self.walk_pairs = {}    # source -> pairs from the walk, kept for its end

    # -- the maps ----------------------------------------------------------------------------
    def fit(self, src):
        f = self.fits.get(src)
        if f is None:
            path = self.state / f"noir-{_safe(src)}.json" if self.state is not None else None
            f = self.fits[src] = NoirFit(self.size, path)
            if self.keystone is not None:
                f.use_keystone(self.keystone)
        return f

    def map_for(self, src, helper_mapped):
        """The pond's mapping for this camera when it should be used, else None (the helper's)."""
        f = self.fit(src)
        if f.H is None:
            return None
        if not helper_mapped or f.instead or f.how == "walk":
            return f.H
        return None

    def use_keystone(self, ks):
        self.keystone = ks
        for f in self.fits.values():
            f.use_keystone(ks)

    def reshape(self, M):
        """The picture moved on the projector (keystone): pond = M @ old pond."""
        for f in self.fits.values():
            f.reshape(M)

    def relearn(self):
        """The NoIR moved (fusion.Drift): forget the pond's maps and learn again, used in place of
        the helper's own from then on. Returns the cameras it affects."""
        sources = sorted(set(self.fits) | set(self.frames))
        for src in sources:
            f = self.fit(src)
            f.H, f.source, f.pairs, f.checks = None, None, [], []
            f.how, f.instead = None, True
            if f.path is not None:
                try:
                    f.path.unlink()
                except OSError:
                    pass
        return sources

    # -- the raw picture positions -----------------------------------------------------------
    def raw(self, src, stamp, cam):
        """A touch message's raw positions: {"row", "to", "legs": [[col, contact row or -1]],
        "touch": [col]}, as fractions of its picture. Raises ValueError if they don't make sense."""
        row, to = float(cam["row"]), int(cam["to"])
        if not 0.0 <= row <= 1.0 or to not in (-1, 1):
            raise ValueError("cam")
        legs = []
        for leg in cam.get("legs", [])[:6]:
            c, r = float(leg[0]), float(leg[1])
            if not (0.0 <= c <= 1.0 and (r == -1 or 0.0 <= r <= 1.0)):
                raise ValueError("cam leg")
            legs.append((c, r))
        touch = [float(c) for c in cam.get("touch", [])[:6]]
        if not all(0.0 <= c <= 1.0 for c in touch):
            raise ValueError("cam touch")
        clean = {"row": row, "to": to, "legs": legs, "touch": touch}
        self.frames.setdefault(src, deque(maxlen=64)).append((stamp, clean))
        return clean

    @staticmethod
    def sight(H, col, row, to):
        """A column's line of sight on the floor through the mapping: (P on the touch line, Q
        nearer the camera) - the same as the helper's own (tools/floor_input.py sights)."""
        step = 12 / 480 * to
        near = row + step if 0.0 <= row + step <= 1.0 else row - step
        p = apply(H, col * 1000, row * 1000)
        q = apply(H, col * 1000, near * 1000)
        if near != row + step:
            q = (2 * p[0] - q[0], 2 * p[1] - q[1])
        return p, q

    def rays(self, H, cam):
        """(touch points, each touch's line of sight, the legs' lines of sight) through H."""
        legs = [self.sight(H, c, cam["row"], cam["to"]) for c, _ in cam["legs"]]
        sights = [self.sight(H, c, cam["row"], cam["to"]) for c in cam["touch"]]
        return [s[0] for s in sights], sights, legs

    def view(self, H, cam):
        """The edges of what the camera sees, as lines of sight (left, right)."""
        return [self.sight(H, c, cam["row"], cam["to"]) for c in (0.0, 1.0)]

    # -- learning ----------------------------------------------------------------------------
    def _lone_legs(self, src, at):
        """One pair of legs (or one leg) in the camera's frame nearest `at`, with where its feet
        meet the floor: (col, row) as fractions x 1000, or None."""
        frames = self.frames.get(src)
        if not frames:
            return None
        stamp, cam = min(frames, key=lambda f: abs(f[0] - at))
        if abs(stamp - at) > self.FRESH or not cam["legs"]:
            return None
        cols = [c for c, _ in cam["legs"]]
        if max(cols) - min(cols) > self.LONE or any(r < 0 for _, r in cam["legs"]):
            return None
        rows = [r for _, r in cam["legs"]]
        return 1000 * sum(cols) / len(cols), 1000 * sum(rows) / len(rows)     # (between their feet)

    def learn(self, people, at, body):
        """After the AI Camera's picture taken at `at` (on the NoIR's clock): one child alone on the
        floor and one pair of legs in a NoIR's picture - a pair for its map. Returns the cameras
        whose map this just made."""
        alone = [p for p in people if p.cls in body]
        if len(alone) != 1 or len(people) != 1:
            return []
        made = []
        for src in list(self.frames):
            if at - self.last_offer.get(src, -math.inf) < self.EVERY:
                continue
            legs = self._lone_legs(src, at)
            if legs is None:
                continue
            self.last_offer[src] = at
            f = self.fit(src)
            if f.how is None:
                f.how = "people"
            if f.offer(legs, (alone[0].fx, alone[0].fy)):
                made.append(src)
        return made

    def walk_pair(self, src, at, target):
        """During the walk: a grown-up standing on a target (pond pixels), exact. Kept for the
        walk's end, when the map is made from them (with any it already had)."""
        legs = self._lone_legs(src, at)
        if legs is None:
            return False
        self.walk_pairs.setdefault(src, []).append((legs, tuple(target)))
        return True

    def finish_walk(self):
        """After the walk: a map from its pairs for each camera that saw enough of them.
        Returns {source: "mapped" | "too few"}."""
        out = {}
        for src, pairs in self.walk_pairs.items():
            f = self.fit(src)
            if len({t for _, t in pairs}) < 4 or len(pairs) < 8:
                out[src] = "too few"
                continue
            keep = f.pairs if f.how == "walk" else []
            f.pairs = keep + pairs
            f.how = "walk"
            out[src] = "mapped" if f.fit() else "too few"
        self.walk_pairs = {}
        return out

    def health(self):
        """{source: what its map is}: no positions."""
        out = {}
        for src, f in self.fits.items():
            out[src] = {"map": "pond" if f.H is not None else "learning",
                        "how": f.how, "pairs": len(f.pairs), "instead": f.instead}
            if f.H is not None and getattr(f, "rms", None) is not None:
                out[src]["rms_px"] = round(f.rms, 1)
        return out


def zone(view, x, y, past):
    """Is (x, y) inside what a low camera sees: the triangle between where it stands (its two edge
    lines of sight meet there) and the two ends of its touch line, `past` pixels beyond that line.
    view: [(P, Q) left edge, (P, Q) right edge]."""
    (pl, ql), (pr, qr) = view
    d1 = (ql[0] - pl[0], ql[1] - pl[1])
    d2 = (qr[0] - pr[0], qr[1] - pr[1])
    det = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(det) < 1e-9:
        return False
    t = ((pr[0] - pl[0]) * d2[1] - (pr[1] - pl[1]) * d2[0]) / det
    apex = (pl[0] + t * d1[0], pl[1] + t * d1[1])

    def out(p):                 # (the line's end, pushed `past` further from the camera)
        n = math.hypot(p[0] - apex[0], p[1] - apex[1]) or 1.0
        return p[0] + (p[0] - apex[0]) / n * past, p[1] + (p[1] - apex[1]) / n * past

    tri = (apex, out(pl), out(pr))

    def cross(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    signs = [cross(tri[i], tri[(i + 1) % 3], (x, y)) for i in range(3)]
    return all(s >= 0 for s in signs) or all(s <= 0 for s in signs)
