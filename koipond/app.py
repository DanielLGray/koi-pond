"""Entry points: run the pond, calibrate, or test the camera from a terminal."""
from __future__ import annotations

import logging
import math
import random
import signal
import time

from . import config as config_mod
from .geometry import Mapper
from .tracker import PeopleTracker, SharedDetections

log = logging.getLogger("koipond")
CALIBRATION_FILE = "calibration.json"

_fonts = {}


def text(surf, msg, centre, size=22, color=(230, 240, 240)):
    """Draw centred text; silently skipped if no font is available."""
    import pygame

    try:
        if size not in _fonts:
            pygame.font.init()
            _fonts[size] = pygame.font.Font(None, size)
        img = _fonts[size].render(msg, True, color)
        surf.blit(img, img.get_rect(center=centre))
    except Exception:  # noqa: BLE001 - text is optional
        pass


class DemoVisitors:
    """Fake people for testing without a camera (--demo)."""

    def __init__(self, w, h, rng):
        self.w, self.h, self.rng = w, h, rng
        self.v = None
        self.next_at = time.monotonic() + 3

    def points(self, now, dt):
        rng = self.rng
        if self.v is None:
            if now >= self.next_at:
                side = rng.choice("lrtb")
                x = {"l": -40, "r": self.w + 40}.get(side, rng.uniform(0.2, 0.8) * self.w)
                y = {"t": -40, "b": self.h + 40}.get(side, rng.uniform(0.2, 0.8) * self.h)
                tx, ty = rng.uniform(0.3, 0.7) * self.w, rng.uniform(0.3, 0.7) * self.h
                self.v = {"x": x, "y": y, "tx": tx, "ty": ty, "stay": rng.uniform(4, 9), "leaving": False}
            return []
        v = self.v
        dx, dy = v["tx"] - v["x"], v["ty"] - v["y"]
        d = math.hypot(dx, dy)
        if d > 4:
            step = min(d, 120 * dt)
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
        return [(v["x"], v["y"], 40.0)]


def _overlay(surf, people, status, fps, calibrated, pond):
    import pygame

    for p in people:
        calm = time.monotonic() - p.still_since >= pond.calm_seconds
        pygame.draw.circle(surf, (90, 255, 140) if calm else (255, 200, 60), (p.x, p.y), p.r, 2)
        text(surf, f"#{p.pid}", (p.x, p.y - p.r - 10), 20)
    text(surf, f"{fps:4.1f} fps | camera: {status} | {'calibrated' if calibrated else 'NOT calibrated'}",
         (pond.w // 2, 16), 22)


def run(args):
    cfg = config_mod.load(args.config)
    dc, cc = cfg["display"], cfg["camera"]
    if args.fps:
        dc["fps"] = args.fps
    size = (int(dc["width"]), int(dc["height"]))
    headless = bool(args.frames)

    from .display import Display
    from .pond import Pond
    import pygame

    display = Display(size, windowed=args.windowed, flip_x=dc["flip_x"], flip_y=dc["flip_y"], headless=headless)
    seed = cfg["pond"]["seed"] or None
    pond = Pond(size, cfg, seed=seed)
    tracker = PeopleTracker()
    shared = SharedDetections()
    mapper = Mapper.load(config_mod.state_dir() / CALIBRATION_FILE, (640, 480), size)

    worker = None
    if cc["enabled"] and not args.no_camera and not args.demo and not headless:
        from .camera import CameraWorker

        worker = CameraWorker(cc, mapper, shared, cfg["debug"]["log_detections"])
        worker.start()
    demo = DemoVisitors(size[0], size[1], random.Random(seed)) if args.demo else None
    debug = bool(cfg["debug"]["overlay"] or args.debug)

    running = True

    def stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    clock = pygame.time.Clock()
    fps = int(dc["fps"])
    last_stamp = 0.0
    frame = 0
    mouse_down = False
    log.info("Pond running: %d koi, %s style, camera=%s", len(pond.fish), pond.style,
             "off" if worker is None else cc["detector"])
    try:
        while running:
            dt = (1.0 / fps) if headless else min(clock.tick(fps) / 1000.0, 0.1)
            now = time.monotonic()
            for ev in pygame.event.get():
                if ev.type == pygame.QUIT:
                    running = False
                elif ev.type == pygame.KEYDOWN:
                    if ev.key in (pygame.K_ESCAPE, pygame.K_q):
                        running = False
                    elif ev.key == pygame.K_d:
                        debug = not debug
                    elif ev.key == pygame.K_SPACE:
                        pond.add_ripple(random.uniform(0, size[0]), random.uniform(0, size[1]), 0.9)
                elif ev.type == pygame.MOUSEBUTTONDOWN:
                    mouse_down = True
                    pond.add_ripple(*ev.pos, 0.8)
                elif ev.type == pygame.MOUSEBUTTONUP:
                    mouse_down = False

            # Gather this frame's people
            if demo or (args.windowed and worker is None):
                pts = demo.points(now, dt) if demo else []
                if mouse_down:
                    mx, my = pygame.mouse.get_pos()
                    pts.append((mx, my, 40.0))
                people = tracker.update(pts, now)
            else:
                pts, stamp, status, kind = shared.snapshot()
                if stamp > last_stamp:
                    last_stamp = stamp
                    if kind == "motion":
                        pts = [p for p in pts if not pond.self_motion_near(p[0], p[1])]
                    people = tracker.update(pts, now)
                else:
                    people = tracker.expire(now)

            pond.update(dt, people, now)
            pond.draw(display.canvas)
            if debug:
                status = shared.snapshot()[2] if worker else ("demo" if demo else "off")
                _overlay(display.canvas, people, status, clock.get_fps(), mapper.calibrated, pond)
            display.present()

            frame += 1
            if headless and frame >= args.frames:
                break
        if args.screenshot:
            pygame.image.save(display.canvas, args.screenshot)
            log.info("Saved %s", args.screenshot)
    finally:
        if worker:
            worker.stop()
            worker.join(timeout=3)
        display.close()
    return 0


def calibrate(args):
    cfg = config_mod.load(args.config)
    dc, cc = cfg["display"], cfg["camera"]
    size = (int(dc["width"]), int(dc["height"]))
    from . import calibrate as cal
    from .camera import CameraRig
    from .display import Display

    out = config_mod.state_dir() / CALIBRATION_FILE
    rig = CameraRig(cc, use_ai=cc["detector"] == "ai")
    try:
        display = Display(size, windowed=args.windowed, flip_x=dc["flip_x"], flip_y=dc["flip_y"])
        try:
            rms, n = cal.run(display, rig, out, text=text)
        finally:
            display.close()
    finally:
        rig.close()
    print(f"Calibration saved to {out}: {n}/12 dots, rms error {rms:.1f} px")
    return 0


def test_camera(args):
    """Print what the camera detects, without touching the display."""
    cfg = config_mod.load(args.config)
    cc = cfg["camera"]
    from .camera import CameraRig, MotionDetector, ai_points, class_ids

    use_ai = cc["detector"] == "ai"
    rig = CameraRig(cc, use_ai)
    mapper = Mapper.load(config_mod.state_dir() / CALIBRATION_FILE, rig.size,
                         (cfg["display"]["width"], cfg["display"]["height"]))
    wanted = class_ids(rig.intrinsics, cc["classes"]) if use_ai else None
    motion = MotionDetector(cc["motion_threshold"], cc["motion_min_cells"])
    print(f"Watching for {args.seconds}s with detector={cc['detector']} (Ctrl+C to stop)...")
    end = time.monotonic() + args.seconds
    last = 0.0
    try:
        while time.monotonic() < end:
            raw = ai_points(rig, rig.metadata(), wanted, float(cc["threshold"])) if use_ai \
                else motion.points(rig.gray())
            if raw is None or time.monotonic() - last < 0.5:
                continue
            last = time.monotonic()
            if not raw:
                print("  (nothing)")
            for cx, cy, r, cls, score in raw:
                px, py = mapper.to_pond(cx, cy)
                print(f"  class={cls:>3} score={score:.2f} camera=({cx:4.0f},{cy:4.0f}) pond=({px:4.0f},{py:4.0f})")
    except KeyboardInterrupt:
        pass
    finally:
        rig.close()
    return 0
