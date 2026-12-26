"""Looking after the cameras: telling a grown-up when one needs a hand.

FloorCare watches the low floor camera (the NoIR on its own Pi) from what it sends:

  * gone quiet: its Pi is off or unplugged, or lost the Wi-Fi (10 minutes, while the pond is up)
  * too dark to see legs: the IR light is off or unplugged, or something covers the camera
  * its Pi short of power or too hot (an IR light on the same supply can do that)
  * its clock is off: the pond makes up for it (sensors.ClockFix), but that Pi should get the time
    from the internet

LensWatch notices a smudged or covered lens on either camera: each camera's picture against its own
usual picture in the same conditions (a toddler's fingers find a camera at floor height quickly).

Only fixed words go to the phone (alerts.py), never a camera's name or anything it saw.
"""
from __future__ import annotations

from collections import deque
import json
import logging
import math
import os
import statistics
import time

import numpy as np

log = logging.getLogger("koipond.care")


def _num(v, lo, hi):
    return type(v) in (int, float) and math.isfinite(v) and lo <= v <= hi


# ---------------------------------------------------------------------------------------- lenses
def lens_measure(gray):
    """(detail, contrast, mean) of a picture. detail is the finest scale's share of the edges
    (Laplacian at full size against half size): a smudge or a haze blurs the finest detail away
    first, whatever the picture shows and however bright it is. contrast is the grey levels'
    spread: a lens covered by a hand, a sticker or a toy has next to none."""
    g = np.asarray(gray, dtype=np.float32)
    if g.ndim == 3:
        g = g.mean(axis=2)
    h, w = g.shape[:2]
    s = max(1, w // 320)
    if s > 1:                             # (block means to about 320 wide: cheap, and less noise)
        h2, w2 = h // s * s, w // s * s
        g = g[:h2, :w2].reshape(h2 // s, s, w2 // s, s).mean(axis=(1, 3))
    if min(g.shape) < 8:
        raise ValueError("picture too small")

    def lap(a):
        return float(np.abs(4 * a[1:-1, 1:-1] - a[:-2, 1:-1] - a[2:, 1:-1] - a[1:-1, :-2] - a[1:-1, 2:]).mean())

    h3, w3 = g.shape[0] // 2 * 2, g.shape[1] // 2 * 2
    half = g[:h3, :w3].reshape(h3 // 2, 2, w3 // 2, 2).mean(axis=(1, 3))
    detail = lap(g) / (lap(half) + 0.5)
    return round(detail, 4), round(float(g.std()), 2), round(float(g.mean()), 1)


class LensWatch:
    """Each camera's usual picture (hourly medians over two weeks, by conditions: the scene, how
    bright the room is), against its last two hours. A lens is:

      smudged   the finest detail down to under 65% of usual, or a haze: the contrast under 55%
      blocked   the contrast down to under 35% of usual (or the detail under 40%)

    and clean again once both are back over 80%. Hours while a lens looks smudged or blocked
    don't go into its usual picture. Conditions named "day" (daylight on a low camera: sun and
    cloud change its contrast all day) are judged by their detail only."""
    KEEP_DAYS = 14
    MIN_HOURS = 12          # hourly medians behind the usual picture before judging
    MIN_EACH = 4            # samples in an hour to keep that hour
    RECENT_S = 7200.0
    MIN_RECENT = 8
    SMUDGED, HAZE, BLOCKED, BLOCKED_DETAIL, CLEAN = 0.65, 0.55, 0.35, 0.40, 0.80
    VARIABLE = ("day",)     # conditions whose contrast says nothing about the lens
    SAVE_EVERY = 3600.0

    def __init__(self, path=None):
        self.path = path
        self.hours = {}         # camera -> conditions -> [[hour start, detail, contrast], ...]
        self.cur = {}           # (camera, conditions) -> [hour start, [details], [contrasts]]
        self.recent = {}        # (camera, conditions) -> deque of (wall, detail, contrast)
        self.state = {}         # camera -> "clean" / "smudged" / "blocked"
        self.ratios = {}        # camera -> (detail ratio, contrast ratio) at the last verdict
        self.saved = -math.inf
        self.load()

    def add(self, cam, key, detail, contrast, wall=None):
        if not (_num(detail, 0, 100) and _num(contrast, 0, 255)):
            return
        wall = time.time() if wall is None else wall
        k = (cam, key)
        self.recent.setdefault(k, deque(maxlen=400)).append((wall, float(detail), float(contrast)))
        hour = wall - wall % 3600
        cur = self.cur.get(k)
        if cur is not None and cur[0] != hour:
            self._close(cam, key, cur)
            cur = None
        if cur is None:
            cur = self.cur[k] = [hour, [], []]
        cur[1].append(float(detail))
        cur[2].append(float(contrast))

    def _close(self, cam, key, cur):
        if len(cur[1]) >= self.MIN_EACH and self.state.get(cam, "clean") == "clean":
            rows = self.hours.setdefault(cam, {}).setdefault(key, [])
            rows.append([cur[0], round(statistics.median(cur[1]), 4), round(statistics.median(cur[2]), 2)])
            cutoff = cur[0] - self.KEEP_DAYS * 86400
            rows[:] = [r for r in rows if r[0] >= cutoff][-self.KEEP_DAYS * 24:]

    def verdict(self, cam, wall=None):
        """"clean", "smudged", "blocked", or None (not enough to go on yet)."""
        wall = time.time() if wall is None else wall
        dr, cr = [], []
        for key, rows in self.hours.get(cam, {}).items():
            old = [r for r in rows if r[0] < wall - 86400]      # (not today's: a fresh smudge isn't usual)
            fresh = [r for r in self.recent.get((cam, key), ()) if wall - r[0] <= self.RECENT_S]
            if len(old) < self.MIN_HOURS or len(fresh) < self.MIN_RECENT:
                continue
            # (a high percentile of the hours: a day or two of smudge in the two weeks doesn't
            # lower what "usual" means much)
            usual_d = float(np.percentile([r[1] for r in old], 75))
            usual_c = float(np.percentile([r[2] for r in old], 75))
            if usual_d <= 0 or usual_c <= 0.5:
                continue
            dr.append(statistics.median(r[1] for r in fresh) / usual_d)
            if key not in self.VARIABLE:
                cr.append(statistics.median(r[2] for r in fresh) / usual_c)
        if not dr:
            return self.state.get(cam)
        d, c = statistics.median(dr), (statistics.median(cr) if cr else 1.0)
        self.ratios[cam] = (round(d, 3), round(c, 3))
        was = self.state.get(cam, "clean")
        if c < self.BLOCKED or d < self.BLOCKED_DETAIL:
            now = "blocked"
        elif d < self.SMUDGED or c < self.HAZE:
            now = "smudged"
        elif was != "clean" and (d < self.CLEAN or c < self.CLEAN):
            now = was                       # (not clean again until it's well back)
        else:
            now = "clean"
        self.state[cam] = now
        return now

    def forget(self):
        self.hours, self.cur, self.recent, self.state, self.ratios = {}, {}, {}, {}, {}
        self.save(force=True)

    def health(self):
        return {cam: {"lens": st, **({"detail": self.ratios[cam][0], "contrast": self.ratios[cam][1]}
                                    if cam in self.ratios else {})}
                for cam, st in self.state.items()}

    def save(self, wall=None, force=False):
        wall = time.time() if wall is None else wall
        if self.path is None or (not force and wall - self.saved < self.SAVE_EVERY):
            return
        self.saved = wall
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"hours": self.hours, "state": self.state}))
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("Couldn't save the lenses' usual pictures (%s)", e)

    def load(self):
        if self.path is None:
            return
        try:
            data = json.loads(self.path.read_text())
            hours = data["hours"]
            clean = {}
            for cam, keys in hours.items():
                for key, rows in keys.items():
                    ok = [[float(r[0]), float(r[1]), float(r[2])] for r in rows
                          if len(r) == 3 and all(_num(v, -1, 1e11) for v in r)]
                    if ok:
                        clean.setdefault(str(cam), {})[str(key)] = ok
            self.hours = clean
            self.state = {str(k): v for k, v in data.get("state", {}).items()
                          if v in ("clean", "smudged", "blocked")}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as e:
            log.warning("Couldn't use %s (%s) - learning the lenses' usual pictures again", self.path, e)


# ---------------------------------------------------------------------------------- the floor camera
class FloorCare:
    """What the low floor camera (or cameras) needs, from what they send. Call update() once per
    metrics window; it returns the alerts due: [(kind, text)]."""
    QUIET_S = 600.0         # silent this long, with the pond up this long, while it's awake or resting
    FORGET_S = 3 * 86400.0  # silent for three days: it's been taken away; stop asking
    DARK = 12.0             # its picture's mean grey level: too dark to see legs...
    DARK_S = 300.0          # ...for five minutes
    IR_SHARE = 0.35         # in a dark room, under this share of its usual dark-room picture
    POWER_OF = (2, 4)       # short of power or too hot in 2 of the last 4 windows
    HOT_C = 80.0
    CLOCK_S = 1.0           # its clock off by more than this...
    CLOCK_FOR = 1800.0      # ...or not synced, for half an hour
    SAVE_EVERY = 600.0

    TEXTS = {
        "floor_quiet": "The floor camera has gone quiet for 10 minutes. Is its small Pi plugged in, "
                       "switched on and on the Wi-Fi?",
        "floor_dark": "The floor camera's picture is too dark to see feet. Is the infrared light on and "
                      "plugged in, and is anything covering the camera?",
        "floor_power": "The floor camera's Pi is short of power or too hot, so it's slowing down. If the "
                       "infrared light shares its power supply, give the light its own.",
        "floor_clock": "The floor camera's Pi doesn't have the right time. The pond is making up for it, "
                       "but connect that Pi to the internet (sudo timedatectl set-ntp true).",
    }

    def __init__(self, path=None):
        self.path = path
        self.known = {}         # source -> {"last": wall, "dark": [its picture's level in a dark room]}
        self.dark_since = {}
        self.power = {}         # source -> deque of bools
        self.clock_since = {}
        self.problems = {}      # source -> set of problem kinds now
        self.saved = -math.inf
        self.load()

    def update(self, wall, up_s, heard, care, awake, room_dark):
        """heard: {source: wall time it was last heard from}. care: {source: its latest health
        (sensors.Sensors.care)}. up_s: how long the pond has been running. awake: the pond is
        awake or resting (someone could be playing). room_dark: True/False, or None if unknown."""
        due = []
        for src, at in heard.items():
            info = self.known.setdefault(src, {"last": at, "dark": []})
            info["last"] = max(info["last"], at)
        for src in list(self.known):
            info = self.known[src]
            if wall - info["last"] > self.FORGET_S:
                del self.known[src]
                self.problems.pop(src, None)
                log.info("A floor camera has been quiet for three days: no longer expecting it")
                continue
            now = set()
            silent = wall - info["last"]
            if silent > self.QUIET_S and up_s > self.QUIET_S and awake:
                now.add("floor_quiet")
            h = care.get(src) or {}
            fresh = silent < 30 and isinstance(h, dict)
            light = h.get("light") if fresh else None
            if _num(light, 0, 255):
                usual = statistics.median(info["dark"]) if len(info.get("dark") or []) >= 40 else None
                low = light < self.DARK or (room_dark is True and usual is not None and usual >= 30
                                            and light < self.IR_SHARE * usual)
                if room_dark is True and awake and not low:   # (its usual picture in a dark room)
                    info["dark"] = (info.get("dark") or [])[-199:] + [round(float(light), 1)]
                if low and awake:
                    self.dark_since.setdefault(src, wall)
                    if wall - self.dark_since[src] >= self.DARK_S:
                        now.add("floor_dark")
                else:
                    self.dark_since.pop(src, None)
            if fresh and ("volt" in h or "hot" in h or "temp" in h):
                bad = bool(h.get("volt")) or bool(h.get("hot")) or (_num(h.get("temp"), 0, 150)
                                                                     and h["temp"] >= self.HOT_C)
                q = self.power.setdefault(src, deque(maxlen=self.POWER_OF[1]))
                q.append(bad)
                if sum(q) >= self.POWER_OF[0]:
                    now.add("floor_power")
            fix = h.get("clock_fix") if fresh else None
            off = (_num(fix, -1e6, 1e6) and abs(fix) > self.CLOCK_S) or (fresh and h.get("synced") is False)
            if off:
                self.clock_since.setdefault(src, wall)
                if wall - self.clock_since[src] >= self.CLOCK_FOR:
                    now.add("floor_clock")
            elif fresh:
                self.clock_since.pop(src, None)
            for kind in sorted(now - self.problems.get(src, set())):
                log.warning("Floor camera: %s", kind.replace("floor_", "").replace("_", " "))
            for kind in sorted(now):
                due.append((kind, self.TEXTS[kind]))
            self.problems[src] = now
        self.save(wall)
        return due

    def expected(self):
        return len(self.known)

    def current(self):
        """The problems now, whichever camera has them (no names)."""
        return sorted(set().union(*self.problems.values())) if self.problems else []

    def forget(self):
        self.known, self.problems = {}, {}
        self.dark_since, self.power, self.clock_since = {}, {}, {}
        self.save(force=True)

    def save(self, wall=None, force=False):
        wall = time.time() if wall is None else wall
        if self.path is None or (not force and wall - self.saved < self.SAVE_EVERY):
            return
        self.saved = wall
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"known": self.known}))
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("Couldn't save which floor cameras to expect (%s)", e)

    def load(self):
        if self.path is None:
            return
        try:
            data = json.loads(self.path.read_text())
            for src, info in data["known"].items():
                if isinstance(src, str) and len(src) <= 24 and _num(info.get("last"), 0, 1e11):
                    dark = [float(v) for v in info.get("dark", []) if _num(v, 0, 255)][-200:]
                    self.known[src] = {"last": float(info["last"]), "dark": dark}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            log.warning("Couldn't use %s (%s)", self.path, e)
