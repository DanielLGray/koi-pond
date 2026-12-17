"""Which Raspberry Pi is this, and what should it run at?

The profile only changes defaults. Anything set in config.toml still wins, and
`[display] profile = "pi3"` (or KOI_PROFILE=pi3) forces a profile.
"""
from __future__ import annotations

import os

PROFILES = {
    # Pi 4 / 400 / CM4: 4 cores, a much faster GPU. Sharper and smoother, camera on its own core.
    "pi4": {"display": {"width": 1280, "height": 720, "fps": 60, "antialias": True},
            "camera": {"fps": 30, "process": True}},
    # Pi 5 runs everything a Pi 4 does with room to spare (it needs the 22-pin camera cable).
    "pi5": {"display": {"width": 1280, "height": 720, "fps": 60, "antialias": True},
            "camera": {"fps": 30, "process": True}},
    # Pi 3 / 3A+ / Zero 2: the original settings, sized for 512 MB-1 GB and a slower CPU.
    "pi3": {"display": {"width": 960, "height": 540, "fps": 30, "antialias": False},
            "camera": {"fps": 15, "process": False}},
    # Not a Pi (developing on a laptop)
    "desktop": {"display": {"width": 1280, "height": 720, "fps": 60, "antialias": True},
                "camera": {"fps": 30, "process": False}},
}


def model():
    try:
        with open("/proc/device-tree/model", "rb") as f:
            return f.read().decode(errors="replace").rstrip("\x00").strip()
    except OSError:
        return ""


def detect(model_str=None):
    """Profile name for this machine (or for a model string)."""
    forced = os.environ.get("KOI_PROFILE", "").strip()
    if forced in PROFILES and model_str is None:
        return forced
    m = model() if model_str is None else model_str
    if "Raspberry Pi" not in m:
        return "desktop"
    if "Raspberry Pi 5" in m or "Compute Module 5" in m or "Raspberry Pi 500" in m:
        return "pi5"
    if "Raspberry Pi 4" in m or "Raspberry Pi 400" in m or "Compute Module 4" in m:
        return "pi4"
    return "pi3"


def ram_mb():
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    return None
