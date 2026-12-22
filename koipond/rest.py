"""Resting when nobody's there, night hours, and noticing the projector being switched off.

  awake          the normal pond
  resting        nobody seen and nothing touched for rest.after_minutes: the picture dims and the
                 frame rate drops (rest.fps). A Pi 4 drawing 60 frames a second around the clock
                 runs hot for no one. The scene keeps going, slowly, so it never looks frozen.
  night          inside rest.night ("22:30-07:00"): dark. A key or the mouse wakes it (for
                 rest.after_minutes); people only do if rest.night_wakes is on.
  projector_off  the projector reports itself disconnected: nothing is drawn. When it comes back
                 the pond restarts itself, so the projector gets a fresh video mode.

Anything the camera sees (people, and the pets you've told it to look for), any key and any
mouse movement count as activity. Waking takes a fraction of a second.
"""
from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path

log = logging.getLogger("koipond.rest")

AWAKE, RESTING, NIGHT, OFF = "awake", "resting", "night", "projector_off"
_TZ_SET_OUTSIDE = "TZ" in os.environ   # (then it's someone's deliberate choice: leave it alone)
_tz_link = [None]


def follow_timezone(localtime_link="/etc/localtime"):
    """The time zone can be changed while the pond runs (raspi-config, timedatectl), but the C
    library keeps the zone it read at start-up, so night hours would stay on the old one until a
    restart. Re-read it when /etc/localtime starts pointing somewhere else."""
    if _TZ_SET_OUTSIDE:
        return
    try:
        link = os.readlink(localtime_link)   # e.g. /usr/share/zoneinfo/America/Chicago
    except OSError:
        return
    if link == _tz_link[0]:
        return
    first = _tz_link[0] is None
    _tz_link[0] = link
    zone = link.split("zoneinfo/", 1)[1] if "zoneinfo/" in link else ""
    if zone and hasattr(time, "tzset") and os.environ.get("TZ") != zone:
        os.environ["TZ"] = zone
        time.tzset()
        if not first:
            log.info("Time zone changed to %s", zone)


_TIME = r"(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a|p)?"


def parse_window(text):
    """"22:30-07:00" -> (1350, 420) minutes after midnight; "" -> None. Raises ValueError.
    Also takes "7pm-7am", "7p to 7a", "19-7" and "7:30pm - 6am"."""
    text = (text or "").strip()
    if not text:
        return None
    m = re.fullmatch(_TIME + r"\s*(?:-|\u2013|to)\s*" + _TIME, text.lower())
    if not m:
        raise ValueError(f"rest.night should look like \"19:00-07:00\" (or \"7pm-7am\"), not {text!r}")
    out = []
    for h, mm, ap in (m.groups()[:3], m.groups()[3:]):
        h, mm = int(h), int(mm or 0)
        if ap:
            if not 1 <= h <= 12:
                raise ValueError(f"rest.night has an impossible time: {text!r}")
            h = h % 12 + (12 if ap.startswith("p") else 0)
        if h > 23 or mm > 59:
            raise ValueError(f"rest.night has an impossible time: {text!r}")
        out.append(h * 60 + mm)
    if out[0] == out[1]:
        raise ValueError(f"rest.night starts and ends at the same time: {text!r}")
    return tuple(out)


SKIP_FILE = "night-skip"   # in the state folder: "tonight" (from the CLI) or until when (Unix time)


def next_time_of_day(after, minute):
    """The first moment after `after` (Unix time) when the local clock shows `minute` (after midnight)."""
    lt = time.localtime(after)
    for d in range(3):
        t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + d, minute // 60, minute % 60, 0, 0, 0, -1))
        if t > after:
            return t
    return after + 86400


def format_window(window):
    """(1140, 420) -> "19:00-07:00"."""
    return "-".join(f"{t // 60:02d}:{t % 60:02d}" for t in window)


def in_window(window, minute):
    a, b = window
    return a <= minute < b if a < b else minute >= a or minute < b   # (it can cross midnight)


class Rest:
    # Dimming is slow on purpose: a quick change of the whole picture can look like movement to
    # the camera's motion fallback, which would wake it straight back up.
    FADE_DOWN = 20.0  # seconds to go from full brightness to dark
    FADE_UP = 0.35    # seconds to wake: it should feel instant
    DARK_FPS = 4      # night / projector off: nothing to draw, just keep listening for keys

    def __init__(self, rc, clock_ok=None):
        self.after = float(rc["after_minutes"]) * 60.0
        self.dim = float(rc["brightness"])
        self.rest_fps = int(rc["fps"])
        self.night_wakes = bool(rc["night_wakes"])
        try:
            self.night = parse_window(rc["night"])
        except ValueError as e:
            log.warning("%s - no night hours", e)
            self.night = None
        self.clock_ok = clock_ok or (lambda: True)
        self.state = AWAKE
        self.last_active = None     # monotonic; starts at the first update
        self.woken_at_night = -1e9  # last permitted activity during night hours
        self._wake_saved = -1e9
        self.level = 1.0            # brightness now (eased toward the state's target)
        self.since = 0.0
        self.projector_off = False
        self.night_dark = False     # dark for the night (night hours, not woken) - projector on or not
        self._night = (False, -1e9)   # (answer, when): the clock is read every few seconds, not every frame
        self.skip_until = 0.0         # a grown-up said "not tonight": no night hours until then (Unix time)
        self._sheet = self._k = None

    def is_night(self, wall=None):
        if self.night is None or not self.clock_ok():
            return False   # a Pi that doesn't know the time yet can't tell night from day
        t = time.localtime(time.time() if wall is None else wall)
        return in_window(self.night, t.tm_hour * 60 + t.tm_min)

    def _is_night(self, now, wall):
        if wall is not None:
            return self.is_night(wall)
        if now - self._night[1] >= 5.0 or now < self._night[1]:
            if self.night:
                follow_timezone()
            self._night = (self.is_night(), now)
        return self._night[0]

    def update(self, dt, now, seen_someone, touched, wall=None):
        """now: monotonic seconds. Returns (old_state, new_state) when it changes, else None."""
        first = self.last_active is None
        if first:
            self.last_active = now
        night = self._is_night(now, wall) and (time.time() if wall is None else wall) >= self.skip_until
        hold = self.after if self.after > 0 else 600.0   # how long a wake-up lasts at night
        if touched or (seen_someone and (not night or self.night_wakes)):
            self.last_active = now
            if night:
                self.woken_at_night = now
        self.night_dark = night and now - self.woken_at_night > hold
        if self.projector_off:
            want = OFF
        elif self.night_dark:
            want = NIGHT
        elif self.after > 0 and now - self.last_active > self.after:
            want = RESTING
        else:
            want = AWAKE
        target = {AWAKE: 1.0, RESTING: self.dim, NIGHT: 0.0, OFF: 0.0}[want]
        if want == OFF or first:
            self.level = target  # (no fade on a projector that's off, or when starting at night)
        else:
            rate = dt / (self.FADE_UP if target > self.level else self.FADE_DOWN)
            self.level += max(-rate, min(rate, target - self.level))
        if want != self.state:
            old, self.state, self.since = self.state, want, now
            return old, want
        return None

    def remember_wake(self, path, now, wall=None):
        """A key woke the pond at night: note when (Unix time), so a restart - the projector coming
        back on after the smart plug switched it off restarts the pond - doesn't forget it."""
        # A moving mouse, radar presence or the floor test can refresh this every frame.
        if now - self._wake_saved < min(15.0, (self.after or 600.0) / 4):
            return
        self._wake_saved = now
        try:
            Path(path).write_text(f"{time.time() if wall is None else wall}\n")
        except OSError:
            pass

    def recall_wake(self, path, now, wall=None):
        try:
            t = float(Path(path).read_text().strip())
        except (OSError, ValueError):
            return
        ago = (time.time() if wall is None else wall) - t
        if 0 <= ago < (self.after if self.after > 0 else 600.0):
            self.woken_at_night = now - ago

    def waiting_for_morning(self, state, now):
        """Before HDMI is connected there's no SDL loop yet. Honour skips and recent wakes."""
        if not self.night:
            return False
        try:
            skip = (Path(state) / SKIP_FILE).read_text().strip()
            if skip == "off":  # an explicit resume supersedes a wake saved before the reboot
                return not self.clock_ok() or self._is_night(now, None)
            if skip == "tonight" or float(skip) > time.time():
                return False
        except (OSError, ValueError):
            pass
        if now - self.woken_at_night <= (self.after or 600.0):
            return False
        return not self.clock_ok() or self._is_night(now, None)

    def skip_tonight(self, on=True, wall=None):
        """No night hours until tonight's (or the night now's) end. Returns that time, or 0."""
        wall = time.time() if wall is None else wall
        if not on or not self.night:
            self.skip_until = 0.0
            self.woken_at_night = self._wake_saved = -1e9
        else:
            start = wall if self.is_night(wall) else next_time_of_day(wall, self.night[0])
            self.skip_until = next_time_of_day(start, self.night[1])
        return self.skip_until

    def skipping(self, wall=None):
        return (time.time() if wall is None else wall) < self.skip_until

    def night_ends(self):
        """"07:00" - when tonight's night hours end."""
        return format_window(self.night).split("-")[1] if self.night else ""

    def fps(self, awake_fps):
        if self.state == AWAKE or self.level > self.dim + 0.02:
            return awake_fps                       # (and while fading: smooth)
        if self.dark:
            return min(awake_fps, self.DARK_FPS)
        return min(awake_fps, self.rest_fps)

    @property
    def dark(self):
        return self.state != AWAKE and self.level <= 0.001   # (resting with brightness 0 too)

    def dim_canvas(self, surf):
        """Darken what was drawn to the current brightness (cheap: one multiply blit)."""
        if self.level >= 0.999:
            return
        import pygame

        k = max(0, min(255, int(round(255 * self.level))))
        # A multiply blit from a grey sheet: many times faster than fill(special_flags=MULT),
        # which has no fast path (7 ms a frame at 720p on a PC, more on a Pi)
        sheet = self._sheet
        if sheet is None or sheet.get_size() != surf.get_size():
            sheet = self._sheet = pygame.Surface(surf.get_size(), 0, surf)
            self._k = None
        if self._k != k:
            sheet.fill((k, k, k))
            self._k = k
        surf.blit(sheet, (0, 0), special_flags=pygame.BLEND_RGB_MULT)


class ProjectorWatch:
    """Polls /sys/class/drm/<card>-<connector>/status: "disconnected" when the projector is off."""

    def __init__(self, card, connector, sys_drm="/sys/class/drm", every=2.0, confirm=2):
        self.path = os.path.join(sys_drm, f"card{card}-{connector}", "status")
        self.every = every
        self.confirm = confirm   # readings in a row: a projector changing inputs can blink off for a moment
        self.next = 0.0
        self.connected = True
        self.differ = 0

    def poll(self, now):
        """Returns True/False when the connection changes, else None."""
        if now < self.next:
            return None
        self.next = now + self.every
        try:
            with open(self.path) as f:
                c = f.read().strip() == "connected"
        except OSError:
            return None
        if c == self.connected:
            self.differ = 0
            return None
        self.differ += 1
        if self.differ < self.confirm:
            return None
        self.connected, self.differ = c, 0
        return c


def wait_for_projector(outputs, sleep, should_stop, ping, timeout=None):
    """At start-up with the projector off: wait here (pinging systemd's watchdog) rather than exit
    and be restarted every 5 s all night, writing to the journal each time. Returns the outputs
    once one is connected, or [] if asked to stop."""
    t0 = time.monotonic()
    said = False
    while not should_stop():
        outs = outputs()
        if outs:
            if said:
                log.info("Projector connected")
            return outs
        if not said:
            log.warning("No projector connected (switched off?) - waiting for it")
            said = True
        ping()
        if timeout is not None and time.monotonic() - t0 > timeout:
            return []
        sleep(2.0)
    return []
