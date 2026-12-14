"""Re-render the README images with a scripted visitor (same pond every time):

    python3 tools/screenshots.py [out_dir] [key=value ...]   e.g. pond.background_brightness=0.4
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pygame  # noqa: E402

from koipond import config  # noqa: E402
from koipond.pond import Pond  # noqa: E402
from koipond.tracker import PeopleTracker  # noqa: E402


def render(out_dir, overrides=(), style="water"):
    cfg = config.load("/nonexistent")
    cfg["pond"]["style"] = style
    for o in overrides:
        key, val = o.split("=", 1)
        sec, k = key.split(".")
        cfg[sec][k] = type(cfg[sec][k])(float(val) if isinstance(cfg[sec][k], float) else val)
    pond = Pond((960, 540), cfg, seed=11)
    tr = PeopleTracker()
    surf = pygame.Surface((960, 540))
    now, dt = 0.0, 1 / 30
    # A visitor walks in from the left, stops at (560, 300) and stands still.
    for _ in range(int(14 / dt)):
        now += dt
        x = min(560, -40 + 150 * now)
        pts = [(x, 300 + 20 * math.sin(now), 42)] if x < 560 else [(560, 300, 42)]
        pond.update(dt, tr.update(pts, now), now)
        if abs(now - 3.0) < dt / 2:
            pond.draw(surf)
            pygame.image.save(surf, os.path.join(out_dir, f"scatter{'-dark' if style == 'dark' else ''}.png"))
    pond.draw(surf)
    pygame.image.save(surf, os.path.join(out_dir, f"pond{'-dark' if style == 'dark' else ''}.png"))


if __name__ == "__main__":
    pygame.display.init()
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "docs")
    render(out, sys.argv[2:])
