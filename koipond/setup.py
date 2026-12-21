"""Guided first-run room setup."""
from __future__ import annotations
import json
import time
from pathlib import Path

MARKER = "setup-complete.json"

def complete(state: Path) -> bool:
    try:
        data = json.loads((state / MARKER).read_text())
        return data.get("version") == 1 and bool(data.get("calibrated"))
    except (OSError, ValueError, TypeError):
        return False

def run(display, rig, state: Path, calibrate, text, focus=True, color=True):
    import pygame
    canvas = display.canvas
    canvas.fill((8, 22, 30))
    text(canvas, "Koi Pond setup", (display.size[0] // 2, display.size[1] // 2 - 50), 42)
    text(canvas, "Clear the floor. Setup will focus, align and check projector color.",
         (display.size[0] // 2, display.size[1] // 2 + 10), 24)
    text(canvas, "Press any key to begin", (display.size[0] // 2, display.size[1] // 2 + 55), 24)
    display.present()
    waiting = True
    while waiting:
        for event in pygame.event.get():
            if event.type in (pygame.KEYDOWN, pygame.MOUSEBUTTONDOWN):
                waiting = False
        time.sleep(.03)
    if focus:
        calibrate.focus(display, rig, text)
    rms, dots = calibrate.run(display, rig, state / "calibration.json", text=text, color=color)
    state.mkdir(parents=True, exist_ok=True)
    tmp = state / (MARKER + ".tmp")
    tmp.write_text(json.dumps({"version": 1, "calibrated": True, "rms_error_px": round(rms, 2),
                               "dots_seen": dots, "created": time.time()}, indent=2))
    tmp.replace(state / MARKER)
    return rms, dots
