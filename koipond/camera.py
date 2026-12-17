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

    def gray(self):
        w, h = self.size
        return self.picam2.capture_array("main")[:h, :w]

    def metadata(self):
        return self.picam2.capture_metadata()

    def metadata_and_gray(self):
        """Metadata and image from the same frame (for snapshots with matching boxes)."""
        req = self.picam2.capture_request()
        try:
            w, h = self.size
            return req.get_metadata(), req.make_array("main")[:h, :w].copy()
        finally:
            req.release()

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


def ai_points(rig, md, threshold):
    """All detections scoring >= threshold, any class, as (cx, cy, radius, class, score) in
    camera pixels. None if this frame has no new inference result."""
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
        if score < threshold:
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


def usable(cls, score, threshold, wanted):
    return score >= threshold and (wanted is None or cls in wanted)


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
        self.snapshot_request = threading.Event()
        self._halt = threading.Event()

    def stop(self):
        self._halt.set()

    def _status(self, status):
        self.shared.set_status(status)
        if self.dlog:
            self.dlog.event("camera_status", status=status, detector=self.cfg["detector"])

    def _fallback(self, why):
        log.warning("%s - falling back to motion detection.", why)
        self.cfg = dict(self.cfg, detector="motion")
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
        wanted = class_ids(rig.intrinsics, self.cfg["classes"]) if use_ai else None
        motion = None if use_ai else MotionDetector(self.cfg["motion_threshold"], self.cfg["motion_min_cells"])
        thr = float(self.cfg["threshold"])
        floor = min(thr, float(self.dcfg.get("detection_floor", thr)))
        det_hz = float(self.dcfg.get("detections_hz", 0))
        snap_every = float(self.dcfg.get("snapshot_minutes", 10)) * 60 if self.dcfg.get("snapshots") else None
        pw, ph = self.mapper.pond_size
        kind = "ai" if use_ai else "motion"
        counters = self.shared.counters
        self._status(kind)
        last_log = last_det = 0.0
        last_snap = time.monotonic()
        while not self._halt.is_set():
            now = time.monotonic()
            want_img = self.snapshot_request.is_set() or (
                snap_every is not None and now - last_snap >= snap_every)
            gray = None
            if use_ai:
                if want_img:
                    md, gray = rig.metadata_and_gray()
                else:
                    md = rig.metadata()
                counters["frames"] += 1
                raw = ai_points(rig, md, floor)
                if raw is None:
                    continue
            else:
                gray = rig.gray()
                counters["frames"] += 1
                raw = motion.points(gray)
            counters["inferences"] += 1

            pts, logged = [], []
            for cx, cy, r, cls, score in raw:
                x, y = self.mapper.to_pond(cx, cy)
                use = usable(cls, score, thr, wanted) and -0.15 * pw < x < 1.15 * pw and -0.15 * ph < y < 1.15 * ph
                if use:
                    rr = min(160.0, max(25.0, r * self.mapper.scale_at(cx, cy) * 0.6))
                    pts.append((x, y, rr, cls))
                logged.append({"c": cls, "s": round(score, 3), "cam": [round(cx), round(cy)], "r": round(r),
                               "pond": [round(x), round(y)], "use": bool(use)})
            counters["points"] += len(pts)
            self.shared.publish(pts, kind)

            if self.dlog and logged and det_hz > 0 and now - last_det >= 1.0 / det_hz:
                last_det = now
                self.dlog.detection(kind=kind, det=logged)
            if want_img and gray is not None:
                # Periodic snapshots only when someone is there (or hourly, to see the empty floor)
                requested = self.snapshot_request.is_set()
                if requested or pts or now - last_snap >= 3600:
                    if self.dlog:
                        self.dlog.camera_snapshot(gray, logged, "request" if requested else "periodic")
                    self.snapshot_request.clear()
                    last_snap = now
            if self.log_detections and logged and now - last_log > 1.0:
                last_log = now
                log.info("detections: %s", logged)
