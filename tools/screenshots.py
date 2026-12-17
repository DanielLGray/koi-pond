"""Re-render the README images with scripted visitors (the same frames every time):

    python3 tools/screenshots.py [out_dir] [section.key=value ...]   e.g. pond.background_brightness=0.4
    KOI_PROFILE=pi4 python3 tools/screenshots.py /tmp               # render as a Pi 4 would (1280x720)
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame  # noqa: E402

from koipond import config  # noqa: E402
from koipond.scenes import make_scene  # noqa: E402
from koipond.tracker import PeopleTracker  # noqa: E402

DT = 1 / 30


def load_cfg(overrides):
    cfg = config.load("/nonexistent")
    for o in overrides:
        key, val = o.split("=", 1)
        sec, k = key.split(".")
        cur = cfg[sec][k]
        cfg[sec][k] = type(cur)(float(val)) if isinstance(cur, (int, float)) and not isinstance(cur, bool) else val
    return cfg


def simulate(scene, seconds, people, shots, out, prefix):
    """people(t) -> list of points; shots: {time: name}."""
    tr = PeopleTracker()
    surf = pygame.Surface((scene.w, scene.h))
    now = 0.0
    for _ in range(int(seconds / DT)):
        now += DT
        scene.update(DT, tr.update(people(now), now), now)
        for t, name in shots.items():
            if abs(now - t) < DT / 2:
                scene.draw(surf)
                pygame.image.save(surf, os.path.join(out, f"{prefix}{name}.png"))


def render(out, overrides=()):
    cfg = load_cfg(overrides)
    W, H = cfg["display"]["width"], cfg["display"]["height"]
    k = min(W, H) / 540.0  # the scripts below are written for 960x540

    # Koi: a visitor walks in (koi scatter), then stands still (koi flock round them)
    def walker(t):
        x = min(560, -40 + 150 * t)
        return [(x * k, (300 + 20 * math.sin(t)) * k, 42 * k)] if x < 560 else [(560 * k, 300 * k, 42 * k)]
    simulate(make_scene("koi", (W, H), cfg, seed=11), 14, walker, {3.0: "scatter", 13.9: "pond"}, out, "")

    # Bubbles: someone strolls through popping them
    sc = make_scene("bubbles", (W, H), cfg, seed=5)
    simulate(sc, 32, lambda t: [((100 + (t - 30) * 200) * k, 280 * k, 40 * k)] if t > 30 else [], {31.6: "bubbles"},
             out, "scene-")

    # Race: a person standing on one side of the track
    sc = make_scene("race", (W, H), cfg, seed=3)
    a = sc.path.offset(0.55 * sc.path.length, sc.hw * 0.45)
    simulate(sc, 26, lambda t: [(a[0], a[1], 40 * k)] if t > 20 else [], {25.5: "race"}, out, "scene-")

    # Trains: someone on the line - the train stops and sounds its horn
    sc = make_scene("trains", (W, H), cfg, seed=2)
    x, y, _ = sc.lines[0].at(sc.diamond[0] + 160)
    simulate(sc, 15, lambda t: [(x, y, 40 * k)], {14.0: "trains"}, out, "scene-")

    # Bowling: walk up and bowl
    sc = make_scene("bowling", (W, H), cfg, seed=7)
    pos = {"x": 60.0 * k}

    def bowler(t):
        if t < 1.2:
            return [(pos["x"], sc.yc, 40 * k)]
        if pos["x"] < sc.xf + 40 * k:
            pos["x"] += 160 * k * DT
            return [(pos["x"], sc.yc, 40 * k)]
        return []
    simulate(sc, 3.2, bowler, {3.15: "bowling"}, out, "scene-")


if __name__ == "__main__":
    pygame.display.init()
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "docs")
    render(out, sys.argv[2:])
