"""The NoIR as a referee for the AI Camera: from what score a detection should count as a person,
for this room and this light.

Too high and a small child in a dim room keeps disappearing; too low and a coat on a chair, or the
projected picture, becomes a "person" the koi swim round. Where the low camera can see, it knows
when someone is really standing there - their legs:

* legs it sees: what the AI Camera scored the person on them (0 if it saw nobody) - a threshold
  above that score would have missed them;
* someone the AI Camera sees inside the NoIR's view, moving, with no legs where it puts them - or
  standing a while without the NoIR ever seeing their legs (a coat): a threshold at or below their
  score lets a phantom in.

Every minute, for bright and for dim light separately, the threshold that gets the most of both
right (F1) is compared with the one in use; when it's clearly better, the threshold moves one
step towards it, between 0.30 and 0.60. People only: pets and toys keep the config's threshold.
Kept in referee.json; `koi-pond fusion relearn` starts again.
"""
from collections import deque
import json
import logging
import math
import os
import time

from .fusion import offset

log = logging.getLogger("koipond")

PEOPLE = (0, 101, 102)
PETS = (16, 17)


def f1(legs, phantoms, t):
    """How well a threshold t does: found legs vs. phantoms let in (1 is perfect)."""
    tp = sum(1 for s in legs if s >= t)
    fn = len(legs) - tp
    fp = sum(1 for s in phantoms if s >= t)
    return 2 * tp / (2 * tp + fn + fp) if tp else 0.0


class Referee:
    EVERY = 60.0            # s between adjustments (the scene's clock)
    MIN_LEGS = 200          # legs seen, per light, before it changes anything
    BETTER = 0.02           # how much better (F1) the best threshold has to be
    STEP = 0.02             # how far one adjustment moves it
    LIMITS = (0.30, 0.60)
    DIM_LUX = 15.0          # below this (the camera's own estimate), the room counts as dim
    SAMPLE = 0.2            # s between pictures used (the next ones are much the same)
    STANDING = 20.0         # s someone stands in the NoIR's view, never confirmed: a phantom
    MOVING = 0.15           # share of the short side per second

    def __init__(self, base, path=None):
        self.base = float(base)
        self.path = path
        start = min(self.LIMITS[1], max(self.LIMITS[0], self.base))
        self.tuned = {"bright": start, "dim": start}
        self.legs = {"bright": deque(maxlen=4000), "dim": deque(maxlen=4000)}
        self.phantoms = {"bright": deque(maxlen=2000), "dim": deque(maxlen=2000)}
        self.watch = {}             # person -> [seconds in view, confirmed, [scores], light, (x, y)]
        # The AI Camera's mistakes the NoIR caught at the threshold in use (for its training on the
        # PC: app.py takes a picture now and then): ("miss", the legs' line of sight) or
        # ("phantom", (x, y))
        self.mistakes = deque(maxlen=8)
        self.last = -math.inf
        self.next_step = None
        self.load()

    def light(self, lux):
        return "dim" if isinstance(lux, (int, float)) and lux < self.DIM_LUX else "bright"

    def threshold(self, lux):
        return self.tuned[self.light(lux)]

    # -- evidence ----------------------------------------------------------------------------
    def observe(self, at, cands, lux, rays, views, people, side, past, near, unit, dt, in_view):
        """One AI Camera picture: everyone it saw at any score (x, y, cls, score); the NoIR's legs
        then; the tracker's people (for speeds, and who's been standing in view unconfirmed);
        in_view(x, y): inside a low camera's view. dt: time since the last picture."""
        light = self.light(lux)
        live = set()
        for p in people:
            if p.cls not in PEOPLE:
                continue
            live.add(p.pid)
            score = max((c[3] for c in cands if c[2] in PEOPLE and math.hypot(c[0] - p.fx, c[1] - p.fy) < near + p.r),
                        default=None)
            w = self.watch.setdefault(p.pid, [0.0, False, [], light, None])
            if score is None or not views or not in_view(p.fx, p.fy):
                continue
            w[0] += dt
            w[2] = (w[2] + [score])[-50:]
            w[3] = light
            w[4] = (p.fx, p.fy)
            if rays and any(o and abs(o[0]) <= side and o[1] >= -past for o in (offset(p.fx, p.fy, r) for r in rays)):
                w[1] = True
        for pid in [pid for pid in self.watch if pid not in live]:
            self._done(self.watch.pop(pid))
        for pid, w in self.watch.items():
            if w[0] >= self.STANDING and not w[1] and w[2]:
                self._done(w)                       # (a coat: count it now, and again later)
                w[0], w[2] = 0.0, []
        if at - self.last < self.SAMPLE or not views:
            return
        self.last = at
        # Legs the NoIR sees: the best person score on them (0: the AI Camera missed them)
        for ray in self._clusters(rays, side):
            on = [c for c in cands if self._on(c, ray, side, past)]
            if any(c[2] in PETS and c[3] >= 0.25 for c in on):
                continue                            # (a dog's legs: not the referee's business)
            best = max((c[3] for c in on if c[2] in PEOPLE), default=0.0)
            self.legs[light].append(best)
            if best < self.tuned[light]:
                self.mistakes.append(("miss", ray))
        # Someone moving in the NoIR's view, with no legs where the AI Camera puts them
        for c in cands:
            if c[2] not in PEOPLE or not in_view(c[0], c[1]):
                continue
            if any(self._on(c, ray, side, past) for ray in rays):
                continue
            moving = any(math.hypot(p.vx, p.vy) >= self.MOVING * unit for p in people
                         if math.hypot(p.fx - c[0], p.fy - c[1]) < near + p.r)
            if moving:
                self.phantoms[light].append(c[3])
                if c[3] >= self.tuned[light]:
                    self.mistakes.append(("phantom", (c[0], c[1])))

    def _done(self, w):
        seconds, confirmed, scores, light, where = w
        if seconds >= 3.0 and not confirmed and scores:
            score = sorted(scores)[len(scores) // 2]
            self.phantoms[light].append(score)
            if score >= self.tuned[light] and where is not None:
                self.mistakes.append(("phantom", where))

    def take_mistakes(self):
        out = list(self.mistakes)
        self.mistakes.clear()
        return out

    @staticmethod
    def _on(c, ray, side, past):
        o = offset(c[0], c[1], ray)
        return bool(o) and abs(o[0]) <= side and o[1] >= -past

    @staticmethod
    def _clusters(rays, side):
        """One ray per person: legs whose touch-line points are close together are one person's."""
        out = []
        for r in rays:
            if all(math.dist(r[0], o[0]) > 0.7 * side for o in out):
                out.append(r)
        return out

    # -- adjusting ---------------------------------------------------------------------------
    def step(self, now):
        """Every EVERY seconds: move each light's threshold a step towards the best one, when
        there's enough evidence and it's clearly better. Returns what changed ({} if nothing)."""
        if self.next_step is None:
            self.next_step = now + self.EVERY
        if now < self.next_step:
            return {}
        self.next_step = now + self.EVERY
        changed = {}
        lo, hi = self.LIMITS
        for light in ("bright", "dim"):
            legs, phantoms = list(self.legs[light]), list(self.phantoms[light])
            if len(legs) < self.MIN_LEGS:
                continue
            cur = self.tuned[light]
            grid = [round(lo + i * 0.01, 2) for i in range(int(round((hi - lo) / 0.01)) + 1)]
            scores = {t: f1(legs, phantoms, t) for t in grid}
            best = max(grid, key=lambda t: (scores[t], -abs(t - cur)))
            if scores[best] >= f1(legs, phantoms, cur) + self.BETTER:
                new = round(min(hi, max(lo, cur + math.copysign(min(self.STEP, abs(best - cur)), best - cur))), 3)
                if new != cur:
                    self.tuned[light] = new
                    changed[light] = new
        if changed:
            self.save()
        return changed

    def health(self):
        return {"bright": self.tuned["bright"], "dim": self.tuned["dim"],
                "legs": {k: len(v) for k, v in self.legs.items()},
                "phantoms": {k: len(v) for k, v in self.phantoms.items()}}

    # -- keeping what it learned -------------------------------------------------------------
    def save(self):
        if self.path is None:
            return
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps({"bright": self.tuned["bright"], "dim": self.tuned["dim"],
                                       "base": self.base, "saved": round(time.time())}))
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("Couldn't save the camera's tuned thresholds (%s)", e)

    def load(self):
        if self.path is None:
            return
        try:
            data = json.loads(self.path.read_text())
            if float(data.get("base", -1)) != self.base:
                return              # (the config's threshold changed: a grown-up chose; start from it)
            values = {k: float(data[k]) for k in ("bright", "dim")}
            if not all(self.LIMITS[0] <= v <= self.LIMITS[1] for v in values.values()):
                raise ValueError("outside the limits")
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            log.warning("Couldn't use %s (%s) - tuning the camera's thresholds again", self.path, e)
            return
        self.tuned = values
        log.info("Camera: using thresholds tuned before: %.2f bright, %.2f dim", values["bright"], values["dim"])
