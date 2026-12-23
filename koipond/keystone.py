"""Squaring up the picture: a projector at an angle throws a trapezoid, not a rectangle.

Projectors fix this with a keystone setting, but a cheap one only corrects one way (or not at all),
and its own correction is often blurry. Here the pond draws its picture into a slightly smaller,
reshaped area of the projector's frame instead, so that on the floor it comes out square: drag
each corner of the picture in until the floor test's grid looks square on your floor.

How: the grown-up menu's K (then 1-4 picks a corner, the arrow keys move it, R puts them all back,
Enter keeps it, Esc leaves it as it was), the phone page's "Square up the picture", or
`koi-pond keystone reset`. The corners are kept in keystone.json in the state folder.

The camera's mapping is moved along with the picture, so nothing needs calibrating again.
"""
from __future__ import annotations

import hashlib
import json
import logging

import numpy as np

from .geometry import find_homography

log = logging.getLogger("koipond.keystone")

FILE = "keystone.json"
SQUARE = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))   # corners 1-4: top left, top right, bottom right, bottom left
STEP = 0.004            # one arrow press, as a share of the picture
MOST = 0.35             # a corner can come in at most this far


def matrix(corners, size):
    """canvas pixels -> projector pixels, for corners given as fractions of the projector's frame."""
    W, H = size
    src = [(0, 0), (W, 0), (W, H), (0, H)]
    dst = [(float(x) * W, float(y) * H) for x, y in corners]
    return find_homography(src, dst)


def is_square(corners):
    return all(abs(a - b) < 1e-6 for c, s in zip(corners, SQUARE) for a, b in zip(c, s))


def valid(corners):
    """Four corners, each inside the frame and not too far in, making a convex shape the right way round."""
    try:
        pts = [(float(x), float(y)) for x, y in corners]
    except (TypeError, ValueError, OverflowError):
        return False
    if len(pts) != 4:
        return False
    for (x, y), (sx, sy) in zip(pts, SQUARE):
        if not (0 <= x <= 1 and 0 <= y <= 1) or abs(x - sx) > MOST or abs(y - sy) > MOST:
            return False
    cross = []
    for i in range(4):
        (ax, ay), (bx, by), (cx, cy) = pts[i], pts[(i + 1) % 4], pts[(i + 2) % 4]
        cross.append((bx - ax) * (cy - by) - (by - ay) * (cx - bx))
    return all(c > 0 for c in cross)


class Keystone:
    def __init__(self, state=None, size=(960, 540)):
        self.path = None if state is None else state / FILE
        self.size = tuple(size)
        self.corners = [list(c) for c in SQUARE]
        self.inputs = {}
        self.original = None
        self.load()
        self.kept = self.corners
        # Old maps have no reference corners. Assume they match the picture on upgrade.
        if self.original is None:
            self.original = self.kept

    def load(self):
        if self.path is None:
            return
        try:
            data = json.loads(self.path.read_text())
            if valid(data.get("corners")):
                self.corners = [list(map(float, c)) for c in data["corners"]]
                if valid(data.get("original")):
                    self.original = data["original"]
                inputs = data.get("inputs")
                if isinstance(inputs, dict):
                    self.inputs = {k: v for k, v in inputs.items()
                                   if isinstance(v, dict) and valid(v.get("corners"))}
                if not is_square(self.corners):
                    log.info("Keystone: the picture is squared up (%s)", self.describe())
            else:
                log.warning("Keystone: %s doesn't hold four sensible corners - ignoring it", self.path)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as e:
            log.warning("Keystone: couldn't read %s (%s)", self.path, e)

    def save(self):
        self.kept = self.corners
        self._write()

    def _write(self):
        if self.path is None:
            return
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"corners": self.kept, "original": self.original, "inputs": self.inputs}))
            tmp.replace(self.path)
        except OSError as e:
            log.warning("Keystone: couldn't save the corners (%s)", e)

    def input_corners(self, source, map_id):
        """Which picture was this helper calibrated against? A new map already includes the
        last saved adjustment. Registering it must never commit a live corner preview."""
        if not map_id:
            return self.original
        entry = self.inputs.get(source)
        if entry is None or entry.get("id") != map_id:
            entry = {"id": map_id, "corners": self.kept}
            self.inputs[source] = entry
            self._write()
        return entry["corners"]

    def from_corners(self, corners):
        """Map pixels from a calibration's canvas to the current canvas."""
        return np.linalg.inv(self.matrix()) @ matrix(corners, self.size)

    def configured_corners(self, source, floor):
        """A changed set of measured corner positions is a new calibration."""
        map_id = hashlib.sha256(np.asarray(floor, dtype="<f8").tobytes()).hexdigest()[:16]
        return self.input_corners(source, map_id)

    @property
    def square(self):
        return is_square(self.corners)

    def matrix(self):
        return matrix(self.corners, self.size)

    def describe(self):
        return ", ".join(f"{i + 1}: {c[0]:.3f},{c[1]:.3f}" for i, c in enumerate(self.corners))

    def nudge(self, corner, dx, dy):
        """Move a corner (0-3) by dx, dy steps. False if that would go too far."""
        new = [list(c) for c in self.corners]
        new[corner][0] = round(new[corner][0] + dx * STEP, 4)
        new[corner][1] = round(new[corner][1] + dy * STEP, 4)
        if not valid(new):
            return False
        self.corners = new
        return True

    def reset(self):
        self.corners = [list(c) for c in SQUARE]


class Warp:
    """Copies the canvas onto the screen through the keystone (and the ceiling mount's mirror) in
    one pass, every frame: OpenCV when it's there (smooth), numpy otherwise (nearest pixel)."""

    def __init__(self, M, size, flip=(False, False)):
        W, H = size
        self.size = (W, H)
        Minv = np.linalg.inv(np.asarray(M, dtype=np.float64))
        ys, xs = np.mgrid[0:H, 0:W].astype(np.float64)
        if flip[0]:
            xs = (W - 1) - xs
        if flip[1]:
            ys = (H - 1) - ys
        den = Minv[2, 0] * xs + Minv[2, 1] * ys + Minv[2, 2]
        mx = (Minv[0, 0] * xs + Minv[0, 1] * ys + Minv[0, 2]) / den
        my = (Minv[1, 0] * xs + Minv[1, 1] * ys + Minv[1, 2]) / den
        self.cv2 = None
        try:
            import cv2
            self.cv2 = cv2
            self.m1, self.m2 = cv2.convertMaps(mx.astype(np.float32), my.astype(np.float32), cv2.CV_16SC2)
        except Exception:  # noqa: BLE001 - no OpenCV: numpy
            self.cv2 = None
            ix = np.clip(np.rint(mx), 0, W - 1).astype(np.int64)
            iy = np.clip(np.rint(my), 0, H - 1).astype(np.int64)
            self.idx = iy * W + ix
            self.outside = ~((mx >= -0.5) & (mx < W - 0.5) & (my >= -0.5) & (my < H - 0.5))

    def apply(self, canvas, screen, pg):
        """True if it drew; False if these surfaces can't be done this way (the caller copies plainly)."""
        W, H = self.size
        if (canvas.get_size() != self.size or screen.get_size() != self.size or canvas.get_bitsize() != 32
                or screen.get_bitsize() != 32 or canvas.get_pitch() != W * 4 or screen.get_pitch() != W * 4):
            return False
        src = pg.surfarray.pixels2d(canvas)
        dst = pg.surfarray.pixels2d(screen)
        try:
            if self.cv2 is not None:
                s8 = src.T.view(np.uint8).reshape(H, W, 4)
                d8 = dst.T.view(np.uint8).reshape(H, W, 4)
                self.cv2.remap(s8, self.m1, self.m2, self.cv2.INTER_LINEAR, dst=d8,
                               borderMode=self.cv2.BORDER_CONSTANT, borderValue=0)
            else:
                d = dst.T
                d[...] = src.T.reshape(-1).take(self.idx)
                d[self.outside] = 0
        finally:
            del src, dst
        return True


def draw_grid(canvas, unit, selected=None):
    """The squaring-up overlay: a grid, the numbered corners and what the keys do."""
    import pygame

    from .ui import text
    W, H = canvas.get_size()
    canvas.fill((0, 0, 0))
    step = int(60 * unit)
    for x in range(0, W + 1, step):
        pygame.draw.line(canvas, (90, 90, 90), (x, 0), (x, H), 1)
    for y in range(0, H + 1, step):
        pygame.draw.line(canvas, (90, 90, 90), (0, y), (W, y), 1)
    pygame.draw.rect(canvas, (255, 255, 255), (0, 0, W, H), max(2, int(4 * unit)))
    pygame.draw.circle(canvas, (255, 255, 255), (W // 2, H // 2), int(min(W, H) * 0.3), max(2, int(3 * unit)))
    r = int(34 * unit)
    for i, (cx, cy) in enumerate(((r, r), (W - r, r), (W - r, H - r), (r, H - r))):
        on = selected == i
        pygame.draw.circle(canvas, (255, 210, 60) if on else (90, 160, 255), (cx, cy), r)
        text(canvas, str(i + 1), (cx, cy), int(36 * unit), (0, 0, 0))
    text(canvas, "Square up the picture: 1-4 picks a corner, arrows move it", (W // 2, H // 2 - int(40 * unit)), int(26 * unit))
    text(canvas, "R: all back    Enter: keep    Esc: undo", (W // 2, H // 2), int(26 * unit))
    text(canvas, "The circle should look round on the floor", (W // 2, H // 2 + int(40 * unit)), int(22 * unit),
         (190, 200, 210))
