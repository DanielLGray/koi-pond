"""Configuration: built-in defaults overridden by /etc/koi-pond/config.toml."""
from __future__ import annotations

import copy
import json
import logging
import math
import os
import re
import tempfile
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    tomllib = None

log = logging.getLogger("koipond.config")

DEFAULT_PATH = "/etc/koi-pond/config.toml"
PRIVATE_SETTINGS = {"plug": ("password", "host"), "alerts": ("ntfy", "server"), "audio": ("speaker",)}

DEFAULTS = {
    # Optional devices: "auto" (the default) uses each one that's plugged in; true / false say so
    # whatever is plugged in. Plugging something in or out while it runs restarts the pond at a quiet
    # moment, to use it (detect.py)
    "devices": {"auto": True},
    "audio": {"enabled": True, "microphone": "auto", "volume": 100, "sensitivity": 100,
              # the wired sound: "auto" (a USB speaker if one is plugged in, else the Pi's own sound
              # output), "default" (the Pi's own, always) or an ALSA device ("plughw:CARD=...,DEV=0")
              "output": "auto",
              # A Bluetooth speaker (a Google Home...) for what can come a moment late: each scene's
              # background sound and the voice. Its address, set by `koi-pond speaker pair`. Splashes,
              # stomps and piano notes stay on the wired speaker (speaker.py)
              "speaker": "", "speaker_volume": 1.0,
              # where each kind of sound plays with that speaker: wired, speaker or both (the phone
              # page changes them too)
              "background": "speaker", "voice": "speaker", "touch": "wired",
              # The USB microphone ([audio] microphone = true): "" finds a USB one by itself, or part
              # of its name (arecord -l lists them). What it hears can wake the pond (hearing.py)
              "microphone_device": "", "mic_wakes": True},
    "sensors": {"enabled": True, "smoothing": 0.55, "lead_ms": 25,     # (listening for a floor camera costs nothing)
                "fuse": True,    # a low camera's legs and the AI Camera's people together (koipond/fusion.py)
                "tune": True},   # ...with its settings learned for the room as it plays
    # HLK-LD2450 radar on a USB serial adapter: someone's in the room even when the camera can't tell
    "radar": {"enabled": "auto", "port": "auto", "max_range_m": 6.0, "hold_seconds": 60.0,
              "floor": []},      # the radar's [x, y] (mm) of the floor test's corners 1-4: positions on the floor
    # BH1750 / TSL2591 on the Pi's I2C pins: the room's light, and the picture's brightness to match
    "light": {"enabled": "auto", "sensor": "auto", "bus": 1, "adapt": True,
              "dark_lux": 1.0, "bright_lux": 100.0, "min_brightness": 0.7},
    # Shelly smart plug for the projector (local network): power, and off at night if asked
    "plug": {"enabled": False, "host": "", "password": "", "poll_seconds": 15,
             "night_off": False, "off_after_minutes": 2.0},
    "floor": {
        "surface": "carpet",  # carpet (default) | hardwood | dark | light | white
    },
    "scene": {
        "name": "koi",         # koi | bubbles | race | trains | bowling | space | piano | bubblewrap | followme
                               # | colorpop | fireflies | paint | lava | moles | learn   (koi-pond scene <name> overrides)
        "playlist": [],        # e.g. ["koi", "bubbles", "trains"]: scenes to rotate through
        "rotate_minutes": 0.0,  # 0 = don't rotate
    },
    "display": {
        "profile": "auto",     # auto | pi4 | pi5 | pi3 | desktop  (sets the defaults below; see hardware.py)
        "width": 960,          # render size; scaled up by the GPU to the projector's mode
        "height": 540,
        "fps": 30,             # the most frames per second to aim for
        "adaptive_fps": True,  # drop to 30/20 fps if the Pi can't keep up, and try again later
        "antialias": False,    # smooth edges on fish, trains, pins (costs a little CPU)
        "outline": False,      # light rims round fish, cars, trains, balls (reads well on dark floors)
        "line_scale": 1.0,     # thicker ripples, rails and markings (2 for wood floors)
        "backdrop": "full",    # "full" scenery, or "minimal": black surround, lit road/track bed only
        "edge_fade": 0.0,       # soften the outer projected rectangle, useful on textured carpet
        "font_bold": False,    # use a heavy sans-serif face for low-contrast floors
        "photometric_compensation": False,  # adapt brightness from the camera's measured light
        # The default ceiling mount is upside down. Set both false for a normal mount.
        "verify_idle_minutes": 0,
        "flip_x": True,
        "flip_y": True,
    },
    "pond": {
        "style": "water",      # "water" (dark teal pond) or "dark" (black: fish swim on your floor)
        "fish": 9,
        "fish_size": 1.0,
        "lily_pads": 5,
        "lotus": True,
        "seed": 0,             # 0 = different pond every start
        "background_brightness": 0.55,  # 1.0 = the original brighter water
        "fish_brightness": 1.2,         # >1 lifts the koi so they pop on the floor
    },
    "camera": {
        "enabled": True,
        "detector": "ai",      # "ai" (IMX500 on-sensor detection) or "motion" (CPU frame differencing)
        "model": "/usr/share/imx500-models/imx500_network_ssd_mobilenetv2_fpnlite_320x320_pp.rpk",
        "yolo": False,         # the model is a YOLO export (tools/gpu/train.py + export.sh)
        "labels": "",          # its labels.txt ("" = labels.txt next to the model)
        "classes": ["person", "cat", "dog", "sports ball", "frisbee", "teddy bear"],
        "threshold": 0.40,
        "keep_threshold": 0.25,  # someone already seen stays while scoring this much, close to where they were
        "fps": 15,
        "process": False,      # run the camera in its own process (another CPU core; crash-proof)
        "motion_threshold": 22,
        "motion_min_cells": 2,
        "motion_hold_seconds": 20.0,  # motion mode: keep someone who stopped moving this long
        # Seen from the ceiling, people "lean" away from the spot under the camera (their heads are
        # nearer it). Put their feet back where they stand, using the camera's height and the lens.
        "feet_fix": True,
        "mount": "auto",       # "auto" (worked out from the calibration) or "wall" (steeply angled projector)
        "height_m": 2.4,       # camera lens to floor, metres (8 ft ceiling ~ 2.4)
        "hfov": 66.0,          # the lens's horizontal field of view, degrees (AI Camera: 66)
        "follow_moves": True,  # notice the camera being knocked and follow it (from the room round the picture)
        "ignore_fixtures": True,  # the picture itself called a cat now and then: not a visitor (people always count)
    },
    "align": {
        # When the floor's been empty a while, blink 12 dots (about 8 s) to check camera and picture
        # still line up; realign by itself if the camera or projector moved
        "enabled": True,
        "every_minutes": 30,
        "empty_seconds": 90,   # the floor has to have been empty this long
        "tolerance": 0.015,    # off by more than this share of the picture's height: realign
    },
    "predict": {
        # The camera's picture is a moment old by the time the pond has drawn it and the projector
        # shows it: draw people where they'll be by then, not where they were
        "enabled": True,
        "display_ms": 0.0,     # how late the projector is; 0 = measured by the alignment check (50 until then)
        "extra_ms": 0.0,       # add (or take off) this much, if effects still trail (or overshoot) a runner
        "max_ms": 200.0,       # never further ahead than this
    },
    "glare": {
        # Black out the bit of picture that would shine on someone's face (glare.py)
        "enabled": True,
        "projector_height_m": 0.0,   # projector lens to floor; 0 = the same as camera.height_m
        "projector_out_m": 0.0,      # how much further toward the picture's middle the projector is than the camera
        "projector_at": [],          # or say outright: [x, y], fractions of the picture ([0.5, -0.1])
    },
    "lidar": {
        # A spinning 2D lidar on the floor at ankle height (RPLIDAR A1/C1, LDROBOT LD06/LD19): exact feet
        "enabled": "auto",
        "model": "auto",       # auto | rplidar | ld06
        "port": "auto",
        "max_range_m": 6.0,
        "floor": [],           # the lidar's [x, y] (mm) of the floor test's corners 1-4; [] = learned from the camera
        "snap": True,          # put the camera's people on the feet the lidar sees
    },
    "calm": {
        # A slower, dimmer, quieter pond, with only the gentle scenes
        "enabled": False,      # (koi-pond calm on|off, or the grown-up menu's C)
        "hours": "",           # every day at these times too, e.g. "6pm-7pm" (winding down for bed)
        "scenes": ["koi", "bubbles", "space", "fireflies", "followme", "paint"],
        "speed": 0.6,          # everything moves at this share of its speed
        "brightness": 0.75,
        "volume": 0.5,
    },
    "learn": {
        # The "find it" game: colours, shapes, letters and numbers, with a voice
        "topics": ["colors", "shapes", "letters", "numbers"],
        "targets": 4,          # things on the floor at once
        "voice": True,         # say the words (espeak-ng; the installer adds it)
        "voice_name": "en-us",
    },
    "phone": {
        # Pond controls on a phone on your home Wi-Fi (koi-pond phone on: shows the link)
        "enabled": False,
        "port": 8780,
    },
    "alerts": {
        # Tell a phone when something needs a grown-up (camera stopped, alignment failing, update rolled back)
        "ntfy": "",            # an ntfy.sh topic: install the ntfy app and subscribe to the same name
        "server": "https://ntfy.sh",
        "every_minutes": 360,  # the same problem at most this often
    },
    "care": {
        # Looking after itself (care.py, checkup.py): alerts about the floor camera and the lenses go
        # through [alerts]; these are the nightly checkup's
        "checkup": "auto",     # when: auto (as night hours begin, else 21:00), a time like "21:30", or off
        "morning": "always",   # the note in the morning: always (quietly when all is well), problems, off
    },
    "play": {
        "favorites": True,     # wake up to the kids' favourite scene after a long rest (play.py)
        "adapt": True,         # games get easier when a child keeps missing, harder as they get better
    },
    "update": {
        "overnight": False,    # update by itself at night (and go back if anything got worse)
    },
    "behaviour": {
        "scare_radius": 190,   # pixels on a 960x540 picture (scaled to the real one)
        "calm_seconds": 2.5,   # stand still this long and the boldest koi come to you
        "flock_seconds": 6.0,  # ...and this many seconds later, every koi has come
        "footstep_spacing": 55,
        "curiosity": 0.5,      # share of koi that come straight away (the rest join over flock_seconds)
    },
    "bubbles": {
        "count": 22,           # bubbles on the floor at once
        "size": 1.0,
        "show_score": True,    # "37 popped" in the corner
    },
    "race": {
        "cars": 6,
        "speed": 1.0,
        "leaderboard": True,
    },
    "trains": {
        "frequency": 1.0,      # 2 = trains twice as often
        "max_cars": 7,
        "speed": 1.0,
    },
    "bowling": {
        "mode": "game",        # "game" = virtual pins + scoring; "spots" = lane + numbered pin dots for real pins
        "lane": "wood",        # "wood" = projected wooden lane; "lines" = just the markings (your floor is the lane)
        "attract": True,       # roll a demo ball now and then when nobody is playing
    },
    "input": {
        "kid_proof": True,     # every key is a toy; grown-ups hold Esc for 3 s for the menu
        "mouse": True,         # the mouse takes part (buttons and wheel do something in each scene)
        "click_next": True,
        "mouse_rotate": 0,     # 0 | 90 | 180 | 270: turn the mouse's directions to match the floor
        "mouse_speed": 1.0,    # pointer speed (SDL's mouse speed scale)
        "cursor": True,        # draw a ring where the mouse is
        "mouse_next_scene": True,  # hold the wheel button down for the next scene
        "idle_seconds": 20.0,  # the mouse stops counting as a visitor after this long untouched
        "effects_per_second": 10.0,  # most key/click effects per second (mashing can't flood it)
        "mute_console": True,  # stop keys reaching the text console behind the pond (Ctrl+Alt+Del etc.)
    },
    "people": {
        "mode": "auto",        # auto (camera tells kids from grown-ups) | kid | adult   (koi-pond mode ...)
        "adult_size": 0.30,    # how big a grown-up looks from the ceiling (fraction of picture height);
                               # `koi-pond teach adult` / `teach kid` measure your room instead
        "adult_fish_size": 1.5,      # koi near a grown-up grow to this size
        "kid_calm_seconds": 1.2,     # koi come to kids after this long still (grown-ups: behaviour.calm_seconds)
        "kid_flock_seconds": 3.0,    # ...and they've all come after this (grown-ups: behaviour.flock_seconds)
    },
    "weather": {
        "enabled": True,       # the grown-ups' weather badge
        "show": "adults",      # "adults" = floats beside grown-ups; "always" = always on the floor
        "place": "auto",       # "auto" (from your internet address), "Portland, Oregon", or "45.52, -122.68"
        "units": "auto",       # auto (US: F + mph) | imperial | metric
        "refresh_minutes": 15,
        "size": 1.0,
    },
    "rest": {
        "after_minutes": 10.0,  # dim and slow down after this long with nobody seen (0 = never)
        "brightness": 0.3,      # how bright while resting
        "fps": 10,              # frame rate while resting
        "night": "19:00-07:00",  # dark then (a key or the mouse still wakes it); "" = no night hours
        "night_wakes": False,   # true: people seen by the camera wake it at night too
    },
    "debug": {
        "overlay": False,      # draw detections + fps on the projection
        "log_detections": False,
    },
    "datalog": {
        "enabled": True,       # JSONL logs in /var/lib/koi-pond/logs (never leaves the Pi)
        "metrics_seconds": 15,
        "detections_hz": 2.0,  # raw detections per second to log (0 = off)
        "detection_floor": 0.15,  # also log detections weaker than camera.threshold, for tuning
        "snapshots": False,    # save a camera image now and then (privacy: off by default)
        "snapshot_minutes": 10.0,
        "snapshot_keep": 300,
        "keep_days": 180,
        "max_mb": 0,           # 0 = auto: 2% of the SD card (200 MB to 4 GB; ~2.5 GB on a 128 GB card)
    },
}

# Allowed values / ranges, checked after loading. Bad values fall back to the default.
CHOICES = {("pond", "style"): ("water", "dark"), ("camera", "detector"): ("ai", "motion"),
           ("display", "profile"): ("auto", "pi4", "pi5", "pi3", "desktop"),
           ("scene", "name"): ("koi", "bubbles", "race", "trains", "bowling", "space", "piano", "bubblewrap",
                               "followme", "colorpop", "fireflies", "paint", "lava", "moles", "learn"),
           ("bowling", "mode"): ("game", "spots"), ("bowling", "lane"): ("wood", "lines"),
           ("floor", "surface"): ("carpet", "hardwood", "dark", "light", "white"),
           ("display", "backdrop"): ("full", "minimal"), ("input", "mouse_rotate"): (0, 90, 180, 270),
           ("people", "mode"): ("auto", "kid", "adult"), ("weather", "show"): ("adults", "always"),
           ("weather", "units"): ("auto", "imperial", "metric"),
           ("light", "sensor"): ("auto", "bh1750", "tsl2591"), ("camera", "mount"): ("auto", "wall"),
           ("lidar", "model"): ("auto", "rplidar", "ld06"), ("care", "morning"): ("always", "problems", "off"),
           ("audio", "background"): ("wired", "speaker", "both"), ("audio", "voice"): ("wired", "speaker", "both"),
           ("audio", "touch"): ("wired", "speaker", "both")}
RANGES = {
    ("display", "verify_idle_minutes"): (0, 1440),
    ("audio", "volume"): (0, 100), ("audio", "sensitivity"): (10, 300), ("audio", "speaker_volume"): (0.0, 2.0),
    ("sensors", "smoothing"): (0.1, 1.), ("sensors", "lead_ms"): (0, 100),
    ("display", "width"): (160, 3840), ("display", "height"): (90, 2160), ("display", "fps"): (5, 60),
    ("pond", "fish"): (0, 40), ("pond", "fish_size"): (0.3, 3.0), ("pond", "lily_pads"): (0, 20),
    ("pond", "background_brightness"): (0.0, 2.0), ("pond", "fish_brightness"): (0.3, 2.0),
    ("camera", "threshold"): (0.05, 0.99), ("camera", "keep_threshold"): (0.05, 0.99), ("camera", "motion_hold_seconds"): (0.0, 600.0), ("camera", "fps"): (1, 30),
    ("behaviour", "curiosity"): (0.0, 1.0), ("behaviour", "calm_seconds"): (0.0, 60.0),
    ("behaviour", "flock_seconds"): (0.0, 120.0),
    ("datalog", "metrics_seconds"): (2, 3600), ("datalog", "detections_hz"): (0.0, 30.0),
    ("datalog", "detection_floor"): (0.0, 0.99), ("datalog", "max_mb"): (0, 100000),
    ("datalog", "keep_days"): (1, 3650), ("datalog", "snapshot_minutes"): (0.5, 1440),
    ("datalog", "snapshot_keep"): (0, 100000),
    ("scene", "rotate_minutes"): (0.0, 1440.0), ("display", "line_scale"): (0.5, 4.0),
    ("radar", "max_range_m"): (0.5, 8.0), ("radar", "hold_seconds"): (0.0, 3600.0),
    ("light", "bus"): (0, 20), ("light", "dark_lux"): (0.01, 1000.0), ("light", "bright_lux"): (0.1, 100000.0),
    ("light", "min_brightness"): (0.3, 1.0),
    ("plug", "poll_seconds"): (5, 3600), ("plug", "off_after_minutes"): (0.0, 240.0),
    ("bubbles", "count"): (0, 80), ("bubbles", "size"): (0.3, 3.0),
    ("race", "cars"): (0, 12), ("race", "speed"): (0.2, 3.0),
    ("trains", "frequency"): (0.1, 10.0), ("trains", "max_cars"): (1, 12), ("trains", "speed"): (0.2, 3.0),
    ("input", "mouse_speed"): (0.1, 5.0), ("input", "idle_seconds"): (1.0, 600.0),
    ("input", "effects_per_second"): (1.0, 60.0), ("people", "adult_size"): (0.02, 3.0),
    ("people", "adult_fish_size"): (1.0, 3.0), ("people", "kid_calm_seconds"): (0.0, 60.0),
    ("people", "kid_flock_seconds"): (0.0, 120.0), ("weather", "refresh_minutes"): (5, 1440),
    ("weather", "size"): (0.4, 3.0),
    ("rest", "after_minutes"): (0.0, 1440.0), ("rest", "brightness"): (0.0, 1.0), ("rest", "fps"): (1, 30),
    ("camera", "height_m"): (1.0, 6.0), ("camera", "hfov"): (30.0, 160.0),
    ("align", "every_minutes"): (2, 1440), ("align", "empty_seconds"): (10, 3600),
    ("align", "tolerance"): (0.003, 0.1),
    ("predict", "display_ms"): (0.0, 500.0), ("predict", "extra_ms"): (-200.0, 300.0), ("predict", "max_ms"): (0.0, 500.0),
    ("glare", "projector_height_m"): (0.0, 6.0), ("glare", "projector_out_m"): (-4.0, 4.0),
    ("lidar", "max_range_m"): (0.5, 12.0),
    ("calm", "speed"): (0.2, 1.0), ("calm", "brightness"): (0.2, 1.0), ("calm", "volume"): (0.0, 1.0),
    ("learn", "targets"): (2, 6), ("phone", "port"): (1024, 65535), ("alerts", "every_minutes"): (1, 10080),
}


# A device's switch: true, false, or "auto" (use it if it's plugged in: detect.py)
SWITCHES = {("radar", "enabled"), ("light", "enabled"), ("lidar", "enabled"), ("audio", "microphone")}


def _coerce(default, v, switch=False):
    """Convert v to the default's type, or raise ValueError."""
    if switch:
        if isinstance(v, bool) or v == "auto":
            return v
        raise ValueError(f"expected true, false or \"auto\", got {v!r}")
    if isinstance(default, bool):
        if isinstance(v, bool):
            return v
    elif isinstance(default, (int, float)):
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            if isinstance(v, float) and not math.isfinite(v):   # TOML allows inf and nan
                raise ValueError(f"expected a number, got {v!r}")
            return type(default)(v)
    elif isinstance(default, str):
        if isinstance(v, str):
            return v
    elif isinstance(default, list):
        if isinstance(v, list):
            return v
        if isinstance(v, str):
            return [v]
    raise ValueError(f"expected {type(default).__name__}, got {v!r}")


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
            try:
                base[k] = _coerce(base[k], v, (path.rstrip("."), k) in SWITCHES)
            except ValueError as e:
                if k in PRIVATE_SETTINGS.get(path.rstrip("."), ()):
                    log.warning("Config %s%s must be a string - using the default", path, k)
                else:
                    log.warning("Config %s%s: %s - using default %r", path, k, e, base[k])


def _validate(cfg):
    for (sec, key), allowed in CHOICES.items():
        if cfg[sec][key] not in allowed:
            log.warning("Config %s.%s = %r is not one of %s - using %r",
                        sec, key, cfg[sec][key], allowed, DEFAULTS[sec][key])
            cfg[sec][key] = DEFAULTS[sec][key]
    for (sec, key), (lo, hi) in RANGES.items():
        v = cfg[sec][key]
        if not lo <= v <= hi:
            fixed = min(hi, max(lo, v))
            fixed = type(v)(math.ceil(fixed) if isinstance(v, int) else fixed)
            log.warning("Config %s.%s = %r is outside %s..%s - using %r", sec, key, v, lo, hi, fixed)
            cfg[sec][key] = fixed
    def number(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

    for dev in ("radar", "lidar"):
        floor = cfg[dev]["floor"]
        ok = isinstance(floor, list) and (not floor or (len(floor) == 4 and all(
            isinstance(c, list) and len(c) == 2 and all(number(v) for v in c) for c in floor)))
        if not ok:
            log.warning("Config %s.floor should be four [x, y] pairs (mm), corners 1-4 - not using it", dev)
            cfg[dev]["floor"] = []
    at = cfg["glare"]["projector_at"]
    if at and not (len(at) == 2 and all(number(v) and -3 <= v <= 4 for v in at)):
        log.warning("Config glare.projector_at should be [x, y] (fractions of the picture) - working it out instead")
        cfg["glare"]["projector_at"] = []
    from .scenes import SCENES as _names
    calm = [s for s in cfg["calm"]["scenes"] if isinstance(s, str) and s in _names]
    if len(calm) != len(cfg["calm"]["scenes"]) or not calm:
        log.warning("Config calm.scenes should name scenes (%s) - using %s", ", ".join(_names),
                    calm or DEFAULTS["calm"]["scenes"])
        cfg["calm"]["scenes"] = calm or list(DEFAULTS["calm"]["scenes"])
    topics = [s for s in cfg["learn"]["topics"] if s in ("colors", "shapes", "letters", "numbers")]
    if len(topics) != len(cfg["learn"]["topics"]) or not topics:
        log.warning("Config learn.topics can be colors, shapes, letters, numbers - using %s",
                    topics or DEFAULTS["learn"]["topics"])
        cfg["learn"]["topics"] = topics or list(DEFAULTS["learn"]["topics"])
    if cfg["light"]["bright_lux"] <= cfg["light"]["dark_lux"]:
        log.warning("Config light.bright_lux must be above light.dark_lux - using the defaults")
        cfg["light"]["dark_lux"], cfg["light"]["bright_lux"] = DEFAULTS["light"]["dark_lux"], DEFAULTS["light"]["bright_lux"]
    from .rest import parse_window

    try:
        parse_window(cfg["rest"]["night"])
    except ValueError as e:
        log.warning("Config %s - no night hours", e)
        cfg["rest"]["night"] = ""
    from .speaker import MAC
    if cfg["audio"]["speaker"] and not MAC.match(cfg["audio"]["speaker"]):
        log.warning("Config audio.speaker should be a Bluetooth address like 12:34:56:78:9A:BC "
                    "(koi-pond speaker pair sets it) - no Bluetooth speaker")
        cfg["audio"]["speaker"] = ""
    if cfg["care"]["checkup"] not in ("auto", "off"):
        from .checkup import parse_time
        try:
            parse_time(cfg["care"]["checkup"])
        except ValueError:
            log.warning("Config care.checkup should be auto, off or a time like 21:00, not %r - using auto",
                        cfg["care"]["checkup"])
            cfg["care"]["checkup"] = "auto"
    try:
        parse_window(cfg["calm"]["hours"])
    except ValueError as e:
        log.warning("Config calm.hours: %s - no calm hours", str(e).replace("rest.night", "calm.hours"))
        cfg["calm"]["hours"] = ""


def _apply(base, over):
    for k, v in over.items():
        if isinstance(v, dict):
            _apply(base[k], v)
        else:
            base[k] = v


def load(path=None):
    """Defaults, then the hardware profile, then the floor surface preset, then the user's file."""
    from . import hardware, surfaces

    path = path or os.environ.get("KOI_CONFIG") or DEFAULT_PATH
    p = Path(path)
    raw = {}
    if p.is_file():
        if tomllib is None:
            log.warning("Python has no tomllib; ignoring %s and using defaults", p)
        else:
            try:
                data = p.read_bytes()
                raw = tomllib.loads(data.decode("utf-8"))
                log.info("Config: %s", p)
                _remember_good(p, data)
            except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
                raw = _last_good(p, e)
    cfg = copy.deepcopy(DEFAULTS)
    # (these two are read before the checks below, so a list or a table here mustn't crash it)
    wanted = (raw.get("display") or {}).get("profile", "auto") if isinstance(raw.get("display"), dict) else "auto"
    profile = wanted if isinstance(wanted, str) and wanted in hardware.PROFILES else hardware.detect()
    _apply(cfg, hardware.PROFILES[profile])
    floor = raw.get("floor") if isinstance(raw.get("floor"), dict) else {}
    surface = floor.get("surface", cfg["floor"]["surface"])
    if not isinstance(surface, str) or surface not in surfaces.SURFACES:
        surface = cfg["floor"]["surface"]
    _apply(cfg, surfaces.SURFACES[surface])
    _merge(cfg, raw)
    _validate(cfg)
    cfg["display"]["profile"] = profile  # record what was actually used
    return cfg


GOOD = "last-good-config.toml"   # in the state folder


def write_private(path, data, *, preserve=False):
    """Atomically save private state. For a sudo config edit, restore the service's access."""
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(data)
        if preserve and path.exists():
            st = path.stat()
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                os.chown(tmp.name, st.st_uid, st.st_gid)
            os.chmod(tmp.name, st.st_mode & 0o777)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def _remember_good(p, data):
    """Keep a copy of the last config that worked: one typo shouldn't undo every setting (a ceiling
    projector's flip_x, say, would turn the picture upside down)."""
    if p.resolve() != Path(DEFAULT_PATH).resolve():
        return   # only the real config (not tests, not --config experiments)
    try:
        sd = state_dir()
        if hasattr(os, "geteuid") and os.geteuid() != sd.stat().st_uid:
            return   # e.g. run by hand as root: leave the copy to the service's own user
        good = sd / GOOD
        if not good.exists() or good.stat().st_mode & 0o077 or good.read_bytes() != data:
            write_private(good, data)
    except OSError:
        pass


def _last_good(p, err):
    try:
        good = state_dir() / GOOD
        if p.resolve() == Path(DEFAULT_PATH).resolve() and good.is_file():
            raw = tomllib.loads(good.read_text("utf-8"))
            log.error("%s has a mistake (%s): using the last settings that worked. Fix it with "
                      "'koi-pond config'.", p, err)
            return raw
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        pass
    log.error("Could not read %s (%s); using defaults. Fix it with 'koi-pond config'.", p, err)
    return {}


def check(path=None):
    """`python3 -m koipond check-config`: 0 = fine, 1 = some settings ignored, 2 = can't be read."""
    path = Path(path or os.environ.get("KOI_CONFIG") or DEFAULT_PATH)
    if tomllib is None:
        return 0
    try:
        tomllib.loads(path.read_bytes().decode("utf-8"))
    except OSError as e:
        print(f"Can't open {path}: {e.strerror}")
        return 2
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        print(f"{path} has a mistake: {e}")
        return 2
    problems = []

    class _Catch(logging.Handler):
        def emit(self, record):
            if record.levelno >= logging.WARNING:
                problems.append(record.getMessage())
    h = _Catch()
    log.addHandler(h)
    log.propagate = False   # (listed once below, not also as a log line)
    try:
        load(path)
    finally:
        log.removeHandler(h)
        log.propagate = True
    for msg in problems:
        print("  - " + msg)
    print("Config OK." if not problems else f"{len(problems)} setting(s) ignored (using their defaults); the rest is fine.")
    return 1 if problems else 0


def _toml_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    return json.dumps(str(v))   # a TOML basic string


def set_value(path, section, key, value):
    """Change one setting in the config file, keeping everything else (comments too) as it is.
    For `koi-pond rest` / `koi-pond night`. Raises ValueError if the result wouldn't read back."""
    path = Path(path)
    try:
        text = path.read_text("utf-8")
    except FileNotFoundError:
        text = ""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    new = f"{key} = {_toml_value(value)}"
    header = re.compile(r"^\s*\[\s*" + re.escape(section) + r"\s*\]\s*(#.*)?$")
    start = next((i for i, ln in enumerate(lines) if header.match(ln)), None)
    if start is None:
        if lines and lines[-1].strip():
            lines.append("\n")
        lines += [f"[{section}]\n", new + "\n"]
    else:
        end = next((i for i in range(start + 1, len(lines)) if re.match(r"^\s*\[", lines[i])), len(lines))
        line = re.compile(r"^(\s*)" + re.escape(key) + r"\s*=\s*(\"(?:[^\"\\]|\\.)*\"|[^#\n]*?)(\s*#.*)?$")
        hit = next((i for i in range(start + 1, end) if line.match(lines[i].rstrip("\n"))), None)
        if hit is not None:
            m = line.match(lines[hit].rstrip("\n"))
            lines[hit] = m.group(1) + new + (m.group(3) or "") + "\n"
        else:
            at = end
            while at > start + 1 and not lines[at - 1].strip():
                at -= 1
            lines.insert(at, new + "\n")
    out = "".join(lines)
    if tomllib is not None:
        try:
            got = tomllib.loads(out)[section][key]
        except (tomllib.TOMLDecodeError, KeyError) as e:
            raise ValueError(f"couldn't change {section}.{key} safely ({e})") from e
        if got != value:
            raise ValueError(f"couldn't change {section}.{key} safely")
    write_private(path, out.encode("utf-8"), preserve=True)


def set_rest(path, what, arg):
    """`koi-pond rest [minutes|off]` and `koi-pond night [22:30-07:00|off]`. Returns a message."""
    from .rest import format_window, parse_window

    if what == "night":
        w = None if arg.strip().lower() in ("off", "none", "") else parse_window(arg)  # (a readable ValueError)
        arg = format_window(w) if w else ""
        set_value(path, "rest", "night", arg)
        return f"Night hours: {arg} (dark then; a key or the mouse wakes it)" if arg else "Night hours: off"
    try:
        minutes = 0.0 if arg in ("off", "never") else float(arg)
    except ValueError:
        minutes = -1.0
    if not 0 <= minutes <= 1440:
        raise ValueError("rest wants minutes between 1 and 1440, or off")
    set_value(path, "rest", "after_minutes", minutes)
    return f"Rests after {minutes:g} min with nobody around" if minutes else "Never rests"


def state_dir():
    sd = os.environ.get("STATE_DIRECTORY", "").split(":")[0]
    p = Path(sd) if sd else Path.home() / ".local" / "state" / "koi-pond"
    p.mkdir(parents=True, exist_ok=True)
    return p
