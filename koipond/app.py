"""Entry points: run the pond, calibrate, or test the camera from a terminal."""
from __future__ import annotations

import json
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
    """Fake people for testing without a camera (--demo). Uses the pond's own clock."""

    def __init__(self, w, h, rng):
        self.w, self.h, self.rng = w, h, rng
        self.v = None
        self.next_at = 3.0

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


def _overlay(surf, people, status, fps, calibrated, pond, now):
    import pygame

    for p in people:
        calm = now - p.still_since >= pond.calm_seconds
        pygame.draw.circle(surf, (90, 255, 140) if calm else (255, 200, 60), (p.x, p.y), p.r, 2)
        text(surf, f"#{p.pid}", (p.x, p.y - p.r - 10), 20)
    text(surf, f"{fps:4.1f} fps | camera: {status} | {'calibrated' if calibrated else 'NOT calibrated'}",
         (pond.w // 2, 16), 22)


def _calibration_info(path):
    try:
        with open(path) as f:
            d = json.load(f)
        return {k: d.get(k) for k in ("created", "rms_error_px", "dots_seen", "camera_size", "pond_size")}
    except (OSError, ValueError):
        return None


def _pond_state(pond, people, fps, status):
    return {
        "fps": round(fps, 1),
        "camera": status,
        "people": [p.summary() for p in people],
        "fish": [{"variety": f.variety, "x": round(f.x), "y": round(f.y), "heading": round(f.heading, 2),
                  "speed": round(f.speed, 1), "fear": round(f.fear, 2), "depth": round(f.depth, 2),
                  "feeding": f.feeding} for f in pond.fish],
        "ripples": len(pond.ripples),
        "pads": [[round(p.x), round(p.y)] for p in pond.pads],
    }


class _Window:
    """Per-metrics-window accumulators for what's happening in the pond."""

    def __init__(self):
        self.frames = 0
        self.people_sum = 0
        self.people_max = 0
        self.feeding_max = 0
        self.fear_sum = 0.0
        self.ripples_sum = 0
        self.motion_rejected = 0

    def add(self, people, pond):
        self.frames += 1
        self.people_sum += len(people)
        self.people_max = max(self.people_max, len(people))
        self.feeding_max = max(self.feeding_max, sum(1 for f in pond.fish if f.feeding))
        self.fear_sum += sum(f.fear for f in pond.fish) / max(1, len(pond.fish))
        self.ripples_sum += len(pond.ripples)

    def summary(self):
        n = max(1, self.frames)
        return {"people_avg": round(self.people_sum / n, 2), "people_max": self.people_max,
                "feeding_max": self.feeding_max, "fear_avg": round(self.fear_sum / n, 3),
                "ripples_avg": round(self.ripples_sum / n, 1), "motion_rejected": self.motion_rejected}


class _Collect(logging.Handler):
    """Holds warnings raised before the data log exists (e.g. config mistakes), to replay them."""

    def __init__(self):
        super().__init__(logging.WARNING)
        self.records = []

    def emit(self, record):
        self.records.append(record)


def run(args):
    early = _Collect()
    logging.getLogger().addHandler(early)
    try:
        cfg = config_mod.load(args.config)
    finally:
        logging.getLogger().removeHandler(early)
    dc, cc, lc = cfg["display"], cfg["camera"], cfg["datalog"]
    if args.fps:
        dc["fps"] = args.fps
    size = (int(dc["width"]), int(dc["height"]))
    headless = bool(args.frames)
    state = config_mod.state_dir()

    from . import datalog
    from .camera import CAM_SIZE
    from .display import Display, DisplayError
    from .pond import Pond
    import pygame

    dlog = datalog.DataLog(lc, state / "logs", enabled=lc["enabled"] and not args.no_log)
    handler = datalog.DataLogHandler(dlog)
    logging.getLogger().addHandler(handler)
    for rec in early.records:
        handler.emit(rec)
    unclean = dlog.begin_session()
    if unclean:
        log.warning("The previous session (%s) didn't shut down cleanly (power cut, crash or kill?)", unclean)
        dlog.event("previous_session_unclean", previous_sid=unclean)

    worker = None
    display = None
    started = False
    reason = "error"
    frame = 0
    visitors = 0
    now = 0.0  # the pond's own clock (sum of frame steps): consistent in live, demo and test runs
    try:
        display = Display(size, windowed=args.windowed, flip_x=dc["flip_x"], flip_y=dc["flip_y"],
                          headless=headless)
        seed = cfg["pond"]["seed"] or None
        pond = Pond(size, cfg, seed=seed)
        tracker = PeopleTracker()
        shared = SharedDetections()
        cal_path = state / CALIBRATION_FILE
        mapper = Mapper.load(cal_path, CAM_SIZE, size)

        if cc["enabled"] and not args.no_camera and not args.demo and not headless:
            from .camera import CameraWorker

            worker = CameraWorker(cc, mapper, shared, cfg["debug"]["log_detections"], dlog=dlog, dcfg=lc)
            worker.start()
        demo = DemoVisitors(size[0], size[1], random.Random(seed)) if args.demo else None
        debug = bool(cfg["debug"]["overlay"] or args.debug)
        dlog.event("session_start", **datalog.session_info(cfg, {
            "display": {"driver": pygame.display.get_driver(), "output": list(display.screen.get_size()),
                        "canvas": list(size), "mode": display.mode},
            "calibration": _calibration_info(cal_path),
            "camera": "off" if worker is None else cc["detector"],
            "demo": bool(demo), "headless": headless,
        }))
        started = True

        running = True
        snapshot_wanted = False

        def stop(*_):
            nonlocal running, reason
            running = False
            reason = "signal"

        def want_snapshot(*_):
            nonlocal snapshot_wanted
            snapshot_wanted = True

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        if hasattr(signal, "SIGUSR1"):
            signal.signal(signal.SIGUSR1, want_snapshot)  # koi-pond snapshot

        clock = pygame.time.Clock()
        fps = int(dc["fps"])
        last_stamp = 0.0
        mouse_down = False
        frames = datalog.FrameStats()
        health = datalog.Health()
        window = _Window()
        metrics_every = float(lc["metrics_seconds"])
        last_metrics = last_poll = time.monotonic()
        prev_cam = dict(shared.counters)
        prev_pond = dict(pond.counters)
        log.info("Pond running: %d koi, %s style, camera=%s, session %s", len(pond.fish), pond.style,
                 "off" if worker is None else cc["detector"], dlog.sid)
        while running:
            frame_ms = (1000.0 / fps) if headless else float(clock.tick(fps))
            dt = min(frame_ms / 1000.0, 0.1)
            now += dt
            for ev in pygame.event.get():
                if ev.type == pygame.QUIT:
                    running, reason = False, "quit"
                elif ev.type == pygame.KEYDOWN:
                    if ev.key in (pygame.K_ESCAPE, pygame.K_q):
                        running, reason = False, "quit"
                    elif ev.key == pygame.K_d:
                        debug = not debug
                    elif ev.key == pygame.K_s:
                        snapshot_wanted = True
                    elif ev.key == pygame.K_SPACE:
                        pond.add_ripple(random.uniform(0, size[0]), random.uniform(0, size[1]), 0.9)
                elif ev.type == pygame.MOUSEBUTTONDOWN:
                    mouse_down = True
                    pond.add_ripple(*ev.pos, 0.8)
                elif ev.type == pygame.MOUSEBUTTONUP:
                    mouse_down = False

            # Who's on the pond this frame?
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
                        n0 = len(pts)
                        pts = [p for p in pts if not pond.self_motion_near(p[0], p[1])]
                        window.motion_rejected += n0 - len(pts)
                    people = tracker.update(pts, now)
                else:
                    people = tracker.expire(now)
            for p in tracker.departed:
                visitors += 1
                dlog.event("visitor", **p.summary())
            tracker.departed.clear()

            t0 = time.perf_counter()
            pond.update(dt, people, now)
            t1 = time.perf_counter()
            pond.draw(display.canvas)
            status = shared.snapshot()[2] if worker else ("demo" if demo else "off")
            if debug:
                _overlay(display.canvas, people, status, clock.get_fps(), mapper.calibrated, pond, now)
            t2 = time.perf_counter()
            display.present()
            t3 = time.perf_counter()
            frames.add(frame_ms, (t1 - t0) * 1000, (t2 - t1) * 1000, (t3 - t2) * 1000)
            window.add(people, pond)

            if snapshot_wanted:
                snapshot_wanted = False
                path = dlog.pond_snapshot(display.canvas, "request", _pond_state(pond, people, clock.get_fps(), status))
                if worker:
                    worker.snapshot_request.set()
                log.info("Snapshot saved: %s", path)

            t_now = time.monotonic()
            if t_now - last_poll >= 1.0:
                health.poll()
                last_poll = t_now
            if t_now - last_metrics >= metrics_every:
                span = t_now - last_metrics
                cam = dict(shared.counters)
                d_cam = {k: cam[k] - prev_cam.get(k, 0) for k in cam}
                dlog.metric(
                    window_s=round(span, 1), target_fps=fps, **frames.summary(span), **window.summary(),
                    visitors_total=visitors,
                    pond={k: v - prev_pond.get(k, 0) for k, v in pond.counters.items()},
                    camera={"status": status, "fps": round(d_cam["frames"] / span, 1),
                            "inference_hz": round(d_cam["inferences"] / span, 1),
                            "points": d_cam["points"], "errors": d_cam["errors"]},
                    sys=health.sample(),
                    log={"dropped": dlog.dropped, "write_errors": dlog.write_errors},
                )
                prev_cam, prev_pond = cam, dict(pond.counters)
                frames.reset()
                window = _Window()
                last_metrics = t_now

            frame += 1
            if headless and frame >= args.frames:
                reason = "frames"
                break
        if args.screenshot:
            pygame.image.save(display.canvas, args.screenshot)
            log.info("Saved %s", args.screenshot)
        for p in tracker.people:  # still standing there when we stopped
            visitors += 1
            dlog.event("visitor", ongoing=True, **p.summary())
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
        log.exception("The pond crashed")
        raise
    finally:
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
    return 0


def calibrate(args):
    cfg = config_mod.load(args.config)
    dc, cc = cfg["display"], cfg["camera"]
    size = (int(dc["width"]), int(dc["height"]))
    from . import calibrate as cal
    from . import datalog
    from .camera import open_rig
    from .display import Display

    state = config_mod.state_dir()
    out = state / CALIBRATION_FILE
    dlog = datalog.DataLog(cfg["datalog"], state / "logs")
    rig, use_ai = open_rig(cc)
    try:
        display = Display(size, windowed=args.windowed, flip_x=dc["flip_x"], flip_y=dc["flip_y"])
        try:
            rms, n = cal.run(display, rig, out, text=text)
        except cal.CalibrationError as e:
            dlog.event("calibration", ok=False, error=str(e), ai=use_ai)
            raise
        finally:
            display.close()
    finally:
        rig.close()
        dlog.close()  # flushes the failure event too
    dlog = datalog.DataLog(cfg["datalog"], state / "logs")
    dlog.event("calibration", ok=True, ai=use_ai, **(_calibration_info(out) or {}))
    dlog.close()
    print(f"Calibration saved to {out}: {n}/12 dots, rms error {rms:.1f} px")
    return 0


def test_camera(args):
    """Print what the camera detects, without touching the display."""
    cfg = config_mod.load(args.config)
    cc = cfg["camera"]
    from .camera import MotionDetector, ai_points, class_ids, open_rig, usable

    rig, use_ai = open_rig(cc)
    mapper = Mapper.load(config_mod.state_dir() / CALIBRATION_FILE, rig.size,
                         (cfg["display"]["width"], cfg["display"]["height"]))
    wanted = class_ids(rig.intrinsics, cc["classes"]) if use_ai else None
    motion = MotionDetector(cc["motion_threshold"], cc["motion_min_cells"])
    thr = float(cc["threshold"])
    floor = min(thr, float(cfg["datalog"]["detection_floor"]))
    print(f"Watching for {args.seconds}s with {'AI' if use_ai else 'motion'} detection, threshold {thr} "
          f"(showing everything above {floor}; 'USED' = the koi react to it). Ctrl+C to stop.")
    end = time.monotonic() + args.seconds
    last = 0.0
    try:
        while time.monotonic() < end:
            raw = ai_points(rig, rig.metadata(), floor) if use_ai else motion.points(rig.gray())
            if raw is None or time.monotonic() - last < 0.5:
                continue
            last = time.monotonic()
            if not raw:
                print("  (nothing)")
            for cx, cy, r, cls, score in raw:
                px, py = mapper.to_pond(cx, cy)
                flag = "USED" if usable(cls, score, thr, wanted) else "    "
                print(f"  {flag} class={cls:>3} score={score:.2f} camera=({cx:4.0f},{cy:4.0f}) "
                      f"pond=({px:4.0f},{py:4.0f})")
    except KeyboardInterrupt:
        pass
    finally:
        rig.close()
    return 0
