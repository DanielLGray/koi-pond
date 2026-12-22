"""Scenes the projector can show. Each one reacts to people on the floor.

    koi      the koi pond (fish scatter, then flock to anyone standing still)
    bubbles  iridescent bubbles to pop with your feet
    race     a race track; cars brake, queue and steer around you
    trains   two railway lines, a diamond crossing and a level crossing; trains stop for you
    bowling  a bowling lane with pin-spot dots: walk up to bowl, or use real pins on the dots
    space    planets and shooting stars
    piano    eight big keys to step on
    toddler scenes (toys.py): bubblewrap, followme, colorpop, fireflies, paint, lava, moles
    learn    find it! colours, shapes, letters and numbers, with a voice
    test     a floor test pattern for setting up the projector (not in the rotation)
"""
from __future__ import annotations

# The rotation ("next"; the grown-up menu's keys 1-9 and 0 pick the first ten)
SCENES = ("koi", "bubbles", "race", "trains", "bowling", "space", "piano",
          "bubblewrap", "followme", "colorpop", "fireflies", "paint", "lava", "moles", "learn")
EXTRA = ("test",)                                           # can be chosen, but not in the rotation
TITLES = {"koi": "Koi pond", "bubbles": "Bubbles", "race": "Race track", "trains": "Trains", "bowling": "Bowling",
          "space": "Space", "piano": "Piano", "bubblewrap": "Bubble wrap", "followme": "Follow-me bubbles",
          "colorpop": "Color pop", "fireflies": "Fireflies", "paint": "Paint trails", "lava": "Floor is lava",
          "moles": "Stomp the moles", "learn": "Find it!",
          "test": "Floor test"}


def next_scene(current, playlist):
    order = [s for s in playlist if s in SCENES] or list(SCENES)
    i = order.index(current) if current in order else -1
    return order[(i + 1) % len(order)]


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
    elif name == "space":
        from .space import Space as cls
    elif name == "piano":
        from .piano import Piano as cls
    elif name == "bubblewrap":
        from .bubblewrap import BubbleWrap as cls
    elif name == "followme":
        from .followme import FollowMe as cls
    elif name == "colorpop":
        from .colorpop import ColorPop as cls
    elif name == "fireflies":
        from .fireflies import Fireflies as cls
    elif name == "paint":
        from .paint import Paint as cls
    elif name == "lava":
        from .lava import Lava as cls
    elif name == "moles":
        from .moles import Moles as cls
    elif name == "learn":
        from .learn import Learn as cls
    elif name == "test":
        from .test import TestPattern as cls
    else:
        raise ValueError(f"unknown scene {name!r} (choose from {', '.join(SCENES)})")
    return cls(size, cfg, seed=seed)
