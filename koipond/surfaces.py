"""What the projector shines on changes what reads well.

A hardwood floor is mid-brown: it soaks up most blue and some green light, so dim colours and
thin lines vanish into the grain, and a projected "background" only greys the wood. Settings
that read well there: a black surround (let the floor be the floor), bright shapes with light
outlines, thicker lines, and lit bands only where something must read (road, track bed).

floor.surface picks one of these. Like the hardware profile, it only sets defaults, so anything
in config.toml still wins.
"""
from __future__ import annotations

SURFACES = {
    # Mid/dark hardwood, dark tile, dark carpet
    "hardwood": {"display": {"outline": True, "line_scale": 2.0, "backdrop": "minimal"},
                 "pond": {"background_brightness": 0.08, "fish_brightness": 1.35, "fish_size": 1.2},
                 "bubbles": {"size": 1.15}, "bowling": {"lane": "lines"}},
    "dark": {"display": {"outline": True, "line_scale": 2.0, "backdrop": "minimal"},
             "pond": {"background_brightness": 0.08, "fish_brightness": 1.35, "fish_size": 1.2},
             "bubbles": {"size": 1.15}, "bowling": {"lane": "lines"}},
    # Light wood, grey carpet, concrete
    "light": {"display": {"outline": True, "line_scale": 1.5, "backdrop": "full"},
              "pond": {"background_brightness": 0.3, "fish_brightness": 1.25, "fish_size": 1.1},
              "bowling": {"lane": "lines"}},
    # White/grey mat, projection screen, white tiles
    "white": {"display": {"outline": False, "line_scale": 1.0, "backdrop": "full"},
              "pond": {"background_brightness": 0.55, "fish_brightness": 1.2, "fish_size": 1.0},
              "bowling": {"lane": "wood"}},
}
