"""Camera -> projector mapping (planar homography), numpy only."""
from __future__ import annotations

import json
import logging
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
    return H / H[2, 2]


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
    def load(cls, path, cam_size, pond_size):
        try:
            with open(path) as f:
                data = json.load(f)
        except FileNotFoundError:
            log.warning("No calibration yet (%s) - run 'koi-pond calibrate'. Using a rough guess.", path)
            return cls(cam_size, pond_size)
        except (OSError, ValueError) as e:
            log.error("Could not read calibration %s: %s", path, e)
            return cls(cam_size, pond_size)
        H = np.asarray(data["homography"], dtype=np.float64)
        # Rescale if the camera or canvas size changed since calibration.
        ccw, cch = data.get("camera_size", cam_size)
        pcw, pch = data.get("pond_size", pond_size)
        S_cam = np.diag([ccw / cam_size[0], cch / cam_size[1], 1.0])
        S_pond = np.diag([pond_size[0] / pcw, pond_size[1] / pch, 1.0])
        H = S_pond @ H @ S_cam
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
        with open(path, "w") as f:
            json.dump(data, f, indent=2)
