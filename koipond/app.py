"""Entry points: run the projector scenes, calibrate, or test the camera from a terminal."""
from __future__ import annotations

import json
import logging
import math
import os
import random
import signal
import time

from . import config as config_mod
from . import hardware, live as dashboard
from . import people as people_mod
from . import setup as setup_mod
from .geometry import Mapper
from .inputs import Interaction, input_device_names
from .sdnotify import Notifier
from .sensors import fuse
from .people import POINTER, Kinds, Lesson
from .scenes import EXTRA, SCENES, TITLES, make_scene, next_scene
from .tracker import PeopleTracker, SharedDetections
from .ui import text

log = logging.getLogger("koipond")
CALIBRATION_FILE = "calibration.json"
SCENE_FILE = "scene"  # in the state folder; written by `koi-pond scene <name>`


CAMERA_STALL = 90.0
SETUP_LIMIT_S = 600.0   # the guided setup may block the main loop this long before the watchdog may act
# Left click moves on to the next scene, except in these, where the click is the point: the floor
# test (which shows where each click lands, to check the mouse) and the toddler scenes (pop, bonk,
# paint...). The piano isn't one: left click moves on there too (right click, keys and feet play it).
# Where left click never changes the scene: the floor test (it marks the spot). Everywhere else,
# with input.click_next, left click moves on (right click plays); `koi-pond clicks play` keeps left
# click for playing everywhere.
CLICK_SCENES = ("test",)
_EDGE_CACHE = {}


QUICK_S = 60.0      # `koi-pond update --overnight`'s quick check of the running pond, before and after
FAVORITE_AFTER_S = 1200.0   # resting this long, then someone comes: wake up to their favourite (play.py)
PICKED_HOLD_S = 7200.0      # ...unless a grown-up chose a scene this recently


def apply_edge_fade(surface, fraction):
    """Soften the projection perimeter for carpet spill and hard room edges."""
    fraction = max(0.0, min(0.25, float(fraction or 0)))
    if not fraction:
        return
    import pygame
    size = surface.get_size()
    w, h = size
    key = (size, round(fraction, 3))
    overlay = _EDGE_CACHE.get(key)
    if overlay is None:
        overlay = pygame.Surface(size, pygame.SRCALPHA)
        bands = max(4, min(12, int(fraction * 80)))
        for i in range(bands):
            alpha = int(115 * (bands - i) / bands)
            inset = int(min(w, h) * fraction * i / bands)
            pygame.draw.rect(overlay, (0, 0, 0, alpha), (inset, inset, w - 2 * inset, h - 2 * inset),
                             max(1, int(min(w, h) * fraction / bands)))
        _EDGE_CACHE[key] = overlay
    # Only the border is shaded: blending just those four strips is a quarter of the work of
    # blending the whole (mostly transparent) overlay, every frame
    b = int(min(w, h) * fraction) + 2
    for area in ((0, 0, w, b), (0, h - b, w, b), (0, b, b, h - 2 * b), (w - b, b, b, h - 2 * b)):
        surface.blit(overlay, area[:2], area)


class KeepAlive:
    """Feed systemd's watchdog from a thread while the main thread does something long and blocking
    - but only for limit_s, so that a real hang is still caught (the watchdog acts 2 minutes later)."""

    def __init__(self, notifier, status, limit_s, every=5.0):
        import threading

        self.notifier, self.status, self.limit_s, self.every = notifier, status, float(limit_s), every
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._feed, name="keepalive", daemon=True)

    def _feed(self):
        end = time.monotonic() + self.limit_s
        while time.monotonic() < end:
            self.notifier.send("WATCHDOG=1", f"STATUS={self.status}")
            if self.done.wait(self.every):
                return

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.done.set()
        self.thread.join(timeout=2)
        return False


class Tint:
    """Multiply the whole picture by a colour (the projector's colour balance from calibration,
    photometric dimming). A multiply *blit* from a sheet: fill(special_flags=BLEND_RGB_MULT) has
    no fast path (7.5 ms a frame at 720p on a PC, several times that on a Pi; the blit is 0.3 ms)."""

    def __init__(self):
        self.sheet = None
        self.rgb = None
        self.grid = None

    def configure(self, info, flip):
        import pygame
        self.grid = self.sheet = self.rgb = None
        vals, old = info.get("grid"), info.get("flip", flip)
        if (isinstance(vals, list) and len(vals) == 12 and all(type(v) is int and 216 <= v <= 255 for v in vals)
                and min(vals) < 255 and isinstance(old, (list, tuple)) and len(old) == 2):
            grid = pygame.Surface((4, 3), depth=32)
            for i, v in enumerate(vals):
                grid.set_at((i % 4, i // 4), (v, v, v))
            self.grid = pygame.transform.flip(grid, old[0] != flip[0], old[1] != flip[1])

    def apply(self, surf, rgb):
        rgb = tuple(max(0, min(255, int(round(c)))) for c in rgb)
        if rgb == (255, 255, 255) and self.grid is None:
            return
        import pygame

        if self.sheet is None or self.sheet.get_size() != surf.get_size():
            # smoothscale writes in the source format. The display may be 16 or 24 bit.
            template = self.grid if self.grid is not None else surf
            self.sheet = pygame.Surface(surf.get_size(), 0, template)
            self.rgb = None
        if rgb != self.rgb:
            if self.grid is None:
                self.sheet.fill(rgb)
            else:
                # Fuse static carpet gains and dynamic white balance into the same blit.
                small = self.grid.copy()
                small.fill(rgb, special_flags=pygame.BLEND_RGB_MULT)
                pygame.transform.smoothscale(small, surf.get_size(), self.sheet)
            self.rgb = rgb
        surf.blit(self.sheet, (0, 0), special_flags=pygame.BLEND_RGB_MULT)


def camera_stalled(worker, cc, stamp, status, now=None):
    """A camera thread (Pi 3: no separate process) that hangs can't be restarted from inside: the
    only cure is restarting the program. Only when the worker thinks it's running ("ai"/"motion")
    and results had been arriving - an unplugged camera shows an error status and is retried."""
    if worker is None or cc.get("process") or not stamp or status not in ("ai", "motion"):
        return False
    return (time.monotonic() if now is None else now) - stamp > CAMERA_STALL


def should_mute_console(ic, windowed, headless, driver):
    """Only when drawing straight to the screen (KMS/DRM) from the service. SDL calls that driver
    "KMSDRM" (upper case), though SDL_VIDEODRIVER=kmsdrm selects it."""
    return bool(ic["mute_console"] and ic["kid_proof"] and not windowed and not headless
                and (driver or "").lower() == "kmsdrm")


class DemoVisitors:
    """Fake people for testing without a camera (--demo). Uses the scene's own clock.
    They take turns being a grown-up and a kid (by how big they look to the camera)."""

    def __init__(self, w, h, rng):
        self.w, self.h, self.rng = w, h, rng
        self.unit = min(w, h) / 540.0
        self.v = None
        self.next_at = 3.0
        self.threshold = 0.30   # the app sets this to the kid/grown-up line in use
        self.adult = False

    def points(self, now, dt):
        rng = self.rng
        if self.v is None:
            if now >= self.next_at:
                side = rng.choice("lrtb")
                x = {"l": -40, "r": self.w + 40}.get(side, rng.uniform(0.2, 0.8) * self.w)
                y = {"t": -40, "b": self.h + 40}.get(side, rng.uniform(0.2, 0.8) * self.h)
                tx, ty = rng.uniform(0.3, 0.7) * self.w, rng.uniform(0.3, 0.7) * self.h
                self.adult = not self.adult
                self.v = {"x": x, "y": y, "tx": tx, "ty": ty, "stay": rng.uniform(4, 9), "leaving": False,
                          "size": self.threshold * (rng.uniform(1.3, 1.6) if self.adult else rng.uniform(0.45, 0.7))}
            return []
        v = self.v
        dx, dy = v["tx"] - v["x"], v["ty"] - v["y"]
        d = math.hypot(dx, dy)
        if d > 4:
            step = min(d, 120 * self.unit * dt)
            v["x"] += dx / d * step
            v["y"] += dy / d * step
        elif not v["leaving"]:
            v["stay"] -= dt
            if v["stay"] <= 0:
                v["leaving"] = True
                v["tx"], v["ty"] = rng.choice([(-80, v["y"]), (self.w + 80, v["y"]), (v["x"], self.h + 80)])
        else:
            self.v = None
            self.next_at = now + rng.uniform(3, 8)
            return []
        return [(v["x"], v["y"], 40.0 * self.unit, 0, v["size"])]


def _overlay(surf, people, status, fps, calibrated, scene, now):
    import pygame

    for p in people:
        calm = now - p.still_since >= scene.calm_seconds
        pygame.draw.circle(surf, (90, 255, 140) if calm else (255, 200, 60), (p.x, p.y), p.r, 2)
        size = f" {people_mod.median(p.sizes):.2f}" if p.sizes else ""
        text(surf, f"#{p.pid}" + (f" c{p.cls}" if p.cls else "") + (f" {p.kind}" if p.kind else "") + size,
             (p.x, p.y - p.r - 10), 20)
    text(surf, f"{scene.name} | {fps:4.1f} fps | camera: {status} | "
               f"{'calibrated' if calibrated else 'NOT calibrated'}", (scene.w // 2, 16), 22,
         bold=bool(scene.cfg["display"].get("font_bold")))


def _calibration_info(path):
    try:
        with open(path) as f:
            d = json.load(f)
        return {k: d.get(k) for k in ("created", "rgb_gain", "rms_error_px", "dots_seen", "contrast", "camera_size", "pond_size", "grid", "flip")}
    except (OSError, ValueError, AttributeError):
        return None


def read_scene_file(state):
    try:
        name = (state / SCENE_FILE).read_text().strip()
    except OSError:
        return None
    return name if name in SCENES + EXTRA else None


def write_scene_file(state, name):
    try:
        (state / SCENE_FILE).write_text(name + "\n")
    except OSError as e:
        log.warning("Couldn't remember the scene choice: %s", e)


NIGHT_WOKEN = "night-woken"   # when a key last woke the pond at night (Unix time): survives a restart
DEVICES = "devices.json"       # radar / light / plug, for `koi-pond devices`


def write_device_status(state, radar, light, plug, now, lidar=None):
    data = {"time": round(time.time(), 1)}
    if radar:
        data["radar"] = radar.status(now)
    if lidar:
        data["lidar"] = lidar.status(now)
    if light:
        data["light"] = light.health(now)
    if plug:
        data["plug"] = plug.health(now)
    try:
        # Live coordinates are for the local operator, not every account on the Pi.
        config_mod.write_private(state / DEVICES, json.dumps(data).encode())
    except OSError as e:
        log.debug("Couldn't write the device status: %s", e)


SCENE_ACK = "scene-ack"   # "<scene> ok|refused": how `koi-pond scene` learns what became of its request


def write_scene_ack(state, wanted, ok):
    try:
        tmp = state / (SCENE_ACK + ".tmp")
        tmp.write_text(f"{wanted} {'ok' if ok else 'refused'}\n")
        tmp.replace(state / SCENE_ACK)
    except OSError as e:
        log.warning("Couldn't confirm the scene request: %s", e)


class SceneManager:
    """Owns the current scene: switching (with a short fade), the playlist and logging."""

    FADE = 5.0

    def __init__(self, size, cfg, seed, dlog, first):
        import pygame

        self.size, self.cfg, self.seed, self.dlog = size, cfg, seed, dlog
        sc = cfg["scene"]
        self.playlist = [n for n in sc["playlist"] if n in SCENES]
        self.rotate_s = float(sc["rotate_minutes"]) * 60.0
        self.since = 0.0
        self.unlock = 0
        self.previous = self.canvas = None
        self.fade = 0.0
        self.black = pygame.Surface(size)
        self.black.fill((0, 0, 0))
        self.calm = None        # calm mode: only these scenes
        self.scene = self._build(first, "start")
        self.pending = None
        self.picker = None      # (current, order) -> the next scene of a rotation (play.Play.pick)
        self.picked = -1e9      # when a grown-up (or a child at the keyboard) last chose a scene

    @property
    def selected(self):
        return self.pending[0] if self.pending else self.scene.name

    def _build(self, name, reason):
        t = time.perf_counter()
        scene = make_scene(name, self.size, self.cfg, seed=self.seed)
        ms = round((time.perf_counter() - t) * 1000)
        log.info("Scene: %s (%s, built in %d ms)", name, reason, ms)
        self.dlog.event("scene", name=name, reason=reason, build_ms=ms)
        return scene

    def switch(self, name, reason, force=False):
        """force: a grown-up's choice (calm mode), not the 15-second limit's business."""
        if name not in SCENES + EXTRA or name == self.selected or self.pending:
            return False
        if self.calm and name in SCENES and name not in self.calm and reason != "request":
            return False        # (only the gentle scenes in calm mode - unless a grown-up asks by name)
        if time.monotonic() < self.unlock and not force:
            return False
        if reason in ("input", "request", "left_click", "phone"):
            self.picked = time.monotonic()
        self.previous = self.canvas.copy() if self.canvas is not None else None
        if self.previous is None:
            self.scene = self._build(name, reason)
        else:
            self.pending = (name, reason)
        self.unlock = time.monotonic() + 15
        self.since = 0.0
        self.fade = self.FADE
        return True

    def next(self, reason):
        order = self.calm or self.playlist
        if reason == "playlist" and self.picker is not None:
            # (a rotation: the kids' favourites come round more often)
            return self.switch(self.picker(self.selected, [s for s in order if s in SCENES] or list(SCENES)), reason)
        return self.switch(next_scene(self.selected, order), reason)

    def tick(self, dt):
        self.since += dt
        self.fade = max(0.0, self.fade - dt)
        if self.pending and self.fade <= self.FADE / 2:
            # SDL surface creation stays on the main thread, under the black midpoint.
            self.scene = self._build(*self.pending)
            self.pending = None
        if self.rotate_s > 0 and self.since >= self.rotate_s:
            self.next("playlist")

    def draw_fade(self, surf):
        self.canvas = surf
        if self.fade > 0:
            progress = self.fade / self.FADE
            if progress > .5 and self.previous is not None:
                surf.blit(self.previous, (0, 0))
            self.black.set_alpha(int(255 * (1 - abs(2*progress - 1))))
            surf.blit(self.black, (0, 0))
        else:
            self.previous = None
        remaining = self.unlock - time.monotonic()
        if remaining > 0:
            surf.fill((102, 228, 214), (0, self.size[1]-5, int(self.size[0]*remaining/15), 5))


class FpsGovernor:
    """Aims for the configured frame rate, but steps down (60 -> 30 -> 20 -> 15) when the Pi
    can't keep up, and tries the faster rate again later. Levels divide 60 Hz evenly, so motion
    stays smooth on a 60 Hz projector."""

    LEVELS = (60, 30, 20, 15)

    def __init__(self, max_fps, enabled=True):
        self.levels = sorted({max_fps, *[lv for lv in self.LEVELS if lv < max_fps]}, reverse=True)
        self.i = 0
        self.enabled = enabled
        self.slow = 0.0
        self.fast = 0.0
        self.retry_after = 60.0
        self.reduce_effects = 0.0

    @property
    def fps(self):
        return self.levels[self.i]

    def feed(self, frame_ms, work_ms):
        """Returns (old, new, reason) when the rate changes."""
        if not self.enabled:
            return None
        budget = 1000.0 / self.fps
        if frame_ms > budget * 1.25:
            self.slow += frame_ms / 1000.0
        else:
            self.slow = max(0.0, self.slow - frame_ms / 2000.0)
        self.reduce_effects = 30.0 if self.slow > 1.2 else max(0., self.reduce_effects - frame_ms/1000)
        if self.slow > 4.0 and self.i < len(self.levels) - 1:
            old = self.fps
            self.i += 1
            self.slow = self.fast = 0.0
            return old, self.fps, "too slow"
        if self.i > 0:
            if work_ms < 0.5 * 1000.0 / self.levels[self.i - 1]:
                self.fast += frame_ms / 1000.0
            else:
                self.fast = 0.0
            if self.fast > self.retry_after:
                old = self.fps
                self.i -= 1
                self.fast = 0.0
                self.retry_after = min(self.retry_after * 2, 1800.0)  # back off if it fails again
                return old, self.fps, "headroom"
        return None


class _Window:
    """Per-metrics-window accumulators: people on the floor and the scene's gauges."""

    def __init__(self):
        self.frames = 0
        self.people_sum = 0
        self.people_max = 0
        self.adults_max = 0
        self.kids_max = 0
        self.motion_rejected = 0
        self.g_sum = {}
        self.g_max = {}
        self.g_count = {}

    def add(self, people, scene):
        self.frames += 1
        people = [p for p in people if p.cls != POINTER]   # the mouse isn't a visitor
        self.people_sum += len(people)
        self.people_max = max(self.people_max, len(people))
        self.adults_max = max(self.adults_max, sum(1 for p in people if p.kind == "adult"))
        self.kids_max = max(self.kids_max, sum(1 for p in people if p.kind == "kid"))
        for k, v in scene.gauges().items():
            self.g_count[k] = self.g_count.get(k, 0) + 1
            self.g_sum[k] = self.g_sum.get(k, 0) + v
            self.g_max[k] = max(self.g_max.get(k, v), v)

    def summary(self):
        n = max(1, self.frames)
        return {"people_avg": round(self.people_sum / n, 2), "people_max": self.people_max,
                "adults_max": self.adults_max, "kids_max": self.kids_max,
                "motion_rejected": self.motion_rejected,
                "gauges": {k: {"avg": round(self.g_sum[k] / self.g_count[k], 3), "max": self.g_max[k]}
                           for k in self.g_sum}}


class _Collect(logging.Handler):
    """Holds warnings raised before the data log exists (e.g. config mistakes), to replay them."""

    def __init__(self):
        super().__init__(logging.WARNING)
        self.records = []

    def emit(self, record):
        self.records.append(record)


def _mute_console(state):
    from .console import ConsoleKeyboard

    console = ConsoleKeyboard(state)
    return console if console.mute() else None


def night_hours_apply(args, headless):
    """Not in `koi-pond demo` or `preview` (someone is checking the projector, whatever the time),
    nor in test runs: only when the pond runs for real."""
    return not (getattr(args, "demo", False) or getattr(args, "debug", False) or headless)


def run(args):
    early = _Collect()
    logging.getLogger().addHandler(early)
    try:
        cfg = config_mod.load(args.config)
    finally:
        logging.getLogger().removeHandler(early)
    dc, cc, lc, ic, wc = cfg["display"], cfg["camera"], cfg["datalog"], cfg["input"], cfg["weather"]
    from .ui import set_font_bold
    set_font_bold(dc.get("font_bold", False))
    if args.fps:
        dc["fps"] = args.fps
    size = (int(dc["width"]), int(dc["height"]))
    headless = bool(args.frames)
    state = config_mod.state_dir()

    # Signals first: starting up takes a few seconds on a Pi (camera, scene, fonts), and a
    # `koi-pond scene ...` (SIGUSR2) or `snapshot` (SIGUSR1) in that window would otherwise
    # kill the program - their default action is to terminate. A stop request during start-up
    # is remembered, and the main loop then never starts.
    running = True
    reason = "error"
    flags = {"snapshot": False, "scene_file": False}

    def stop(*_):
        nonlocal running, reason
        running = False
        reason = "signal"

    def flag(name):
        def handler_(*_):
            flags[name] = True
        return handler_

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if hasattr(signal, "SIGUSR1"):
        signal.signal(signal.SIGUSR1, flag("snapshot"))     # koi-pond snapshot
        signal.signal(signal.SIGUSR2, flag("scene_file"))   # koi-pond scene / mode / teach
    if float(ic["mouse_speed"]) != 1.0:  # SDL scales the pointer's movement (must be set before SDL starts)
        os.environ.setdefault("SDL_MOUSE_NORMAL_SPEED_SCALE", str(float(ic["mouse_speed"])))

    from . import datalog
    from .camera import CAM_SIZE
    from .display import Display, DisplayError
    import pygame

    from . import study as study_mod

    # (not with pretend visitors: they'd be mixed into the real data)
    study = None if args.demo else study_mod.apply(cfg, state, state / "logs")
    dlog = datalog.DataLog(lc, state / "logs", enabled=lc["enabled"] and not args.no_log)
    handler = datalog.DataLogHandler(dlog)
    logging.getLogger().addHandler(handler)
    for rec in early.records:
        handler.emit(rec)
    unclean = dlog.begin_session()
    if unclean:
        log.warning("The previous session (%s) didn't shut down cleanly (power cut, crash or kill?)", unclean)
        dlog.event("previous_session_unclean", previous_sid=unclean)

    if people_mod.take_teach_request(state):   # left over from before a restart: it's stale
        log.info("Ignored an old 'koi-pond teach' request")
    first = getattr(args, "scene", None) or read_scene_file(state) or cfg["scene"]["name"]
    if first not in SCENES + EXTRA:
        log.warning("Unknown scene %r - showing the koi pond", first)
        first = "koi"

    worker = None
    display = None
    console = None
    weather = None
    sound = sensors = fusion = drift = None
    walk = walk_lesson = None
    radar = light = plug = lidar = None
    phone = voc = ears = None
    started = False
    from .alerts import Alerts, count_start
    alerts = Alerts(cfg["alerts"], state)
    healthy_at = time.monotonic() + 30.0     # (mark_healthy once it has run this long)
    if night_hours_apply(args, headless):
        starts = count_start(state)
        if starts >= 5:
            log.warning("The pond has started %d times in 10 minutes", starts)
            alerts.send("crash", f"The pond has restarted {starts} times in 10 minutes. "
                        "koi-pond logs shows why.")
    frame = 0
    visitors = 0
    now = 0.0  # the scenes' own clock (sum of frame steps): consistent in live, demo and test runs
    notifier = Notifier()
    try:
        from .display import connected_outputs, will_use_kms
        from .rest import SKIP_FILE, ProjectorWatch, Rest, wait_for_projector
        from .weather import clock_trusted

        rest = Rest(cfg["rest"], clock_ok=clock_trusted)
        rest.recall_wake(state / NIGHT_WOKEN, time.monotonic())
        live = night_hours_apply(args, headless)
        if rest.night and not live:
            rest.night = None
            log.info("Night hours are off for demo / preview / test runs")
        # The projector may have no HDMI signal until the plug restores power after a reboot.
        # Demo, preview and headless runs may read status but must never switch the relay.
        plug_cfg = cfg["plug"] if live else dict(cfg["plug"], night_off=False)
        if plug_cfg["enabled"]:
            if plug_cfg["host"]:
                from .plug import Plug
                plug = Plug(plug_cfg, marker=state / "plug-night-off").start()
            else:
                log.warning("plug.enabled is on but plug.host is empty - no smart plug")

        if will_use_kms(args.windowed, headless) and not connected_outputs():
            # Projector off at start-up: wait here instead of exiting and being restarted every
            # 5 s all night (each restart writing to the journal on the SD card)
            dlog.event("no_display", error="no connected projector - waiting")
            if should_mute_console(ic, args.windowed, headless, "kmsdrm"):
                # Keys typed while we wait would otherwise go to the login prompt (or a shell, if
                # the Pi logs in by itself) - perhaps all night if the projector stays off
                console = _mute_console(state)
            def waiting():
                nonlocal healthy_at
                notifier.send("WATCHDOG=1", "STATUS=waiting for the projector")
                if time.monotonic() >= healthy_at:
                    mark_healthy(state)          # (waiting for the projector is working as it should)
                    healthy_at = float("inf")
                if plug and plug_cfg["night_off"] and (state / "plug-night-off").exists():
                    now = time.monotonic()
                    if not rest.waiting_for_morning(state, now):
                        plug.night(False, now)

            if not wait_for_projector(connected_outputs, time.sleep, lambda: not running, waiting):
                return 0    # stopped while waiting
            time.sleep(3.0)   # give the projector a moment to settle on a video mode
        display = Display(size, windowed=args.windowed, flip_x=dc["flip_x"], flip_y=dc["flip_y"],
                          headless=headless)
        if not headless and not args.demo and cc["enabled"] and not args.no_camera and setup_mod.due(state):
            # First boot (or a grown-up's Tab, F1, End): the guided routine owns the camera and
            # projector for focus, homography and color checks, then the normal loop starts. It's a
            # bonus, not a gate: no camera, nobody pressing a key or a failed calibration must still
            # leave a working pond (a crash here would restart into the same setup, over and over).
            display.close()
            from .calibrate import CameraStuck
            try:
                # (the watchdog is fed from a thread: opening the camera blocks for as long as the
                # IMX500 takes to load its model - minutes, the first time - and calibration runs
                # for half a minute without a break)
                with KeepAlive(notifier, "guided setup", SETUP_LIMIT_S):
                    rms, dots = setup(args, wait=setup_mod.WAIT_S, stop=lambda: not running, service=True)
                dlog.event("setup", ok=True, rms_error_px=round(rms, 2), dots_seen=dots)
            except CameraStuck as e:
                # The camera is wedged inside this process: the pond's own camera couldn't open it.
                # Ending the process frees it; systemd starts the pond again (setup won't come back).
                log.error("%s", e)
                dlog.event("setup", ok=False, error=str(e)[:200])
                alerts.send("camera", "The camera got stuck during setup; the pond restarted to free it.", wait=True)
                reason = "camera_stuck"
                return 1
            except Exception as e:  # noqa: BLE001 - see above
                log.warning("Guided setup didn't finish (%s) - starting the pond. "
                            "Run 'koi-pond setup' (or press Tab, F1, End) to try again.", e)
                dlog.event("setup", ok=False, skipped=isinstance(e, setup_mod.Skipped), error=str(e)[:200])
            if not running:
                return 0
            display = Display(size, windowed=args.windowed, flip_x=dc["flip_x"], flip_y=dc["flip_y"],
                              headless=headless)
        watch = ProjectorWatch(*display.output) if display.output else None
        from .keystone import Keystone
        ks = Keystone(state, size)
        if not ks.square:
            display.set_keystone(ks.matrix())
        ks_edit = None          # squaring up the picture: {"corner", "backup", "last"}
        seed = cfg["pond"]["seed"] or None
        from .effects import Effects
        from .sound import Sound
        effects = Effects()
        tint = Tint()
        # What's plugged in: each optional device set to "auto" is used if it's there (detect.py)
        from . import detect
        found = {}
        if cfg["devices"]["auto"] and not headless and not args.demo:
            try:
                found = detect.scan(cfg, state)
            except Exception as e:  # noqa: BLE001 - finding devices must never stop the pond
                log.warning("Couldn't look for plugged-in devices (%s)", e)
        devwatch = detect.Watch(time.monotonic()) if cfg["devices"]["auto"] and live else None

        def use(value, key):
            return detect.wants(value) is True or (detect.wants(value) == "auto" and key in found)
        if not headless:
            out = cfg["audio"]["output"]
            device = found.get("output") if out == "auto" else (None if out == "default" else out)
            if device and "AUDIODEV" not in os.environ:
                # (the wired sound to a USB speaker: SDL's ALSA output, to that card)
                os.environ["SDL_AUDIODRIVER"], os.environ["AUDIODEV"] = "alsa", device
                log.info("Wired sound: %s", device)
            sound = Sound(cfg["audio"])
            if device and not sound.effects and os.environ.get("AUDIODEV") == device:
                log.warning("Couldn't play sound on %s: the Pi's own sound output instead", device)
                os.environ.pop("AUDIODEV", None)
                os.environ.pop("SDL_AUDIODRIVER", None)
                sound = Sound(cfg["audio"])
            if cfg["audio"]["speaker"] and sound.music:
                # A Bluetooth speaker for the background sounds and the voice (speaker.py)
                from .speaker import Speaker
                sound.speaker = Speaker(cfg["audio"]["speaker"], level=lambda: sound.playing_volume
                                        * float(cfg["audio"]["speaker_volume"])).start()
            from .voice import Voice
            voc = Voice(state / "voice", cfg["learn"]["voice_name"],
                        enabled=bool(cfg["learn"]["voice"] and sound.effects)).start()
            voc.speaker = sound.speaker
            voc.outputs = lambda: sound.outputs("voice")
            from .sound import read_routes
            sound.routes.update(read_routes(state))     # (the phone page's choices, over the config's)
            if sound.speaker is not None:
                try:                                    # (how much later it plays, as measured: hearing.py)
                    sound.speaker.latency = max(0.0, min(1.0, json.loads(
                        (state / "speaker.json").read_text())["latency_ms"] / 1000.0))
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            if use(cfg["audio"]["microphone"], "microphone") and not args.demo:
                # A USB microphone: claps, shouts and singing - never words, nothing kept (hearing.py)
                from .hearing import Ears
                ears = Ears(cfg["audio"]["microphone_device"],
                            sensitivity=float(cfg["audio"]["sensitivity"]) / 100.0).start()

                def quiet_for(seconds, outs):
                    # (the pond's own sound: not something it heard, on the Bluetooth speaker later)
                    late = sound.speaker.latency if sound.speaker is not None and "speaker" in outs else 0.0
                    ears.pond_sound(seconds + late + 0.15)
                sound.on_play = voc.on_play = quiet_for
            if cfg["sensors"]["enabled"]:
                from .sensors import Sensors
                try:
                    sensors = Sensors()
                    sensors.set_keystone(ks)
                    sensors.smoothing = cfg["sensors"]["smoothing"]
                    sensors.lead = cfg["sensors"]["lead_ms"]/1000
                    from .noirmap import NoirMaps
                    sensors.noir_maps = NoirMaps(size, state)     # (its own map for each low camera)
                    sensors.noir_maps.use_keystone(ks)
                    if cfg["sensors"]["fuse"]:
                        from .fusion import Drift, Fusion
                        # (the low camera's legs and the AI Camera's people; its settings learned)
                        fusion = Fusion(size, state / "fusion.json", tune=cfg["sensors"]["tune"])
                        drift = Drift()
                except OSError as exc:
                    log.warning("Optional sensors unavailable: %s", exc)
        # Radar and light sensor: each in its own thread, so a missing or slow one never
        # holds up the picture
        if use(cfg["radar"]["enabled"], "radar"):
            from .radar import Radar
            radar = Radar(dict(cfg["radar"], port=found.get("radar") or cfg["radar"]["port"])).start()
            if cfg["radar"]["floor"]:
                radar.use_keystone(ks)
        if use(cfg["light"]["enabled"], "light"):
            from .lightsensor import LightSensor
            light = LightSensor(dict(cfg["light"], sensor=found.get("light") or cfg["light"]["sensor"])).start()
        if use(cfg["lidar"]["enabled"], "lidar"):
            from .lidar import Lidar
            port, model = found.get("lidar") or (cfg["lidar"]["port"], cfg["lidar"]["model"])
            lidar = Lidar(dict(cfg["lidar"], port=port, model=model), size, state / "lidar.json").start()
            lidar.fit.use_keystone(ks)
        if not headless and (state / DEVICES).exists():
            # Clear old positions even when the last device was disabled in the config.
            write_device_status(state, radar, light, plug, time.monotonic(), lidar)
        last_status = 0.0
        scenes = SceneManager(size, cfg, seed, dlog, first)
        # Looking after itself: the floor camera and the lenses (care.py), the nightly checkup
        # (checkup.py) with the learned settings' safety net (safety.py), and what the kids enjoy
        # (play.py). Not with pretend visitors: they'd be taken for real ones.
        from .care import FloorCare, LensWatch
        from .checkup import Checkup
        from .play import GAMES, Play
        from .safety import Safety
        care_on = not args.demo
        floor_care = FloorCare(state / "care.json") if sensors is not None and care_on else None
        lenses = LensWatch(state / "lenses.json") if care_on else None
        checkup = Checkup(state, cfg["care"], rest.night) if care_on else None
        safety = Safety(state) if care_on and fusion is not None else None
        play = Play(state / "play.json", cfg["play"]) if care_on else Play(None, {"favorites": False, "adapt": False})
        play_rng = random.Random(seed)
        scenes.picker = lambda current, order: play.pick(current, order, play_rng)
        play_scene, play_counts, play_total = None, {}, 0
        lens_state = {}             # camera -> the lens's state, as last logged
        floor_state = []            # the floor camera's problems, as last logged
        quick = None                # `koi-pond update --overnight`'s quick check, while it runs
        started_mono = time.monotonic()
        last_mistake_pic, mistake_pics = -1e9, []
        rest_entered = None         # when the pond last went awake / resting / dark (the rest clock)
        care_lines, care_lines_at = {}, -1e9
        speaker_test = None         # `koi-pond speaker test`: say hello once the speaker is connected
        speaker_timer = None        # ...after timing it with the microphone (hearing.SpeakerTimer)
        last_busy = -1e9            # someone seen or something touched (the rest clock): devices restart quietly
        devices_restart_last = None  # (when the pond last restarted for something plugged in: Unix time)
        last_mash_heard = -1e9
        speaker_state = None
        unit = min(size) / 540.0      # the tuning below was done on a 960x540 picture
        tracker = PeopleTracker(match_dist=170.0 * unit, still_speed=40.0 * unit,
                                hold_still=float(cc["motion_hold_seconds"]), area=size)
        tracker.paths = bool(study)
        shared = SharedDetections()
        cal_path = state / CALIBRATION_FILE
        flip = (dc["flip_x"], dc["flip_y"])
        mapper = Mapper.load(cal_path, CAM_SIZE, size, flip=flip)
        from .alignment import Check
        check = Check(mapper, dc["verify_idle_minutes"], time.monotonic())
        info = (_calibration_info(cal_path) or {}) if mapper.calibrated else {}
        gain = info.get("rgb_gain")
        if dc["photometric_compensation"]:
            tint.configure(info, flip)
        if not (isinstance(gain, list) and len(gain) == 3 and all(type(v) is int and 190 <= v <= 255 for v in gain)):
            gain = None

        if cc["enabled"] and not args.no_camera and not args.demo and not headless:
            from .camera import CameraProcess, CameraWorker

            kind = CameraProcess if cc["process"] else CameraWorker
            # (photometric_compensation is a display setting, but the camera measures it)
            wcc = dict(cc, photometric_compensation=bool(dc.get("photometric_compensation")))
            worker = kind(wcc, mapper, shared, cfg["debug"]["log_detections"], dlog=dlog, dcfg=lc)
            worker.start()
        # The NoIR referees the AI Camera's threshold for people, for this room and its light (referee.py)
        referee = sent_threshold = None
        if fusion is not None and cfg["sensors"]["tune"] and worker is not None and cc["detector"] == "ai":
            from .referee import Referee
            referee = Referee(float(cc["threshold"]), state / "referee.json")
        # Checking, when the floor is empty, that camera and picture still line up (aligncheck.py)
        align = None
        if worker is not None and cfg["align"]["enabled"]:
            from .aligncheck import AlignCheck
            align = AlignCheck(worker.check, shared, mapper, size, cfg["align"], cal_path)
        demo = DemoVisitors(size[0], size[1], random.Random(seed)) if args.demo else None
        debug = bool(cfg["debug"]["overlay"] or args.debug)
        from .calm import Calm
        from .camera import BODY
        from .glare import GlareShield
        from .lag import Lag
        glare = GlareShield(cfg["glare"], cc, mapper, size) if cfg["glare"]["enabled"] else None
        lag = Lag(cfg["predict"], state)
        predicting = bool(cfg["predict"]["enabled"] and worker is not None)
        calm = Calm(cfg["calm"], state)
        calm_on = calm_move = False
        calm_level = 1.0        # brightness, eased toward calm.brightness / 1
        quiet = False
        if cfg["phone"]["enabled"]:
            from .phone import PhoneServer
            phone = PhoneServer(state, cfg["phone"]["port"], SCENES, TITLES).start()
        last_phone_status = 0.0
        align_alerted = False

        # Keyboard, mouse, kids and grown-ups, the weather badge
        inter = Interaction(size, cfg, random.Random(seed), unit, display.to_canvas)
        if not args.windowed:
            pygame.mouse.set_visible(False)   # we draw our own pointer
        if console is None and should_mute_console(ic, args.windowed, headless, pygame.display.get_driver()):
            console = _mute_console(state)
        # Sizes are learned per detector, and a model trained on the PC (camera.yolo) draws its boxes
        # differently from the stock one: it keeps its own ("yolo"), so teaching one doesn't skew the other
        size_key = (lambda k: "yolo" if k == "ai" and cc.get("yolo") else k)
        kinds = Kinds(cfg["people"], state, size_key(cc["detector"]) if worker else "none")
        lesson = None
        badge = None
        if wc["enabled"]:
            from .badge import WeatherBadge
            from .weather import WeatherService

            badge = WeatherBadge(size, wc, unit)
            weather = WeatherService(wc, state, dlog)
            if not headless:
                weather.start()
        devices = input_device_names()
        dlog.event("session_start", **datalog.session_info(cfg, {
            "display": {"driver": pygame.display.get_driver(), "output": list(display.screen.get_size()),
                        "canvas": list(size), "mode": display.mode},
            "calibration": _calibration_info(cal_path),
            "camera": "off" if worker is None else cc["detector"],
            "scene": scenes.scene.name, "demo": bool(demo), "headless": headless,
            "profile": dc["profile"], "ram_mb": hardware.ram_mb(),
            "camera_mode": None if worker is None else ("process" if cc["process"] else "thread"),
            "people_mode": kinds.mode, "adult_threshold": round(kinds.threshold, 4),
            "console_muted": console is not None, "weather": bool(weather),
            "study": study, "input_devices": devices,
            "glare": bool(glare), "predict": predicting, "lidar": bool(lidar), "phone": bool(phone),
            "keystone": not ks.square, "calm": calm.describe(), "alerts": alerts.on,
        }))
        if study:
            log.info("%s", study_mod.describe(study))
        started = True

        clock = pygame.time.Clock()
        governor = FpsGovernor(int(dc["fps"]), bool(dc["adaptive_fps"]) and not headless)
        fps = governor.fps
        body_points = {}
        last_stamp = 0.0
        frames = datalog.FrameStats()
        health = datalog.Health()
        last_devices = time.monotonic()
        last_visit_pic = -1e9
        known = set()
        window = _Window()
        metrics_every = float(lc["metrics_seconds"])
        last_metrics = last_poll = time.monotonic()
        next_status = last_poll
        last_inferences = 0
        status_start = last_poll
        prev_cam = dict(shared.counters)
        prev_counters = dict(scenes.scene.counters)
        log.info("Running: scene=%s, camera=%s, session %s", scenes.scene.name,
                 "off" if worker is None else cc["detector"], dlog.sid)
        def set_mode(mode, why):
            if kinds.set_mode(mode):
                people_mod.write_mode(state, mode)
                inter.toast.show(people_mod.TITLES[mode], 3.0)
                dlog.event("mode", mode=mode, reason=why)
                log.info("Mode: %s (%s)", mode, why)

        def move_keystone(change):
            """Change the corners (change() does), then move the picture and everything mapped onto it."""
            import numpy as np
            old = ks.matrix()
            if change() is False:
                return False
            new = ks.matrix()
            display.set_keystone(None if ks.square else new)
            M = np.linalg.inv(new) @ old          # old canvas pixels -> new canvas pixels
            H = M @ np.asarray(mapper.H, dtype=np.float64)
            mapper.H = [list(map(float, row)) for row in H / H[2, 2]]
            if worker is not None:
                worker.check.send_homography(mapper.H)
            if sensors is not None:
                sensors.set_keystone(ks)
                if sensors.noir_maps is not None:
                    sensors.noir_maps.reshape(M)
            if radar is not None and cfg["radar"]["floor"]:
                radar.use_keystone(ks)
            if lidar is not None:
                lidar.fit.reshape(M)
            return True

        def keystone(op):
            nonlocal ks_edit
            mono_ = time.monotonic()
            if op == "start":
                if ks_edit is None:
                    ks_edit = {"corner": 0, "backup": [list(c) for c in ks.corners], "last": mono_}
                    inter.keys.keystone = True
                    inter.toast.show("Square up the picture: 1-4 picks a corner, arrows move it", 5.0)
                    dlog.event("keystone", what="start")
                return
            if ks_edit is None:
                return
            ks_edit["last"] = mono_
            if op in ("1", "2", "3", "4"):
                ks_edit["corner"] = int(op) - 1
            elif op in ("up", "down", "left", "right"):
                dx, dy = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}[op]
                if not move_keystone(lambda: ks.nudge(ks_edit["corner"], dx, dy)):
                    inter.toast.show("That corner can't go further", 2.0)
            elif op == "reset":
                move_keystone(ks.reset)
            elif op in ("done", "cancel"):
                if op == "cancel":
                    move_keystone(lambda: setattr(ks, "corners", [list(c) for c in ks_edit["backup"]]))
                ks.save()
                from .aligncheck import save_mapping
                if mapper.calibrated:
                    save_mapping(mapper, cal_path, "keystone")
                inter.keys.keystone = False
                ks_edit = None
                inter.toast.show("Picture kept" if op == "done" else "Picture put back as it was", 3.0)
                dlog.event("keystone", what=op, corners=ks.corners)
                log.info("Keystone %s: %s", "kept" if op == "done" else "undone", ks.describe())

        def set_calm(what, why):
            calm.set(what)
            dlog.event("calm", what=what, reason=why)

        def start_walk(why):
            nonlocal walk, walk_lesson
            if worker is None or not mapper.calibrated:
                inter.toast.show("The walk needs the AI Camera, set up (calibrated)", 5.0)
                log.info("Walk asked for (%s), but the camera isn't running or calibrated", why)
                return
            if walk is not None:
                return
            from .walk import Walk
            if align and align.active:
                align.abort(time.monotonic(), "the setup walk")
            walk = Walk(size, time.monotonic(), say=(voc.say if voc else None),
                        noir_maps=sensors.noir_maps if sensors else None,
                        offset_s=fusion.offset if fusion else 0.0)
            walk_lesson = Lesson("adult", kinds.detector)
            dlog.event("walk", what="start", why=why)
            log.info("Setup walk started (%s)", why)

        def stop_walk(why):
            if walk is not None:
                walk.done = "stopped"
                finish_walk(None)
                log.info("Setup walk stopped (%s)", why)

        def finish_walk(now_):
            """The walk's end: the NoIR's map from its stars, the tuner's settings now, a grown-up's
            size; the report to walk.json, the log, the screen and the voice."""
            nonlocal walk, walk_lesson
            extra = {}
            if walk.done == "finished":
                if sensors is not None and sensors.noir_maps is not None and sensors.noir_maps.walk_pairs:
                    extra["noir_map"] = sensors.noir_maps.finish_walk()
                    if "mapped" in extra["noir_map"].values():
                        dlog.event("low_camera_mapped", cameras=sum(v == "mapped" for v in extra["noir_map"].values()),
                                   how="walk")
                if fusion is not None and fusion.tuner and now_ is not None and fusion.tuner.step(now_, force=True):
                    dlog.event("fusion_tuned", **fusion.settings())
                if walk_lesson is not None:
                    extra["grown_up"] = walk_lesson.finish(state, kinds.detector)
                    kinds.reload()
            if fusion is not None:
                extra["fusion"] = fusion.settings()
            if sensors is not None and sensors.noir_maps is not None:
                sensors.noir_maps.walk_pairs = {}     # (a stopped walk's pairs aren't used)
            rep = walk.report(extra)
            rep["t"] = round(time.time())
            try:
                tmp = state / "walk.json.tmp"
                tmp.write_text(json.dumps(rep, indent=1))
                os.replace(tmp, state / "walk.json")
            except OSError as e:
                log.warning("Couldn't save the walk's report (%s)", e)
            dlog.event("walk", what="end", result=rep["result"], stars=len(rep["stars"]),
                       reached=sum(1 for st in rep["stars"] if st["reached"]),
                       ai_seen=sum(1 for st in rep["stars"] if st["ai_seen"]), noir_stars=rep["noir_stars"],
                       advice=len(rep["advice"]))
            for line in rep["advice"]:
                log.info("Walk: %s", line)
            nothing = rep["advice"] == ["Both cameras saw you everywhere: nothing to change."]
            if walk.done == "finished":
                if voc:
                    voc.say("All done, thank you! " + ("Both cameras saw you everywhere." if nothing else
                                                     "There's something to check: koi pond walk shows what."))
                inter.toast.show("Walk done: " + ("all good" if nothing else "see koi-pond walk"), 8.0)
            walk = walk_lesson = None

        def relearn_noir(why):
            """The NoIR (or a low Brio) moved: learn where the floor is again (noirmap.py)."""
            maps = getattr(sensors, "noir_maps", None) if sensors is not None else None
            sources = maps.relearn() if maps is not None else []
            dlog.event("low_camera_relearn", why=why, cameras=len(sources))
            log.warning("The NoIR no longer lines up with the AI Camera (%s): learning where the floor is "
                        "again from people it sees", why)

        def room_lux():
            """The room's light: the light sensor's, else the AI Camera's own guess (None if neither)."""
            if light:
                info = light.health(time.monotonic())
                if not info.get("error") and isinstance(info.get("lux"), (int, float)):
                    return float(info["lux"])
            return shared.lux if isinstance(shared.lux, (int, float)) else None

        def mistake_evidence(kind_, where):
            """Where the floor camera caught the AI Camera out, in the AI Camera's own pixels (for
            training on the PC: tools/gpu/train.py checks it against the big detector)."""
            if kind_ == "phantom":
                pts = [where]
            else:
                (px, py), (qx, qy) = where
                d = math.hypot(qx - px, qy - py) or 1.0
                ux, uy = (qx - px) / d, (qy - py) / d          # (towards the floor camera)
                reach = math.hypot(*size)
                pts = [(px + ux * t, py + uy * t) for t in
                       (-fusion.past + k * (reach + fusion.past) / 11 for k in range(12))]
                pts = [(x, y) for x, y in pts if -0.1 * size[0] <= x <= 1.1 * size[0] and -0.1 * size[1] <= y <= 1.1 * size[1]]
            out = []
            for x, y in pts:
                cx, cy = mapper.to_camera(x, y)
                if math.isfinite(cx) and math.isfinite(cy):
                    out.append([round(cx, 1), round(cy, 1)])
            return out

        def reload_learned():
            """The safety net put yesterday's learned settings back: use them (and start the
            evidence afresh, or it would walk straight back)."""
            nonlocal referee, sent_threshold
            if fusion is not None and fusion.tuner is not None:
                from .fusion import Tuner
                fusion.tuner = Tuner(fusion, fusion.tuner.path)
            if referee is not None:
                from .referee import Referee
                referee = Referee(referee.base, referee.path)
                sent_threshold = None
            if sensors is not None and sensors.noir_maps is not None:
                sensors.noir_maps.fits.clear()

        LENS_TEXT = {
            ("ai", "smudged"): "The picture from the camera on the projector looks blurry: wipe its lens gently with a "
                               "soft cloth (and check the projector is still in focus).",
            ("ai", "blocked"): "Something seems to be covering the camera on the projector.",
            ("floor", "smudged"): "The floor camera's lens looks smudged (little fingers?): wipe it gently with a soft cloth.",
            ("floor", "blocked"): "Something seems to be covering the floor camera.",
        }

        def look_after(span, wall, mono_, status_, cam_fps, inference_hz, render_fps, sysh, fusion_window):
            """Every metrics window: the lenses, the floor camera, today's numbers, the checkup and
            the morning note."""
            nonlocal floor_state, care_lines_at
            awake_or_resting = rest.state in ("awake", "resting")
            lux = room_lux()
            dark_room = None if lux is None else lux < 15.0
            verdicts = {}
            if lenses is not None:
                for detail, contrast, _mean in shared.take_lens():
                    if awake_or_resting and scene_name() != "test":
                        lenses.add("ai", f"{scene_name()}/{rest.state}/{'dim' if dark_room else 'bright'}",
                                   detail, contrast, wall)
                if sensors is not None:
                    for _src, detail, contrast, lvl in sensors.take_lens():
                        dim = dark_room if dark_room is not None else (lvl is not None and lvl < 60)
                        lenses.add("floor", "ir" if dim else "day", detail, contrast, wall)
                for cam in ("ai", "floor"):
                    v = lenses.verdict(cam, wall)
                    if v is None:
                        continue
                    verdicts[cam] = v
                    if v != lens_state.get(cam, "clean"):
                        dlog.event("lens", camera=cam, state=v, ratios=list(lenses.ratios.get(cam, ())))
                        if v == "clean":
                            log.info("Lens (%s): clean again", cam)
                        else:
                            log.warning("Lens (%s): %s", cam, v)
                    lens_state[cam] = v
                    if v in ("smudged", "blocked"):
                        alerts.send("lens", LENS_TEXT[(cam, v)])
                lenses.save(wall)
            if floor_care is not None:
                for kind_, text_ in floor_care.update(wall, mono_ - started_mono, sensors.heard, sensors.care_report(),
                                                      awake_or_resting, dark_room):
                    alerts.send(kind_, text_)
                now_problems = floor_care.current()
                if now_problems != floor_state:
                    dlog.event("floor_camera", problems=now_problems)
                    floor_state = now_problems
            play.flush(wall)
            if checkup is None:
                return
            restarts = getattr(worker, "restarts", 0) if worker is not None else 0
            if restarts > look_after.restarts:
                checkup.day.count("camera_restarts", restarts - look_after.restarts)
            look_after.restarts = restarts
            bits = sysh.get("throttled", 0)
            checkup.day.window(
                span=span, awake=rest.state == "awake", camera_expected=worker is not None,
                camera_ok=status_ in ("ai", "motion"), cam_fps=cam_fps, inference_hz=inference_hz,
                render_fps=render_fps, temp_c=sysh.get("temp_c"),
                power_bad=bool(sysh.get("undervolt")) or (type(bits) is int and bool(bits & 0x5)),
                floor_expected=bool(floor_care and floor_care.expected()),
                floor_heard=bool(sensors and any(wall - t < 30 for t in sensors.heard.values())),
                floor_problems=floor_care.current() if floor_care else [], fusion=fusion_window, lens=verdicts,
                mic=None if ears is None else ears.state == "listening")
            checkup.save(wall)
            due = checkup.tick(wall)
            if due == "align" and align and mapper.calibrated:
                log.info("Checkup soon: checking the alignment first, once the floor is clear")
                align.check_soon(60.0)
            elif due == "run":
                from . import __version__
                rep = checkup.run(wall, extra={"version": __version__}, safety=safety)
                net = rep.get("learned") or {}
                dlog.event("checkup", ok=rep["ok"], problems=len(rep["problems"]), worse=len(rep["worse"]),
                           rolled_back=bool(net.get("rolled_back")))
                if net.get("rolled_back"):
                    reload_learned()
                care_lines_at = -1e9
            try:
                update = json.loads((state / "update-overnight.json").read_text())
            except (OSError, ValueError):
                update = None
            note = checkup.morning(wall, update)
            if note:
                alerts.send("morning", note[0], priority=note[1])
                dlog.event("checkup_note", ok=note[1] == "low")
        look_after.restarts = getattr(worker, "restarts", 0) if worker is not None else 0

        def scene_name():
            return scenes.scene.name

        def care_summary(wall):
            """The phone page's lines: the last checkup, and what was learned this week."""
            nonlocal care_lines, care_lines_at
            if wall - care_lines_at < 600.0:
                return care_lines
            care_lines_at = wall
            learned = (safety.summary(wall) if safety else []) + play.summary(TITLES)
            rep = checkup.last() if checkup else None
            care_lines = {"learned": learned,
                          "checkup": None if rep is None else {"date": rep["date"], "ok": rep["ok"],
                                                               "lines": rep["problems"] + rep["worse"]}}
            return care_lines

        def act(a):
            """Carry out one action from the keyboard, the mouse or the grown-up menu."""
            nonlocal running, reason, debug
            kind_ = a[0]
            sc = scenes.scene
            if kind_ == "splash":
                sc.splash(a[1], a[2], a[3])
                if sound:
                    sound.effect("splash")
            elif kind_ == "mash":
                sc.mash()
            elif kind_ == "press":
                if ic["click_next"] and a[3] == 1 and sc.name not in CLICK_SCENES and scenes.next("left_click"):
                    write_scene_file(state, scenes.selected)
                    inter.toast.show(TITLES[scenes.selected], 2.0)
                    if sound:
                        sound.effect("scene")
                elif sc.name != "piano" or a[3] != 1 or not ic["click_next"]:   # a blocked scene change shouldn't play a note
                    sc.press(a[1], a[2], a[3])
                    if sound:
                        sound.effect("click")
            elif kind_ == "release":
                sc.release(*a[1:])
            elif kind_ == "scroll":
                sc.scroll(a[1], a[2], a[3])
            elif kind_ in ("next", "scene", "scene_index"):
                if kind_ == "next":
                    changed = scenes.next("input")
                else:
                    changed = scenes.switch(a[1] if kind_ == "scene" else SCENES[a[1]], "input")
                if not changed:
                    return
                write_scene_file(state, scenes.selected)
                inter.toast.show(TITLES[scenes.selected], 2.0)
                if sound:
                    sound.effect("scene")
            elif kind_ == "debug":
                debug = not debug
            elif kind_ == "snapshot":
                flags["snapshot"] = True
            elif kind_ == "quit":
                running, reason = False, "quit"
            elif kind_ == "cycle_mode":
                modes = people_mod.MODES
                set_mode(modes[(modes.index(kinds.mode) + 1) % len(modes)], "menu")
            elif kind_ == "admin_open":
                dlog.event("admin_menu")
            elif kind_ == "setup":
                if worker is None:
                    inter.toast.show("Setup needs the camera", 3.0)
                else:
                    # Restart into the guided setup (the service runs it at start-up when asked)
                    setup_mod.request(state)
                    write_scene_file(state, scenes.selected)
                    running, reason = False, "setup_requested"
            elif kind_ == "night_skip":
                if not rest.night:
                    inter.toast.show("No night hours are set", 3.0)
                else:
                    skip_night(not rest.skipping(), "menu")
            elif kind_ == "calm_toggle":
                set_calm("off" if calm_on else "on", "menu")
            elif kind_ == "keystone":
                keystone(a[1])

        t_start = time.monotonic() if not headless else 0.0
        resumed_night = False

        def skip_night(on, why):
            """Menu L / `koi-pond night skip`: the kids are up late tonight."""
            nonlocal resumed_night
            until = rest.skip_tonight(on)
            resumed_night = not on
            try:
                if resumed_night:
                    (state / NIGHT_WOKEN).unlink(missing_ok=True)
                (state / SKIP_FILE).write_text(f"{until:.0f}\n" if until else "")
            except OSError as e:
                log.warning("Couldn't save the night override: %s", e)
            dlog.event("night_skip", on=bool(until), reason=why)
            end = time.strftime("%H:%M", time.localtime(until)) if until else ""
            inter.toast.show(f"No night hours tonight - back on at {end}" if until else "Night hours back on", 4.0)

        def read_night_skip():
            try:
                what = (state / SKIP_FILE).read_text().strip()
            except OSError:
                return
            if what == "tonight":
                if rest.night:
                    skip_night(True, "request")
            elif what in ("", "off"):
                if live and (what == "off" or rest.skipping()):
                    skip_night(False, "request")
            else:
                try:
                    rest.skip_until = float(what)
                except ValueError:
                    pass

        read_night_skip()
        rest_s = {}
        inputs = {pygame.KEYDOWN, pygame.MOUSEBUTTONDOWN, pygame.MOUSEWHEEL}
        moved = 0.0   # recent mouse movement in pixels, fading: a mouse on a shiny floor can twitch
                      # by itself now and then, but a hand moves it steadily
        last_input = align_warned = -1e9
        poked = False
        notifier.send("READY=1")
        last_ping = -1e9
        while running:
            if study and time.time() >= study["until"]:
                log.info("Study ended. Restarting with normal logging.")
                dlog.event("study_end", days=study.get("days"))
                reason = "study_over"
                break
            if time.monotonic() - last_ping >= 5.0:     # systemd's watchdog: "still drawing"
                last_ping = time.monotonic()
                notifier.send("WATCHDOG=1", f"STATUS={scenes.scene.name}, {fps} fps, {kinds.mode} mode, {rest.state}")
            draw_fps = rest.fps(fps)
            frame_ms = (1000.0 / draw_fps) if headless else float(clock.tick(draw_fps))
            frame_t0 = time.perf_counter()
            dt = min(frame_ms / 1000.0, 0.1)
            # (the scenes step at most 0.1 s at a time, but while dark at 4 fps the clock mustn't
            # fall behind: timeouts and the session's run time are kept by it)
            now += min(frame_ms / 1000.0, 1.0) if rest.dark else dt
            rest_s[rest.state] = rest_s.get(rest.state, 0.0) + frame_ms / 1000.0
            scene = scenes.scene
            touched, poked = poked, False
            resumed_night = False
            moved *= 0.5 ** (frame_ms / 300.0)
            for ev in pygame.event.get():
                if ev.type == pygame.QUIT:
                    running, reason = False, "quit"
                else:
                    if ev.type == pygame.MOUSEMOTION:
                        rel = getattr(ev, "rel", (0, 0))
                        moved += abs(rel[0]) + abs(rel[1])
                    touched = touched or ev.type in inputs or moved > 12
                    for a in inter.handle(ev, now):
                        act(a)
            for a in inter.tick(dt, now):
                act(a)
            if flags["scene_file"]:     # koi-pond scene / mode / teach
                flags["scene_file"] = False
                touched = True          # someone asked for something: let them see it
                wanted = read_scene_file(state)
                if wanted:
                    if not scenes.switch(wanted, "request") and wanted != scenes.selected:
                        write_scene_file(state, scenes.selected)
                    write_scene_ack(state, wanted, scenes.selected == wanted)
                mode = people_mod.read_mode(state)
                if mode:
                    set_mode(mode, "request")
                kinds.reload()   # `koi-pond teach reset` may have cleared what was learned
                read_night_skip()
                calm.read()      # koi-pond calm on|off|auto
                try:             # koi-pond keystone reset
                    if (state / "keystone-request").read_text().strip() == "reset":
                        move_keystone(ks.reset)
                        ks.save()
                        if mapper.calibrated:
                            from .aligncheck import save_mapping
                            save_mapping(mapper, cal_path, "keystone reset")
                        inter.toast.show("Picture corners put back", 3.0)
                    (state / "keystone-request").unlink()
                except FileNotFoundError:
                    pass
                except OSError as e:
                    log.warning("Couldn't read the keystone request (%s)", e)
                try:            # koi-pond walk: two minutes that set the cameras up together
                    asked = (state / "walk-request").read_text().strip()
                    (state / "walk-request").unlink()
                    if asked == "stop":
                        stop_walk("koi-pond walk stop")
                    else:
                        start_walk("koi-pond walk")
                except FileNotFoundError:
                    pass
                except OSError as e:
                    log.warning("Couldn't read the walk request (%s)", e)
                what = people_mod.take_teach_request(state)
                if what and worker is None:
                    inter.toast.show("Teaching kids and grown-ups needs the camera", 4.0)
                    dlog.event("teach", what=what, ok=False, error="camera off")
                elif what:
                    lesson = Lesson(what, kinds.detector)
                    log.info("Learning how big a %s looks", what)
                try:                    # koi-pond checkup now / relearn; update --overnight's quick check
                    if sound is not None:          # koi-pond speaker mode
                        from .sound import read_routes
                        sound.routes.update(read_routes(state))
                    for req in ("checkup-request", "care-relearn", "quickcheck-request", "speaker-test"):
                        path_ = state / req
                        if not path_.exists():
                            continue
                        path_.unlink()
                        if req == "checkup-request" and checkup is not None:
                            from . import __version__
                            rep = checkup.preview(extra={"version": __version__})
                            tmp = state / "checkup-now.json.tmp"
                            tmp.write_text(json.dumps(rep, allow_nan=False))
                            os.replace(tmp, state / "checkup-now.json")
                        elif req == "care-relearn":
                            if lenses is not None:
                                lenses.forget()
                            if floor_care is not None:
                                floor_care.forget()
                            if checkup is not None:
                                checkup.forget()
                            log.info("Forgot what the cameras and the checkups usually look like: learning it again")
                        elif req == "speaker-test":
                            speaker_test = time.monotonic() + 20.0      # (once it's connected: below)
                            if sound is not None and sound.speaker is not None:
                                sound.speaker.timed = False
                        elif req == "quickcheck-request":
                            quick = {"until": time.monotonic() + QUICK_S, "t0": time.monotonic(),
                                     "frames": shared.counters["frames"], "inferences": shared.counters["inferences"]}
                            log.info("Quick check for an update: watching for a minute")
                except OSError as e:
                    log.warning("Couldn't read a request (%s)", e)
                try:                    # koi-pond align: check as soon as the floor is clear
                    (state / "align-request").unlink()
                    if align and mapper.calibrated:
                        align.check_soon(5.0)
                        log.info("Alignment check asked for: it runs once the floor is clear")
                    else:
                        log.warning("Alignment check asked for, but it needs the camera and a calibration")
                except FileNotFoundError:
                    pass
                except OSError as e:
                    log.warning("Couldn't read the alignment request (%s)", e)
            if scenes.scene is not scene:  # switched: start the new scene's counters from zero
                scene = scenes.scene
                prev_counters = {}

            # Who's on the floor this frame?
            if demo or (args.windowed and worker is None):
                if demo:
                    demo.threshold = kinds.threshold
                people = tracker.update(demo.points(now, dt) if demo else [], now)
            else:
                pts, stamp, status, kind = shared.snapshot()
                if camera_stalled(worker, cc, stamp, status):
                    silent = time.monotonic() - stamp
                    log.error("The camera has sent nothing for %.0f s (hung?) - restarting to reset it", silent)
                    dlog.event("camera_stall", silent_s=round(silent, 1), had_frames=True)
                    alerts.send("camera", "The camera stopped sending pictures; the pond restarted to reset it.",
                                wait=True)
                    running, reason = False, "camera_stalled"   # systemd starts us again
                if stamp > last_stamp:
                    last_stamp = stamp
                    kinds.set_detector(size_key(kind))
                    if kind == "motion":
                        n0 = len(pts)
                        pts = [p for p in pts if not scene.self_motion_near(p[0], p[1])
                               and not (badge and badge.covers(p[0], p[1])) and not inter.covers(p[0], p[1])]
                        window.motion_rejected += n0 - len(pts)
                    body_points = {cls: [(p[0], p[1]) for p in pts if p[3] == cls] for cls in (103, 104)}
                    pts = [p for p in pts if p[3] not in (103, 104)]
                    if lesson:
                        lesson.feed(pts)
                    if walk is not None and walk_lesson is not None:
                        walk_lesson.feed(pts)
                    if lidar and cfg["lidar"]["snap"]:
                        pts = lidar.snap(pts, 0.15 * min(size))     # (the lidar sees legs exactly)
                    mono_now = time.monotonic()
                    if fusion is not None and worker is not None:
                        # The low camera's legs at the moment of the AI Camera's picture (both Pis'
                        # clocks agree): people moved sideways onto them, and anyone the AI Camera
                        # missed this time kept where the low camera still sees their legs
                        wall = time.time()
                        at = wall - (mono_now - shared.captured)
                        rays = sensors.rays(at + fusion.offset)
                        if fusion.tuner:
                            fusion.tuner.observe(at, pts, tracker.people, sensors.history(), wall,
                                                 tracker.match_dist)
                        if referee is not None:
                            from .noirmap import zone
                            views = list(sensors.views.values())
                            referee.observe(at, shared.candidates, shared.lux, rays, views, tracker.people,
                                            fusion.side, fusion.past, tracker.match_dist, fusion.unit,
                                            1.0 / max(1.0, float(cc["fps"])),
                                            lambda x, y: any(zone(v, x, y, fusion.past) for v in views))
                            want = referee.threshold(shared.lux)
                            if want != sent_threshold:
                                sent_threshold = want
                                worker.check.set_person_threshold(0.0 if want == referee.base else want)
                            changed = referee.step(now)
                            if changed:
                                dlog.event("camera_tuned", **changed)
                                log.info("Camera: the NoIR says people count from %s", changed)
                            for kind_, where in referee.take_mistakes():
                                # The floor camera caught the AI Camera out: count it, and in a study
                                # with pictures keep the picture now and then, for training on the PC
                                if checkup is not None:
                                    checkup.day.count("mistakes")
                                mistake_pics[:] = [t for t in mistake_pics if mono_now - t < 86400.0]
                                if (study and study.get("pictures") and mono_now - last_mistake_pic >= 120.0
                                        and len(mistake_pics) < 100 and not worker.snapshot_request.is_set()):
                                    cam_pts = mistake_evidence(kind_, where)
                                    if cam_pts:
                                        last_mistake_pic = mono_now
                                        mistake_pics.append(mono_now)
                                        dlog.event("camera_mistake", kind=kind_, cam=cam_pts)
                                        worker.snapshot_request.set(3)
                        extra = fusion.support(tracker.people, pts, rays, now, tracker.match_dist)
                        pts = fusion.correct(pts, rays) + extra
                        if fusion.tuner and fusion.tuner.step(now):
                            dlog.event("fusion_tuned", **fusion.settings())
                            log.info("Two cameras: settings now %s", fusion.settings())
                    lag.camera_result(mono_now)
                    people = tracker.update(pts, now, lag=max(0.0, mono_now - shared.captured))
                    if fusion is not None and worker is not None and sensors.noir_maps is not None:
                        # One child alone and one pair of legs: where the NoIR sees the floor
                        made = sensors.noir_maps.learn(people, at + fusion.offset, BODY)
                        if made:
                            dlog.event("low_camera_mapped", cameras=len(made), how="people")
                    if fusion is not None and fusion.tuner and worker is not None and predicting:
                        # (where it'll draw them, to check against where the NoIR then sees their legs)
                        fusion.tuner.predicted(at, people, lag.ahead(tracker.smoothing_lag(lag.interval)),
                                               float(cfg["predict"]["max_ms"]) / 1000.0, tracker.still_speed)
                    if lidar and worker is not None:
                        # One person alone, walking about: teaches the lidar where the picture is
                        alone = [p for p in people if p.cls in BODY and p.seen == now]
                        if len(alone) == 1 and len(people) == 1 and lidar.learn((alone[0].x, alone[0].y)):
                            dlog.event("lidar_mapped", pairs=len(lidar.fit.pairs))
                else:
                    people = tracker.expire(now)
                if predicting:
                    people = tracker.predict(now, lag.ahead(tracker.smoothing_lag(lag.interval)),
                                             float(cfg["predict"]["max_ms"]) / 1000.0,
                                             gain=fusion.gain if fusion is not None else 1.0)
            kinds.classify(people)
            for p in tracker.departed:
                visitors += 1
                dlog.event("visitor", scene=scene.name, pond=rest.state, **p.summary())
            tracker.departed.clear()
            pv = inter.pointer.visitor()   # the mouse joins in like a person on the floor
            if pv is not None:
                pv.kind = kinds.audience()
                people = people + [pv]
            ms = inter.pointer.take_session()
            if ms:
                dlog.event("mouse", scene=scene.name, **ms)
            for m in inter.keys.events:
                dlog.event("mash", scene=scene.name, **m)
            inter.keys.events.clear()
            if walk is not None and walk.step(time.monotonic(), dt, [p for p in people if p.cls != POINTER],
                                              sensors.rays() if sensors else [], time.time(),
                                              fusion.side if fusion else 0.1 * min(size),
                                              fusion.past if fusion else 0.04 * min(size)):
                finish_walk(now)
            if lesson:
                if lesson.tick(dt):
                    res = lesson.finish(state, kinds.detector)  # the detector actually in use now
                    dlog.event("teach", **res)
                    kinds.reload()
                    who = "grown-up" if res["what"] == "adult" else "kid"
                    inter.toast.show(f"Learned: a {who} looks {res['size']:.2f} tall" if res.get("ok")
                                     else f"Couldn't learn: {res.get('error')}", 6.0)
                    log.info("Lesson: %s", res)
                    lesson = None
                else:
                    who = "GROWN-UP" if lesson.what == "adult" else "KID"
                    inter.toast.show(f"Learning: {who} - walk around under the camera  {int(lesson.left) + 1}s", 1.0)
            scene.audience = kinds.audience()
            scene.pointer = (pv.x, pv.y) if pv is not None else None

            # Resting, night, projector off
            mono = time.monotonic() if not headless else now
            if watch:
                c = watch.poll(mono)
                if c is False:
                    rest.projector_off = True
                    dlog.event("projector", on=False)
                    log.info("Projector switched off (or unplugged)")
                elif c is True:
                    # Restart for a fresh video mode: some projectors stay blank on the old one
                    dlog.event("projector", on=True)
                    log.info("Projector back on - restarting to set the video mode afresh")
                    running, reason = False, "projector_on"
            # Someone there - unless they haven't moved at all for longer than the rest time: that's
            # more likely a coat on a chair the camera takes for a person, or someone asleep
            seen = any(p.cls != POINTER and (rest.after <= 0 or now - p.still_since < rest.after) for p in people)
            # Keep draining camera packets in the dark. Treat them as people for night_wakes,
            # and only play a touch or shake after the floor has actually woken up.
            if sensors:
                seen = sensors.poll(scene, defer=True) or seen
            else:
                scene.hands, scene.feet = [], []
            if time.monotonic() - last_stamp < .3:
                scene.hands = fuse(scene.hands, body_points.get(103, []), 25*unit)
                scene.feet = fuse(scene.feet, body_points.get(104, []), 25*unit)
                seen = seen or bool(scene.hands or scene.feet)
            if radar and radar.present(mono, size):
                seen = True    # (in the room - or on the floor, with radar.floor set)
            if lidar:
                scene.feet.extend(lidar.feet())          # (the piano plays each foot)
                seen = seen or lidar.present()
            woken = rest.woken_at_night
            # (a lesson, or the test pattern while someone up a ladder focuses the projector: stay on)
            # The resume key or command is not a request to wake the floor for another ten minutes.
            wake = (touched and not resumed_night) or lesson is not None or scene.name == "test"
            # What the microphone heard: someone's there (it can wake the pond), and the scene's reactions below
            heard = ears.take() if ears is not None else []
            if ears is not None:
                if sound:
                    sound.heard(ears.level)
                if heard and cfg["audio"]["mic_wakes"]:
                    seen = True
            change = rest.update(dt, mono, seen, wake)
            if seen or touched:
                last_busy = mono
            if devwatch is not None and devwatch.poll(time.monotonic()):
                # Something plugged in or out: restart at a quiet moment to use it (detect.py) - at
                # most every 10 minutes, so a loose plug can't keep the pond restarting
                quiet_now = rest.state != "awake" or mono - last_busy > 60.0
                if devices_restart_last is None:      # (read once: the last restart for this)
                    try:
                        devices_restart_last = float((state / "devices-restart").read_text())
                    except (OSError, ValueError):
                        devices_restart_last = 0.0
                recent = 0.0 <= time.time() - devices_restart_last < 600.0
                if quiet_now and not recent and walk is None and lesson is None and ks_edit is None:
                    try:
                        (state / "devices-restart").write_text(f"{time.time():.0f}\n")
                    except OSError:
                        pass
                    dlog.event("devices_changed")
                    log.info("Restarting to use what was plugged in (or to stop using what was unplugged)")
                    running, reason = False, "devices_changed"
            if rest.woken_at_night != woken:
                rest.remember_wake(state / NIGHT_WOKEN, mono)
            if plug:
                plug.night(rest.night_dark and rest.dark, mono)
                for _, on in plug.take_switches():
                    dlog.event("plug", on=on, night=rest.night_dark)
            if change:
                log.info("Rest: %s -> %s", *change)
                dlog.event("rest", state=change[1], previous=change[0], scene=scene.name)
                if (change[1] == "awake" and change[0] in ("resting", "night") and rest_entered is not None
                        and mono - rest_entered >= FAVORITE_AFTER_S and seen
                        and time.monotonic() - scenes.picked > PICKED_HOLD_S
                        and scenes.selected != "test" and ks_edit is None and walk is None and lesson is None):
                    # Back after a long rest: the kids' favourite, if it's clearly more played (play.py)
                    fav = play.wake_choice(scenes.selected, scenes.calm or [s for s in scenes.playlist if s in SCENES]
                                           or list(SCENES))
                    if fav and scenes.switch(fav, "favorite", force=True):
                        write_scene_file(state, scenes.selected)
                        dlog.event("favorite", scene=fav)
                        log.info("Woke up to a favourite: %s", fav)
                rest_entered = mono
                if change[1] == "night" and (change[0] == "awake" or mono - t_start < 60):
                    # Going dark at the start of the night, or just switched on at night: say why,
                    # so a black floor doesn't look broken
                    inter.toast.show(f"Night hours until {rest.night_ends()} - press a key or move the mouse", 6.0)
            dark = rest.dark   # night / projector off: nothing to work out or draw

            if worker is not None:
                knock = shared.take_camera_moved()   # (not `moved`: that's the mouse)
                if knock:
                    # The camera noticed it was moved and is following (camera.ShiftWatch): keep that
                    # for a restart, and confirm it with dots as soon as the floor is free
                    dlog.event("camera_moved", scene=scene.name, **knock[1])
                    from .aligncheck import save_mapping
                    save_mapping(mapper, cal_path, "camera moved")
                    check.result = {"state": "camera moved"}
                    if align:
                        align.check_soon()
            if touched or pv is not None:
                last_input = mono
            if align:
                # Anyone about? People on the floor (in motion mode the check's own dots look like
                # movement: only other signs count), the radar, hands and feet from the sensors, and
                # anyone using the keyboard or mouse in the last minute (from the sofa, perhaps)
                on_floor = sum(1 for p in people if p.cls != POINTER and not (align.active and p.cls == -1))
                on_floor += bool(radar and radar.present(mono, size)) + bool(scene.hands or scene.feet)
                on_floor += mono - last_input < 60.0
                can_show = not dark and rest.state in ("awake", "resting")
                if align.active and not can_show:
                    align.abort(mono, "the pond went dark")
                elif align.active:
                    res = align.step(mono, on_floor)
                    if res:
                        dlog.event("align_check", scene=scene.name, **{k: v for k, v in res.items() if k != "H"})
                        if checkup is not None:
                            checkup.aligned(res, room_lux())
                        if fusion is not None and drift.checked(res, mono) == "relearn":
                            relearn_noir("the AI Camera checked out fine")
                        if res.get("moved"):
                            align.apply(res["H"], "alignment check")
                            check.result = {"state": "realigned"}
                        if res.get("display_lag_ms") is not None:
                            lag.save_measured(res["display_lag_ms"])
                            log.info("The projector shows a frame %.0f ms after it's handed over (%d dots)",
                                     res["display_lag_ms"], res["lag_samples"])
                        if res.get("ok"):
                            align_alerted = False
                        elif align.failures >= 3 and not align_alerted:
                            align_alerted = True
                            alerts.send("align", "The alignment check keeps failing: the camera can't find the "
                                        "picture. Press Tab, F1, End on the pond's keyboard to set up again.")
                elif not check.active and not check.requested and align.due(
                        mono, on_floor, can_show and not inter.keys.admin.open and scenes.fade <= 0
                        and scene.name != "test" and lesson is None and ks_edit is None and walk is None):
                    # (not over the floor test or a lesson: a grown-up is setting something up)
                    align.start(mono)
                # Checks keep failing (they only run on an empty floor): tell the next person who
                # comes along, at most every 10 minutes
                if align.failures >= 3 and on_floor and not align.active and mono - align_warned >= 600.0:
                    align_warned = mono
                    inter.toast.show("The camera can't find the picture - a grown-up can press Tab, F1, End to set up again", 10.0)

            # Calm mode: the gentle scenes only, slower, dimmer, quieter
            now_calm = calm.active(mono)
            if now_calm != calm_on:
                calm_on = now_calm
                scenes.calm = list(cfg["calm"]["scenes"]) if calm_on else None
                log.info("Calm mode %s (%s)", "on" if calm_on else "off", calm.describe())
                dlog.event("calm_mode", on=calm_on, why=calm.describe())
                calm_move = calm_on        # (to a gentle scene, once - a grown-up may then pick any)
                if not dark:
                    inter.toast.show("Calm mode" if calm_on else "Calm mode off", 3.0)
            if calm_move:
                if scenes.selected in scenes.calm or scenes.selected == "test":
                    calm_move = False
                elif not scenes.pending and scenes.switch(scenes.calm[0], "calm", force=True):
                    write_scene_file(state, scenes.selected)
                    calm_move = False
            want_level = float(cfg["calm"]["brightness"]) if calm_on else 1.0
            calm_level += max(-dt / 4.0, min(dt / 4.0, want_level - calm_level))   # (over a few seconds)
            if sound:
                sound.set_damp(0.0 if quiet else float(cfg["calm"]["volume"]) if calm_on else 1.0)
                if hasattr(scene, "set_volume") and getattr(scene, "_volume", None) != sound.playing_volume:
                    scene.set_volume(sound.playing_volume)       # (the piano's own notes)
                    scene._volume = sound.playing_volume
            if voc:
                voc.volume = sound.playing_volume if sound else 0.0
                voc.tick()
            sp = sound.speaker if sound else None
            if sp is not None and sp.state != speaker_state:
                speaker_state = sp.state
                dlog.event("speaker", state=sp.state)
            if speaker_timer is not None:
                done = speaker_timer.step(time.monotonic())
                if done is not None:
                    speaker_timer = None
                    dlog.event("speaker_timed", **done)
                    if done["latency_ms"] is not None:
                        sp.latency = done["latency_ms"] / 1000.0
                        log.info("The Bluetooth speaker plays %d ms after the wired one", done["latency_ms"])
                    else:
                        log.warning("Couldn't time the Bluetooth speaker (the microphone heard the wired one: %s, "
                                    "the Bluetooth one: %s)", done["wired_heard"], done["speaker_heard"])
                    try:
                        tmp = state / "speaker.json.tmp"
                        tmp.write_text(json.dumps({**done, "t": round(time.time())}))
                        os.replace(tmp, state / "speaker.json")
                    except OSError as e:
                        log.warning("Couldn't keep the speaker's timing (%s)", e)
            elif (speaker_test is not None and ears is not None and ears.state == "listening" and sp is not None
                  and sp.up and not getattr(sp, "timed", False)):
                # First how much later it plays than the wired speaker, with a beep on each
                from .hearing import SpeakerTimer
                from .sound import waveform
                sp.timed = True
                speaker_timer = SpeakerTimer(ears.analyzer, lambda s: waveform(s).play(), sp.play)
            if (speaker_test is not None and speaker_timer is None
                    and ((sp is not None and sp.up) or time.monotonic() > speaker_test)):
                where = "Bluetooth" if sp is not None and sp.up else "wired"
                if voc and voc.enabled:
                    voc.say(f"Hello! This is the koi pond, on the {where} speaker.")
                elif sp is not None and sp.up:
                    import numpy as np
                    t = np.arange(int(0.6 * 22050)) / 22050
                    sp.say(0.2 * np.sin(2 * np.pi * 660 * t) * np.exp(-4 * t))
                log.info("Speaker test: on the %s speaker", where)
                speaker_test = None
            if ks_edit is not None and time.monotonic() - ks_edit["last"] > 180.0:
                keystone("done")         # (left half-way: keep what was done)

            # The phone page: requests queued by its thread, carried out here between frames
            if phone:
                for what, arg in phone.take():
                    dlog.event("phone", action=what, arg=arg)
                    poked = True             # someone's there, doing something: wake up (next frame)
                    if what == "scene":
                        if scenes.switch(arg, "request", force=True):
                            write_scene_file(state, scenes.selected)
                            inter.toast.show(TITLES[scenes.selected], 2.0)
                    elif what == "next":
                        if scenes.next("phone"):
                            write_scene_file(state, scenes.selected)
                            inter.toast.show(TITLES[scenes.selected], 2.0)
                    elif what == "calm":
                        set_calm(arg, "phone")
                    elif what == "mode":
                        set_mode(arg, "phone")
                    elif what == "night":
                        if rest.night:
                            skip_night(arg == "skip", "phone")
                    elif what == "quiet":
                        quiet = arg == "on"
                        inter.toast.show("Quiet" if quiet else "Sound on", 2.0)
                    elif what == "align":
                        if align and mapper.calibrated:
                            align.check_soon(5.0)
                            inter.toast.show("Checking the alignment once the floor is clear", 3.0)
                    elif what == "keystone":
                        keystone(arg)
                    elif what == "walk":
                        if arg == "stop":
                            stop_walk("phone")
                        else:
                            start_walk("phone")
                    elif what == "route" and sound is not None:
                        kind_, where = arg.split(":")
                        sound.set_route(kind_, where)
                        from .sound import write_routes
                        write_routes(state, sound.routes)
                        inter.toast.show(f"{kind_.capitalize()} sounds: "
                                         + {"wired": "wired speaker", "speaker": "Bluetooth speaker",
                                            "both": "both speakers"}[where], 3.0)
                if mono - last_phone_status >= 1.0:
                    last_phone_status = mono
                    lastcheck = align.last if align else None
                    phone.status = {
                        "scene": scenes.selected, "scenes": list(SCENES), "calm": calm_on,
                        "calm_how": calm.describe(), "mode": kinds.mode, "rest": rest.state, "fps": fps,
                        "people": sum(1 for p in people if p.cls != POINTER), "quiet": quiet,
                        "camera": "off" if worker is None else shared.snapshot()[2],
                        "lag_ms": round(lag.display * 1000) if worker is not None else None,
                        "alignment": None if not lastcheck else ("ok" if lastcheck.get("ok") else "failed"),
                        "keystone_editing": ks_edit is not None, "night_skipped": rest.skipping(),
                        "speaker": sound.speaker.state if sound and sound.speaker else None,
                        "routes": dict(sound.routes) if sound and sound.speaker else None,
                        "mic": None if ears is None else (ears.state if ears.state != "listening" or not ears.last_event
                                                          else f"listening (last heard: {ears.last_event})"),
                        **care_summary(time.time()),
                    }
            scene.calm = calm_on

            t0 = time.perf_counter()
            if not dark:
                if sensors and rest.state == "awake":
                    if fusion is not None:
                        sensors.place(people, fusion)     # (touches under the foot that made them)
                    sensors.dispatch(scene)
                # (the music fades out while resting: nobody's been around for a while)
                scene.level = sound.update(scene.name if rest.state == "awake" else None) if sound else 0
                # What the kids play with, and how hard the games are for them (play.py)
                if scene is not play_scene:
                    play_scene, play_counts, play_total = scene, dict(scene.counters), sum(scene.counters.values())
                kids_ = [p for p in people if p.cls in BODY and getattr(p, "kind", None) != "adult"]
                scene.ease = play.ease(scene.name) if scene.audience != "adult" else 1.0
                scene.update(dt * (float(cfg["calm"]["speed"]) if calm_on else 1.0), people, now)
                total_ = sum(scene.counters.values())
                if rest.state == "awake":
                    play.tick(scene.name, dt, len(kids_), total_ != play_total
                              or any(math.hypot(p.vx, p.vy) > tracker.still_speed for p in kids_))
                if total_ != play_total and scene.name in GAMES:
                    ch = play.counted(scene.name, {k: v - play_counts.get(k, 0) for k, v in scene.counters.items()},
                                      len(kids_) if scene.audience != "adult" else 0)
                    if ch:
                        dlog.event("game_level", scene=scene.name, ease=ch[1], was=ch[0])
                play_counts, play_total = dict(scene.counters), total_
                for kind_, value in heard:
                    if kind_ in ("clap", "shout"):
                        # (like mashing the keys: something big - not in calm mode, at most every 1.2 s)
                        if calm_on or mono - last_mash_heard < 1.2:
                            continue
                        last_mash_heard = mono
                    scene.hear(kind_, value)
                if scene.toast:
                    inter.toast.show(*scene.toast)
                    scene.toast = None
                if badge:
                    anchors = [p for p in people if p.kind == "adult" and p.cls != POINTER]
                    badge.update(dt, anchors, wc["show"] == "always" or kinds.mode == "adult")
            t1 = time.perf_counter()
            status = shared.snapshot()[2] if worker else ("demo" if demo else "off")
            if dark:
                if sound:
                    sound.update(None)
                display.canvas.fill((0, 0, 0))
                inter.toast.draw(display.canvas, inter.unit)
            else:
                scene.aa = dc["antialias"] and not governor.reduce_effects
                scene.draw(display.canvas)
                if (sensors or any(body_points.values())) and scene.name == "test":
                    part = "hands" if int(now / 5) % 2 == 0 else "feet"
                    text(display.canvas, "Show me your " + part, (size[0]//2, size[1]//2), 36)
                    for point in getattr(scene, part, []):
                        pygame.draw.circle(display.canvas, (255, 90, 173), point, 22, 4)
                if radar and scene.name == "test":       # where the radar puts people (radar.floor)
                    for point in radar.on_floor(size, mono):
                        pygame.draw.circle(display.canvas, (90, 200, 255), point, int(40 * unit), 4)
                        text(display.canvas, "RADAR", (point[0], point[1] - 55 * unit), 20, (90, 200, 255))
                if lidar and scene.name == "test":       # each leg the lidar sees
                    for point in lidar.feet(mono):
                        pygame.draw.circle(display.canvas, (80, 255, 120), point, int(18 * unit), 3)
                if scene.name != "test":
                    effects.draw(display.canvas, people, now, scene.level)
                if badge:
                    badge.draw(display.canvas, weather.current(), time.time())
                # The room's light (light sensor), else the camera's rough guess (photometric)
                k = 1.0
                if dc.get("photometric_compensation"):
                    k = max(0.85, min(1.0, float(getattr(shared, "photometric", 1.0))))
                if light:
                    k = light.brightness(dt, mono, fallback=k)
                k *= calm_level
                tint.apply(display.canvas, [c * k for c in (gain or (255, 255, 255))])
                apply_edge_fade(display.canvas, dc.get("edge_fade", 0.0))
                rest.dim_canvas(display.canvas)
                # (the fade before the pointer, toasts and menu: the old scene's picture covers the
                # whole floor for half the fade, and would hide the new scene's name)
                scenes.draw_fade(display.canvas)
                inter.draw(display.canvas, now, kinds.mode)
                if debug:
                    _overlay(display.canvas, people, status, clock.get_fps(), mapper.calibrated, scene, now)
                if ks_edit is not None:
                    from .keystone import draw_grid
                    draw_grid(display.canvas, unit, ks_edit["corner"])
                    inter.toast.draw(display.canvas, inter.unit)
                if glare:
                    # last of all: nothing bright where someone's head is (red rings in the floor test)
                    glare.update(people)
                    glare.draw(display.canvas, show=scene.name == "test")
            if walk is not None and not dark:
                walk.draw(display.canvas, time.monotonic())    # (the stars, over the scene)
            if align and align.active and not dark:
                align.draw(display.canvas)     # (black and one dot, over everything)
            t2 = time.perf_counter()
            if not headless:
                clear = not (dark or seen or people or touched or scenes.fade or lesson or rest.night_dark
                             or study or flags["snapshot"] or (align and align.active) or inter.keys.admin.open
                             or scene.name == "test" or mono - last_input < 60.0)
                result = check.tick(mono, display.canvas, worker,
                                    clear and status == "ai" and mono - last_stamp < 1,
                                    rest.state == "resting" and mapper.calibrated and align is not None)
                if result:
                    dlog.event("alignment", **result)
                    inter.toast.show("Alignment " + result["state"], 3)
            display.present()
            if align and align.active:
                align.presented(time.monotonic())
            lag.drew(time.perf_counter() - frame_t0)
            if sensors and rest.state == "awake":
                sensors.presented()
            t3 = time.perf_counter()
            full = rest.state == "awake" and rest.level > 0.99
            if full:   # (resting frames are slow on purpose: they'd look like the Pi struggling)
                frames.add(frame_ms, (t1 - t0) * 1000, (t2 - t1) * 1000, (t3 - t2) * 1000)
            window.add(people, scene)
            change = governor.feed(frame_ms, (t2 - t0) * 1000) if full else None
            if change:
                old, fps, why = change
                log.info("Frame rate %d -> %d fps (%s)", old, fps, why)
                dlog.event("fps_change", old=old, new=fps, reason=why, scene=scene.name)

            if study and study.get("pictures") and worker and not flags["snapshot"] and time.time() < study["until"]:
                # Study mode with pictures: someone new arrived - what does the camera see, and
                # what was on the floor? (at most every 2 minutes)
                arrived = [p for p in people if p.cls != POINTER and p.pid not in known]
                known = {p.pid for p in people}
                if arrived and time.monotonic() - last_visit_pic >= 120.0:
                    last_visit_pic = time.monotonic()
                    flags["snapshot"] = "visitor"
            if flags["snapshot"]:
                why = flags["snapshot"] if isinstance(flags["snapshot"], str) else "request"
                flags["snapshot"] = False
                snap = {"scene": scene.name, "fps": round(clock.get_fps(), 1), "camera": status,
                        "rest": rest.state, "people": [p.summary() for p in people], **scene.state()}
                path = dlog.pond_snapshot(display.canvas, why, snap, half=why == "visitor")
                if worker:
                    worker.snapshot_request.set(2 if why == "visitor" else 1)
                log.info("Snapshot saved: %s", path)

            t_now = time.monotonic()
            if t_now - last_devices >= 60.0:   # a Bluetooth mouse or keyboard coming and going
                last_devices = t_now
                now_devs = input_device_names()
                if now_devs != devices:
                    added, gone = sorted(set(now_devs) - set(devices)), sorted(set(devices) - set(now_devs))
                    log.info("Input devices: +%s -%s", added, gone)
                    dlog.event("input_devices", added=added, removed=gone, now=now_devs)
                    devices = now_devs
            if not headless and not args.demo and t_now >= next_status:
                next_status = t_now + 1
                if (state / "reload-settings").exists():
                    try:
                        (state / "reload-settings").unlink()
                        fresh = config_mod.load(args.config)
                        ic["click_next"] = fresh["input"]["click_next"]
                        for field in ("enabled", "volume", "sensitivity"):
                            cfg["audio"][field] = fresh["audio"][field]
                        sound.configure(cfg["audio"])
                        if hasattr(scene, "set_volume"):
                            scene.set_volume(sound.playing_volume)
                            scene._volume = sound.playing_volume
                    except OSError as exc:
                        log.warning("Live settings unavailable: %s", exc)
                requested = state / "verify-request"
                if requested.exists():
                    try:
                        check.requested = 0 <= time.time() - float(requested.read_text()) < 15
                        requested.unlink()
                    except (ValueError, OSError):
                        pass
                count = shared.counters["inferences"]
                dashboard.report(scenes=scenes, rest=rest, status=status, check=check, shared=shared,
                                 hz=(count-last_inferences)/max(.1, t_now-status_start), fps=clock.get_fps(),
                                 cfg=cfg, light=light, plug=plug, sound=sound, sensors=sensors,
                                 study=bool(study), now=t_now, stamp=last_stamp, mode=kinds.mode, ears=ears)
                last_inferences, status_start = count, t_now
            if t_now - last_poll >= 1.0:
                health.poll()
                last_poll = t_now
            if quick is not None and t_now >= quick["until"]:
                # `koi-pond update --overnight` compares this before and after an update
                from . import __version__
                el = max(1e-3, t_now - quick["t0"])
                result = {"t": round(time.time()), "version": __version__,
                          "camera": status if worker is not None else "off",
                          "camera_fps": round((shared.counters["frames"] - quick["frames"]) / el, 1),
                          "inference_hz": round((shared.counters["inferences"] - quick["inferences"]) / el, 1),
                          "floor_cameras": sum(1 for t in sensors.heard.values() if time.time() - t < 10) if sensors else 0,
                          "floor_expected": floor_care.expected() if floor_care else 0}
                quick = None
                try:
                    tmp = state / "quickcheck.json.tmp"
                    tmp.write_text(json.dumps(result))
                    os.replace(tmp, state / "quickcheck.json")
                    log.info("Quick check: %s", result)
                except OSError as e:
                    log.warning("Couldn't write the quick check (%s)", e)
            if (radar or light or plug or lidar) and t_now - last_status >= 2.0:
                write_device_status(state, radar, light, plug, mono, lidar)
                last_status = t_now
            if t_now - last_metrics >= metrics_every:
                span = t_now - last_metrics
                fusion_window = None
                if fusion is not None:
                    fusion_window = fusion.health()
                    if sensors.noir_maps is not None and sensors.noir_maps.fits:
                        fusion_window["maps"] = sensors.noir_maps.health()
                    if referee is not None:
                        fusion_window["referee"] = referee.health()
                    if drift.window(fusion_window, mono) == "check":
                        # The two cameras keep disagreeing: is it the AI Camera? (it can put itself
                        # right) Else the NoIR moved: learn its map again
                        dlog.event("fusion_drift", **{k: fusion_window.get(k) for k in ("pairs", "side_med", "lone", "unmatched")})
                        if align and mapper.calibrated:
                            log.info("The two cameras disagree: checking the AI Camera's alignment when the floor is clear")
                            align.check_soon(20.0)
                        else:
                            drift.checked({"ok": True}, mono)
                            relearn_noir("the cameras disagree")
                cam = dict(shared.counters)
                d_cam = {k: cam[k] - prev_cam.get(k, 0) for k in cam}
                frame_summary = frames.summary(span)
                dlog.metric(
                    mapping_loaded=mapper.calibrated,
                    microphone_clips=sound.clips if sound else 0,
                    sensors=sensors.health() if sensors else {},
                    **({"fusion": fusion_window} if fusion is not None else {}),
                    window_s=round(span, 1), target_fps=fps, scene=scene.name,
                    **frame_summary, **window.summary(), visitors_total=visitors,
                    counters={k: v - prev_counters.get(k, 0) for k, v in scene.counters.items()},
                    input=inter.take_stats(), mode=kinds.mode,
                    rest={k: round(v, 1) for k, v in rest_s.items() if v >= 0.05},
                    weather=None if weather is None else bool(weather.current()),
                    camera={"status": status, "requested_fps": cc["fps"],
                            "fps": round(d_cam["frames"] / span, 1),
                            "dropped_estimate": d_cam["dropped_estimate"],
                            "inference_hz": round(d_cam["inferences"] / span, 1),
                            "points": d_cam["points"], "errors": d_cam["errors"]},
                    sys=(health_sample := health.sample()),
                    log={"dropped": dlog.dropped, "write_errors": dlog.write_errors},
                    lag=lag.summary(tracker.smoothing_lag(lag.interval)) if predicting else None,
                    glare={"patches": len(glare.patches), "on": glare.geometry() is not None} if glare else None,
                    calm=calm_on,
                    **({"lidar": lidar.health(mono)} if lidar else {}),
                    **({"radar": radar.health(mono)} if radar else {}),
                    **({"light": light.health(mono)} if light else {}),
                    **({"plug": plug.health(mono)} if plug else {}),
                    **({"speaker": sound.speaker.status()} if sound and sound.speaker else {}),
                    **({"hearing": ears.health()} if ears is not None else {}),
                )
                sysh = health_sample
                if (sysh.get("undervolt") or int(sysh.get("throttled", 0) or 0) & 0x5
                        or float(sysh.get("temp_c", 0) or 0) >= 82.0):
                    alerts.send("power", "The Pi is short of power or too hot, so it's slowing down. It needs the "
                                "official 5.1 V 3 A supply, and air around it (koi-pond stats shows more).")
                try:
                    look_after(span, time.time(), time.monotonic(), status, d_cam["frames"] / span,
                               d_cam["inferences"] / span,
                               frame_summary["fps"] if frame_summary.get("frames", 0) >= 10 else None,
                               sysh, fusion_window)
                except Exception:  # noqa: BLE001 - looking after itself must never stop the pond
                    log.exception("Looking after the cameras failed this time")
                prev_cam, prev_counters = cam, dict(scene.counters)
                rest_s = {}
                frames.reset()
                window = _Window()
                last_metrics = t_now

            if not dark:
                selected = scenes.selected
                scenes.tick(dt)
                if scenes.scene is not scene:
                    prev_counters = {}
                if scenes.selected != selected:
                    write_scene_file(state, scenes.selected)
            frame += 1
            if frame >= 30 and time.monotonic() >= healthy_at:
                mark_healthy(state)
                healthy_at = float("inf")
            if headless and frame >= args.frames:
                reason = "frames"
                break
        if args.screenshot:
            pygame.image.save(display.canvas, args.screenshot)
            log.info("Saved %s", args.screenshot)
        for p in tracker.people:  # still standing there when we stopped
            visitors += 1
            dlog.event("visitor", ongoing=True, scene=scenes.scene.name, pond=rest.state, **p.summary())
    except DisplayError as e:
        # Normal while the projector is off: systemd retries every 5 s, so note it at most every 10 min.
        marker = state / "logs" / ".no_display"
        try:
            quiet = time.time() - marker.stat().st_mtime < 600
        except OSError:
            quiet = False
        if not quiet:
            dlog.event("no_display", error=str(e))
            try:
                marker.touch()
            except OSError:
                pass
        reason = "no_display"
        raise
    except Exception:
        log.exception("Crashed")
        raise
    finally:
        if sensors:
            sensors.sock.close()
        for device in (radar, light, plug, lidar, phone):
            if device:
                device.stop()
        if voc:
            voc.close()
        if ears is not None:
            ears.close()
        if sound and sound.speaker:
            sound.speaker.close()
        if sound:
            sound.close()
        if console:
            console.restore()
        if weather:
            weather.stop()
        if worker:
            worker.stop()
            worker.join(timeout=3)
        if started:
            dlog.event("session_end", reason=reason, frames=frame, runtime_s=round(now, 1),
                       visitors=visitors, dropped=dlog.dropped)
        dlog.end_session()
        dlog.close()
        logging.getLogger().removeHandler(handler)
        if display:
            display.close()
        if reason == "camera_stuck":
            _hard_exit(1)
    return 0


def _squared_up(display, state, size):
    """Draw calibration and setup through the same keystone as the pond (the dots must land where
    the pond's picture is)."""
    from .keystone import Keystone
    ks = Keystone(state, size)
    if not ks.square:
        display.set_keystone(ks.matrix())
    return display


def mark_healthy(state):
    """The pond came up and has run for a while: `koi-pond update` waits for this before keeping
    a new version (and rolls back to the old one if it never comes)."""
    from . import __version__
    try:
        (state / "healthy").write_text(f"{__version__} {int(time.time())}\n")
    except OSError as e:
        log.debug("couldn't write the health marker: %s", e)


def _hard_exit(code):
    """Leave now. A normal exit would wait on the camera library's stuck thread for ever."""
    logging.shutdown()
    os._exit(code)


def calibrate(args):
    cfg = config_mod.load(args.config)
    from .ui import set_font_bold
    set_font_bold(cfg["display"].get("font_bold", False))
    dc, cc = cfg["display"], cfg["camera"]
    size = (int(dc["width"]), int(dc["height"]))
    from . import calibrate as cal
    from . import datalog
    from .camera import open_rig
    from .display import Display

    state = config_mod.state_dir()
    out = state / CALIBRATION_FILE
    dlog = datalog.DataLog(cfg["datalog"], state / "logs")
    # The projector first, so it can show the camera starting (minutes, the first time on the AI
    # Camera) instead of going blank and looking stuck.
    display = rig = None
    use_ai = False
    try:
        display = _squared_up(Display(size, windowed=args.windowed, flip_x=dc["flip_x"], flip_y=dc["flip_y"]),
                              state, size)
        rig, use_ai = cal.start_camera(display, text, lambda: open_rig(cc))
        if args.focus:
            cal.focus(display, rig, text)
        rms, n = cal.run(display, rig, out, text=text, color=args.color)
        dlog.event("calibration", ok=True, ai=use_ai, **(_calibration_info(out) or {}))
    except Exception as e:
        dlog.event("calibration", ok=False, error=str(e), ai=use_ai)
        if display is not None and not isinstance(e, cal.CameraStuck):
            try:
                cal.notice(display, text, "Calibration didn't work", str(e), 6.0)
            except Exception:  # noqa: BLE001 - the projector may be what failed
                pass
        raise
    finally:
        try:
            if display is not None:
                cal.close_camera(display, text, rig)     # CameraStuck if it won't let go
            elif rig is not None:
                rig.close()
        finally:
            if display is not None:
                display.close()
            dlog.close()  # flushes the failure event too
    c = getattr(cal.run, "contrast", None)
    print(f"Calibration saved to {out}: {n}/12 dots, rms error {rms:.1f} px")
    print(f"Projector contrast on this floor: {f'{c:.0f}:1' if c else '?'} - {cal.contrast_verdict(c)}")
    return 0


def setup(args, wait=None, stop=None, service=False):
    """The guided setup: `koi-pond setup` (waits for a key for as long as it takes), or the service
    at start-up (service=True: returns (rms, dots), raises if it didn't finish)."""
    cfg = config_mod.load(args.config)
    from .ui import set_font_bold
    set_font_bold(cfg["display"].get("font_bold", False))
    size = (int(cfg["display"]["width"]), int(cfg["display"]["height"]))
    state = config_mod.state_dir()
    align_only = False
    if service:
        try:
            align_only = (state / setup_mod.REQUEST).read_text().strip() == "realign"
        except OSError:
            pass
    setup_mod.clear_request(state)   # one try per request: a failure mustn't come back at every start
    from . import calibrate as cal
    from .camera import open_rig
    from .display import Display
    # Start the projector first so it can show progress during the camera's initial model load.
    display = _squared_up(Display(size, windowed=getattr(args, "windowed", False),
                                  flip_x=cfg["display"]["flip_x"], flip_y=cfg["display"]["flip_y"]), state, size)
    rig = None
    try:
        try:
            rig, _ = cal.start_camera(display, text, lambda: open_rig(cfg["camera"]), stop=stop)
        except Exception as e:
            if not (stop and stop()):
                # A camera that won't start shouldn't hold up every restart for minutes: setup waits
                # for a grown-up's Tab, F1 or End (or `koi-pond setup`) from now on.
                setup_mod.dismiss(state, e)
            raise
        if align_only:
            rms, dots = cal.run(display, rig, state / CALIBRATION_FILE, text=text, color=True)
        else:
            rms, dots = setup_mod.run(display, rig, state, cal, text, wait=wait, stop=stop)
    except Exception as e:
        # Say what happened on the floor, where the grown-up is looking (it used to stay on the
        # focus checkerboard, looking frozen)
        if not isinstance(e, (setup_mod.Skipped, cal.CameraStuck)) and not (stop and stop()):
            log.warning("Setup didn't finish: %s", e)
            cal.notice(display, text, "Setup didn't finish",
                       f"{e} The pond starts now; Tab, F1, End tries again.", 8.0)
        raise
    finally:
        try:
            cal.close_camera(display, text, rig)     # CameraStuck if it won't let go
        finally:
            display.close()
    if service:
        return rms, dots
    print(f"Setup complete: {dots}/12 dots, RMS error {rms:.1f}px")
    return 0


def weather_check(args):
    """`koi-pond weather`: fetch once and print what the badge would show."""
    cfg = config_mod.load(args.config)
    wc = dict(cfg["weather"])
    if args.place:
        wc["place"] = args.place
    from .weather import WeatherService, ring_items

    svc = WeatherService(wc, config_mod.state_dir())
    try:
        rep, ms = svc.fetch_once()
    except Exception as e:  # noqa: BLE001
        print(f"Couldn't get the weather for {wc['place']!r}: {e}")
        print("Check the internet connection, or set weather.place in the config (koi-pond config).")
        return 1
    unit = "F" if rep["units"] == "imperial" else "C"
    print(f"{rep['place'] or wc['place']}: {rep['temp']}°{unit}, {rep['words']} ({ms} ms)")
    print("Badge:  " + "  •  ".join(ring_items(rep)))
    return 0


def test_camera(args):
    """Print what the camera detects, without touching the display."""
    cfg = config_mod.load(args.config)
    cc = cfg["camera"]
    from .camera import Chooser, FeetLocator, MotionDetector, ai_points, open_rig, wanted_classes

    rig, use_ai = open_rig(cc)
    mapper = Mapper.load(config_mod.state_dir() / CALIBRATION_FILE, rig.size,
                         (cfg["display"]["width"], cfg["display"]["height"]),
                         flip=(cfg["display"]["flip_x"], cfg["display"]["flip_y"]))
    wanted = wanted_classes(rig, cc, use_ai)
    locator = FeetLocator(cc, mapper)        # (the same feet the pond uses: camera.mount)
    motion = MotionDetector(cc["motion_threshold"], cc["motion_min_cells"])
    thr = float(cc["threshold"])
    floor = min(thr, float(cc["keep_threshold"]), float(cfg["datalog"]["detection_floor"]))
    # (every frame through the same choosing as the pond, so USED means the same; printed twice a second)
    chooser = Chooser(cc, wanted, mapper.pond_size, use_ai)
    print(f"Watching for {args.seconds}s with {'AI' if use_ai else 'motion'} detection, threshold {thr} "
          f"(showing everything above {floor}; USED = the koi react to it, KEPT = someone already seen, at a "
          f"lower score; PICT = a pet or toy on something that stays put, such as the picture, ignored; "
          f"for the first 15 s it's still learning those). Ctrl+C to stop.")
    end = time.monotonic() + args.seconds
    last = 0.0
    try:
        while time.monotonic() < end:
            raw = ai_points(rig, rig.metadata(), floor) if use_ai else motion.points(rig.gray())
            if raw is None:
                continue
            now = time.monotonic()
            where = [locator.measure(d[0], d[1], d[6], d[7], d[3]) for d in raw]
            sure, kept, fixed = chooser.choose(raw, where, now)
            chooser.counted([(where[i][0], where[i][1], d[3], sure[i]) for i, d in enumerate(raw)
                             if sure[i] or i in kept], now)
            for f in chooser.learned():
                print(f"  (learned something that stays put: {f.summary()})")
            if now - last < 0.5:
                continue
            last = now
            if not raw:
                print("  (nothing)")
            ph = float(cfg["display"]["height"])
            for i, (cx, cy, r, cls, score, size, bw, bh) in enumerate(raw):
                px, py = where[i][:2]
                flag = "USED" if sure[i] else "KEPT" if i in kept else "PICT" if i in fixed else "    "
                sz = size * mapper.scale_at(cx, cy) / ph
                print(f"  {flag} class={cls:>3} score={score:.2f} camera=({cx:4.0f},{cy:4.0f}) "
                      f"pond=({px:4.0f},{py:4.0f}) size={sz:.3f}")
    except KeyboardInterrupt:
        pass
    finally:
        rig.close()
    return 0
