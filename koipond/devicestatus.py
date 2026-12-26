"""`koi-pond devices [--watch]`: what the radar, lidar, light sensor and smart plug say right now.

The running pond writes $STATE/devices.json every 2 seconds. --watch keeps it on screen, which is
how to read off the radar's coordinates of the floor test's corners for radar.floor: stand on each
numbered corner in turn and note x and y.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path


def describe(data, now=None):
    now = time.time() if now is None else now
    lines = []
    age = now - float(data.get("time", 0))
    if age > 10:
        lines.append(f"(from {age:.0f} s ago: is the pond running?)")
    r = data.get("radar")
    if r is not None:
        state = r.get("error") or ("someone there" if r.get("present") else "nobody")
        lines.append(f"Radar ({r.get('port') or 'no port'}): {state}, {r.get('frames', 0)} frames")
        for i, t in enumerate(r.get("targets") or [], 1):
            lines.append(f"  person {i}: x {t['x_mm']:+5d} mm, y {t['y_mm']:5d} mm, moving {t['speed_cm_s']:+4d} cm/s")
    ld = data.get("lidar")
    if ld is not None:
        mapped = {"config": "placed by lidar.floor", "learned": "knows where the picture is"}.get(
            ld.get("mapped"), f"learning where the picture is ({ld.get('pairs', 0)} sightings so far)")
        state = ld.get("error") or f"{len(ld.get('legs') or [])} leg(s), {mapped}"
        lines.append(f"Lidar ({ld.get('model') or 'no lidar'} on {ld.get('port') or 'no port'}): {state}, "
                     f"{ld.get('sweeps', 0)} sweeps")
        for i, leg in enumerate(ld.get("legs") or [], 1):
            lines.append(f"  leg {i}: x {leg['x_mm']:+5d} mm, y {leg['y_mm']:5d} mm")
    li = data.get("light")
    if li is not None:
        lux = li.get("lux")
        state = li.get("error") or ("waiting for a reading" if lux is None else f"{lux:g} lux")
        lines.append(f"Light ({li.get('sensor') or 'no sensor'}): {state}, "
                     f"picture at {round(100 * float(li.get('brightness', 1)))}%")
    pl = data.get("plug")
    if pl is not None:
        if pl.get("error"):
            state = pl["error"]
        elif pl.get("on") is None:
            state = "not read yet"
        else:
            watts = pl.get("watts")
            state = ("on" if pl["on"] else "off") + ("" if watts is None else f", {watts:g} W")
        lines.append(f"Smart plug: {state}" + (" (switches off for the night)" if pl.get("night_off") else ""))
    if len(lines) == (1 if age > 10 else 0):
        lines.append("No radar, lidar, light sensor or smart plug is turned on (see docs/ROOM.md).")
    return "\n".join(lines)


NAMES = {"radar": "radar", "lidar": "floor lidar", "light": "light sensor", "microphone": "USB microphone",
         "output": "USB speaker (the wired sound)"}


def plugged(data):
    """What the pond found plugged in at its last start (detect.py)."""
    found = data.get("found") or {}
    if not found:
        return ["Plugged in: nothing optional found at the last start."]
    out = ["Plugged in (found at the last start):"]
    for k, v in found.items():
        what = " ".join(map(str, v)) if isinstance(v, list) else str(v)
        out.append(f"  {NAMES.get(k, k)}: {what}")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="koi-pond devices")
    ap.add_argument("--watch", action="store_true", help="keep updating (Ctrl+C to stop)")
    args = ap.parse_args(argv)
    state = Path(os.environ.get("STATE_DIRECTORY") or "/var/lib/koi-pond")
    path = state / "devices.json"
    while True:
        try:
            text = describe(json.loads(path.read_text()))
        except (OSError, ValueError):
            text = "No device status yet: plug a radar, lidar or light sensor in (or set up the smart plug)."
        try:
            text = "\n".join(plugged(json.loads((state / "plugged.json").read_text())) + [text])
        except (OSError, ValueError):
            pass
        if args.watch:
            sys.stdout.write("\033[2J\033[H" + text + "\n")
            sys.stdout.flush()
            try:
                time.sleep(1.0)
            except KeyboardInterrupt:
                return 0
        else:
            print(text)
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
