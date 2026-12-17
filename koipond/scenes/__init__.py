"""Scenes the projector can show. Each one reacts to people on the floor.

    koi      the koi pond (fish scatter, then flock to anyone standing still)
    bubbles  iridescent bubbles to pop with your feet
    race     a race track; cars brake, queue and steer around you
    trains   two railway lines, a diamond crossing and a level crossing; trains stop for you
    bowling  a bowling lane with pin-spot dots: walk up to bowl, or use real pins on the dots
"""
from __future__ import annotations

SCENES = ("koi", "bubbles", "race", "trains", "bowling")
TITLES = {"koi": "Koi pond", "bubbles": "Bubbles", "race": "Race track", "trains": "Trains", "bowling": "Bowling"}


def make_scene(name, size, cfg, seed=None):
    if name == "koi":
        from ..pond import Pond as cls
    elif name == "bubbles":
        from .bubbles import Bubbles as cls
    elif name == "race":
        from .race import Race as cls
    elif name == "trains":
        from .trains import Trains as cls
    elif name == "bowling":
        from .bowling import Bowling as cls
    else:
        raise ValueError(f"unknown scene {name!r} (choose from {', '.join(SCENES)})")
    return cls(size, cfg, seed=seed)
