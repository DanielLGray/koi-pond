"""Guided first-run room setup: focus the camera, line it up with the projection, check colour.

It runs by itself once, on a fresh install (never set up and never calibrated), and again when a
grown-up asks for it with Tab, F1, End on the keyboard (or `koi-pond setup`). It is a bonus, not a
gate: if nobody presses a key within a minute, or the camera is missing, or calibration fails, the
pond starts anyway and setup can be run later. Once it has been offered and passed by (or tried and
failed), it doesn't offer itself again at every restart.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

MARKER = "setup-complete.json"
REQUEST = "setup-request"   # written by the grown-up key sequence: run setup at the next start
DISMISSED = "setup-dismissed"   # offered at first start and passed by: don't offer it at every restart
WAIT_S = 60.0               # how long the service waits for "press any key" before starting the pond


class Skipped(Exception):
    """Nobody started the setup (or the service is stopping)."""


def complete(state: Path) -> bool:
    try:
        data = json.loads((state / MARKER).read_text())
        return data.get("version") == 1 and bool(data.get("calibrated"))
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def due(state: Path) -> bool:
    """Should the service run the guided setup at this start? When a grown-up asked for it, or on a
    fresh install. A pond calibrated before guided setup existed counts as set up."""
    state = Path(state)
    if (state / REQUEST).exists():
        return True
    return (not complete(state) and not (state / "calibration.json").exists()
            and not (state / DISMISSED).exists())


def dismiss(state: Path, why):
    try:
        (Path(state) / DISMISSED).write_text(json.dumps({"why": str(why)[:200], "at": time.time()}) + "\n")
    except OSError:
        pass


def request(state: Path):
    (Path(state) / REQUEST).write_text("1\n")


def clear_request(state: Path):
    try:
        (Path(state) / REQUEST).unlink()
    except FileNotFoundError:
        pass


def run(display, rig, state: Path, calibrate, text, focus=True, color=True, wait=None, ping=None, stop=None):
    """wait: seconds to wait for a key (None = forever, for `koi-pond setup` in a terminal).
    ping: called often (the service's watchdog). stop: returns True when the service is stopping."""
    import pygame
    canvas = display.canvas
    W, H = display.size
    deadline = None if wait is None else time.monotonic() + float(wait)
    while True:
        if ping:
            ping()
        if stop and stop():
            raise Skipped("the pond is stopping")
        left = None if deadline is None else deadline - time.monotonic()
        if left is not None and left <= 0:
            dismiss(state, "nobody pressed a key")
            raise Skipped("nobody pressed a key")
        if any(e.type in (pygame.KEYDOWN, pygame.MOUSEBUTTONDOWN) for e in pygame.event.get()):
            break
        canvas.fill((8, 22, 30))
        text(canvas, "Koi Pond setup", (W // 2, H // 2 - 50), 42)
        text(canvas, "Clear the floor. Setup will focus, align and check projector color.", (W // 2, H // 2 + 10), 24)
        text(canvas, "Press any key to begin", (W // 2, H // 2 + 55), 24)
        if left is not None:
            text(canvas, f"(or the pond starts in {int(left) + 1} s - set it up later with Tab, F1, End)",
                 (W // 2, H // 2 + 95), 20, (150, 170, 175))
        display.present()
        time.sleep(.03)
    try:
        if focus:
            calibrate.focus(display, rig, text, ping=ping, stop=stop)
            if stop and stop():
                raise Skipped("the pond is stopping")
        rms, dots = calibrate.run(display, rig, Path(state) / "calibration.json", text=text, color=color)
    except Skipped:
        raise
    except Exception as e:
        # Tried and failed (someone was there and saw it): don't come back at every restart.
        # Tab, F1, End or `koi-pond setup` try again.
        dismiss(state, e)
        raise
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    tmp = state / (MARKER + ".tmp")
    tmp.write_text(json.dumps({"version": 1, "calibrated": True, "rms_error_px": round(rms, 2),
                               "dots_seen": dots, "created": time.time()}, indent=2))
    tmp.replace(state / MARKER)
    return rms, dots
