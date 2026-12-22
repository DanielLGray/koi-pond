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

The dots also time the projector. While the check runs the camera sends a small picture of every
frame with the moment it was taken; the time from a dot being handed to the projector to the
camera seeing it light up is how far behind the picture on the floor is. The pond draws people
that much further along their way (tracker.PeopleTracker.predict).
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
        self.lags = []         # this check's projector timings (s)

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
        self._timing(True)
        self.lags = []
        self.run = {"phase": "settle", "t": now, "rid": None, "ref": None, "i": 0, "seen": [],
                    "drawn": None, "shown": None, "frames": []}

    def _timing(self, on):
        fn = getattr(self.link, "time_frames", None)
        if fn:
            fn(on)

    def _finish(self, now, result):
        self.link.hold_exposure(False)
        self._timing(False)
        self.run = None
        if len(self.lags) >= 4 and not result.get("aborted"):
            result["display_lag_ms"] = round(1000 * float(np.median(self.lags)), 1)
            result["lag_samples"] = len(self.lags)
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
        take = getattr(self.shared, "take_lag_frames", None)
        if take:
            r["frames"].extend(take())
            del r["frames"][:-60]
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
                lag = self._lag(r, pos)
                if lag is not None:
                    self.lags.append(lag)
                r["i"] += 1
                r["t"] = now
                r["drawn"] = r["shown"] = None      # (the pictures are kept: they're the next dot's "before")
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
            if r["drawn"] is None:
                r["drawn"] = r["i"]

    def presented(self, t):
        """The app has just handed a frame to the projector (time.monotonic()). The first one with
        the current dot on it starts that dot's clock."""
        r = self.run
        if r is not None and r["phase"] == "dot" and r["drawn"] == r["i"] and r["shown"] is None:
            r["shown"] = t

    # ------------------------------------------------------------------ how late the projector is
    def _lag(self, r, pos):
        """Seconds from handing dot i to the projector to it lighting up on the floor, from the
        small pictures the camera sent around then (each with when it was taken), or None."""
        shown, frames = r["shown"], sorted(r["frames"], key=lambda f: f[1])
        if shown is None or len(frames) < 4:
            return None
        if pos is not None:
            cx, cy = pos
        else:
            return None                    # (not seen at all: nothing to time)
        small = frames[0][0]
        sh, sw = small.shape[:2]
        fh, fw = self.mapper.cam_size[1], self.mapper.cam_size[0]
        kx, ky = sw / float(fw), sh / float(fh)
        x, y = int(round(cx * kx)), int(round(cy * ky))
        rad = 2
        if not (rad <= x < sw - rad and rad <= y < sh - rad):
            return None
        stamps = [f[1] for f in frames]
        gaps = np.diff(stamps)
        period = float(np.median(gaps)) if len(gaps) else 1 / 30
        readout = 0.8 * period              # rolling shutter: lower rows are read later
        mids, levels = [], []
        for img, stamp, exposure in frames:
            patch = np.asarray(img[y - rad:y + rad + 1, x - rad:x + rad + 1], dtype=np.float32)
            levels.append(float(patch.mean()))
            mids.append(stamp + exposure / 2.0 + (cy / fh) * readout)
        levels = np.array(levels)
        before = levels[[i for i, m in enumerate(mids) if shown - 0.4 < m < shown]]
        if not len(before):
            return None
        base = float(np.median(before))
        lv = levels - base
        top = float(lv.max())
        if top < 8.0:
            return None
        half = 0.5 * top
        for i in range(1, len(lv)):
            if lv[i] >= half and mids[i] > shown - 0.02:
                a, b = lv[i - 1], lv[i]
                f = (half - a) / (b - a) if b > a else 1.0
                t50 = mids[i - 1] + f * (mids[i] - mids[i - 1])
                lag = t50 - shown
                return lag if 0.0 <= lag <= 0.5 else None
        return None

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
        # (through the lens correction: the mapping works on straightened camera pixels)
        ux, uy = self.mapper.undistort(cam[:, 0], cam[:, 1])
        cam = np.column_stack([ux, uy])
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
