"""Automatic camera <-> projector calibration.

The projector shows white dots one at a time on a black screen; the camera finds
each dot; a homography maps camera pixels to pond pixels from then on.
"""
from __future__ import annotations

import inspect
import logging
import math
import threading
import time

import numpy as np

from .geometry import Mapper, apply, find_homography, homography_problem, reprojection_errors

log = logging.getLogger("koipond.calibrate")


class CalibrationError(RuntimeError):
    pass


FRAME_TIMEOUT = 10.0    # seconds without a camera frame: the camera has stopped
CAMERA_START_S = 300.0  # the AI Camera's first model load can take a few minutes; longer is a fault
STOPPED = "The camera stopped sending pictures. Check its cable, then restart the pond."


def _timed(fn):
    """Call a camera method with a frame timeout when it takes one: CalibrationError if the camera
    has stopped, instead of waiting for ever."""
    try:
        takes = "timeout" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        takes = False
    try:
        return fn(timeout=FRAME_TIMEOUT) if takes else fn()
    except TimeoutError:
        log.error("No picture from the camera for %.0f s", FRAME_TIMEOUT)
        raise CalibrationError(STOPPED) from None


def _gray(rig):
    return _timed(rig.gray)


def _grab(rig, n=2):
    return np.mean([_gray(rig).astype(np.float32) for _ in range(n)], axis=0)


def _wait(display, rig, seconds):
    """Keep the display alive and drain camera frames so the next grab is fresh."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        display.pg.event.pump()
        _gray(rig)


def busy(display, say, title, detail="", t=None, progress=None, bg=(8, 22, 30)):
    """A "still working" screen: a title, a line of detail, dots going round, and a progress bar
    when there's a count to show. Drawn and shown at once."""
    pg, canvas = display.pg, display.canvas
    W, H = display.size
    t = time.monotonic() if t is None else t
    canvas.fill(bg)
    u = min(W, H) / 540
    say(canvas, title, (W // 2, H // 2 - 70 * u), 34)
    if detail:
        say(canvas, detail, (W // 2, H // 2 - 28 * u), 22, (170, 200, 205))
    for i in range(10):            # dots going round: they keep moving while it works
        a = t * 4.0 + i * math.tau / 10
        k = (i + 1) / 10
        pg.draw.circle(canvas, (int(90 + 150 * k), int(120 + 120 * k), int(130 + 110 * k)),
                       (W // 2 + math.cos(a) * 30 * u, H // 2 + 40 * u + math.sin(a) * 30 * u),
                       max(2, int((2 + 4 * k) * u)))
    if progress is not None:
        bw, bh = W * 0.5, max(6, int(10 * u))
        x0, y0 = (W - bw) / 2, H // 2 + 95 * u
        pg.draw.rect(canvas, (60, 80, 88), (x0, y0, bw, bh), border_radius=bh // 2)
        pg.draw.rect(canvas, (120, 220, 200), (x0, y0, bw * max(0.0, min(1.0, progress)), bh),
                     border_radius=bh // 2)
    display.present()


def _close(opened):
    """Close what an opener gave back: a rig, or open_rig's (rig, use_ai)."""
    rig = opened[0] if isinstance(opened, tuple) else opened
    try:
        rig.close()
    except Exception:  # noqa: BLE001 - best effort
        log.debug("closing an abandoned camera failed", exc_info=True)


def start_camera(display, say, opener, limit_s=CAMERA_START_S, stop=None):
    """Open the camera in a thread while the projector shows that it's working. The AI Camera loads
    its model while starting - minutes, the first time - and until now the floor just went blank.
    stop: returns True to give up (the service is stopping)."""
    box = {}
    lock = threading.Lock()

    def go():
        try:
            rig = opener()
        except BaseException as e:  # noqa: BLE001 - handed to the main thread below
            box["error"] = e
            return
        with lock:
            if box.get("gave_up"):   # nobody is waiting for it any more: let the camera go
                _close(rig)
            else:
                box["rig"] = rig

    th = threading.Thread(target=go, name="camera-start", daemon=True)
    th.start()
    t0 = time.monotonic()
    log.info("Starting the camera (the AI Camera's first model load can take a few minutes)")
    try:
        while th.is_alive():
            took = time.monotonic() - t0
            if stop and stop():
                raise CalibrationError("stopped while the camera was starting")
            if took > limit_s:
                raise CalibrationError(f"The camera didn't start within {limit_s / 60:.0f} minutes. "
                                       "Check its cable, then restart the pond.")
            display.pg.event.pump()
            busy(display, say, "Starting the camera",
                 f"Loading the AI Camera's model - the first time can take a few minutes ({int(took) // 60}:{int(took) % 60:02d})")
            th.join(1 / 15)
        if "error" in box:
            raise box["error"]
        log.info("Camera ready after %.0f s", time.monotonic() - t0)
        return box["rig"]
    except BaseException:
        # Display failures and Ctrl+C can abandon the opener just like a timeout.
        with lock:
            box["gave_up"] = True
            rig = box.pop("rig", None)
        if rig is not None:
            _close(rig)
        raise


def find_dot(diff, min_peak=20.0):
    """Centroid of the bright blob in a difference image, or None."""
    h, w = diff.shape
    small = diff[: h // 2 * 2, : w // 2 * 2].reshape(h // 2, 2, w // 2, 2).mean(axis=(1, 3))
    peak = float(small.max())
    if peak < min_peak:
        return None, peak
    mask = small > peak * 0.5
    if mask.mean() > 0.08:  # far too big: room lights changed, not our dot
        return None, peak
    ys, xs = np.nonzero(mask)
    wts = small[ys, xs]
    cx = float((xs * wts).sum() / wts.sum()) * 2 + 0.5
    cy = float((ys * wts).sum() / wts.sum()) * 2 + 0.5
    return (cx, cy), peak


GREY = 110  # the settle colour; in linear light it's ~15.5 % of white


def estimate_contrast(grey, black):
    """Roughly how much brighter projector white is than the unlit floor, as the camera sees it.

    Both frames are taken at the same locked exposure. Only pixels the projection actually lights
    are counted. Camera values are treated as gamma 2.2, and grey 110 as 15.5 % of white."""
    diff = grey - black
    if diff.max() <= 4:
        return None
    mask = diff > 0.25 * np.percentile(diff, 99)
    if mask.mean() < 0.02:
        return None
    g = np.mean((grey[mask] / 255.0) ** 2.2)
    b = max(np.mean((black[mask] / 255.0) ** 2.2), (2 / 255.0) ** 2.2)
    white = b + (g - b) / ((GREY / 255.0) ** 2.2)
    return float(min(99.0, white / b))


def contrast_verdict(c):
    if c is None:
        return "couldn't measure"
    if c >= 15:
        return "great"
    if c >= 6:
        return "OK - darker room = punchier colours"
    return "LOW - the room is too bright for this floor: dim the lights, shrink the image, or add a mat"


def run(display, rig, out_path, text=None, color=False):
    pg = display.pg
    canvas = display.canvas
    W, H = display.size
    say = text or (lambda *a, **k: None)

    def show(draw=None, bg=(0, 0, 0)):
        canvas.fill(bg)
        if draw:
            draw()
        display.present()

    log.info("Calibrating: settling exposure")
    show(lambda: say(canvas, "Lining the camera up with the picture - keep the floor clear",
                     (W // 2, H // 2), 34), bg=(GREY, GREY, GREY))
    _wait(display, rig, 2.5)
    _timed(rig.lock_exposure)
    try:
        show(bg=(GREY, GREY, GREY))
        _wait(display, rig, 0.6)
        grey = _grab(rig, 3)
        lit = _timed(rig.rgb_sample) if color else None
        show()
        _wait(display, rig, 1.0)
        ref = _grab(rig, 3)
        gain = neutral_gain(lit, _timed(rig.rgb_sample)) if color else None
        contrast = estimate_contrast(grey, ref)
        log.info("Projector contrast on this floor: %s (%s)",
                 f"{contrast:.0f}:1" if contrast else "?", contrast_verdict(contrast))

        cols, rows = 4, 3
        targets = [(W * (0.12 + 0.76 * i / (cols - 1)), H * (0.15 + 0.70 * j / (rows - 1)))
                   for j in range(rows) for i in range(cols)]
        radius = max(16, int(min(W, H) * 0.045))  # big enough to stand out on a dark, grainy floor
        found, results, dots = [], [], []
        for k, (tx, ty) in enumerate(targets):
            # Between dots, a moment of "dot 5 of 12" so it's plain that it's working. (Not while the
            # camera looks: the frames are drained before each grab, so this never reaches a picture.)
            busy(display, say, "Lining up the camera", f"Dot {k + 1} of {len(targets)} - keep the floor clear",
                 progress=k / len(targets), bg=(0, 0, 0))
            _wait(display, rig, 0.35)

            def draw_dot(tx=tx, ty=ty):
                for (px, py), ok in results:
                    pg.draw.circle(canvas, (0, 140, 60) if ok else (150, 30, 30), (px, py), 6)
                pg.draw.circle(canvas, (255, 255, 255), (tx, ty), radius)
            show(draw_dot)
            _wait(display, rig, 0.7)
            diff = np.clip(_grab(rig, 2) - ref, 0, None)
            pos, peak = find_dot(diff)
            if pos is None:  # dark floor or a bright room: try once more with a bigger dot
                def draw_big(tx=tx, ty=ty):
                    pg.draw.circle(canvas, (255, 255, 255), (tx, ty), radius * 1.7)
                show(draw_big)
                _wait(display, rig, 0.7)
                pos, peak = find_dot(np.clip(_grab(rig, 3) - ref, 0, None), min_peak=12.0)
            log.info("dot %d/%d at (%d,%d): %s (peak %.0f)", k + 1, len(targets), tx, ty,
                     f"camera ({pos[0]:.0f},{pos[1]:.0f})" if pos else "NOT SEEN", peak)
            results.append(((tx, ty), pos is not None))
            dots.append({"target": [round(tx), round(ty)], "peak": round(peak),
                         "camera": [round(pos[0], 1), round(pos[1], 1)] if pos else None})
            if pos:
                found.append((pos, (tx, ty)))
    finally:
        rig.unlock_exposure()

    if len(found) < 4:
        show(lambda: say(canvas, f"Calibration failed: saw {len(found)}/12 dots", (W // 2, H // 2), 34))
        time.sleep(4)
        raise CalibrationError(
            f"Only saw {len(found)} of 12 dots. Check the camera can see the whole projection, "
            "the lens is focused, and the room isn't too bright.")

    def fail(why):   # keep the old calibration: a wrong one is worse than a rough one
        show(lambda: say(canvas, "Calibration failed - kept the previous one", (W // 2, H // 2), 34))
        time.sleep(3)
        raise CalibrationError(f"Saw {len(found)} dots, but {why}. Check the camera sees the whole "
                               "projection and nothing moved, then try again.")

    cam = np.array([f[0] for f in found])
    pond = np.array([f[1] for f in found])
    try:
        Hm = find_homography(cam, pond)
    except ValueError as e:
        fail(str(e))
    errs = np.array(reprojection_errors(Hm, cam, pond))
    if len(found) >= 6:
        keep = errs < max(15.0, 3 * float(np.median(errs)))
        if keep.sum() >= 4 and not keep.all():
            log.info("Dropping %d outlier dot(s)", int((~keep).sum()))
            cam, pond = cam[keep], pond[keep]
            try:
                Hm = find_homography(cam, pond)
            except ValueError as e:
                fail(str(e))
            errs = np.array(reprojection_errors(Hm, cam, pond))
    why = homography_problem(Hm, rig.size, (W, H))
    if why:
        fail(why)
    rms = float(np.sqrt((errs ** 2).mean()))
    if rms > .025 * min(W, H):
        fail(f"the remaining error is {rms:.1f}px")
    mapper = Mapper(rig.size, (W, H), Hm)
    from .alignment import regional_gain
    grid = regional_gain(grey, ref, mapper) if color else None
    mapper.save(out_path, {"flip": list(getattr(display, "flip", (False, False))), "grid": grid,
                           "rgb_gain": gain, "rms_error_px": round(rms, 2), "dots_seen": len(found), "dots": dots,
                           "contrast": round(contrast, 1) if contrast else None})
    log.info("Saved %s (%d dots, rms error %.1f px)", out_path, len(found), rms)

    # Show what the camera covers, so you can see whether it sees the whole pond.
    cw, ch = rig.size
    edge = [(x, 0) for x in np.linspace(0, cw, 20)] + [(cw, y) for y in np.linspace(0, ch, 15)] + \
           [(x, ch) for x in np.linspace(cw, 0, 20)] + [(0, y) for y in np.linspace(ch, 0, 15)]
    outline = [apply(mapper.H, x, y) for x, y in edge]

    def draw_result():
        pg.draw.lines(canvas, (0, 220, 255), True, outline, 3)
        for (px, py), ok in results:
            pg.draw.circle(canvas, (0, 200, 90) if ok else (200, 40, 40), (px, py), 9)
        say(canvas, f"Calibrated: {len(found)}/12 dots, error {rms:.1f}px", (W // 2, H // 2 - 20), 34)
        say(canvas, "Cyan line = what the camera can see", (W // 2, H // 2 + 20), 24)
        say(canvas, f"Contrast on this floor: {f'{contrast:.0f}:1' if contrast else '?'} - {contrast_verdict(contrast)}",
            (W // 2, H // 2 + 54), 24)
    show(draw_result)
    end = time.monotonic() + 6
    while time.monotonic() < end:
        pg.event.pump()
        time.sleep(0.05)
    run.contrast = contrast
    return rms, len(found)


def focus(display, rig, say, seconds=30, ping=None, stop=None):
    """A relative edge score from the same projected checkerboard at each lens setting.
    ping: called every frame (the service's watchdog); stop: returns True to end early."""
    width, height = display.size
    canvas = display.canvas
    start = time.monotonic()
    best = score = 0.0
    last_left = -1
    log.info("Focus: %d s with the checkerboard", seconds)
    while time.monotonic() - start < seconds:
        if ping:
            ping()
        if stop and stop():
            return
        display.pg.event.pump()
        canvas.fill((12, 12, 12))
        for i in range(14):
            for j in range(8):
                if (i+j) % 2:
                    canvas.fill((235, 235, 235), (width*(i+1)//16, height*(j+2)//11, width//16, height//11))
        left = max(0, int(seconds - (time.monotonic() - start)) + 1)
        say(canvas, f"Focus: turn the camera's focus ring slowly. Score {score:.1f}, best {best:.1f} - {left} s left",
            (width//2, 30), 24)
        if best and left <= 10 and score < .9*best:
            say(canvas, "Turn back slowly toward the best score", (width//2, 66), 22, (255, 215, 120))
        display.present()
        frame = _grab(rig, 3)
        edges = np.diff(frame, axis=1)
        score = float(np.percentile(abs(edges), 99))
        best = max(best, score)
        if left != last_left:
            log.info("Focus %d s left, current %.1f, best %.1f", left, score, best)
            last_left = left
    log.info("Focus: best score %.1f", best)


def neutral_gain(lit, dark):
    """Conservative projector white balance from an ambient-subtracted grey patch."""
    delta = lit - dark
    valid = delta.mean(axis=2) > 15
    if valid.mean() < .05:
        return [255]*3
    rgb = np.median(delta[valid], axis=0)
    if min(rgb) < 8:
        return [255]*3
    return np.rint(255*np.clip(min(rgb)/rgb, .75, 1)).astype(int).tolist()
