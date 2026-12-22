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

log = logging.getLogger("koipond.camera")

CAM_SIZE = (640, 480)
ROOM_LABELS = ["kid", "adult", "hand", "foot", "toy"]
KID, ADULT, HAND, FOOT, TOY = range(101, 106)
BODY = (0, -1, KID, ADULT)  # stock person, motion blob, or a reviewed model's kid or adult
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
    """All detections scoring >= threshold, any class, as (cx, cy, radius, class, score, size)
    in camera pixels (size = sqrt(box area): how big they look from the ceiling). None if this
    frame has no new inference result."""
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
        pts.append((x + w / 2.0, y + h / 2.0, (w + h) / 4.0, int(cls) + (KID if reviewed else 0), float(score), math.sqrt(w * h)))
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
            out.append((cx, cy, r, -1, 1.0, 2.0 * r))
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


SNAP_REASONS = {1: "request", 2: "visitor"}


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
        wanted = wanted_classes(rig, self.cfg, use_ai)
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
        last_light = 0.0
        last_sensor = None
        # display.photometric_compensation (passed in with the camera's settings): how bright the
        # floor looks, every 2 s. The AI path has no picture otherwise, so it takes one for this.
        photo = bool(self.cfg.get("photometric_compensation"))
        last_photo, photo_level = -1e9, 1.0
        while not self._halt.is_set():
            now = time.monotonic()
            want_img = self.snapshot_request.is_set() or (
                snap_every is not None and now - last_snap >= snap_every)
            want_photo = photo and now - last_photo >= 2.0
            gray = None
            if use_ai:
                if want_img or want_photo:
                    md, gray = rig.metadata_and_gray()
                else:
                    md = rig.metadata()
                counters["frames"] += 1
                stamp = md.get("SensorTimestamp")
                if stamp is not None and last_sensor is not None:
                    elapsed = (stamp-last_sensor) / 1e9
                    counters["dropped_estimate"] += max(0, round(elapsed*self.cfg["fps"])-1)
                last_sensor = stamp
            else:
                gray = rig.gray()
                counters["frames"] += 1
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
                    continue
            else:
                raw = motion.points(gray)
            counters["inferences"] += 1

            pts, logged = [], []
            for cx, cy, r, cls, score, size in raw:
                x, y = self.mapper.to_pond(cx, cy)
                use = usable(cls, score, thr, wanted) and -0.15 * pw < x < 1.15 * pw and -0.15 * ph < y < 1.15 * ph
                k = self.mapper.scale_at(cx, cy)
                sz = round(size * k / ph, 4)  # apparent size as a fraction of the picture height
                if use:
                    rr = min(160.0, max(25.0, r * k * 0.6))
                    pts.append((x, y, rr, cls, sz))
                logged.append({"c": cls, "s": round(score, 3), "cam": [round(cx), round(cy)], "r": round(r),
                               "sz": sz, "pond": [round(x), round(y)], "use": bool(use)})
            counters["points"] += len(pts)
            self.shared.publish(pts, kind)

            # (with nobody really there, only weak guesses: at most one record a second, and never
            # more than the 12 best boxes - an empty room would otherwise fill the card with them)
            if self.dlog and logged and det_hz > 0 and now - last_det >= (1.0 / det_hz if pts else max(1.0, 1.0 / det_hz)):
                last_det = now
                self.dlog.detection(kind=kind, det=sorted(logged, key=lambda d: -d["s"])[:12])
            if self.dlog and now - last_light >= 60.0:
                # How bright the room is, once a minute: the projection is harder to see when
                # it's bright, and this shows when that is over a day
                last_light = now
                light = light_info(md if use_ai else None, gray)
                if light:
                    self.dlog.record("camera", "light", kind=kind, **light)
            if want_img and gray is not None:
                # Periodic snapshots only when someone is there (or hourly, to see the empty floor)
                requested = self.snapshot_request.is_set()
                if requested or pts or now - last_snap >= 3600 or self.dcfg.get("snapshot_always"):
                    if self.dlog:
                        why = getattr(self.snapshot_request, "reason", lambda: "request")()
                        # "timer": a study's every-5-minutes picture, taken whether or not anyone
                        # was seen (the GPU check needs those apart: they show outright misses)
                        self.dlog.camera_snapshot(gray, logged, why if requested else
                                                  "timer" if self.dcfg.get("snapshot_always") else "periodic")
                    self.snapshot_request.clear()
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
    def publish(self, points, kind):
        self._put(("publish", points, kind, dict(self.counters)))

    def set_status(self, status):
        self._put(("status", status))

    def set_photometric(self, value):
        self._put(("photometric", float(value)))

    # DataLog
    def event(self, rtype, **fields):
        self._put(("event", rtype, fields))

    def detection(self, **fields):
        self._put(("detection", fields))

    def record(self, stream, rtype, **fields):
        self._put(("record", stream, rtype, fields))

    def camera_snapshot(self, gray, detections, reason):
        self._put(("snapshot", gray, detections, reason))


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
            kind = open(os.path.join(sysfs, n, "name")).read().strip().lower()
        except OSError:
            continue
        if any(k in kind for k in ("unicam", "rp1-cfe", "bcm2835-isp", "pispbe")):
            nodes.add(f"/dev/{n}")
    return nodes


def _proc_info(proc, pid):
    info = {"pid": int(pid), "comm": "?", "ppid": 0}
    try:
        info["comm"] = open(f"{proc}/{pid}/comm").read().strip()
        stat = open(f"{proc}/{pid}/stat").read()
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
            parent_cmd = open(f"{proc}/{u['ppid']}/cmdline", "rb").read() if parent else b""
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


def _child_main(cam_cfg, H, cam_size, pond_size, dcfg, log_detections, conn, stop, snap, verbose):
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

    worker = CameraWorker(cam_cfg, Mapper(cam_size, pond_size, H), link, log_detections, dlog=link, dcfg=dcfg)
    worker.snapshot_request = snap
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
                  self.log_detections, writer, self.stop_flag, self.snapshot_request, self.verbose))
        self.proc.start()
        writer.close()  # only the child holds the write end, so its death reads as EOF
        self.conn = reader
        self.started_at = self.last_result = time.monotonic()
        self.had_result = False
        log.info("Camera process started (pid %s)", self.proc.pid)

    def _handle(self, msg):
        kind = msg[0]
        if kind == "publish":
            _, pts, k, counters = msg
            self.last_result, self.had_result = time.monotonic(), True
            self.shared.publish(pts, k)
            for key, v in counters.items():
                self.shared.counters[key] = self._base.get(key, 0) + v
        elif kind == "status":
            self.shared.set_status(msg[1])
        elif kind == "photometric":
            self.shared.set_photometric(msg[1])
        elif self.dlog is None:
            return
        elif kind == "event":
            self.dlog.event(msg[1], **msg[2])
        elif kind == "detection":
            self.dlog.detection(**msg[1])
        elif kind == "record":
            self.dlog.record(msg[1], msg[2], **msg[3])
        elif kind == "snapshot":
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
                log.warning("Camera process has sent nothing for %.0f s (hung?) - restarting it", silent)
                if self.dlog:
                    self.dlog.event("camera_stall", silent_s=round(silent, 1), had_frames=self.had_result)
                self.proc.terminate()
                self.proc.join(3.0)
                if self.proc.is_alive():
                    self.proc.kill()
                    self.proc.join(3.0)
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
