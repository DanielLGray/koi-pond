"""Preview how a rendered frame looks projected onto a floor.

    python3 tools/floor_sim.py frame.png out.png [--floor hardwood|light|white] [--room dark|dim|lit]

Simple light model: seen = floor_colour x (projector_light + room_light), worked out in linear
light. Hardwood is a mid-brown that reflects about 25-45 % of red and much less blue, so projected
colours come out warmer and darker, and dim colours sink into the wood grain.
"""
import argparse
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame  # noqa: E402

FLOORS = {  # linear reflectance (R, G, B) and how strong the grain/plank variation is
    "hardwood": ((0.42, 0.25, 0.13), 0.35),
    "light": ((0.62, 0.50, 0.36), 0.25),
    "white": ((0.80, 0.80, 0.80), 0.03),
}
ROOMS = {"dark": 0.01, "dim": 0.04, "lit": 0.15}  # room light relative to the projector's white


def wood_texture(w, h, seed=1, strength=0.35):
    rng = np.random.default_rng(seed)
    plank = max(8, w // 15)
    y = np.arange(h)[:, None].astype(np.float32)
    x = np.arange(w)[None, :].astype(np.float32)
    idx = (y // plank).astype(int)
    tone = rng.uniform(0.75, 1.2, size=idx.max() + 2)[idx]
    offs = rng.uniform(0, 1000, size=idx.max() + 2)[idx]
    grain = (np.sin((x + offs) * 0.012 + np.sin((x + offs) * 0.003) * 3 + y * 0.35) * 0.5 + 0.5)
    fine = rng.random((h, w)).astype(np.float32)
    tex = tone * (1 - strength * 0.6 * grain) * (1 - strength * 0.25 * fine)
    seams = (y % plank) < max(1, plank // 40)
    tex = np.where(seams, tex * 0.6, tex)
    ends = ((x + offs * 7) % (w * 0.6)) < 2
    tex = np.where(ends, tex * 0.7, tex)
    return tex.astype(np.float32)


def simulate(frame, floor="hardwood", room="dim", seed=1):
    """frame: (h, w, 3) uint8 sRGB projector image -> what you'd see on the floor (uint8)."""
    h, w = frame.shape[:2]
    alb, strength = FLOORS[floor]
    tex = wood_texture(w, h, seed, strength) if floor != "white" else np.ones((h, w), np.float32)
    albedo = tex[..., None] * np.array(alb, np.float32)[None, None, :]
    light = (frame.astype(np.float32) / 255.0) ** 2.2 + ROOMS[room]
    seen = albedo * light
    seen /= 0.80  # normalise so projector white on a white floor is ~1
    return (np.clip(seen, 0, 1) ** (1 / 2.2) * 255).astype(np.uint8)


def load(path):
    surf = pygame.image.load(path)
    return pygame.surfarray.array3d(surf).transpose(1, 0, 2)


def save(arr, path):
    pygame.image.save(pygame.surfarray.make_surface(arr.transpose(1, 0, 2)), path)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("frame")
    ap.add_argument("out")
    ap.add_argument("--floor", default="hardwood", choices=FLOORS)
    ap.add_argument("--room", default="dim", choices=ROOMS)
    a = ap.parse_args()
    pygame.init()
    save(simulate(load(a.frame), a.floor, a.room), a.out)
