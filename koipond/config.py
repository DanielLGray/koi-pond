"""Configuration: built-in defaults overridden by /etc/koi-pond/config.toml."""
from __future__ import annotations

import copy
import logging
import os
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    tomllib = None

log = logging.getLogger("koipond.config")

DEFAULT_PATH = "/etc/koi-pond/config.toml"

DEFAULTS = {
    "display": {
        "width": 960,          # render size; scaled up by the GPU to the projector's mode
        "height": 540,
        "fps": 30,
        "flip_x": False,       # mirror if the image comes out reversed
        "flip_y": False,
    },
    "pond": {
        "style": "water",      # "water" (dark teal pond) or "dark" (black: fish swim on your floor)
        "fish": 9,
        "fish_size": 1.0,
        "lily_pads": 5,
        "lotus": True,
        "seed": 0,             # 0 = different pond every start
    },
    "camera": {
        "enabled": True,
        "detector": "ai",      # "ai" (IMX500 on-sensor detection) or "motion" (CPU frame differencing)
        "model": "/usr/share/imx500-models/imx500_network_ssd_mobilenetv2_fpnlite_320x320_pp.rpk",
        "classes": ["person", "cat", "dog"],
        "threshold": 0.40,
        "fps": 15,
        "motion_threshold": 22,
        "motion_min_cells": 2,
    },
    "behaviour": {
        "scare_radius": 190,   # pond pixels
        "calm_seconds": 2.5,   # stand still this long and the koi come to you
        "footstep_spacing": 55,
        "curiosity": 0.65,     # 0..1 share of fish that will come and visit
    },
    "debug": {
        "overlay": False,      # draw detections + fps on the projection
        "log_detections": False,
    },
}


def _merge(base, extra, path=""):
    for k, v in extra.items():
        if k not in base:
            log.warning("Unknown config key %s%s (ignored)", path, k)
            continue
        if isinstance(base[k], dict):
            if isinstance(v, dict):
                _merge(base[k], v, f"{path}{k}.")
            else:
                log.warning("Config %s%s should be a table", path, k)
        else:
            base[k] = v


def load(path=None):
    cfg = copy.deepcopy(DEFAULTS)
    path = path or os.environ.get("KOI_CONFIG") or DEFAULT_PATH
    p = Path(path)
    if p.is_file():
        if tomllib is None:
            log.warning("Python has no tomllib; ignoring %s and using defaults", p)
        else:
            try:
                with open(p, "rb") as f:
                    _merge(cfg, tomllib.load(f))
                log.info("Config: %s", p)
            except (OSError, tomllib.TOMLDecodeError) as e:
                log.error("Could not read %s (%s); using defaults", p, e)
    return cfg


def state_dir():
    sd = os.environ.get("STATE_DIRECTORY", "").split(":")[0]
    p = Path(sd) if sd else Path.home() / ".local" / "state" / "koi-pond"
    p.mkdir(parents=True, exist_ok=True)
    return p
