"""Is the camera still lined up with the picture?

Ceiling mounts get knocked and slip, a projector gets nudged when someone changes its input, and
everything shifts a little as the house warms and cools. When the mapping from camera to picture
is off, the fish dodge the wrong spot and the piano keys play under the wrong foot.

So, when the floor has been empty for a while, the pond blinks: the picture goes black for about
eight seconds while twelve dots are shown one at a time, just like calibration. Where the camera
sees each dot says how well the stored mapping still fits:

  * close enough: nothing changes (the check is logged)
  * off: the twelve dots are a fresh calibration, so the mapping is refitted from them, saved,
    and handed to the camera straight away - a moved camera *or* a moved projector is fixed
  * dots missing (the camera can't see the picture any more, lights too bright): logged and
    tried again later; after three misses in a row, the pond asks a grown-up to run setup

Someone stepping onto the floor stops the check at once and the picture comes straight back.

A camera that is knocked during play is handled in the camera itself (camera.ShiftWatch): it
follows the move at once from the room around the picture, then asks for a check here to confirm.
"""
from __future__ import annotations

import json
import logging
import time

import numpy as np

log = logging.getLogger("koipond.aligncheck")


class AlignCheck:
    SETTLE_S = 0.6      # black, before the reference picture
    DOT_S = 0.45        # each dot is up this long before its picture is asked for
    WAIT_S = 3.0        # a picture that hasn't come by then: give up this time
    FIRST_S = 120.0     # the first check after start: a camera knocked while the pond was off
    RETRY_S = 600.0     # after a check that couldn't finish

    def __init__(self, link, shared, mapper, size, cfg, cal_path=None, now=None):
        self.link, self.shared, self.mapper = link, shared, mapper
        self.size = tuple(size)
        self.cfg = cfg
        self.cal_path = cal_path
        W, H = self.size
        cols, rows = 4, 3      # the same twelve places as calibration
        self.targets = [(W * (0.12 + 0.76 * i / (cols - 1)), H * (0.15 + 0.70 * j / (rows - 1)))
                        for j in range(rows) for i in range(cols)]
        self.radius = max(16, int(min(W, H) * 0.045))
        now = time.monotonic() if now is None else now
        self.next_due = now + self.FIRST_S
        self.empty_since = now
        self.soon = False
        self.failures = 0
        self.run = None
        self.last = None       # the last result (for status and tests)

    @property
    def active(self):
        return self.run is not None

    # ------------------------------------------------------------------ when
    def due(self, now, people, can_show):
        """people: how many are on the floor (not counting the mouse pointer). can_show: the pond is
        awake or resting (not dark, no menu or setup in the way)."""
        if people:
            self.empty_since = None
            return False
        if self.empty_since is None:
            self.empty_since = now
        if not can_show or not self.mapper.calibrated:
            return False
        quiet = now - self.empty_since
        if self.soon:
            return quiet >= self.soon
        return now >= self.next_due and quiet >= float(self.cfg.get("empty_seconds", 90))

    def check_soon(self, quiet=20.0):
        """Check once the floor has been clear for `quiet` seconds (a knock, `koi-pond align`)."""
        self.soon = min(self.soon or quiet, quiet)

    # ------------------------------------------------------------------ running
    def start(self, now):
        log.info("Alignment check: the floor has been empty - showing %d dots", len(self.targets))
        self.link.hold_exposure(True)
        self.run = {"phase": "settle", "t": now, "rid": None, "ref": None, "i": 0, "seen": []}

    def _finish(self, now, result):
        self.link.hold_exposure(False)
        self.run = None
        self.soon = False
        result["t"] = time.time()
        self.last = result
        if result.get("aborted"):
            self.next_due = now + 60.0                 # (back to waiting for an empty floor)
        elif result.get("ok"):
            self.failures = 0
            self.next_due = now + 60.0 * float(self.cfg.get("every_minutes", 30))
        else:
            self.failures += 1
            self.next_due = now + self.RETRY_S
        result["failures"] = self.failures
        return result

    def abort(self, now, why):
        log.info("Alignment check stopped: %s", why)
        return self._finish(now, {"ok": False, "aborted": why})

    def step(self, now, people):
        """Advance the check; call every frame while active. Returns the result when it ends."""
        r = self.run
        if r is None:
            return None
        if people:
            return self.abort(now, "someone came onto the floor")
        if r["rid"] is not None:                      # waiting for a picture
            gray = self.shared.take_check_frame(r["rid"])
            if gray is None:
                if now - r["asked"] > self.WAIT_S:
                    return self.abort(now, "the camera sent no picture")
                return None
            r["rid"] = None
            img = np.asarray(gray, dtype=np.float32)
            if r["phase"] == "settle":
                r["ref"] = img
                r["phase"], r["t"] = "dot", now
            else:
                from .calibrate import find_dot
                pos, peak = find_dot(np.clip(img - r["ref"], 0, None), min_peak=15.0)
                r["seen"].append((pos, self.targets[r["i"]], round(float(peak))))
                r["i"] += 1
                r["t"] = now
                if r["i"] >= len(self.targets):
                    return self._finish(now, self._evaluate(r["seen"]))
            return None
        wait = self.SETTLE_S if r["phase"] == "settle" else self.DOT_S
        if now - r["t"] >= wait:
            r["rid"] = self.link.request()
            r["asked"] = now
        return None

    def draw(self, canvas):
        """While checking: black, and the current dot (drawn last, over everything)."""
        r = self.run
        if r is None:
            return
        import pygame
        canvas.fill((0, 0, 0))
        if r["phase"] == "dot" and r["i"] < len(self.targets):
            pygame.draw.circle(canvas, (255, 255, 255), [int(v) for v in self.targets[r["i"]]], self.radius)

    # ------------------------------------------------------------------ verdict
    def _evaluate(self, seen):
        from .geometry import apply, find_homography, homography_problem, reprojection_errors
        found = [(p, t) for p, t, _ in seen if p is not None]
        W, H = self.size
        res = {"seen": len(found), "of": len(seen), "peaks": [pk for _, _, pk in seen]}
        if len(found) < 6:
            log.warning("Alignment check: the camera saw only %d of %d dots", len(found), len(seen))
            return dict(res, ok=False, why=f"saw only {len(found)} of {len(seen)} dots")
        cam = np.array([f[0] for f in found], dtype=np.float64)
        pond = np.array([f[1] for f in found], dtype=np.float64)
        errs = np.array([np.hypot(*np.subtract(apply(self.mapper.H, *c), t)) for c, t in zip(cam, pond)])
        med = float(np.median(errs))
        tol = float(self.cfg.get("tolerance", 0.015)) * min(W, H)
        res.update(error_px=round(med, 1), tolerance_px=round(tol, 1))
        if med <= tol:
            log.info("Alignment check: still lined up (off by %.1f px)", med)
            return dict(res, ok=True, moved=False)
        try:
            Hm = find_homography(cam, pond)
            e = np.array(reprojection_errors(Hm, cam, pond))
            keep = e < max(15.0, 3 * float(np.median(e)))
            if keep.sum() >= 6 and not keep.all():
                cam, pond = cam[keep], pond[keep]
                Hm = find_homography(cam, pond)
                e = np.array(reprojection_errors(Hm, cam, pond))
        except ValueError as ex:
            return dict(res, ok=False, why=str(ex))
        rms = float(np.sqrt((e ** 2).mean()))
        why = homography_problem(Hm, self.mapper.cam_size, self.size)
        if why or rms > 0.02 * min(W, H):
            log.warning("Alignment check: off by %.0f px, and the dots don't fit a new mapping (%s)",
                        med, why or f"{rms:.1f} px left over")
            return dict(res, ok=False, why=why or f"the dots don't fit together ({rms:.1f} px)")
        log.warning("Alignment check: off by %.0f px - the camera or projector moved; realigned "
                    "(%.1f px left over)", med, rms)
        return dict(res, ok=True, moved=True, H=[list(map(float, row)) for row in Hm], rms_px=round(rms, 2))

    # ------------------------------------------------------------------ applying
    def apply(self, H, why):
        """Use a new mapping: here, in the camera, and in calibration.json (so a restart keeps it)."""
        self.mapper.H = [list(map(float, row)) for row in H]
        self.mapper.calibrated = True
        self.link.send_homography(self.mapper.H)
        if self.cal_path is not None:
            save_mapping(self.mapper, self.cal_path, why)


def save_mapping(mapper, path, why):
    """Save mapper's mapping, keeping what else calibration.json knows (colour balance, contrast)."""
    extra = {}
    try:
        with open(path) as f:
            old = json.load(f)
        extra = {k: v for k, v in old.items() if k not in ("version", "created", "camera_size", "pond_size", "homography")}
    except (OSError, ValueError):
        pass
    # The in-memory map is already in the current display orientation. Tag it accordingly
    # so restarting after a camera knock cannot apply a second flip to the same map.
    flip = getattr(mapper, "flip", None)
    if flip is not None:
        previous = extra.get("flip")
        grid = extra.get("grid")
        if isinstance(previous, list) and len(previous) == 2 and isinstance(grid, list) and len(grid) == 12:
            extra["grid"] = [grid[(2-y if previous[1] != flip[1] else y)*4 +
                                  (3-x if previous[0] != flip[0] else x)]
                             for y in range(3) for x in range(4)]
        extra["flip"] = list(flip)
    extra.update(adjusted=time.strftime("%Y-%m-%dT%H:%M:%S"), adjusted_why=why)
    try:
        mapper.save(path, extra)
    except OSError as e:
        log.warning("Couldn't save the new mapping (%s)", e)
