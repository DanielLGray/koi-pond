"""Camera input.

detector = "ai"     : the IMX500 runs MobileNet-SSD on the sensor itself; we only read
                      the boxes. It isn't fooled by the projected fish.
detector = "motion" : plain frame differencing on the CPU. Works from straight above,
                      but sees the projection too, so the pond masks out its own fish
                      and ripples (see Pond.self_motion_near).
"""
from __future__ import annotations

import logging
import math
import os
import threading
import time
from collections import deque

import numpy as np

from .fixtures import Fixtures
from .keep import Keep

log = logging.getLogger("koipond.camera")

CAM_SIZE = (640, 480)
ROOM_LABELS = ["kid", "adult", "hand", "foot", "toy"]
KID, ADULT, HAND, FOOT, TOY = range(101, 106)
BODY = (0, -1, KID, ADULT)  # stock person, motion blob, or a reviewed model's kid or adult
PEOPLE = (0, KID, ADULT)    # (the AI Camera's people: what the NoIR referees)
# Class ids for the stock MobileNet-SSD model (COCO, 91-id layout) if the model has no labels.
COCO_IDS = {"person": 0, "bicycle": 1, "car": 2, "bird": 15, "cat": 16, "dog": 17, "horse": 18,
            "sports ball": 36, "frisbee": 33, "teddy bear": 87}


def yolo_intrinsics(intr, cam_cfg):
    """A YOLO model exported for the IMX500 (tools/gpu): its boxes come normalised and x before y,
    and its class names (in the pond's numbering, "-" for unused ids) are in labels.txt."""
    intr.bbox_normalization = True
    intr.bbox_order = "xy"
    intr.postprocess = ""
    path = cam_cfg.get("labels") or os.path.join(os.path.dirname(cam_cfg["model"]), "labels.txt")
    try:
        with open(path) as f:
            intr.labels = [line.strip() for line in f if line.strip()]
        intr.ignore_dash_labels = False     # the "-" lines keep person at 0, cat at 16, dog at 17
    except OSError as e:
        log.warning("No labels for the YOLO model (%s): class numbers are used as they come", e)
    return intr


class CameraRig:
    """Opens the camera the same way for running and for calibration, so the pixel
    coordinates always match the stored calibration."""

    def __init__(self, cam_cfg, use_ai):
        from picamera2 import Picamera2

        self.imx500 = None
        self.intrinsics = None
        cam_num = 0
        if use_ai:
            from picamera2.devices import IMX500
            from picamera2.devices.imx500 import NetworkIntrinsics

            log.info("Loading %s onto the IMX500 (the first load can take a couple of minutes)...",
                     cam_cfg["model"])
            self.imx500 = IMX500(cam_cfg["model"])
            intr = self.imx500.network_intrinsics
            if not intr:
                intr = NetworkIntrinsics()
                intr.task = "object detection"
            elif intr.task != "object detection":
                raise RuntimeError(f"{cam_cfg['model']} is a '{intr.task}' model, not object detection")
            if cam_cfg.get("yolo"):
                yolo_intrinsics(intr, cam_cfg)
            intr.update_with_defaults()
            self.intrinsics = intr
            cam_num = self.imx500.camera_num
        self.picam2 = Picamera2(cam_num)
        try:
            config = self.picam2.create_preview_configuration(
                main={"size": CAM_SIZE, "format": "YUV420"},
                controls={"FrameRate": float(cam_cfg["fps"])},
                buffer_count=4,
            )
            self.picam2.configure(config)
            self.picam2.start()
        except Exception:
            # Release the camera, or every retry fails with "camera in use".
            try:
                self.picam2.close()
            except Exception:  # noqa: BLE001
                pass
            raise
        self.size = tuple(self.picam2.camera_configuration()["main"]["size"])
        log.info("Camera started: %s %s", self.size, "IMX500 AI" if use_ai else "motion")

    def _within(self, start, timeout):
        """Finish a capture started with wait=False, but give up after `timeout` seconds: a camera
        that has stopped sending frames would otherwise wait for ever (and calibration would just
        sit there, looking stuck)."""
        import concurrent.futures
        job = start()
        try:
            return job.get_result(timeout=timeout)
        except concurrent.futures.TimeoutError:        # (the same as TimeoutError from Python 3.11)
            # The capture stays queued, and Picamera2 runs its jobs in order: stop() would wait
            # behind it for ever (the frozen setup). Clear it so the camera can still be closed.
            self.flush()
            raise TimeoutError(f"no camera frame for {timeout:.0f} s") from None

    def flush(self):
        """Cancel captures still waiting for a frame."""
        cam = self.picam2
        try:
            if hasattr(cam, "cancel_all_and_flush"):
                cam.cancel_all_and_flush()
            elif hasattr(cam, "_job_list"):             # (an older Picamera2)
                with cam.lock:
                    for job in cam._job_list:
                        job.cancel()
                    cam._job_list = []
        except Exception:  # noqa: BLE001 - best effort: closing comes next
            log.debug("couldn't cancel the waiting captures", exc_info=True)

    def gray(self, timeout=None):
        w, h = self.size
        if timeout is None:
            return self.picam2.capture_array("main")[:h, :w]
        return self._within(lambda: self.picam2.capture_array("main", wait=False), timeout)[:h, :w]

    def rgb_sample(self, timeout=None):
        """One RGB sample per chroma cell of the YUV420 preview."""
        w, h = self.size
        if timeout is None:
            buf = self.picam2.capture_array("main")
        else:
            buf = self._within(lambda: self.picam2.capture_array("main", wait=False), timeout)
        y = buf[:h:2, :w:2].astype(float)
        u, v = buf[h:].reshape(2, h//2, -1)[:, :, :w//2].astype(float) - 128
        return np.stack([y+1.402*v, y-.344*u-.714*v, y+1.772*u], axis=2)

    def metadata(self, timeout=None):
        if timeout is None:
            return self.picam2.capture_metadata()
        return self._within(lambda: self.picam2.capture_metadata(wait=False), timeout)

    def metadata_and_gray(self):
        """Metadata and image from the same frame (for snapshots with matching boxes)."""
        req = self.picam2.capture_request()
        try:
            w, h = self.size
            return req.get_metadata(), req.make_array("main")[:h, :w].copy()
        finally:
            req.release()

    def lock_exposure(self, timeout=None):
        md = self.metadata(timeout)
        self.picam2.set_controls({"AeEnable": False,
                                  "ExposureTime": int(md.get("ExposureTime", 20000)),
                                  "AnalogueGain": float(md.get("AnalogueGain", 2.0))})

    def unlock_exposure(self):
        self.picam2.set_controls({"AeEnable": True})

    def close(self):
        self.flush()
        try:
            self.picam2.stop()
            self.picam2.close()
        except Exception:  # noqa: BLE001 - best effort on shutdown
            pass


def open_rig(cam_cfg):
    """Open the camera like the pond does. Falls back to a plain camera if there's no usable IMX500.
    Returns (rig, use_ai)."""
    if cam_cfg["detector"] == "ai":
        try:
            return CameraRig(cam_cfg, True), True
        except ImportError as e:
            log.warning("IMX500 support didn't import (%s) - using the plain camera.", e)
        except RuntimeError as e:
            if "dev-node not found" not in str(e):
                raise
            log.warning("No IMX500 AI Camera found - using the plain camera.")
    return CameraRig(cam_cfg, False), False


def class_ids(intrinsics, names):
    if not names or names == ["any"]:
        return None
    labels = intrinsics.labels if intrinsics is not None else None
    if labels and intrinsics.ignore_dash_labels:
        labels = [lab for lab in labels if lab and lab != "-"]
    ids = set()
    for n in names:
        if isinstance(n, int):
            ids.add(n)
        elif labels and n in labels:
            ids.add(labels.index(n))
        elif n in COCO_IDS:
            ids.add(COCO_IDS[n])
        else:
            log.warning("Unknown class %r ignored", n)
    return ids


def wanted_classes(rig, cfg, use_ai):
    if not use_ai:
        return None
    if getattr(rig.intrinsics, "labels", None) == ROOM_LABELS:
        return set(range(KID, TOY + 1))
    return class_ids(rig.intrinsics, cfg["classes"])


def ai_points(rig, md, threshold):
    """All detections scoring >= threshold, any class, as (cx, cy, radius, class, score, size, w, h)
    in camera pixels (size = sqrt(box area): how big they look from the ceiling; w, h: the box).
    None if this frame has no new inference result."""
    outs = rig.imx500.get_outputs(md, add_batch=True)
    if outs is None:
        return None
    intr = rig.intrinsics
    if intr.postprocess == "nanodet":
        from picamera2.devices.imx500 import postprocess_nanodet_detection
        from picamera2.devices.imx500.postprocess import scale_boxes

        iw, ih = rig.imx500.get_input_size()
        boxes, scores, classes = postprocess_nanodet_detection(
            outputs=outs[0], conf=threshold, iou_thres=0.65, max_out_dets=10)[0]
        boxes = scale_boxes(boxes, 1, 1, ih, iw, False, False)
    else:
        boxes, scores, classes = outs[0][0], outs[1][0], outs[2][0]
        if intr.bbox_normalization:
            boxes = boxes / rig.imx500.get_input_size()[1]
        if intr.bbox_order == "xy":
            boxes = boxes[:, [1, 0, 3, 2]]
    reviewed = getattr(intr, "labels", None) == ROOM_LABELS
    pts = []
    for box, score, cls in zip(boxes, scores, classes):
        if score < threshold:
            continue
        x, y, w, h = rig.imx500.convert_inference_coords(box, md, rig.picam2)
        if w <= 0 or h <= 0:
            continue
        pts.append((x + w / 2.0, y + h / 2.0, (w + h) / 4.0, int(cls) + (KID if reviewed else 0), float(score),
                    math.sqrt(w * h), float(w), float(h)))
    return pts


class MotionDetector:
    def __init__(self, threshold=22, min_cells=2):
        self.threshold = float(threshold)
        self.min_cells = int(min_cells)
        self.bg = None

    def points(self, gray):
        h, w = gray.shape
        h4, w4 = h // 4, w // 4
        small = gray[: h4 * 4, : w4 * 4].reshape(h4, 4, w4, 4).mean(axis=(1, 3), dtype=np.float32)
        if self.bg is None or self.bg.shape != small.shape:
            self.bg = small
            return []
        diff = np.abs(small - self.bg)
        self.bg += (small - self.bg) * 0.12
        gh, gw = h4 // 8, w4 // 8
        cells = (diff[: gh * 8, : gw * 8] > self.threshold).reshape(gh, 8, gw, 8).sum(axis=(1, 3))
        active = cells >= 12
        if active.mean() > 0.4:  # whole-scene change (lights, projector) - re-learn
            self.bg = small
            return []
        seen = np.zeros_like(active)
        out = []
        for sy, sx in zip(*np.nonzero(active)):
            if seen[sy, sx]:
                continue
            q = deque([(sy, sx)])
            seen[sy, sx] = True
            cs = []
            while q:
                cy, cx = q.popleft()
                cs.append((cy, cx))
                for ny, nx in ((cy + 1, cx), (cy - 1, cx), (cy, cx + 1), (cy, cx - 1)):
                    if 0 <= ny < gh and 0 <= nx < gw and active[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        q.append((ny, nx))
            if len(cs) < self.min_cells:
                continue
            wts = np.array([cells[c] for c in cs], np.float32)
            ys = np.array([c[0] for c in cs], np.float32)
            xs = np.array([c[1] for c in cs], np.float32)
            cy = float((ys * wts).sum() / wts.sum() + 0.5) * 32  # 8 cells * 4 px
            cx = float((xs * wts).sum() / wts.sum() + 0.5) * 32
            r = float(np.sqrt(len(cs))) * 16
            # (the blob's box, so a wall camera can take its bottom: the legs moving = the feet)
            bw = float(xs.max() - xs.min() + 1) * 32
            bh = 2.0 * (float(ys.max() + 1) * 32 - cy)
            out.append((cx, cy, r, -1, 1.0, 2.0 * r, bw, bh))
        return out


def light_info(md, gray=None):
    """The camera's own idea of the room's light (libcamera metadata), or the picture's brightness."""
    out = {}
    for key, name, nd in (("Lux", "lux", 1), ("ExposureTime", "exposure_us", 0), ("AnalogueGain", "gain", 2),
                          ("DigitalGain", "dgain", 2), ("ColourTemperature", "colour_k", 0)):
        v = (md or {}).get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf"):
            out[name] = round(float(v), nd) if nd else int(v)
    if gray is not None:
        try:
            out["mean"] = round(float(gray.mean()), 1)
        except (AttributeError, ValueError, TypeError):
            pass
    return out


def usable(cls, score, threshold, wanted):
    return score >= threshold and (wanted is None or cls in wanted)


class Chooser:
    """Which of a frame's detections count, the same for the pond and `koi-pond test-camera`:
    scoring the threshold, standing in (or just off) the picture, and not a pet or toy on something
    that stays put (fixtures.py) - or, scoring less, keeping someone who was just there (keep.py)."""

    def __init__(self, cfg, wanted, pond_size, use_ai):
        self.wanted = wanted
        self.pw, self.ph = pond_size
        self.thr = float(cfg["threshold"])
        self.person_thr = self.thr      # (people only: tuned by the pond with the NoIR's help, referee.py)
        self.keep_thr = float(cfg.get("keep_threshold", self.thr))
        self.fixtures = Fixtures(wanted, keep=BODY) if use_ai and cfg.get("ignore_fixtures", True) else None
        self.keeper = (Keep(self.keep_thr, 0.15 * self.ph, people=(0, KID, ADULT))
                       if use_ai and self.keep_thr < self.thr else None)

    def choose(self, raw, where, now):
        """raw: ai_points() or MotionDetector.points(); where: [(x, y, height)] per detection (pond
        pixels). Returns (sure, kept, fixed): who counts at the full threshold (a list of bools), and
        the indices kept at the lower one, and of those left out on a fixture."""
        fx, kp, pw, ph = self.fixtures, self.keeper, self.pw, self.ph
        fixed = fx.update([(d[0], d[1], d[6], d[7], d[3], d[4]) for d in raw], now) if fx else set()
        inside = [-0.15 * pw < x < 1.15 * pw and -0.15 * ph < y < 1.15 * ph for x, y, _ in where]
        sure = [usable(d[3], d[4], self.person_thr if d[3] in PEOPLE else self.thr, self.wanted)
                and i not in fixed and inside[i] for i, d in enumerate(raw)]
        kept = set()
        if kp is not None:
            weak = [(i, where[i][0], where[i][1], d[3], d[4]) for i, d in enumerate(raw)
                    if not sure[i] and inside[i] and usable(d[3], d[4], self.keep_thr, self.wanted)
                    and not (fx and fx.covers((d[0], d[1], d[6], d[7]), now))]
            if weak:
                kept = kp.pick(weak, [(where[i][0], where[i][1], d[3]) for i, d in enumerate(raw) if sure[i]], now)
        return sure, kept, fixed

    def counted(self, used, now):
        """used: [(x, y, cls, sure)] of this frame's detections that counted."""
        if self.keeper is not None:
            self.keeper.update(used, now)

    def learned(self):
        return self.fixtures.take_new() if self.fixtures else []


LENS_EVERY, LENS_FIRST = 60.0, 10.0   # s between lens samples (care.LensWatch), and before the first
SNAP_REASONS = {1: "request", 2: "visitor", 3: "mistake"}   # (3: the floor camera caught it out: referee.py)


class _EventFlag(threading.Event):
    """threading.Event that also says why it was set (same interface as _Flag)."""

    def __init__(self):
        super().__init__()
        self.code = 1

    def set(self, code=1):
        self.code = code
        super().set()

    def reason(self):
        return SNAP_REASONS.get(self.code, "request")


# How far the middle of a foot (or what stands on the floor) is in from the edge of its box (m)
FOOT_IN_M = {0: 0.12, -1: 0.12, KID: 0.10, ADULT: 0.13, FOOT: 0.05, TOY: 0.04}
OTHER_FOOT_IN_M = 0.08    # pets, balls, teddy bears...


class FeetLocator:
    """Where on the floor (pond pixels) something is, from its box in the camera's picture
    (geometry.foot_point explains how).

    mount = "auto": the camera's position comes from the calibration and the lens. This works for a
        camera on the ceiling or on a wall, at any angle, as long as the projector looks more or
        less straight down (its picture on the floor is roughly rectangular).
    mount = "wall": for a projector at a steep angle, whose picture is a clear trapezoid (the
        calibration can't tell where the camera is then): feet are at the bottom of each box. The
        camera must be the right way up, the floor at the bottom of its picture."""

    WALL_INSET = 0.04      # the box's bottom is the nearest toe; the foot is a little further in

    def __init__(self, cfg, mapper):
        self.cfg, self.mapper = cfg, mapper
        self._for = None
        self._pose = None

    def pose(self):
        key = id(self.mapper.H), tuple(self.mapper.H[2])
        if key != self._for:
            from .geometry import camera_pose
            self._for = key
            self._pose = camera_pose(self.mapper.H, self.mapper.cam_size, self.cfg.get("hfov", 66.0))
            if self._pose:
                log.info("Camera: %.0f degrees from straight down; the spot under it is at (%.0f, %.0f) on "
                         "the picture", self._pose["tilt"], *self._pose["nadir"])
            else:
                log.warning("Couldn't work out where the camera is from the calibration (a steeply angled "
                            "projector?): using the middle of each box. With the camera on a wall, "
                            "camera.mount = \"wall\" finds feet at the bottom of each box instead.")
        return self._pose

    def locate(self, cx, cy, bw, bh, cls):
        return self.measure(cx, cy, bw, bh, cls)[:2]

    def measure(self, cx, cy, bw, bh, cls):
        """(x, y, height_m): where it stands (pond pixels), and how tall it is (metres; 0 when the
        picture can't tell - right under the camera, a box cut off by the edge of the picture)."""
        if not self.cfg.get("feet_fix", True) or not self.mapper.calibrated or cls == HAND:
            return (*self.mapper.to_pond(cx, cy), 0.0)  # (a hand isn't on the floor: its middle is the best guess)
        if self.cfg.get("mount", "auto") == "wall":
            return (*self.mapper.to_pond(cx, cy + (0.5 - self.WALL_INSET) * bh), 0.0)
        pose = self.pose()
        if not pose:
            return (*self.mapper.to_pond(cx, cy), 0.0)
        from .geometry import foot_point, standing_height, undistort_box
        per_m = pose["height"] / max(0.5, float(self.cfg.get("height_m", 2.4)))
        box = undistort_box(cx, cy, bw, bh, self.mapper.k1, self.mapper.cam_size)
        x, y = foot_point(self.mapper.H, pose, box, FOOT_IN_M.get(cls, OTHER_FOOT_IN_M) * per_m)
        h = 0.0
        cw, ch = self.mapper.cam_size
        cut = cx - bw / 2 < 2 or cy - bh / 2 < 2 or cx + bw / 2 > cw - 2 or cy + bh / 2 > ch - 2
        if (cls in BODY or cls in (16, 17)) and not cut:
            h = standing_height(pose, box, (x, y), radius=0.1 * per_m) / per_m
            h = round(h, 2) if 0.3 <= h <= 2.3 else 0.0
        return x, y, h


class CheckLink:
    """The app's line to the camera for the alignment check (aligncheck.py), the same whether the
    camera runs in a thread or its own process: plain shared numbers, no locks (see below).

    req      the app bumps it to ask for one picture; the camera sends it back tagged with the number
    lock     1 = hold the exposure still (the check compares pictures, so it mustn't drift)
    hom      a new camera->pond mapping for the camera to use: [seq, 9 numbers]. seq is odd while
             the app writes, even when done (a seqlock: the camera never takes half a write)
    lag      1 = send a small picture of every frame, with when it was taken: the check times how
             long the projector takes to show something (aligncheck.py)
    person   the threshold for people the NoIR worked out (referee.py), 0 = the config's"""

    def __init__(self, ctx=None):
        if ctx is None:
            import multiprocessing as ctx
        self.req = ctx.RawValue("i", 0)
        self.lock = ctx.RawValue("b", 0)
        self.lag = ctx.RawValue("b", 0)
        self.hom = ctx.RawArray("d", 10)
        self.person = ctx.RawValue("d", 0.0)     # a tuned threshold for people (referee.py); 0 = the config's

    # the app's side
    def request(self):
        self.req.value += 1
        return self.req.value

    def hold_exposure(self, on):
        self.lock.value = 1 if on else 0

    def time_frames(self, on):
        self.lag.value = 1 if on else 0

    def set_person_threshold(self, value):
        """The pond's tuned threshold for people (0: back to the config's)."""
        self.person.value = float(value or 0.0)

    def send_homography(self, H):
        flat = [float(v) for row in H for v in row]
        seq = int(self.hom[0])
        self.hom[0] = seq + 1            # odd: writing
        for i, v in enumerate(flat):
            self.hom[1 + i] = v
        self.hom[0] = seq + 2            # even: done

    # the camera's side
    def take_homography(self, seen):
        """(seq, H) if there's a new one since `seen`, else None."""
        a = int(self.hom[0])
        if a == seen or a % 2:
            return None
        vals = list(self.hom[1:10])
        if int(self.hom[0]) != a:
            return None
        return a, [vals[0:3], vals[3:6], vals[6:9]]


class ShiftWatch:
    """Notices the camera itself being moved (knocked, its mount slipping). The room around the
    projection - furniture, floorboards, the skirting - stops lining up with how it looked. A few
    textured patches outside the picture are matched against a reference view every few seconds; a
    move seen three times running comes back as a 3x3 transform (reference pixels -> now pixels).
    A camera turning on its mount moves every pixel by the same transform, near or far, which is
    what makes this work for the floor too."""

    SCALE = 2          # work at half size
    PATCH = 16
    SEARCH = 12        # +/- half-size pixels (24 camera pixels)
    MOVE = 1.0         # half-size pixels: smaller moves are noise
    CONFIRM = 3

    def __init__(self, H, cam_size, pond_size, every=5.0):
        self.cam_size, self.pond_size, self.every = tuple(cam_size), tuple(pond_size), float(every)
        self.last = -1e9
        self.reset(H)

    def reset(self, H):
        """A new mapping (or start): the view now is the reference again."""
        cw, ch = self.cam_size
        w, h = cw // self.SCALE, ch // self.SCALE
        ys, xs = np.mgrid[0:h, 0:w]
        X = (xs + 0.5) * self.SCALE
        Y = (ys + 0.5) * self.SCALE
        Hm = np.asarray(H, dtype=np.float64)
        d = Hm[2, 0] * X + Hm[2, 1] * Y + Hm[2, 2]
        with np.errstate(divide="ignore", invalid="ignore"):
            px = (Hm[0, 0] * X + Hm[0, 1] * Y + Hm[0, 2]) / d
            py = (Hm[1, 0] * X + Hm[1, 1] * Y + Hm[1, 2]) / d
        pw, ph = self.pond_size
        m = 0.12      # keep clear of the picture's edge and the light spilling past it
        inside = (px > -m * pw) & (px < (1 + m) * pw) & (py > -m * ph) & (py < (1 + m) * ph) & (d > 0)
        self.outside = ~inside
        self.ref = None
        self.patches = []
        self.pending = []
        self.usable = self.outside.mean() > 0.10

    @staticmethod
    def _small(gray, s):
        g = np.asarray(gray, dtype=np.float32)
        h, w = g.shape[0] // s * s, g.shape[1] // s * s
        return g[:h, :w].reshape(h // s, s, w // s, s).mean(axis=(1, 3))

    def _pick(self, img):
        P, S = self.PATCH, self.SEARCH
        h, w = img.shape
        gx = np.abs(np.diff(img, axis=1, prepend=img[:, :1]))
        gy = np.abs(np.diff(img, axis=0, prepend=img[:1, :]))
        energy = gx + gy
        cands = []
        for y in range(S, h - S - P, 6):
            for x in range(S, w - S - P, 6):
                if not self.outside[y:y + P, x:x + P].all():
                    continue
                e = float(energy[y:y + P, x:x + P].mean())
                if e > 3.0 and float(img[y:y + P, x:x + P].std()) > 6.0:
                    cands.append((e, x, y))
        cands.sort(reverse=True)
        chosen = []
        for e, x, y in cands:
            if all(abs(x - cx) > 2 * P or abs(y - cy) > 2 * P for cx, cy in chosen):
                chosen.append((x, y))
            if len(chosen) == 16:
                break
        return chosen

    def _match(self, img, x, y):
        """(dx, dy) of the reference patch at (x, y) in img, or None if it isn't clearly there."""
        from numpy.lib.stride_tricks import sliding_window_view
        P, S = self.PATCH, self.SEARCH
        t = self.ref[y:y + P, x:x + P]
        t = t - t.mean()
        tn = float(np.sqrt((t * t).sum()))
        if tn < 1e-3:
            return None
        win = img[y - S:y + S + P, x - S:x + S + P]
        if win.shape != (2 * S + P, 2 * S + P):
            return None
        v = sliding_window_view(win, (P, P))                    # (2S+1, 2S+1, P, P)
        vm = v - v.mean(axis=(2, 3), keepdims=True)
        vn = np.sqrt((vm * vm).sum(axis=(2, 3)))
        ncc = (vm * t).sum(axis=(2, 3)) / (vn * tn + 1e-6)
        j, i = np.unravel_index(int(np.argmax(ncc)), ncc.shape)
        best = float(ncc[j, i])
        if best < 0.75:
            return None
        rest = ncc.copy()
        rest[max(0, j - 2):j + 3, max(0, i - 2):i + 3] = -1
        if float(rest.max()) > best - 0.08:                     # repeating texture: can't tell
            return None

        def sub(a, b, c):                                      # parabola through 3 samples
            den = a - 2 * b + c
            return 0.0 if abs(den) < 1e-9 else 0.5 * (a - c) / den
        dx = i - S + (sub(ncc[j, i - 1], best, ncc[j, i + 1]) if 0 < i < 2 * S else 0.0)
        dy = j - S + (sub(ncc[j - 1, i], best, ncc[j + 1, i]) if 0 < j < 2 * S else 0.0)
        return float(dx), float(dy)

    @staticmethod
    def _similarity(src, dst):
        """Least-squares rotation + scale + shift taking src (Nx2) to dst."""
        ms, md = src.mean(axis=0), dst.mean(axis=0)
        a, b = src - ms, dst - md
        var = float((a * a).sum())
        if var < 1e-9:
            return np.array([[1, 0, md[0] - ms[0]], [0, 1, md[1] - ms[1]], [0, 0, 1.0]])
        c = float((a * b).sum()) / var
        s = float((a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]).sum()) / var
        A = np.array([[c, -s], [s, c]])
        tr = md - A @ ms
        return np.array([[c, -s, tr[0]], [s, c, tr[1]], [0, 0, 1.0]])

    def update(self, gray, now):
        """Look again (at most every `every` seconds). Returns a confirmed move as a 3x3 transform
        in camera pixels (reference -> now), else None."""
        if not self.usable or now - self.last < self.every or gray is None:
            return None
        self.last = now
        img = self._small(gray, self.SCALE)
        if img.shape != self.outside.shape:
            return None
        if self.ref is None:
            self.ref = img
            self.patches = self._pick(img)
            if len(self.patches) < 5:
                self.usable = False
                log.info("Camera move watch off: not enough to see around the picture")
            return None
        src, dst = [], []
        for x, y in self.patches:
            m = self._match(img, x, y)
            if m is not None:
                c = (x + self.PATCH / 2.0, y + self.PATCH / 2.0)
                src.append(c)
                dst.append((c[0] + m[0], c[1] + m[1]))
        if len(src) < max(4, len(self.patches) // 2):
            self.pending = []                 # someone in the way, the lights changed: try again
            return None
        src, dst = np.array(src), np.array(dst)
        # The patches that agree on one move (turn + shift): every pair proposes one, the one most
        # agree with wins (someone walking through moves a patch or two, not most of them)
        best = None
        n = len(src)
        for i in range(n):
            for j in range(i + 1, n):
                A = self._similarity(src[[i, j]], dst[[i, j]])
                if not 0.97 < math.hypot(A[0, 0], A[1, 0]) < 1.03:
                    continue                  # (a camera knock doesn't zoom)
                fit = src @ A[:2, :2].T + A[:2, 2]
                keep = np.hypot(*(fit - dst).T) < 1.0
                if best is None or keep.sum() > best.sum():
                    best = keep
        if best is None or best.sum() < max(4, 0.6 * n):
            self.pending = []
            return None
        A = self._similarity(src[best], dst[best])
        h, w = img.shape
        corners = np.array([[0, 0, 1], [w, 0, 1], [w, h, 1], [0, h, 1]], dtype=np.float64)
        moved = float(np.abs((corners @ A.T)[:, :2] - corners[:, :2]).max())
        if moved < self.MOVE:
            self.pending = []
            return None
        if self.pending:
            prev = self.pending[-1]
            if float(np.abs((corners @ prev.T)[:, :2] - (corners @ A.T)[:, :2]).max()) > 1.0:
                self.pending = []             # still moving (or a person passing): wait for it to settle
        self.pending.append(A)
        if len(self.pending) < self.CONFIRM:
            return None
        self.pending = []
        S = np.diag([self.SCALE, self.SCALE, 1.0])
        return S @ A @ np.linalg.inv(S)       # (in camera pixels)


def capture_allowed(cfg, reason):
    """Reject expired study pictures even after a blocking capture or a delayed IPC message."""
    return reason == "request" or "study_until" not in cfg or time.time() < cfg["study_until"]


class CameraWorker(threading.Thread):
    """Runs the camera in the background and publishes people positions in pond pixels."""

    def __init__(self, cam_cfg, mapper, shared, log_detections=False, dlog=None, dcfg=None):
        super().__init__(name="camera", daemon=True)
        self.cfg = cam_cfg
        self.mapper = mapper
        self.shared = shared
        self.log_detections = log_detections
        self.dlog = dlog
        self.dcfg = dcfg or {}
        self.snapshot_request = _EventFlag()
        self.check = CheckLink()      # (a CameraProcess hands its own, shared with the app, to the child)
        self._halt = threading.Event()
        self.locator = FeetLocator(self.cfg, self.mapper)

    def stop(self):
        self._halt.set()

    # -------------------------------------------------- feet under boxes, and a camera that moved
    def _use_homography(self, H, why):
        self.mapper.H = [list(map(float, r)) for r in np.asarray(H, dtype=np.float64)]
        self.mapper.calibrated = True
        log.info("Camera mapping updated (%s)", why)

    def _camera_moved(self, A):
        """ShiftWatch saw the camera move: keep mapping the floor right straight away."""
        H = np.asarray(self.mapper.H, dtype=np.float64) @ np.linalg.inv(A)
        H = H / H[2, 2]
        self._use_homography(H, "camera moved")
        dx, dy = float(A[0, 2]), float(A[1, 2])
        rot = math.degrees(math.atan2(A[1, 0], A[0, 0]))
        log.warning("The camera moved (%.0f, %.0f px, %.1f deg) - following it", dx, dy, rot)
        moved = getattr(self.shared, "camera_moved", None)
        if moved:
            moved(self.mapper.H, {"dx": round(dx, 1), "dy": round(dy, 1), "deg": round(rot, 2)})

    def _status(self, status):
        self.shared.set_status(status)
        if self.dlog:
            self.dlog.event("camera_status", status=status, detector=self.cfg["detector"])

    def _fallback(self, why):
        log.warning("%s - falling back to motion detection.", why)
        self.cfg = dict(self.cfg, detector="motion")
        self.locator.cfg = self.cfg
        self._status("fallback to motion: " + why)

    def run(self):
        backoff = 5
        while not self._halt.is_set():
            try:
                self._session()
                backoff = 5
            except ImportError as e:
                if self.cfg["detector"] == "ai":
                    self._fallback(f"IMX500 support didn't import ({e})")
                    continue
                log.error("picamera2 is not installed (%s). The pond will run without a camera.", e)
                self._status("no picamera2")
                return
            except Exception as e:  # noqa: BLE001 - keep the pond running whatever the camera does
                if self.cfg["detector"] == "ai" and "dev-node not found" in str(e):
                    self._fallback("No IMX500 AI Camera found")
                    continue
                self.shared.counters["errors"] += 1
                log.exception("Camera problem; retrying in %ss", backoff)
                self._status(f"camera error: {e}")
                self._halt.wait(backoff)
                backoff = min(backoff * 2, 60)

    def _session(self):
        use_ai = self.cfg["detector"] == "ai"
        self._status("starting camera")
        rig = CameraRig(self.cfg, use_ai)
        try:
            self._loop(rig, use_ai)
        finally:
            rig.close()

    def _loop(self, rig, use_ai):
        wanted = wanted_classes(rig, self.cfg, use_ai)
        motion = None if use_ai else MotionDetector(self.cfg["motion_threshold"], self.cfg["motion_min_cells"])
        thr = float(self.cfg["threshold"])
        floor = min(thr, float(self.cfg.get("keep_threshold", thr)), float(self.dcfg.get("detection_floor", thr)))
        det_hz = float(self.dcfg.get("detections_hz", 0))
        snap_every = float(self.dcfg.get("snapshot_minutes", 10)) * 60 if self.dcfg.get("snapshots") else None
        pw, ph = self.mapper.pond_size
        kind = "ai" if use_ai else "motion"
        counters = self.shared.counters
        self._status(kind)
        last_log = last_det = 0.0
        last_snap = time.monotonic()
        retry_at = last_snap
        last_light = 0.0
        last_sensor = None
        # display.photometric_compensation (passed in with the camera's settings): how bright the
        # floor looks, every 2 s. The AI path has no picture otherwise, so it takes one for this.
        photo = bool(self.cfg.get("photometric_compensation"))
        last_photo, photo_level = -1e9, 1.0
        # A lens sample now and then, with nobody in the picture (care.LensWatch: a smudge)
        last_lens = time.monotonic() - LENS_EVERY + LENS_FIRST
        # the alignment check (aligncheck.py) and a camera that moves (ShiftWatch)
        check = self.check
        served = check.req.value
        locked = False
        seen_h = int(check.hom[0])
        watch = (ShiftWatch(self.mapper.H, rig.size, self.mapper.pond_size, self.cfg.get("move_check_seconds", 5.0))
                 if self.cfg.get("follow_moves", True) and self.mapper.calibrated else None)
        kpi, last_kpi = [], time.monotonic()
        last_beat = last_kpi
        # (the picture called a TV every frame and now and then a cat; someone who was there a
        # moment ago at a lower score: see Chooser)
        chooser = Chooser(self.cfg, wanted, (pw, ph), use_ai)
        while not self._halt.is_set():
            now = time.monotonic()
            got = check.take_homography(seen_h)
            if got:
                seen_h, H = got
                self._use_homography(H, "alignment check")
                if watch:
                    watch.reset(H)
            want_lock = bool(check.lock.value)
            if want_lock != locked:
                try:
                    rig.lock_exposure() if want_lock else rig.unlock_exposure()
                except Exception:  # noqa: BLE001 - the check copes with a drifting exposure
                    log.debug("exposure lock failed", exc_info=True)
                locked = want_lock
            want_check = check.req.value != served
            want_lag = bool(check.lag.value) and locked
            # (not while the alignment check holds the exposure: its black screen with one dot would
            # count as a dark floor for the brightness, and be saved as a study's timed picture)
            requested = self.snapshot_request.is_set()
            reason = self.snapshot_request.reason() if requested else None
            if requested and not capture_allowed(self.dcfg, reason):
                self.snapshot_request.clear()
                requested = False
            due = (not locked and snap_every is not None and now - last_snap >= snap_every
                   and now >= retry_at and capture_allowed(self.dcfg, "timer"))
            want_img = requested or due
            if due:
                # No inference or empty room? Avoid copying every frame for the next hour.
                retry_at = now + 1.0
            want_photo = photo and now - last_photo >= 2.0 and not locked
            want_watch = watch is not None and watch.usable and now - watch.last >= watch.every and not locked
            want_lens = now - last_lens >= LENS_EVERY and not locked
            gray = None
            if use_ai:
                if want_img or want_photo or want_check or want_watch or want_lag or want_lens:
                    md, gray = rig.metadata_and_gray()
                else:
                    md = rig.metadata()
                if rig.imx500 is not None:
                    try:
                        k = rig.imx500.get_kpi_info(md)
                        if k:
                            kpi.append(k)
                    except Exception:  # noqa: BLE001 - only a measurement
                        pass
                counters["frames"] += 1
                stamp = md.get("SensorTimestamp")
                if stamp is not None and last_sensor is not None:
                    elapsed = (stamp-last_sensor) / 1e9
                    counters["dropped_estimate"] += max(0, round(elapsed*self.cfg["fps"])-1)
                last_sensor = stamp
            else:
                if want_lag:
                    md, gray = rig.metadata_and_gray()
                else:
                    md, gray = None, rig.gray()
                counters["frames"] += 1
            captured = None
            stamp = md.get("SensorTimestamp") if md else None
            if stamp is not None:
                captured = stamp / 1e9      # (the kernel's monotonic clock: the same as time.monotonic)
            if want_lag and gray is not None and stamp is not None:
                send = getattr(self.shared, "lag_frame", None)
                if send:
                    send(np.ascontiguousarray(gray[::4, ::4]), captured, float(md.get("ExposureTime", 0)) / 1e6)
            if want_check and gray is not None:
                served = check.req.value
                send = getattr(self.shared, "check_frame", None)
                if send:
                    send(served, np.array(gray, copy=True))
            if want_watch and gray is not None:
                A = watch.update(gray, now)
                if A is not None:
                    self._camera_moved(A)
                    watch.reset(self.mapper.H)
            if want_photo:
                # (measured here, before a frame without inference results is skipped below: one
                # picture every 2 s whatever the detector is doing - while the IMX500 is still
                # loading its model that's every frame for a while, and each is a full copy)
                last_photo = now
                try:
                    mean = float(gray.mean())
                    if mean > 1:   # (smoothed: the projection is in the picture, so jumps would pump)
                        photo_level += 0.3 * (max(0.85, min(1.0, 128.0 / mean)) - photo_level)
                        self.shared.set_photometric(photo_level)
                except (AttributeError, TypeError, ValueError):
                    pass
            if use_ai:
                raw = ai_points(rig, md, floor)
                if raw is None:
                    # (so a stall can tell a sensor that stopped from a network that stopped)
                    beat = getattr(self.shared, "frames_only", None)
                    if beat and now - last_beat >= 2.0:
                        last_beat = now
                        beat()
                    continue
                last_beat = now
            else:
                raw = motion.points(gray)
            counters["inferences"] += 1

            pts, logged, used = [], [], []
            tuned = check.person.value
            want = tuned if 0.05 <= tuned <= 0.99 else chooser.thr
            if want != chooser.person_thr:
                log.info("Camera: people count from a score of %.2f (%s)", want,
                         "tuned with the NoIR" if want != chooser.thr else "the config's")
                chooser.person_thr = want
            where = [self.locator.measure(d[0], d[1], d[6], d[7], d[3]) for d in raw]
            sure, keeping, fixed = chooser.choose(raw, where, now)
            for f in chooser.learned():
                log.info("Ignoring visitors on something that stays put: %s", f.summary())
                if self.dlog:
                    self.dlog.record("camera", "fixture", **f.summary())
            for i, (cx, cy, r, cls, score, size, bw, bh) in enumerate(raw):
                x, y, tall = where[i]
                use, kept = sure[i], i in keeping
                k = self.mapper.scale_at(cx, cy)
                sz = round(size * k / ph, 4)  # apparent size as a fraction of the picture height
                if use or kept:
                    rr = min(160.0, max(25.0, r * k * 0.6))
                    pts.append((x, y, rr, cls, sz, tall))
                    used.append((x, y, cls, bool(use)))
                logged.append({"c": cls, "s": round(score, 3), "cam": [round(cx), round(cy)], "r": round(r),
                               "sz": sz, "pond": [round(x), round(y)], "use": bool(use or kept),
                               **({"m": tall} if tall else {}), **({"fx": 1} if i in fixed else {}),
                               **({"keep": 1} if kept else {})})
            chooser.counted(used, now)
            counters["points"] += len(pts)
            self.shared.confidence = max((d["s"] for d in logged if d["use"]), default=None) if use_ai else None
            # (everyone at any score, counted or not, on the picture and not on a fixture: the pond
            # checks which scores the NoIR agrees are people - referee.py)
            cands = sorted(((round(where[i][0], 1), round(where[i][1], 1), d[3], round(d[4], 3))
                            for i, d in enumerate(raw) if use_ai and i not in fixed
                            and -0.15 * pw < where[i][0] < 1.15 * pw and -0.15 * ph < where[i][1] < 1.15 * ph),
                           key=lambda c: -c[3])[:12]
            lux = (md or {}).get("Lux") if use_ai else None
            self.shared.publish(pts, kind, captured, cands,
                                lux if isinstance(lux, (int, float)) and not isinstance(lux, bool) and lux == lux else None)
            if want_lens and gray is not None:
                if pts:
                    last_lens = now - LENS_EVERY + 5.0      # (someone's there: try again in 5 s)
                else:
                    last_lens = now
                    send = getattr(self.shared, "set_lens", None)
                    if send:
                        try:
                            from .care import lens_measure
                            send(*lens_measure(gray))
                        except (ValueError, TypeError):
                            pass

            # (with nobody really there, only weak guesses: at most one record a second, and never
            # more than the 12 best boxes - an empty room would otherwise fill the card with them)
            if self.dlog and logged and det_hz > 0 and now - last_det >= (1.0 / det_hz if pts else max(1.0, 1.0 / det_hz)):
                last_det = now
                self.dlog.detection(kind=kind, det=sorted(logged, key=lambda d: -d["s"])[:12])
            if kpi and now - last_kpi >= 60.0:
                # How long the IMX500 takes per picture (its own figures): the network on the sensor,
                # and its DSP step. A slow model shows up here before it shows up as a laggy pond
                last_kpi = now
                if self.dlog:
                    dnn, dsp = (float(np.mean([k[i] for k in kpi])) for i in (0, 1))
                    self.dlog.record("camera", "kpi", dnn_ms=round(dnn, 2), dsp_ms=round(dsp, 2), n=len(kpi))
                kpi = []
            if self.dlog and now - last_light >= 60.0:
                # How bright the room is, once a minute: the projection is harder to see when
                # it's bright, and this shows when that is over a day
                last_light = now
                light = light_info(md if use_ai else None, gray)
                if light:
                    self.dlog.record("camera", "light", kind=kind, **light)
            if want_img and gray is not None:
                # Periodic snapshots only when someone is there (or hourly, to see the empty floor)
                if requested:
                    if self.dlog and capture_allowed(self.dcfg, reason):
                        self.dlog.camera_snapshot(gray, logged, reason)
                    if self.snapshot_request.reason() == reason:
                        self.snapshot_request.clear()
                    # A coincident timer gets its own frame, independent of visitor frequency.
                    if due:
                        retry_at = now
                elif due and (pts or now - last_snap >= 3600 or self.dcfg.get("snapshot_always")):
                    why = "timer" if self.dcfg.get("snapshot_always") else "periodic"
                    if self.dlog and capture_allowed(self.dcfg, why):
                        self.dlog.camera_snapshot(gray, logged, why)
                    last_snap = now
            if self.log_detections and logged and now - last_log > 1.0:
                last_log = now
                log.info("detections: %s", logged)


# ---------------------------------------------------------------------------- camera in its own process
# Nothing here shares a lock between the processes. A child that crashes mid-call (a segfault in
# libcamera, a pulled cable) must not be able to leave a lock held, or the app would hang on it.
# So: messages go up a one-way pipe that only the child writes to (its death reads as EOF), and
# the stop/snapshot flags are plain shared bytes.

class _Flag:
    """A cross-process flag with the threading.Event interface, but no lock."""

    def __init__(self, ctx):
        self._v = ctx.RawValue("b", 0)

    def set(self, code=1):
        self._v.value = code

    def clear(self):
        self._v.value = 0

    def is_set(self):
        return bool(self._v.value)

    def reason(self):
        return SNAP_REASONS.get(self._v.value, "request")

    def wait(self, timeout=None):
        end = None if timeout is None else time.monotonic() + timeout
        while not self.is_set():
            if end is not None and time.monotonic() >= end:
                return False
            time.sleep(0.05)
        return True


class _ToParent:
    """Child-side stand-ins for SharedDetections and DataLog: everything goes up the pipe."""

    def __init__(self, conn):
        self.conn = conn
        self.lock = threading.Lock()   # several child threads may send
        self.broken = False
        self.counters = {"frames": 0, "dropped_estimate": 0, "inferences": 0, "points": 0, "errors": 0}

    def _put(self, msg):
        if self.broken:
            return
        try:
            with self.lock:
                self.conn.send(msg)
        except (OSError, EOFError, ValueError):
            self.broken = True  # the app has gone

    # SharedDetections
    def publish(self, points, kind, captured=None, candidates=None, lux=None):
        self._put(("publish", points, kind, dict(self.counters), getattr(self, "confidence", None), captured,
                   candidates, lux))

    def frames_only(self):
        """Frames are arriving but no results (an AI Camera whose network has stopped)."""
        self._put(("frames", dict(self.counters)))

    def set_status(self, status):
        self._put(("status", status))

    def set_photometric(self, value):
        self._put(("photometric", float(value)))

    def set_lens(self, detail, contrast, mean):
        self._put(("lens", float(detail), float(contrast), float(mean)))

    # DataLog
    def event(self, rtype, **fields):
        self._put(("event", rtype, fields))

    def detection(self, **fields):
        self._put(("detection", fields))

    def record(self, stream, rtype, **fields):
        self._put(("record", stream, rtype, fields))

    def camera_snapshot(self, gray, detections, reason):
        self._put(("snapshot", gray, detections, reason))

    # the alignment check
    def check_frame(self, rid, gray):
        self._put(("check", rid, gray))

    def lag_frame(self, small, stamp, exposure):
        self._put(("lag", small, stamp, exposure))

    def camera_moved(self, H, info):
        self._put(("moved", H, info))


class _ForwardLogs(logging.Handler):
    def __init__(self, link):
        super().__init__(logging.WARNING)
        self.link = link

    def emit(self, record):
        fields = {"level": record.levelname, "logger": record.name, "msg": record.getMessage(),
                  "process": "camera"}
        if record.exc_info:
            import traceback

            fields["exc"] = "".join(traceback.format_exception(*record.exc_info))[-4000:]
        self.link.event("log", **fields)


def _name_process(name):
    """Show up in ps/top/fuser as `name` (and free_camera can tell it's ours)."""
    try:
        import ctypes
        ctypes.CDLL(None).prctl(15, name.encode()[:15], 0, 0, 0)     # PR_SET_NAME
    except Exception:  # noqa: BLE001 - only a name
        pass


CHILD_NAME = "koi-camera"


def camera_nodes(sysfs="/sys/class/video4linux"):
    """The Pi camera's device nodes (the camera port and the ISP), as /dev paths."""
    nodes = set()
    try:
        names = os.listdir(sysfs)
    except OSError:
        return nodes
    for n in names:
        try:
            with open(os.path.join(sysfs, n, "name")) as f:
                kind = f.read().strip().lower()
        except OSError:
            continue
        if any(k in kind for k in ("unicam", "rp1-cfe", "bcm2835-isp", "pispbe")):
            nodes.add(f"/dev/{n}")
    return nodes


def _proc_info(proc, pid):
    info = {"pid": int(pid), "comm": "?", "ppid": 0}
    try:
        with open(f"{proc}/{pid}/comm") as f:
            info["comm"] = f.read().strip()
        with open(f"{proc}/{pid}/stat") as f:
            stat = f.read()
        info["ppid"] = int(stat[stat.rindex(")") + 2:].split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return info


def camera_users(nodes=None, proc="/proc"):
    """Other processes with the camera open - the ones we're allowed to see (our own user's, or
    everyone's as root). Something holding it made the camera start but send no pictures."""
    nodes = camera_nodes() if nodes is None else set(nodes)
    if not nodes:
        return []
    me, out = os.getpid(), []
    for pid in os.listdir(proc):
        if not pid.isdigit() or int(pid) == me:
            continue
        try:
            fds = os.listdir(f"{proc}/{pid}/fd")
        except OSError:
            continue
        for fd in fds:
            try:
                if os.readlink(f"{proc}/{pid}/fd/{fd}") in nodes:
                    out.append(_proc_info(proc, pid))
                    break
            except OSError:
                continue
    return out


def free_camera(nodes=None, proc="/proc", kill=os.kill):
    """End a pond camera process left over from an earlier run (its pond gone, it still holds the
    camera). Ones that belong to a running pond are left alone."""
    import signal
    freed = []
    for u in camera_users(nodes, proc):
        if u["comm"] != CHILD_NAME:
            continue
        parent = _proc_info(proc, u["ppid"]) if u["ppid"] > 1 else None
        try:
            with open(f"{proc}/{u['ppid']}/cmdline", "rb") as f:
                parent_cmd = f.read() if parent else b""
        except OSError:
            parent_cmd = b""
        if parent and b"koipond" in parent_cmd:
            continue                     # a live pond's (`koi-pond preview`, say)
        log.warning("Ending a leftover pond camera process (%d) that still held the camera", u["pid"])
        try:
            kill(u["pid"], signal.SIGKILL)
            freed.append(u["pid"])
        except OSError:
            pass
    if freed:
        time.sleep(1.0)                  # let the kernel let go of the camera
    return freed


def _child_main(cam_cfg, H, cam_size, pond_size, dcfg, log_detections, conn, stop, snap, verbose, check=None,
                k1=0.0):
    import os
    import signal

    from .geometry import Mapper
    from .logsetup import setup

    _name_process(CHILD_NAME)
    setup(verbose)
    signal.signal(signal.SIGINT, signal.SIG_IGN)            # the app decides when we stop
    signal.signal(signal.SIGTERM, lambda *_: stop.set())     # systemd stop: close the camera cleanly
    # `koi-pond scene` / `snapshot` signal the app (USR2 / USR1). Should one ever reach this
    # process too (`systemctl kill` signals the whole service unless told otherwise), the default
    # action would end it: the camera would drop out until the app noticed and started a new one.
    signal.signal(signal.SIGUSR1, signal.SIG_IGN)
    signal.signal(signal.SIGUSR2, signal.SIG_IGN)
    link = _ToParent(conn)
    logging.getLogger().addHandler(_ForwardLogs(link))
    parent = os.getppid()

    def watchdog():  # never outlive the app
        while not stop.wait(2.0):
            if os.getppid() != parent or link.broken:
                stop.set()
    threading.Thread(target=watchdog, daemon=True).start()

    worker = CameraWorker(cam_cfg, Mapper(cam_size, pond_size, H, k1), link, log_detections, dlog=link, dcfg=dcfg)
    worker.snapshot_request = snap
    if check is not None:
        worker.check = check
    worker._halt = stop
    worker.run()
    conn.close()


class CameraProcess:
    """Runs the camera in a separate process. On a Pi 4 that's another CPU core, free of the
    render loop's GIL. A camera crash can't take the display down either: the process is
    restarted and the scene keeps running. Same interface as CameraWorker.

    A camera can also hang rather than crash (libcamera waiting for a frame that never comes):
    the process is then alive but silent. If no result arrives for STALL seconds (STALL_FIRST
    until the first one: the AI Camera's first firmware upload takes a minute or two), it's
    stopped and restarted like a crash."""

    STALL_FIRST = 180.0
    STALL = 30.0

    def __init__(self, cam_cfg, mapper, shared, log_detections=False, dlog=None, dcfg=None, verbose=False):
        import multiprocessing as mp

        self.ctx = mp.get_context("spawn")  # a clean interpreter: no SDL/GL state copied by fork
        self.cfg, self.mapper, self.shared = cam_cfg, mapper, shared
        self.log_detections, self.dlog, self.dcfg, self.verbose = log_detections, dlog, dcfg or {}, verbose
        self.stop_flag = _Flag(self.ctx)
        self.snapshot_request = _Flag(self.ctx)
        self.check = CheckLink(self.ctx)
        self.proc = None
        self.conn = None
        self.restarts = 0
        self._halt = threading.Event()
        self._base = dict(shared.counters)
        self._pump_thread = threading.Thread(target=self._pump, name="camera-link", daemon=True)

    def start(self):
        try:
            free_camera()       # a camera process left over from an earlier pond would keep the camera
        except Exception:  # noqa: BLE001 - only a tidy-up
            log.debug("couldn't check for a leftover camera process", exc_info=True)
        self._spawn()
        self._pump_thread.start()

    def _spawn(self):
        self._base = dict(self.shared.counters)  # child counters restart from 0
        self.stop_flag.clear()
        reader, writer = self.ctx.Pipe(duplex=False)
        self.proc = self.ctx.Process(
            target=_child_main, name="koi-camera", daemon=True,
            args=(self.cfg, self.mapper.H, self.mapper.cam_size, self.mapper.pond_size, self.dcfg,
                  self.log_detections, writer, self.stop_flag, self.snapshot_request, self.verbose,
                  self.check, getattr(self.mapper, "k1", 0.0)))
        self.proc.start()
        writer.close()  # only the child holds the write end, so its death reads as EOF
        self.conn = reader
        self.started_at = self.last_result = time.monotonic()
        self.frames_seen = self.frames_at_result = 0
        self.had_result = False
        log.info("Camera process started (pid %s)", self.proc.pid)

    def _handle(self, msg):
        kind = msg[0]
        if kind == "publish":
            _, pts, k, counters, self.shared.confidence, captured, cands, lux = (*msg, None, None, None, None)[:8]
            self.last_result, self.had_result = time.monotonic(), True
            self.frames_seen = self.frames_at_result = counters.get("frames", 0)
            self.shared.publish(pts, k, captured, cands, lux)
            for key, v in counters.items():
                self.shared.counters[key] = self._base.get(key, 0) + v
        elif kind == "frames":
            # (counted in the metrics too: camera fps above 0 with inference_hz at 0)
            self.frames_seen = msg[1].get("frames", 0)
            for key, v in msg[1].items():
                self.shared.counters[key] = self._base.get(key, 0) + v
        elif kind == "status":
            self.shared.set_status(msg[1])
        elif kind == "photometric":
            self.shared.set_photometric(msg[1])
        elif kind == "lens":
            self.shared.set_lens(msg[1], msg[2], msg[3])
        elif kind == "check":
            self.shared.check_frame(msg[1], msg[2])
        elif kind == "lag":
            self.shared.lag_frame(msg[1], msg[2], msg[3])
        elif kind == "moved":
            # (the app's copy too: a restarted camera process starts from it, and it gets saved)
            self.mapper.H = [list(map(float, r)) for r in msg[1]]
            self.shared.camera_moved(msg[1], msg[2])
        elif self.dlog is None:
            return
        elif kind == "event":
            self.dlog.event(msg[1], **msg[2])
        elif kind == "detection":
            self.dlog.detection(**msg[1])
        elif kind == "record":
            self.dlog.record(msg[1], msg[2], **msg[3])
        elif kind == "snapshot" and capture_allowed(self.dcfg, msg[3]):
            self.dlog.camera_snapshot(msg[1], msg[2], msg[3])

    def _pump(self):
        backoff = 5.0
        while not self._halt.is_set():
            try:
                if self.conn.poll(0.5):
                    self._handle(self.conn.recv())
                    continue
            except (EOFError, OSError):
                time.sleep(0.2)  # the child has gone (or is going): check below
            except Exception:  # noqa: BLE001 - a garbled message must not stop the link
                log.exception("Bad message from the camera process")
            if self._halt.is_set():
                continue
            if self.proc.is_alive():
                silent = time.monotonic() - self.last_result
                if silent < (self.STALL if self.had_result else self.STALL_FIRST):
                    continue
                # (frames still coming in with no results: the AI network stopped, not the sensor)
                frames = self.frames_seen - self.frames_at_result
                log.warning("Camera process has sent nothing for %.0f s (hung? %s) - restarting it", silent,
                            f"{frames} frames came without results" if frames else "no frames either")
                if self.dlog:
                    self.dlog.event("camera_stall", silent_s=round(silent, 1), had_frames=self.had_result,
                                    frames_without_results=frames)
                self.proc.terminate()
                self.proc.join(3.0)
                if self.proc.is_alive():
                    self.proc.kill()
                    self.proc.join(3.0)
                if self.proc.is_alive():
                    # (stuck inside the camera driver: it holds the camera, so each new process
                    # fails to open it until the Pi restarts)
                    log.error("The old camera process (%s) won't stop - it's stuck in the camera driver. "
                              "Restart the Pi if the camera doesn't come back.", self.proc.pid)
            code = self.proc.exitcode
            lived = time.monotonic() - self.started_at
            if lived > 60:
                backoff = 5.0
            log.warning("Camera process exited (code %s) after %.0f s; restarting in %.0f s", code, lived, backoff)
            self.shared.counters["errors"] += 1
            self.shared.set_status(f"camera process exited ({code})")
            if self.dlog:
                self.dlog.event("camera_process_exit", code=code, lived_s=round(lived, 1))
            try:
                self.conn.close()
            except OSError:
                pass
            if self._halt.wait(backoff):
                break
            backoff = min(backoff * 2, 60.0)
            self.restarts += 1
            self._spawn()

    def stop(self):
        self._halt.set()
        self.stop_flag.set()

    def join(self, timeout=3.0):
        if self._pump_thread.is_alive():
            self._pump_thread.join(timeout)
        if self.proc is not None:
            self.proc.join(timeout)
            if self.proc.is_alive():
                self.proc.terminate()
                self.proc.join(1.0)
            if self.proc.is_alive():
                # SIGTERM only asks it to close the camera; if that hangs it would keep the camera
                # (and hold up this process's exit) for ever
                log.warning("The camera process didn't stop; ending it")
                self.proc.kill()
                self.proc.join(2.0)

    def is_alive(self):
        return self.proc is not None and self.proc.is_alive()
