"""Camera -> projector mapping (planar homography), numpy only."""
from __future__ import annotations

import json
import logging
import math
import os
import time

import numpy as np

log = logging.getLogger("koipond.geometry")

AI_CAMERA_HFOV = 66.0   # Raspberry Pi AI Camera: horizontal field of view, degrees (66 +/- 3)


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


# ---------------------------------------------------------------------------- the camera's lens
LENS_LIMIT = 0.25          # |k1| beyond this is no lens the pond would be used with: a bad fit


def _lens_f(cam_size):
    """A focal length to measure the bend in (the AI Camera's, for this picture size)."""
    return (cam_size[0] / 2.0) / math.tan(math.radians(AI_CAMERA_HFOV) / 2.0)


def undistort(x, y, k1, cam_size):
    """Straighten a camera pixel: moved out from (or in toward) the middle by k1 * r^2, r measured
    in focal lengths. Works on numbers or numpy arrays."""
    if not k1:
        return x, y
    cx, cy = cam_size[0] / 2.0, cam_size[1] / 2.0
    f = _lens_f(cam_size)
    dx, dy = x - cx, y - cy
    s = 1.0 + k1 * (dx * dx + dy * dy) / (f * f)
    return cx + dx * s, cy + dy * s


def fit_lens(cam, pond, cam_size):
    """The lens bend and mapping that fit the calibration's dots best: (k1, H, rms). k1 stays 0
    unless it clearly helps - twelve dots can be bent to fit anything a little."""
    cam = np.asarray(cam, dtype=np.float64)
    pond = np.asarray(pond, dtype=np.float64)

    def fit(k):
        ux, uy = undistort(cam[:, 0], cam[:, 1], k, cam_size)
        src = np.column_stack([ux, uy])
        H = find_homography(src, pond)
        e = np.array(reprojection_errors(H, src, pond))
        return float(np.sqrt((e ** 2).mean())), H

    rms0, H0 = fit(0.0)
    if len(cam) < 10:
        return 0.0, H0, rms0
    best = (rms0, 0.0, H0)
    for k in np.arange(-LENS_LIMIT, LENS_LIMIT + 1e-9, 0.01):
        try:
            r, H = fit(float(k))
        except ValueError:
            continue
        if r < best[0]:
            best = (r, float(k), H)
    lo = best[1]
    for k in np.arange(lo - 0.01, lo + 0.01 + 1e-9, 0.001):           # then finer
        try:
            r, H = fit(float(k))
        except ValueError:
            continue
        if r < best[0]:
            best = (r, float(k), H)
    rms, k1, H = best
    if k1 and rms < 0.75 * rms0 and rms0 - rms > 0.5 and abs(k1) < LENS_LIMIT:
        return round(k1, 4), H, rms
    return 0.0, H0, rms0


def undistort_box(cx, cy, bw, bh, k1, cam_size):
    """A camera box (middle, width, height) straightened through the lens correction."""
    if not k1:
        return cx, cy, bw, bh
    xs = np.array([cx - bw / 2, cx + bw / 2, cx + bw / 2, cx - bw / 2, cx])
    ys = np.array([cy - bh / 2, cy - bh / 2, cy + bh / 2, cy + bh / 2, cy])
    ux, uy = undistort(xs, ys, k1, cam_size)
    return float(ux[4]), float(uy[4]), float(ux[:4].max() - ux[:4].min()), float(uy[:4].max() - uy[:4].min())


BACKUPS = 30      # earlier calibrations kept in profiles/ (koi-pond profile undo)


class Mapper:
    """Maps camera pixels to pond (render-canvas) pixels.

    k1: the camera lens's barrel (k1 > 0 straightens it out) or pincushion bend, fitted at
    calibration (fit_lens). Straight lines on the floor come out slightly curved through a wide lens,
    and one flat mapping can't follow a curve: without this, the corners of the floor are off by a
    few centimetres. 0 = no correction (older calibrations)."""

    def __init__(self, cam_size, pond_size, H=None, k1=0.0):
        self.cam_size = tuple(cam_size)
        self.pond_size = tuple(pond_size)
        self.calibrated = H is not None
        if H is None:
            # Uncalibrated guess: camera frame stretched over the whole pond.
            H = np.diag([pond_size[0] / cam_size[0], pond_size[1] / cam_size[1], 1.0])
        self.H = [list(map(float, r)) for r in np.asarray(H)]
        self.k1 = float(k1) if math.isfinite(float(k1)) else 0.0

    def undistort(self, x, y):
        """A camera pixel as it would be through a perfect (pinhole) lens."""
        return undistort(x, y, self.k1, self.cam_size)

    def to_pond(self, x, y):
        if self.k1:
            x, y = undistort(x, y, self.k1, self.cam_size)
        return apply(self.H, x, y)

    def to_camera(self, x, y):
        """A pond pixel back to the camera pixel that sees it (through the lens's bend)."""
        ux, uy = apply(np.linalg.inv(np.asarray(self.H, dtype=np.float64)), x, y)
        if not self.k1:
            return ux, uy
        cx, cy = self.cam_size[0] / 2.0, self.cam_size[1] / 2.0
        f = _lens_f(self.cam_size)
        px, py = ux, uy
        for _ in range(8):          # (straightening moves a point by 1 + k1 r^2: undo it a step at a time)
            s = 1.0 + self.k1 * ((px - cx) ** 2 + (py - cy) ** 2) / (f * f)
            px, py = cx + (ux - cx) / s, cy + (uy - cy) / s
        return float(px), float(py)

    def scale_at(self, x, y):
        ax, ay = self.to_pond(x, y)
        bx, by = self.to_pond(x + 10, y)
        cx, cy = self.to_pond(x, y + 10)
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
            k1 = float(data.get("lens_k1", 0.0) or 0.0)
            if not (math.isfinite(k1) and abs(k1) <= LENS_LIMIT) or (ccw, cch) != tuple(cam_size):
                k1 = 0.0          # (a lens fitted to another picture size doesn't carry over)
        except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError, AttributeError) as e:
            log.error("Calibration %s is damaged (%s) - run 'koi-pond calibrate'. Using a rough guess.", path, e)
            return cls(cam_size, pond_size)
        log.info("Loaded calibration from %s (rms error %.1f px%s)", path, data.get("rms_error_px", -1),
                 f", lens correction {k1:+.3f}" if k1 else "")
        mapper = cls(cam_size, pond_size, H, k1)
        mapper.flip = flip
        return mapper

    def save(self, path, extra=None):
        data = {
            "version": 1,
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "camera_size": list(self.cam_size),
            "pond_size": list(self.pond_size),
            "homography": self.H,
            "lens_k1": round(self.k1, 5),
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
                # (every alignment check that realigns, a knocked camera and the keystone save one:
                # keep the latest BACKUPS, or over months they'd pile up into thousands)
                ours = sorted(p for p in folder.glob("before-*.json") if p.stem[7:].isdigit())
                for old in ours[:-BACKUPS]:
                    old.unlink()
            except OSError as e:
                log.warning("Couldn't keep a copy of the old calibration (%s)", e)
        tmp = f"{path}.tmp"
        with open(tmp, "w") as f:     # write-then-rename: a power cut can't leave half a file
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)


# ---------------------------------------------------------------------------- where people stand
# A camera sees a person as a box, and the box isn't where they stand. From the ceiling their head
# is nearer the camera, so it shows further out than their feet; from a wall the box reaches far up
# past them. The middle of the box can land half a metre or more from the child. But every upright
# thing points at one spot in the picture - where the camera's straight-down line would show
# (the "nadir"). Their feet are the end of the box nearest that spot: that point is on the floor,
# so the calibration maps it exactly, and the foot itself is a few centimetres further in.

def camera_pose(H, cam_size, hfov_deg=AI_CAMERA_HFOV):
    """The camera's position over the floor, from a camera->pond homography and the lens's field
    of view. Pond pixels are taken to be square on the floor: true of a projector looking straight
    down, near enough for one at a slight angle. Returns a dict, or None if the mapping doesn't
    come apart into a believable camera:
      nadir    (x, y) pond pixels: the floor point straight under the camera
      height   the camera's height above the floor, pond pixels
      tilt     degrees from looking straight down
      down     (x, y, w): where straight down shows in the picture (homogeneous: w ~ 0 = far away)"""
    try:
        cw, ch = cam_size
        f = (cw / 2.0) / math.tan(math.radians(float(hfov_deg)) / 2.0)
        K = np.array([[f, 0, cw / 2.0], [0, f, ch / 2.0], [0, 0, 1.0]])
        M = np.linalg.inv(K) @ np.linalg.inv(np.asarray(H, dtype=np.float64))   # pond -> camera rays
    except (np.linalg.LinAlgError, ValueError, TypeError, ZeroDivisionError):
        return None
    n1, n2 = np.linalg.norm(M[:, 0]), np.linalg.norm(M[:, 1])
    if not (np.isfinite(n1) and np.isfinite(n2)) or min(n1, n2) < 1e-12:
        return None
    lam = 2.0 / (n1 + n2)
    r1, r2, t = M[:, 0] * lam, M[:, 1] * lam, M[:, 2] * lam
    if t[2] < 0:                      # the floor is in front of the camera
        r1, r2, t = -r1, -r2, -t
    # Pond pixels are only roughly square on the floor and the lens figure is nominal: allow some
    # slack, but not a mapping that is nothing like a camera over a floor
    if abs(n1 - n2) / max(n1, n2) > 0.35 or abs(float(r1 @ r2)) > 0.35:
        return None
    R = np.column_stack([r1, r2, np.cross(r1, r2)])
    U, _, Vt = np.linalg.svd(R)
    R = U @ Vt
    C = -R.T @ t
    if not np.all(np.isfinite(C)) or abs(C[2]) < 1.0:
        return None
    down = K @ (R @ np.array([0.0, 0.0, -math.copysign(1.0, C[2])]))
    up = math.copysign(1.0, C[2])          # which way of the floor's third axis is up, toward the camera
    t = -R @ C                             # (after squaring R up)
    return {"nadir": (float(C[0]), float(C[1])), "height": abs(float(C[2])),
            "tilt": math.degrees(math.acos(min(1.0, abs(float(R[2, 2]))))),
            "down": tuple(float(v) for v in down),
            "P": K @ np.column_stack([R, t]), "up": up}


def camera_nadir(H, cam_size, hfov_deg=AI_CAMERA_HFOV):
    """(x, y, height, tilt) from camera_pose, or None."""
    p = camera_pose(H, cam_size, hfov_deg)
    return None if p is None else (p["nadir"][0], p["nadir"][1], p["height"], p["tilt"])


def _toward_down(pose, cx, cy):
    """Unit vector from (cx, cy) toward where straight down shows in the picture, and how far that is."""
    dx, dy, dw = pose["down"]
    if dw > 1e-9:
        u = np.array([dx / dw - cx, dy / dw - cy])
        dist = float(np.hypot(*u))
    else:
        u, dist = np.array([dx, dy]), float("inf")
    n = float(np.hypot(*u))
    return (u / n if n > 1e-9 else None), dist


def standing_height(pose, box, feet, cam_size=None, radius=0.0):
    """How tall something standing at `feet` (pond pixels) is, in pond pixels, from its camera box
    (cx, cy, w, h): the top of an upright person is the end of the box away from straight down,
    and it is straight above their feet. radius: how far the far side of their head is from the
    middle (pond pixels) - the box's end is that, not the middle of the head. 0 when the picture
    can't tell: right under the camera (the box is the top of their head), or the top cut off by
    the edge of the picture."""
    cx, cy, bw, bh = box
    u, dist = _toward_down(pose, cx, cy)
    if u is None or bw <= 0 or bh <= 0 or dist < 0.6 * math.hypot(bw, bh):
        return 0.0
    t = min((bw / 2) / abs(u[0]) if abs(u[0]) > 1e-9 else float("inf"),
            (bh / 2) / abs(u[1]) if abs(u[1]) > 1e-9 else float("inf"))
    qx, qy = cx - u[0] * t, cy - u[1] * t                 # the top of their head, in the picture
    if cam_size is not None:
        cw, ch = cam_size
        if qx < 2 or qy < 2 or qx > cw - 2 or qy > ch - 2:
            return 0.0
    P = np.asarray(pose["P"], dtype=np.float64)
    fx, fy = feet
    away = np.array([fx, fy]) - np.array(pose["nadir"])
    n = float(np.hypot(*away))
    if radius and n > 1e-6:
        fx, fy = fx + away[0] / n * radius, fy + away[1] / n * radius
    a = P @ np.array([fx, fy, 0.0, 1.0])
    b = P[:, 2] * pose["up"]                              # one pond pixel straight up
    # (a + h b) projects onto (qx, qy): least squares in h over both coordinates
    c = np.array([b[0] - qx * b[2], b[1] - qy * b[2]])
    d = np.array([qx * a[2] - a[0], qy * a[2] - a[1]])
    den = float(c @ c)
    if den < 1e-12:
        return 0.0
    h = float(c @ d) / den
    return h if math.isfinite(h) and h > 0 else 0.0


def foot_point(H, pose, box, foot_px):
    """Pond position of the feet of something whose camera box is (cx, cy, w, h), for a camera at
    `pose` (camera_pose). foot_px: how far the middle of the foot is in from the box's edge, on the
    floor (pond pixels)."""
    cx, cy, bw, bh = box
    middle = np.array(apply(H, cx, cy))
    dx, dy, dw = pose["down"]
    if dw > 1e-9:                     # straight down shows in (or near) the picture
        u = np.array([dx / dw - cx, dy / dw - cy])
        dist = float(np.hypot(*u))
    else:                             # far below the picture: just the direction
        u, dist = np.array([dx, dy]), float("inf")
    n = float(np.hypot(*u))
    if n < 1e-9 or bw <= 0 or bh <= 0:
        return tuple(middle)
    u /= n
    t = min((bw / 2) / abs(u[0]) if abs(u[0]) > 1e-9 else float("inf"),
            (bh / 2) / abs(u[1]) if abs(u[1]) > 1e-9 else float("inf"))
    edge = np.array(apply(H, cx + u[0] * t, cy + u[1] * t))
    away = edge - np.array(pose["nadir"])
    a = float(np.hypot(*away))
    feet = edge + away / a * foot_px if a > 1e-9 else edge
    # Right under the camera the box is the top of the head and shoulders, around the feet: the
    # nearer to that spot, the more the middle of the box is the answer
    w = min(1.0, dist / (0.5 * math.hypot(bw, bh)))
    return tuple(middle + w * (feet - middle))
