"""`koi-pond walk`: two minutes that set the cameras up together.

A grown-up walks to nine stars on the floor, one at a time, with a voice saying where next. Each
star is an exact spot on the floor, so the walk gives the cameras what a day of play can't:

* the NoIR's own map from exact positions (noirmap.py: walk_pair / finish_walk);
* how far off the AI Camera puts someone at each star, and any it can't see at all;
* plenty of one person moving about alone for the two cameras' tuner (fusion.Tuner);
* how big a grown-up looks (people.Lesson), for telling kids from grown-ups.

At the end it says what's good and what to change - where a camera can't see, which way to turn
the NoIR - and keeps the report in walk.json (`koi-pond walk` prints it).
"""
import math

from .camera import BODY
from .fusion import offset

# Round the edge and into the middle (fractions of the floor), and how to say where each is
STARS = [((0.15, 0.2), "top left"), ((0.5, 0.2), "top middle"), ((0.85, 0.2), "top right"),
         ((0.85, 0.5), "right side"), ((0.85, 0.8), "bottom right"), ((0.5, 0.8), "bottom middle"),
         ((0.15, 0.8), "bottom left"), ((0.15, 0.5), "left side"), ((0.5, 0.5), "middle")]


class Walk:
    INTRO = 4.0         # s for the first words before the first star
    DWELL = 1.5         # s standing on a star
    TIMEOUT = 25.0      # s to reach a star before going on without it
    NEAR = 0.08         # share of the short side: the ring drawn round the star
    ACCEPT = 0.15       # ...and how near the AI Camera has to put them (it may be a little off: that's
                        # what the walk measures)
    GIVE_UP = 60.0      # s with nobody seen at all: stop

    def __init__(self, size, now, say=None, noir_maps=None, offset_s=0.0):
        self.size = tuple(size)
        self.unit = min(size)
        self.say = say or (lambda text: None)
        self.noir_maps = noir_maps
        self.offset_s = offset_s
        self.stars = [((u * size[0], v * size[1]), name) for (u, v), name in STARS]
        self.i = -1
        self.t = now
        self.started = now
        self.on_since = None
        self.last_someone = now
        self.results = []
        self.ai = []                # where the AI Camera put them on this star
        self.noir = 0.0             # s the NoIR saw legs on this star
        self.pairs = 0              # NoIR map pairs from this star
        self.done = None
        self.say("Let's set up the cameras. Please walk to the star, and stand on it until it turns green.")

    @property
    def active(self):
        return self.done is None

    @property
    def target(self):
        return self.stars[self.i][0] if 0 <= self.i < len(self.stars) else None

    def _next(self, now):
        self.i += 1
        self.t, self.on_since, self.ai, self.noir, self.pairs = now, None, [], 0.0, 0
        if self.i < len(self.stars) and self.i > 0:
            self.say("Next star." if self.i < len(self.stars) - 1 else "Last one, in the middle.")

    def _record(self, reached, now):
        self.results.append({
            "where": self.stars[self.i][1], "reached": reached, "seconds": round(now - self.t, 1),
            "ai_seen": bool(self.ai),
            "ai_off": round(sorted(self.ai)[len(self.ai) // 2] / self.unit, 3) if self.ai else None,
            "noir_seen": self.noir >= 0.3, "noir_pairs": self.pairs})

    def step(self, now, dt, people, rays, wall, side, past):
        """Every frame: people (the tracker's), the low cameras' legs now (pond pixels). Returns
        True when the walk has just finished (then report() has it)."""
        if self.done is not None:
            return False
        if self.i < 0:
            if now - self.t >= self.INTRO:
                self._next(now)
            return False
        body = [p for p in people if p.cls in BODY]
        if body or rays:
            self.last_someone = now
        elif now - self.last_someone > self.GIVE_UP:
            self.done = "nobody came"
            self.say("I'll stop the walk for now: nobody came.")
            return True
        (tx, ty) = self.target
        near = self.ACCEPT * self.unit
        on = [p for p in body if math.hypot(p.fx - tx, p.fy - ty) < near]
        legs = [r for r in rays if (o := offset(tx, ty, r)) and abs(o[0]) <= side and o[1] >= -past]
        if legs:
            self.noir += dt
        if on:
            self.ai.append(min(math.hypot(p.fx - tx, p.fy - ty) for p in on))
        standing = bool(on) or (bool(legs) and not body)       # (the AI Camera can't see this star: the NoIR's word)
        if standing and len(body) <= 1 and self.noir_maps is not None:
            for src in list(self.noir_maps.frames):
                self.pairs += self.noir_maps.walk_pair(src, wall + self.offset_s, (tx, ty))
        if standing:
            self.on_since = self.on_since if self.on_since is not None else now
            if now - self.on_since >= self.DWELL:
                self._record(True, now)
                return self._advance(now)
        else:
            self.on_since = None
        if now - self.t > self.TIMEOUT:
            self._record(False, now)
            return self._advance(now)
        return False

    def _advance(self, now):
        if self.i + 1 >= len(self.stars):
            self.done = "finished"
            return True
        self._next(now)
        return False

    # -- the report --------------------------------------------------------------------------
    def report(self, extra=None):
        """What the walk found, and what to change (words), for walk.json and the screen."""
        r = self.results
        unseen = [s["where"] for s in r if s["reached"] and not s["ai_seen"]]
        missed = [s["where"] for s in r if not s["reached"]]
        offs = [s["ai_off"] for s in r if s["ai_off"] is not None]
        noir = [s["where"] for s in r if s["noir_seen"]]
        advice = []
        if self.done == "nobody came":
            advice.append("Nobody came to the stars: run koi-pond walk again when a grown-up can walk them.")
        if missed:
            advice.append(f"No one was seen at the {_join(missed)} star{'s' if len(missed) > 1 else ''}: "
                          "check the AI Camera can see there (koi-pond preview).")
        if unseen:
            advice.append(f"The AI Camera didn't see you at the {_join(unseen)}: turn it a little towards "
                          "there, or check nothing blocks its view.")
        if offs and max(offs) > 0.08:
            worst = max((s for s in r if s["ai_off"] is not None), key=lambda s: s["ai_off"])
            advice.append(f"The AI Camera put you up to {round(100 * max(offs))}% of the floor away from the "
                          f"stars (most at the {worst['where']}): recalibrate it (koi-pond calibrate).")
        if self.noir_maps is not None and self.noir_maps.frames:
            if not noir:
                advice.append("The NoIR didn't see your legs at any star: check it's running and looking "
                              "across the floor at ankle height.")
            else:
                left = sum(1 for s in noir if "left" in s)
                right = sum(1 for s in noir if "right" in s)
                if left and not right:
                    advice.append(f"The NoIR saw your legs at the {_join(noir)}: turn it a little towards the "
                                  "right to cover more of the floor.")
                elif right and not left:
                    advice.append(f"The NoIR saw your legs at the {_join(noir)}: turn it a little towards the "
                                  "left to cover more of the floor.")
        if not advice and self.done == "finished":
            advice.append("Both cameras saw you everywhere: nothing to change.")
        out = {"result": self.done or "stopped", "stars": r, "advice": advice,
               "ai_off_median": round(sorted(offs)[len(offs) // 2], 3) if offs else None,
               "noir_stars": len(noir)}
        out.update(extra or {})
        return out

    # -- drawing -----------------------------------------------------------------------------
    def draw(self, canvas, now):
        """The stars over the scene: done ones small and green, the current one big and pulsing,
        filling up while someone stands on it."""
        import pygame
        from . import ui
        u = self.unit
        for k, ((x, y), _) in enumerate(self.stars):
            if k < self.i or (self.done and k < len(self.results)):
                ok = k < len(self.results) and self.results[k]["reached"]
                _star(canvas, (x, y), 0.025 * u, (90, 220, 120) if ok else (120, 120, 120))
        if self.done is None and self.target is not None:
            x, y = self.target
            pulse = 0.5 + 0.5 * math.sin(6.0 * now)
            r = (0.055 + 0.01 * pulse) * u
            pygame.draw.circle(canvas, (255, 255, 255), (int(x), int(y)), int(self.NEAR * u), max(2, int(0.006 * u)))
            filled = 0.0 if self.on_since is None else min(1.0, (now - self.on_since) / self.DWELL)
            _star(canvas, (x, y), r, _mix((255, 220, 60), (90, 220, 120), filled))
            ui.text(canvas, f"{self.i + 1} / {len(self.stars)}", (x, y + 0.11 * u), size=max(14, int(0.04 * u)))
        elif self.i < 0:
            ui.text(canvas, "Setting up the cameras: walk to each star", (self.size[0] / 2, self.size[1] / 2),
                    size=max(16, int(0.05 * u)))


def _star(canvas, centre, r, colour):
    import pygame
    x, y = centre
    pts = []
    for k in range(10):
        a = -math.pi / 2 + k * math.pi / 5
        rr = r if k % 2 == 0 else r * 0.45
        pts.append((x + rr * math.cos(a), y + rr * math.sin(a)))
    pygame.draw.polygon(canvas, colour, pts)
    pygame.draw.polygon(canvas, (20, 20, 20), pts, max(1, int(r * 0.08)))


def _mix(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def _join(items):
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def describe(rep):
    """The walk's report as lines of text, for `koi-pond walk`."""
    lines = []
    result = {"finished": "Walk finished.", "nobody came": "Walk stopped: nobody came to the stars.",
              "stopped": "Walk stopped."}.get(rep.get("result"), "Walk: " + str(rep.get("result")))
    lines.append(result)
    for s in rep.get("stars", []):
        ai = "AI Camera: not seen" if not s.get("ai_seen") else f"AI Camera: {round(100 * (s.get('ai_off') or 0))}% off"
        noir = "NoIR: legs seen" if s.get("noir_seen") else "NoIR: -"
        lines.append(f"  {s.get('where', '?'):<14} {'ok ' if s.get('reached') else 'not reached'}  {ai:<22} {noir}")
    if rep.get("noir_map"):
        for state in rep["noir_map"].values():
            lines.append("NoIR map: " + ("made from the walk" if state == "mapped" else "too few stars seen to make one"))
    g = rep.get("grown_up") or {}
    if g.get("ok"):
        lines.append(f"Grown-up size learned: {g.get('size')}")
    if rep.get("fusion"):
        f = rep["fusion"]
        lines.append(f"Two cameras: timing {f.get('offset_ms')} ms, match width {f.get('side')}, "
                     f"leg spacing {f.get('pair')}, hold {f.get('hold_s')} s, prediction {f.get('gain')}")
    lines.append("")
    lines += [f"* {a}" for a in rep.get("advice", [])]
    return lines


def main(argv=None):
    """python3 -m koipond.walk: print the last walk's report (walk.json)."""
    import json
    import sys

    from .config import state_dir
    path = state_dir() / "walk.json"
    try:
        rep = json.loads(path.read_text())
    except FileNotFoundError:
        print("No walk yet: koi-pond walk")
        return 1
    except (OSError, ValueError) as e:
        print(f"Couldn't read {path}: {e}")
        return 1
    print("\n".join(describe(rep)))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
