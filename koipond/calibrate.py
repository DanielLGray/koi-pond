"""Automatic camera <-> projector calibration.

The projector shows white dots one at a time on a black screen; the camera finds
each dot; a homography maps camera pixels to pond pixels from then on.
"""
from __future__ import annotations

import inspect
import logging
import math
import textwrap
import threading
import time

import numpy as np

from .geometry import Mapper, find_homography, fit_lens, homography_problem, reprojection_errors, undistort

log = logging.getLogger("koipond.calibrate")


class CalibrationError(RuntimeError):
    pass


FRAME_TIMEOUT = 10.0    # seconds without a camera frame: the camera has stopped
CAMERA_START_S = 300.0  # the AI Camera's first model load can take a few minutes; longer is a fault
STOPPED = "The camera stopped sending pictures. If it keeps happening, check its ribbon cable at both ends."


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


def busy(display, say, title, detail="", t=None, progress=None, bg=(8, 22, 30), spinner=True):
    """A "still working" screen: a title, a line or two of detail, dots going round, and a progress
    bar when there's a count to show. Drawn and shown at once."""
    pg, canvas = display.pg, display.canvas
    W, H = display.size
    t = time.monotonic() if t is None else t
    canvas.fill(bg)
    u = min(W, H) / 540
    lines = textwrap.wrap(detail, max(30, int(W / (11 * u)))) if detail else []
    block = 46 + 30 * len(lines) + (90 if spinner else 0) + (30 if progress is not None else 0)
    y = H / 2 - block * u / 2
    say(canvas, title, (W // 2, y + 20 * u), 34)
    y += 46 * u
    for line in lines:
        say(canvas, line, (W // 2, y + 13 * u), 22, (170, 200, 205))
        y += 30 * u
    if spinner:
        cy = y + 50 * u
        for i in range(10):            # dots going round: they keep moving while it works
            a = t * 4.0 + i * math.tau / 10
            k = (i + 1) / 10
            pg.draw.circle(canvas, (int(90 + 150 * k), int(120 + 120 * k), int(130 + 110 * k)),
                           (W // 2 + math.cos(a) * 30 * u, cy + math.sin(a) * 30 * u),
                           max(2, int((2 + 4 * k) * u)))
        y += 90 * u
    if progress is not None:
        bw, bh = W * 0.5, max(6, int(10 * u))
        x0 = (W - bw) / 2
        pg.draw.rect(canvas, (60, 80, 88), (x0, y + 10 * u, bw, bh), border_radius=bh // 2)
        pg.draw.rect(canvas, (120, 220, 200), (x0, y + 10 * u, bw * max(0.0, min(1.0, progress)), bh),
                     border_radius=bh // 2)
    display.present()


def notice(display, say, title, detail="", seconds=5.0):
    """A message that stays up for a few seconds (the projector still answering, so it never looks
    frozen)."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        display.pg.event.pump()
        busy(display, say, title, detail, spinner=False)
        time.sleep(0.1)


class CameraStuck(CalibrationError):
    """The camera wouldn't close. Only ending the process lets it go (the pond restarts)."""


class _NoFrames(Exception):
    def __init__(self, opened):
        super().__init__("no frames")
        self.opened = opened


FIRST_FRAME_S = 10.0    # after starting, the first picture comes within a second or two
CAMERA_TRIES = 3
CLOSE_S = 10.0          # closing takes well under a second; longer and it's stuck
STUCK = ("The camera stopped answering and wouldn't close. The pond restarts to free it; if it keeps "
         "happening, restart the Pi.")


def _rig_of(opened):
    """A rig, from what an opener gave back: a rig, or open_rig's (rig, use_ai)."""
    return opened[0] if isinstance(opened, tuple) else opened


def _close(opened):
    try:
        _rig_of(opened).close()
    except Exception:  # noqa: BLE001 - best effort
        log.debug("closing an abandoned camera failed", exc_info=True)


def _takes_timeout(fn):
    try:
        return "timeout" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def _first_frame(rig):
    """Raises TimeoutError if the camera started but sends no pictures."""
    fn = getattr(rig, "gray", None)
    if fn is not None:
        fn(timeout=FIRST_FRAME_S) if _takes_timeout(fn) else fn()


def _clock(seconds):
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def while_busy(display, say, work, title, detail, limit_s=None, late_error=None, stop=None, on_late=None):
    """Run work() in a thread while the projector shows `title` and `detail(seconds)` with the dots
    going round. Returns what work() returns, or raises what it raised. If it takes longer than
    limit_s (late_error) or stop() says so, gives up on it; on_late gets its result if it comes."""
    box, lock = {}, threading.Lock()

    def go():
        try:
            result = work()
        except BaseException as e:  # noqa: BLE001 - handed to the main thread below
            box["error"] = e
            return
        with lock:
            late = box.get("gave_up")
            if not late:
                box["result"] = result
        if late and on_late:          # nobody is waiting for it any more (e.g. let the camera go)
            on_late(result)

    th = threading.Thread(target=go, name="camera-work", daemon=True)
    th.start()
    t0 = time.monotonic()
    try:
        while th.is_alive():
            took = time.monotonic() - t0
            if stop and stop():
                raise CalibrationError("stopped while the camera was starting")
            if limit_s is not None and took > limit_s:
                raise late_error or CalibrationError(f"{title} took too long")
            display.pg.event.pump()
            busy(display, say, title, detail(took) if callable(detail) else detail)
            th.join(1 / 15)
    except BaseException:
        # Given up on - a stop, the time limit, the projector failing, Ctrl+C: whatever work() still
        # brings back (a camera) goes to on_late, not nowhere
        with lock:
            box["gave_up"] = True
            done = "result" in box
            result = box.pop("result", None)
        if done and on_late:
            on_late(result)
        raise
    if "error" in box:
        raise box["error"]
    return box.get("result")


def close_camera(display, say, opened, title="Closing the camera"):
    """Close the camera, but not for ever: CameraStuck if it hangs (seen after the camera stopped
    sending pictures, which left setup frozen)."""
    if opened is None:
        return
    try:
        while_busy(display, say, lambda: _rig_of(opened).close(), title, "", limit_s=CLOSE_S,
                   late_error=CameraStuck(STUCK))
    except CameraStuck:
        log.error("The camera didn't close within %.0f s", CLOSE_S)
        raise


def _no_pictures():
    from .camera import camera_users
    others = [u for u in camera_users() if u["comm"] != "koi-camera"]
    if others:
        who = ", ".join(f"{u['comm']} (process {u['pid']})" for u in others[:3])
        log.error("The camera is also open in: %s", who)
        return (f"The camera started but sent no pictures: {who} is using it too. "
                "Stop that, then restart the pond.")
    return ("The camera started but sent no pictures. Check its ribbon cable at both ends and restart the "
            "Pi. (If another program is using the camera, `sudo fuser -v /dev/video0` shows which.)")


def start_camera(display, say, opener, limit_s=CAMERA_START_S, stop=None, tries=CAMERA_TRIES):
    """Open the camera in a thread while the projector shows that it's working. The AI Camera loads
    its model while starting - minutes, the first time - and until now the floor just went blank.
    Then check it actually sends pictures: once, it started with every buffer refused ("Device or
    resource busy") and no picture ever came. It's closed and opened again (up to `tries` times).
    stop: returns True to give up (the service is stopping)."""
    from .camera import free_camera
    free_camera()        # a leftover pond camera process from an earlier run holds on to it
    t0 = time.monotonic()
    log.info("Starting the camera (the AI Camera's first model load can take a few minutes)")
    for attempt in range(1, tries + 1):
        def work():
            opened = opener()
            try:
                _first_frame(_rig_of(opened))
            except TimeoutError:
                raise _NoFrames(opened) from None
            return opened

        def detail(took, attempt=attempt):
            if attempt == 1:
                return f"Loading the AI Camera's model - the first time can take a few minutes ({_clock(took)})"
            return f"The camera sent no pictures - trying again ({attempt} of {tries}, {_clock(took)})"
        try:
            # (one time budget for all the tries: setup has its own limit for the watchdog's sake)
            left = limit_s - (time.monotonic() - t0)
            if left <= 0:
                raise CalibrationError(f"The camera didn't start within {limit_s / 60:.0f} minutes. "
                                       "Check its cable, then restart the pond.")
            opened = while_busy(display, say, work, "Starting the camera", detail, limit_s=left,
                                late_error=CalibrationError(
                                    f"The camera didn't start within {limit_s / 60:.0f} minutes. "
                                    "Check its cable, then restart the pond."),
                                stop=stop, on_late=_close)
        except _NoFrames as e:
            log.warning("The camera started but sent no pictures (try %d of %d)", attempt, tries)
            close_camera(display, say, e.opened, "Restarting the camera")
            if attempt == tries:
                raise CalibrationError(_no_pictures()) from None
            end = time.monotonic() + 5.0      # a few seconds for the camera port to settle
            while time.monotonic() < end:
                if stop and stop():
                    raise CalibrationError("stopped while the camera was starting") from None
                display.pg.event.pump()
                busy(display, say, "Restarting the camera", "It sent no pictures - trying again")
                time.sleep(1 / 15)
            continue
        log.info("Camera ready after %.0f s", time.monotonic() - t0)
        return opened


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
    # Only the blob around the brightest spot: the dot's light bouncing off a wall makes a second
    # bright patch, and averaging the two would put the dot between them
    py, px = np.unravel_index(int(np.argmax(small)), small.shape)
    r = max(8, int(0.08 * max(small.shape)))
    y0, x0 = max(0, py - r), max(0, px - r)
    win = mask[y0:py + r + 1, x0:px + r + 1]
    ys, xs = np.nonzero(win)
    ys, xs = ys + y0, xs + x0
    sh, sw = small.shape
    if ys.min() == 0 or xs.min() == 0 or ys.max() == sh - 1 or xs.max() == sw - 1:
        # Touching the edge of the picture: a dot cut off (its middle would be wrong), or the dot's
        # light on a wall beyond what the camera sees. Either way, not a dot to line up on.
        return None, peak
    wts = small[ys, xs]
    cx = float((xs * wts).sum() / wts.sum()) * 2 + 0.5
    cy = float((ys * wts).sum() / wts.sum()) * 2 + 0.5
    return (cx, cy), peak


def consistent(cam, pond, cam_size, pond_size, tol):
    """The largest set of dots that agree on one believable floor mapping (every 4 of them tried:
    at most 495 for 12 dots), as a boolean mask - or None if no 4 dots make a believable one.
    A dot the camera didn't really see (it was out of view, and light on the wall was taken for
    it) disagrees with the rest and is left out, instead of bending the whole mapping."""
    from itertools import combinations
    cam, pond = np.asarray(cam, float), np.asarray(pond, float)
    best, best_err = None, float("inf")
    for idx in combinations(range(len(cam)), 4):
        try:
            H = find_homography(cam[list(idx)], pond[list(idx)])
        except ValueError:
            continue
        if homography_problem(H, cam_size, pond_size):
            continue
        err = np.array(reprojection_errors(H, cam, pond))
        inl = err < tol
        score = float(np.sqrt((err[inl] ** 2).mean())) if inl.any() else float("inf")
        if best is None or inl.sum() > best.sum() or (inl.sum() == best.sum() and score < best_err):
            best, best_err = inl, score
    return best


def describe_dots(targets, size):
    """Where some dots are on the picture, in the floor test's terms (corners 1-4)."""
    W, H = size
    sides = []
    for name, test in (("top (corners 1-2 in the floor test)", lambda x, y: y < 0.3 * H),
                       ("bottom (corners 3-4)", lambda x, y: y > 0.7 * H),
                       ("left (corners 1 and 4)", lambda x, y: x < 0.3 * W),
                       ("right (corners 2 and 3)", lambda x, y: x > 0.7 * W)):
        n = sum(1 for x, y in targets if test(x, y))
        if n and n >= len(targets) / 2:
            sides.append(name)
    return " and ".join(sides) if sides else "around the picture"


def save_view(path, img, dots, size_cam):
    """What the camera saw, with each dot marked where it was found (green: used, red: left out),
    numbered 1-12 in the order they were shown. For checking the camera covers the picture."""
    try:
        import pygame
        g = np.clip(np.asarray(img, dtype=np.float32), 0, 255)
        g = (255 * (g / max(1.0, float(np.percentile(g, 99.5)))) ** 0.6).clip(0, 255).astype(np.uint8)
        surf = pygame.surfarray.make_surface(np.repeat(g.T[:, :, None], 3, axis=2))
        pygame.font.init()
        font = pygame.font.Font(None, 22)
        for k, d in enumerate(dots):
            if d.get("camera") is None:
                continue
            x, y = (int(v) for v in d["camera"])
            color = (40, 220, 90) if d.get("used", True) else (240, 50, 50)
            pygame.draw.circle(surf, color, (x, y), 9, 2)
            surf.blit(font.render(str(k + 1), True, color), (x + 10, y - 8))
        tmp = path.with_name(path.stem + ".tmp.png")
        pygame.image.save(surf, str(tmp))
        tmp.replace(path)
        log.info("What the camera saw: %s", path)
    except Exception as e:  # noqa: BLE001 - a picture for checking, never worth failing over
        log.warning("Couldn't save the camera's view (%s)", e)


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

    # (failures are shown on the projector by whoever called: setup or `koi-pond calibrate`)
    view = out_path.parent / "calibration-view.png"
    if len(found) < 4:
        save_view(view, grey, dots, rig.size)
        raise CalibrationError(
            f"Only saw {len(found)} of 12 dots. Check the camera can see the whole projection, "
            f"the lens is focused, and the room isn't too bright. What the camera saw: {view}")

    seen = [d for d in dots if d["camera"] is not None]
    missing = [tuple(d["target"]) for d in dots if d["camera"] is None]

    def fail(why, left_out=()):   # keep the old calibration: a wrong one is worse than a rough one
        save_view(view, grey, dots, rig.size)
        where = left_out or missing
        hint = (f" The dots that don't fit are at the {describe_dots(where, (W, H))} of the picture: the camera "
                "probably can't see that part (light on a wall was taken for those dots). Point the camera "
                "toward the middle of the picture so it sees all of it." if where else
                " Check the camera sees the whole projection and nothing moved.")
        raise CalibrationError(f"Saw {len(found)} dots, but {why}. The previous calibration is kept.{hint} "
                               f"What the camera saw: {view} (green: dots used, red: left out).")

    cam = np.array([f[0] for f in found])
    pond = np.array([f[1] for f in found])
    keep = np.ones(len(cam), bool)
    if len(found) >= 6:
        best = consistent(cam, pond, rig.size, (W, H), max(15.0, 0.04 * min(W, H)))
        if best is None:
            fail("no four of them make a sensible floor")
        if best.sum() < max(6, len(found) - 4):
            for d, ok in zip(seen, best):
                d["used"] = bool(ok)
            fail(f"only {int(best.sum())} of them line up with each other",
                 [tuple(d["target"]) for d, ok in zip(seen, best) if not ok] + missing)
        keep = best
        if not keep.all():
            for d, ok in zip(seen, keep):
                d["used"] = bool(ok)
            log.info("Leaving out %d dot(s) that don't line up with the rest (%s): the camera may not see "
                     "the %s of the picture", int((~keep).sum()),
                     ", ".join(str(dots.index(d) + 1) for d, ok in zip(seen, keep) if not ok),
                     describe_dots([tuple(d["target"]) for d, ok in zip(seen, keep) if not ok], (W, H)))
    cam, pond = cam[keep], pond[keep]
    used = int(keep.sum())
    if not keep.all():   # (on the result screen, the dots left out are red too)
        out = {tuple(d["target"]) for d, ok in zip(seen, keep) if not ok}
        results = [((px, py), ok and (round(px), round(py)) not in out) for (px, py), ok in results]
    try:
        Hm = find_homography(cam, pond)
    except ValueError as e:
        fail(str(e))
    errs = np.array(reprojection_errors(Hm, cam, pond))
    why = homography_problem(Hm, rig.size, (W, H))
    if why:
        fail(why)
    # The lens bends straight lines a little: with enough dots, straighten them out too (and keep
    # the bend only when it clearly fits better, and still makes a sensible floor)
    k1, Hk, rms_k = fit_lens(cam, pond, rig.size)
    if k1 and homography_problem(Hk, rig.size, (W, H)):
        log.info("Not using a lens correction of %+.3f: it doesn't make a sensible floor", k1)
        k1 = 0.0
    if k1:
        rms0 = float(np.sqrt((errs ** 2).mean()))
        log.info("Lens correction %+.3f: error %.1f px -> %.1f px", k1, rms0, rms_k)
        Hm = Hk
        ux, uy = undistort(cam[:, 0], cam[:, 1], k1, rig.size)
        errs = np.array(reprojection_errors(Hm, np.column_stack([ux, uy]), pond))
    rms = float(np.sqrt((errs ** 2).mean()))
    if rms > .025 * min(W, H):
        fail(f"the remaining error is {rms:.1f}px")
    mapper = Mapper(rig.size, (W, H), Hm, k1)
    from .alignment import regional_gain
    grid = regional_gain(grey, ref, mapper) if color else None
    mapper.save(out_path, {"flip": list(getattr(display, "flip", (False, False))), "grid": grid,
                           "rgb_gain": gain, "rms_error_px": round(rms, 2), "dots_seen": len(found), "dots_used": used, "dots": dots,
                           "contrast": round(contrast, 1) if contrast else None})
    log.info("Saved %s (%d dots seen, %d used, rms error %.1f px)", out_path, len(found), used, rms)
    save_view(view, grey, dots, rig.size)
    unseen = [k + 1 for k, d in enumerate(dots) if d["camera"] is None or d.get("used") is False]
    if unseen:
        log.warning("The camera didn't see dot%s %s, at the %s of the picture: it can't follow anyone there. "
                    "Point it toward the middle of the picture (what it saw: %s)", "s" if len(unseen) > 1 else "",
                    ", ".join(map(str, unseen)), describe_dots([tuple(dots[k - 1]["target"]) for k in unseen], (W, H)),
                    view)

    # Show what the camera covers, so you can see whether it sees the whole pond.
    cw, ch = rig.size
    edge = [(x, 0) for x in np.linspace(0, cw, 20)] + [(cw, y) for y in np.linspace(0, ch, 15)] + \
           [(x, ch) for x in np.linspace(cw, 0, 20)] + [(0, y) for y in np.linspace(ch, 0, 15)]
    # (clamped: an edge of the camera's view close to the horizon maps very far out on the floor)
    outline = [tuple(min(10.0 * W, max(-10.0 * W, v)) for v in mapper.to_pond(x, y)) for x, y in edge]

    def draw_result():
        pg.draw.lines(canvas, (0, 220, 255), True, outline, 3)
        for (px, py), ok in results:
            pg.draw.circle(canvas, (0, 200, 90) if ok else (200, 40, 40), (px, py), 9)
        dots_text = f"{len(found)}/12 dots" if used == len(found) else f"{used} of {len(found)} dots used"
        say(canvas, f"Calibrated: {dots_text}, error {rms:.1f}px", (W // 2, H // 2 - 20), 34)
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


FOCUS_S = 180         # the longest the focus step waits (press Enter or click when it's done)


def focus(display, rig, say, seconds=FOCUS_S, ping=None, stop=None):
    """A relative edge score from the same projected checkerboard at each lens setting. Turn the
    lens slowly; when the score has peaked, press Enter (or space, or click) to go on - or it goes on
    by itself after `seconds`. The score shown is the middle of the last few frames, so it doesn't
    jump about. ping: called every frame (the service's watchdog); stop: returns True to end early."""
    pg = display.pg
    width, height = display.size
    canvas = display.canvas
    start = time.monotonic()
    best = score = 0.0
    recent = []
    last_left = -1
    log.info("Focus: up to %d s with the checkerboard (Enter or a click when it's sharp)", seconds)
    while time.monotonic() - start < seconds:
        if ping:
            ping()
        if stop and stop():
            return
        done = False
        for ev in pg.event.get():
            if time.monotonic() - start < 3:
                continue                   # (a key still held from starting setup isn't "done")
            if ev.type == pg.KEYDOWN and ev.key in (pg.K_RETURN, pg.K_KP_ENTER, pg.K_SPACE):
                done = True
            elif ev.type == pg.MOUSEBUTTONDOWN and getattr(ev, "button", 1) == 1:
                done = True
        if done:
            log.info("Focus: done by hand after %d s", time.monotonic() - start)
            break
        canvas.fill((12, 12, 12))
        for i in range(14):
            for j in range(8):
                if (i+j) % 2:
                    canvas.fill((235, 235, 235), (width*(i+1)//16, height*(j+2)//11, width//16, height//11))
        left = max(0, int(seconds - (time.monotonic() - start)) + 1)
        say(canvas, f"Focus: turn the camera's focus ring slowly. Score {score:.1f}, best {best:.1f}",
            (width//2, 30), 24)
        say(canvas, f"Press Enter or click when it's as sharp as it gets ({_clock(left)} left)",
            (width//2, 62), 22, (200, 210, 220))
        bar = int(width * 0.5 * min(1.0, score / best)) if best else 0
        canvas.fill((60, 60, 60), (width//4, height - 36, width//2, 14))
        canvas.fill((90, 220, 120) if best and score >= .97 * best else (230, 200, 90),
                    (width//4, height - 36, bar, 14))
        if best and score < .9*best:
            say(canvas, "Turn back slowly toward the best score", (width//2, 94), 22, (255, 215, 120))
        display.present()
        frame = _grab(rig, 3)
        edges = np.diff(frame, axis=1)
        recent.append(float(np.percentile(abs(edges), 99)))
        del recent[:-5]
        score = float(np.median(recent))
        best = max(best, score)
        if left != last_left and left % 10 == 0:
            log.info("Focus %d s left, current %.1f, best %.1f", left, score, best)
            last_left = left
    log.info("Focus: best score %.1f, ended on %.1f", best, score)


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
