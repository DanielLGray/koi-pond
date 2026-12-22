"""Calm mode: a slower, dimmer, quieter pond, with only the gentle scenes.

Some children are overwhelmed by a lot going on (and everyone winds down before bed). Calm mode
slows every scene down (calm.speed), dims the picture (calm.brightness), turns the sound down
(calm.volume) and keeps to calm.scenes (koi, bubbles, space, fireflies, follow-me, paint by default).

On: calm.enabled in the config (always), calm.hours (every day at those times, e.g. "6pm-7pm"),
or by hand - `koi-pond calm on|off|auto`, the grown-up menu's C, or the phone page. By hand wins
until it's set back to auto ("as set up").
"""
from __future__ import annotations

import logging
import time

from .rest import in_window, parse_window

log = logging.getLogger("koipond.calm")

FILE = "calm"       # in the state folder: "on", "off", or "auto" / nothing (as set up)


class Calm:
    def __init__(self, cfg, state=None):
        self.cfg = cfg
        self.state = state
        try:
            self.hours = parse_window(cfg.get("hours", ""))
        except ValueError:
            self.hours = None
        self.override = None          # True / False by hand, None = as set up
        self.read()
        self._clock = (None, -1e9)

    def read(self):
        if self.state is None:
            return
        try:
            what = (self.state / FILE).read_text().strip()
        except OSError:
            what = ""
        self.override = {"on": True, "off": False}.get(what)

    def set(self, what):
        """"on", "off" or "auto". Returns the override now."""
        self.override = {"on": True, "off": False}.get(what)
        if self.state is not None:
            try:
                (self.state / FILE).write_text(("auto" if self.override is None else what) + "\n")
            except OSError as e:
                log.warning("Couldn't save calm mode (%s)", e)
        return self.override

    def scheduled(self, wall=None):
        if self.cfg.get("enabled"):
            return True
        if self.hours is None:
            return False
        t = time.localtime(time.time() if wall is None else wall)
        return in_window(self.hours, t.tm_hour * 60 + t.tm_min)

    def active(self, now=None, wall=None):
        """Calm now? (The clock is read every few seconds, not every frame.)"""
        if self.override is not None:
            return self.override
        if wall is not None or now is None:
            return self.scheduled(wall)
        ans, when = self._clock
        if ans is None or now - when >= 5.0 or now < when:
            ans = self.scheduled()
            self._clock = (ans, now)
        return ans

    def describe(self):
        how = {True: "on (by hand)", False: "off (by hand)"}.get(self.override)
        if how:
            return how
        if self.cfg.get("enabled"):
            return "on (config)"
        if self.hours:
            return f"{self.cfg.get('hours')} every day"
        return "off"
