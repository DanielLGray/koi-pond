"""Camera -> projector mapping (planar homography), numpy only."""
from __future__ import annotations

import json
import logging
import os
import time

import numpy as np

log = logging.getLogger("koipond.geometry")


def _normalise(pts):
    c = pts.mean(axis=0)
    d = np.sqrt(((pts - c) ** 2).sum(axis=1)).mean() or 1.0
    s = np.sqrt(2) / d
    T = np.array([[s, 0, -s * c[0]], [0, s, -s * c[1]], [0, 0, 1]])
    hp = np.column_stack([pts, np.ones(len(pts))]) @ T.T
    return hp[:, :2], T


def find_homography(src, dst):
    """Least-squares DLT homography mapping src (Nx2) -> dst (Nx2), N >= 4."""
    src = np.asarray(src, dtype=np.float64)
    dst = np.asarray(dst, dtype=np.float64)
    if len(src) < 4 or len(src) != len(dst):
        raise ValueError("need at least 4 point pairs")
    s, Ts = _normalise(src)
    d, Td = _normalise(dst)
    rows = []
    for (x, y), (u, v) in zip(s, d):
        rows.append([-x, -y, -1, 0, 0, 0, u * x, u * y, u])
        rows.append([0, 0, 0, -x, -y, -1, v * x, v * y, v])
    _, _, vt = np.linalg.svd(np.asarray(rows))
    Hn = vt[-1].reshape(3, 3)
    H = np.linalg.inv(Td) @ Hn @ Ts
    if not np.all(np.isfinite(H)) or abs(H[2, 2]) < 1e-12:
        raise ValueError("the points don't pin down a mapping (are they all in a line?)")
    return H / H[2, 2]


def homography_problem(H, cam_size, pond_size, strict=True):
    """None if H is a believable camera -> floor mapping, else what's wrong with it.

    A camera looking down at a flat floor sees it as a convex four-sided shape: the camera's
    corners must land in a convex quadrilateral of sensible size, with no "horizon" inside the
    picture. A few dots in a line can fit any old mapping exactly, so the fit error alone can't
    tell. strict=False (loading a saved one) only rejects what can't work at all, so an unusual
    mount that calibrated fine before isn't thrown away."""
    H = np.asarray(H, dtype=np.float64)
    if H.shape != (3, 3) or not np.all(np.isfinite(H)):
        return "not a valid mapping"
    cw, ch = cam_size
    corners = [(0, 0), (cw, 0), (cw, ch), (0, ch)]
    if not strict:
        q = [apply(H, x, y) for x, y in corners]
        area = 0.5 * abs(sum(q[i][0] * q[(i + 1) % 4][1] - q[(i + 1) % 4][0] * q[i][1] for i in range(4)))
        return None if all(map(np.isfinite, np.ravel(q))) and area > 1.0 else "the mapping squashes everything flat"
    if any(H[2, 0] * x + H[2, 1] * y + H[2, 2] <= 0 for x, y in corners):
        return "the camera's view folds over (the floor's horizon is inside the picture)"
    q = [apply(H, x, y) for x, y in corners]
    cross = []
    for i in range(4):
        (ax, ay), (bx, by), (cx, cy) = q[i], q[(i + 1) % 4], q[(i + 2) % 4]
        cross.append((bx - ax) * (cy - by) - (by - ay) * (cx - bx))
    if not (all(c > 0 for c in cross) or all(c < 0 for c in cross)):
        return "the camera's view comes out twisted, not a four-sided shape"
    area = 0.5 * abs(sum(q[i][0] * q[(i + 1) % 4][1] - q[(i + 1) % 4][0] * q[i][1] for i in range(4)))
    pa = float(pond_size[0] * pond_size[1])
    if not 0.02 * pa < area < 60 * pa:
        return f"the camera's view comes out {area / pa:.2g}x the size of the picture"
    return None


def apply(H, x, y):
    w = H[2][0] * x + H[2][1] * y + H[2][2]
    if abs(w) < 1e-9:
        w = 1e-9
    return ((H[0][0] * x + H[0][1] * y + H[0][2]) / w, (H[1][0] * x + H[1][1] * y + H[1][2]) / w)


def reprojection_errors(H, src, dst):
    return [float(np.hypot(*(np.subtract(apply(H, *s), d)))) for s, d in zip(src, dst)]


class Mapper:
    """Maps camera pixels to pond (render-canvas) pixels."""

    def __init__(self, cam_size, pond_size, H=None):
        self.cam_size = tuple(cam_size)
        self.pond_size = tuple(pond_size)
        self.calibrated = H is not None
        if H is None:
            # Uncalibrated guess: camera frame stretched over the whole pond.
            H = np.diag([pond_size[0] / cam_size[0], pond_size[1] / cam_size[1], 1.0])
        self.H = [list(map(float, r)) for r in np.asarray(H)]

    def to_pond(self, x, y):
        return apply(self.H, x, y)

    def scale_at(self, x, y):
        ax, ay = apply(self.H, x, y)
        bx, by = apply(self.H, x + 10, y)
        cx, cy = apply(self.H, x, y + 10)
        return (np.hypot(bx - ax, by - ay) + np.hypot(cx - ax, cy - ay)) / 20.0

    @classmethod
    def load(cls, path, cam_size, pond_size, flip=None):
        try:
            with open(path) as f:
                data = json.load(f)
        except FileNotFoundError:
            log.warning("No calibration yet (%s) - run 'koi-pond calibrate'. Using a rough guess.", path)
            return cls(cam_size, pond_size)
        except (OSError, ValueError) as e:
            log.error("Could not read calibration %s: %s", path, e)
            return cls(cam_size, pond_size)
        try:
            H = np.asarray(data["homography"], dtype=np.float64)
            # Rescale if the camera or canvas size changed since calibration.
            ccw, cch = data.get("camera_size", cam_size)
            pcw, pch = data.get("pond_size", pond_size)
            S_cam = np.diag([ccw / cam_size[0], cch / cam_size[1], 1.0])
            S_pond = np.diag([pond_size[0] / pcw, pond_size[1] / pch, 1.0])
            H = S_pond @ H @ S_cam
            old = data.get("flip", flip)
            if flip is not None and old is not None:
                for axis in (0, 1):
                    if old[axis] != flip[axis]:
                        H[axis] = pond_size[axis]*H[2] - H[axis]
            why = homography_problem(H, cam_size, pond_size, strict=False)
            if why:
                raise ValueError(why)
        except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError, AttributeError) as e:
            log.error("Calibration %s is damaged (%s) - run 'koi-pond calibrate'. Using a rough guess.", path, e)
            return cls(cam_size, pond_size)
        log.info("Loaded calibration from %s (rms error %.1f px)", path, data.get("rms_error_px", -1))
        return cls(cam_size, pond_size, H)

    def save(self, path, extra=None):
        data = {
            "version": 1,
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "camera_size": list(self.cam_size),
            "pond_size": list(self.pond_size),
            "homography": self.H,
        }
        data.update(extra or {})
        if os.path.isfile(path):
            # Keep the one being replaced (`koi-pond profile restore before-...`). A backup that
            # can't be made (full card, permissions, a filesystem without links) mustn't throw away
            # a calibration that has just worked.
            from pathlib import Path
            try:
                folder = Path(path).parent / "profiles"
                folder.mkdir(exist_ok=True)
                os.link(path, folder / f"before-{time.time_ns()}.json")
            except OSError as e:
                log.warning("Couldn't keep a copy of the old calibration (%s)", e)
        tmp = f"{path}.tmp"
        with open(tmp, "w") as f:     # write-then-rename: a power cut can't leave half a file
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
