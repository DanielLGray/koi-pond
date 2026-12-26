"""What the kids enjoy, and games pitched at their level.

Favourites: while a child is on the floor, each scene collects how long they were there and how
much of that time they were playing - moving about, or making the scene do something (a note, a
pop, a splash). A scene's score is that share, over the last couple of weeks (older time counts
for less: it halves every 14 days). Children who wander off or stand about in one scene and run
around in another have told us something. The favourites:

  * start the day: when the pond wakes after a long rest (20 minutes or more) for someone it
    sees, it changes to the favourite if that's clearly more played than the scene showing -
    unless a grown-up picked a scene in the last two hours, or calm mode is on and the favourite
    isn't a calm scene ([play] favorites)
  * a playlist that rotates (scene.rotate_minutes) picks favourites more often
  * the phone page and `koi-pond checkup` list them

Difficulty ([play] adapt): the games with a right and a wrong - Stomp the moles (stomped or got
away), Find it! (found or touched another) and Color pop (the colour asked for or another) - keep
the child's hits and misses. Every 12 tries, more than 80% hits makes the game a step harder,
under 45% a step easier: moles stay up longer, fewer things to choose from, more bubbles of the
colour wanted. Only for children (grown-ups get the games' own grown-up pace).
"""
from __future__ import annotations

import json
import logging
import math
import os
import time

log = logging.getLogger("koipond.play")

GAMES = {"moles": ("bonks", "escaped"), "learn": ("found", "other"), "colorpop": ("found", None)}
NAMES = {"moles": "Stomp the moles", "learn": "Find it!", "colorpop": "Color pop"}


def _num(v, lo=-1e12, hi=1e12):
    return type(v) in (int, float) and math.isfinite(v) and lo <= v <= hi


class Play:
    HALF_LIFE = 14 * 86400.0
    PRIOR = 300.0           # s of half-played time every scene starts with (a fair start)
    MIN_PRESENT = 300.0     # s of a child there before a scene can be a favourite
    MIN_SCENES = 3          # scenes with that much before favourites mean anything
    BETTER = 0.05           # a favourite has to be this much more played than the scene showing
    TRIES = 12
    HARDER, EASIER = 0.80, 0.45
    STEP = 1.15
    EASE = (0.7, 1.8)
    SAVE_EVERY = 600.0

    def __init__(self, path=None, cfg=None):
        cfg = cfg or {}
        self.path = path
        self.favorites_on = bool(cfg.get("favorites", True))
        self.adapt_on = bool(cfg.get("adapt", True))
        self.scenes = {}        # scene -> {"present": s, "active": s}
        self.buffer = {}        # scene -> [present, active] since the last flush
        self.ease_by = {}       # game -> how much easier than standard (1 = as made; >1 easier)
        self.tries = {}         # game -> [hits, misses] since the last adjustment
        self.at = None          # when the scores were last decayed (wall)
        self.saved = -math.inf
        self.load()

    # -- favourites --------------------------------------------------------------------------
    def tick(self, scene, dt, kids, active):
        """Every frame: kids on the floor (how many) and whether one of them is playing."""
        if kids <= 0 or not _num(dt, 0, 1):
            return
        b = self.buffer.setdefault(scene, [0.0, 0.0])
        b[0] += dt
        if active:
            b[1] += dt

    def flush(self, wall=None):
        """Every metrics window: older time counts for less, then this window's is added."""
        wall = time.time() if wall is None else wall
        if self.at is not None and wall > self.at:
            k = 0.5 ** ((wall - self.at) / self.HALF_LIFE)
            for s in self.scenes.values():
                s["present"] *= k
                s["active"] *= k
        self.at = wall
        for scene, (present, active) in self.buffer.items():
            s = self.scenes.setdefault(scene, {"present": 0.0, "active": 0.0})
            s["present"] += present
            s["active"] += active
        self.buffer = {}
        self.save(wall)

    def score(self, scene):
        s = self.scenes.get(scene, {"present": 0.0, "active": 0.0})
        return (s["active"] + 0.5 * self.PRIOR) / (s["present"] + self.PRIOR)

    def favorites(self, among=None, n=3):
        """The most played scenes (those with enough time), best first; [] until there's enough."""
        known = [k for k, s in self.scenes.items() if s["present"] >= self.MIN_PRESENT
                 and (among is None or k in among)]
        if len(known) < min(self.MIN_SCENES, len(among) if among is not None else self.MIN_SCENES):
            return []
        return sorted(known, key=lambda k: -self.score(k))[:n]

    def wake_choice(self, current, among):
        """The scene to wake up to, or None to stay."""
        if not self.favorites_on:
            return None
        fav = self.favorites(among, 1)
        if not fav or fav[0] == current or self.score(fav[0]) < self.score(current) + self.BETTER:
            return None
        return fav[0]

    def pick(self, current, order, rng):
        """The next scene of a rotating playlist: the more played, the more likely (never the same)."""
        choices = [s for s in order if s != current]
        if not choices:
            return current
        if not self.favorites_on or not self.favorites(order):
            i = order.index(current) if current in order else -1
            return order[(i + 1) % len(order)]
        weights = [self.score(s) ** 2 for s in choices]
        return rng.choices(choices, weights=weights)[0]

    # -- difficulty --------------------------------------------------------------------------
    def ease(self, scene):
        return self.ease_by.get(scene, 1.0) if self.adapt_on else 1.0

    def counted(self, scene, delta, kids):
        """A game's counters went up (delta: {name: n}) with a child playing. Returns
        (old, new) when the game got easier or harder, else None."""
        if not self.adapt_on or scene not in GAMES or kids <= 0:
            return None
        hit_key, miss_key = GAMES[scene]
        hits = max(0, int(delta.get(hit_key, 0)))
        if miss_key is None:          # (Color pop: every other colour popped is a miss)
            misses = max(0, int(delta.get("popped", 0)) - hits)
        else:
            misses = max(0, int(delta.get(miss_key, 0)))
        if not hits and not misses:
            return None
        t = self.tries.setdefault(scene, [0, 0])
        t[0] += hits
        t[1] += misses
        if t[0] + t[1] < self.TRIES:
            return None
        rate = t[0] / (t[0] + t[1])
        self.tries[scene] = [0, 0]
        old = self.ease_by.get(scene, 1.0)
        lo, hi = self.EASE
        new = old
        if rate > self.HARDER:
            new = max(lo, old / self.STEP)
        elif rate < self.EASIER:
            new = min(hi, old * self.STEP)
        new = round(new, 3)
        if new == old:
            return None
        self.ease_by[scene] = new
        self.save(force=True)
        log.info("%s: %.0f%% found, so %s (ease %.2f)", NAMES[scene], 100 * rate,
                 "a little easier" if new > old else "a little harder", new)
        return old, new

    # -- what it learned ---------------------------------------------------------------------
    def summary(self, titles=None):
        titles = titles or {}
        lines = []
        fav = self.favorites()
        if fav:
            lines.append("Favourite scenes: " + ", ".join(titles.get(s, s) for s in fav))
        for game, e in sorted(self.ease_by.items()):
            if abs(e - 1.0) >= 0.05:
                lines.append(f"{NAMES.get(game, game)}: {'easier' if e > 1 else 'harder'} than standard "
                             f"({e:.2f})")
        return lines

    # -- keeping it --------------------------------------------------------------------------
    def save(self, wall=None, force=False):
        wall = time.time() if wall is None else wall
        if self.path is None or (not force and wall - self.saved < self.SAVE_EVERY):
            return
        self.saved = wall
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"scenes": self.scenes, "ease": self.ease_by, "at": self.at}))
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("Couldn't save what the kids play (%s)", e)

    def load(self):
        if self.path is None:
            return
        try:
            data = json.loads(self.path.read_text())
            for k, s in data.get("scenes", {}).items():
                if isinstance(k, str) and _num(s.get("present"), 0) and _num(s.get("active"), 0):
                    self.scenes[k] = {"present": float(s["present"]), "active": min(float(s["active"]), float(s["present"]))}
            lo, hi = self.EASE
            self.ease_by = {k: float(v) for k, v in data.get("ease", {}).items()
                            if k in GAMES and _num(v, lo, hi)}
            if _num(data.get("at"), 0):
                self.at = float(data["at"])
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError, TypeError) as e:
            log.warning("Couldn't use %s (%s) - learning what the kids play again", self.path, e)
