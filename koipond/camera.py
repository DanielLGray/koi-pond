"""Camera input.

detector = "ai"     : the IMX500 runs MobileNet-SSD on the sensor itself; we only read
                      the boxes. It isn't fooled by the projected fish.
detector = "motion" : plain frame differencing on the CPU. Works from straight above,
                      but sees the projection too, so the pond masks out its own fish
                      and ripples (see Pond.self_motion_near).
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque

import numpy as np

log = logging.getLogger("koipond.camera")

CAM_SIZE = (640, 480)
# Class ids for the stock MobileNet-SSD model (COCO, 91-id layout) if the model has no labels.
COCO_IDS = {"person": 0, "bicycle": 1, "car": 2, "bird": 15, "cat": 16, "dog": 17, "horse": 18,
            "sports ball": 36, "frisbee": 33, "teddy bear": 87}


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
            intr.update_with_defaults()
            self.intrinsics = intr
            cam_num = self.imx500.camera_num
        self.picam2 = Picamera2(cam_num)
        config = self.picam2.create_preview_configuration(
            main={"size": CAM_SIZE, "format": "YUV420"},
            controls={"FrameRate": float(cam_cfg["fps"])},
            buffer_count=4,
        )
        self.picam2.configure(config)
        self.picam2.start()
        self.size = tuple(self.picam2.camera_configuration()["main"]["size"])
        log.info("Camera started: %s %s", self.size, "IMX500 AI" if use_ai else "motion")

    def gray(self):
        w, h = self.size
        return self.picam2.capture_array("main")[:h, :w]

    def metadata(self):
        return self.picam2.capture_metadata()

    def lock_exposure(self):
        md = self.metadata()
        self.picam2.set_controls({"AeEnable": False,
                                  "ExposureTime": int(md.get("ExposureTime", 20000)),
                                  "AnalogueGain": float(md.get("AnalogueGain", 2.0))})

    def unlock_exposure(self):
        self.picam2.set_controls({"AeEnable": True})

    def close(self):
        try:
            self.picam2.stop()
            self.picam2.close()
        except Exception:  # noqa: BLE001 - best effort on shutdown
            pass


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


def ai_points(rig, md, wanted, threshold):
    """Detections as (cx, cy, radius, class, score) in camera pixels, or None if no new inference."""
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
    pts = []
    for box, score, cls in zip(boxes, scores, classes):
        if score < threshold or (wanted is not None and int(cls) not in wanted):
            continue
        x, y, w, h = rig.imx500.convert_inference_coords(box, md, rig.picam2)
        if w <= 0 or h <= 0:
            continue
        pts.append((x + w / 2.0, y + h / 2.0, (w + h) / 4.0, int(cls), float(score)))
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
            out.append((cx, cy, r, -1, 1.0))
        return out


class CameraWorker(threading.Thread):
    def __init__(self, cam_cfg, mapper, shared, log_detections=False):
        super().__init__(name="camera", daemon=True)
        self.cfg = cam_cfg
        self.mapper = mapper
        self.shared = shared
        self.log_detections = log_detections
        self._halt = threading.Event()

    def stop(self):
        self._halt.set()

    def run(self):
        backoff = 5
        while not self._halt.is_set():
            try:
                self._session()
                backoff = 5
            except ImportError as e:
                if self.cfg["detector"] == "ai":
                    log.warning("IMX500 support didn't import (%s) - falling back to motion detection.", e)
                    self.cfg = dict(self.cfg, detector="motion")
                    continue
                log.error("picamera2 is not installed (%s). The pond will run without a camera.", e)
                self.shared.set_status("no picamera2")
                return
            except RuntimeError as e:
                if self.cfg["detector"] == "ai" and "dev-node not found" in str(e):
                    log.warning("No IMX500 AI Camera found - falling back to motion detection.")
                    self.cfg = dict(self.cfg, detector="motion")
                    continue
                log.exception("Camera problem; retrying in %ss", backoff)
                self.shared.set_status(f"camera error: {e}")
                self._halt.wait(backoff)
                backoff = min(backoff * 2, 60)
            except Exception as e:  # noqa: BLE001 - keep the pond running whatever the camera does
                log.exception("Camera problem; retrying in %ss", backoff)
                self.shared.set_status(f"camera error: {e}")
                self._halt.wait(backoff)
                backoff = min(backoff * 2, 60)

    def _session(self):
        use_ai = self.cfg["detector"] == "ai"
        self.shared.set_status("starting camera")
        rig = CameraRig(self.cfg, use_ai)
        try:
            wanted = class_ids(rig.intrinsics, self.cfg["classes"]) if use_ai else None
            motion = None if use_ai else MotionDetector(self.cfg["motion_threshold"], self.cfg["motion_min_cells"])
            thr = float(self.cfg["threshold"])
            pw, ph = self.mapper.pond_size
            self.shared.set_status("ai" if use_ai else "motion")
            last_log = 0.0
            while not self._halt.is_set():
                if use_ai:
                    raw = ai_points(rig, rig.metadata(), wanted, thr)
                    if raw is None:
                        continue
                else:
                    raw = motion.points(rig.gray())
                pts = []
                for cx, cy, r, cls, score in raw:
                    x, y = self.mapper.to_pond(cx, cy)
                    if -0.15 * pw < x < 1.15 * pw and -0.15 * ph < y < 1.15 * ph:
                        rr = min(160.0, max(25.0, r * self.mapper.scale_at(cx, cy) * 0.6))
                        pts.append((x, y, rr))
                self.shared.publish(pts, "ai" if use_ai else "motion")
                if self.log_detections and raw and time.monotonic() - last_log > 1.0:
                    last_log = time.monotonic()
                    log.info("detections: %s", [(round(c[0]), round(c[1]), c[3], round(c[4], 2)) for c in raw])
        finally:
            rig.close()
