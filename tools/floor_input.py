"""Brio / NoIR sidecar. Only coordinates and health leave this process."""
import argparse
import json
import socket
from pathlib import Path
import subprocess
import sys
import time

import cv2
import numpy as np


def emit(data):
    raw = json.dumps(data).encode()
    if args.pipe:
        print(raw.decode(), flush=True)
    else:
        sock.sendto(raw, ("127.0.0.1", 8766))


def corners(cap):
    points = []
    window = "Mark projected corners"
    cv2.namedWindow(window)

    def click(event, x, y, flags, param):
        if event == cv2.EVENT_LBUTTONDOWN and len(points) < 4:
            points.append((x, y))

    cv2.setMouseCallback(window, click)
    while len(points) < 4:
        ok, frame = cap.read()
        if not ok:
            raise SystemExit("No camera frame")
        label = ["top left", "top right", "bottom right", "bottom left"][len(points)]
        cv2.putText(frame, "Click logical " + label, (10, 40), 0, .8, (50, 255, 255), 2)
        cv2.imshow(window, frame)
        if cv2.waitKey(20) == 27:
            raise SystemExit()
    cv2.destroyAllWindows()
    pts = np.float32(points)
    if not cv2.isContourConvex(pts) or cv2.contourArea(pts) < 500:
        raise SystemExit("Corners too close or out of order")
    return cv2.getPerspectiveTransform(pts, np.float32([[0, 0], [1, 0], [1, 1], [0, 1]]))


def run():
    if args.capture:
        args.capture.mkdir(mode=0o700, parents=True, exist_ok=True)
    saved = 0
    if args.noir:
        from picamera2 import Picamera2
        camera = Picamera2(args.camera)
        camera.configure(camera.create_preview_configuration(main={"size": (640, 480), "format": "RGB888"}))
        camera.start()

        class PiCapture:
            def read(self):
                return True, camera.capture_array()

        cap = PiCapture()
    else:
        cap = cv2.VideoCapture(args.camera)
    if args.setup:
        np.save(args.map, corners(cap))
    transform = np.load(args.map)
    if args.pose:
        import mediapipe as mp
        pose = mp.tasks.vision.PoseLandmarker.create_from_options(
            mp.tasks.vision.PoseLandmarkerOptions(base_options=mp.tasks.BaseOptions(
                model_asset_path=args.pose), num_poses=3))
    bg = cv2.createBackgroundSubtractorMOG2(history=300, detectShadows=True)
    start = last = time.time()
    warm = []
    active = False
    frames = 0
    throttled = False
    while True:
        ok, frame = cap.read()
        stamp = time.time()
        if not ok:
            raise SystemExit("Camera disconnected")
        frames += 1
        h, w = frame.shape[:2]
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        light = float(gray.mean())
        mask = bg.apply(gray) == 255
        if stamp-start < 3:
            warm.append(light)
            continue
        drift = abs(light - np.median(warm)) > 35
        if stamp-last >= 3:
            if args.noir:
                flags = subprocess.check_output(["vcgencmd", "get_throttled"], text=True)
                throttled = bool(int(flags.split("=")[1], 16) & 4)
            print(f"{frames/(stamp-last):.1f} fps, light {light:.0f}, throttled {throttled}",
                  "recalibrate lighting" if drift else "", file=sys.stderr)
            frames, last = 0, stamp

        def send(kind, points):
            mapped = cv2.perspectiveTransform(np.float32([points]), transform)[0].tolist() if points else []
            emit(dict(kind=kind, time=stamp, points=mapped, light=light,
                      drift=bool(drift), throttled=throttled))

        if args.pose:
            result = pose.detect(mp.Image(image_format=mp.ImageFormat.SRGB,
                                          data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)))
            for kind, indices in (("hand", (19, 20)), ("foot", (31, 32))):
                send(kind, [(ls[i].x*w, ls[i].y*h) for ls in result.pose_landmarks
                            for i in indices if ls[i].visibility > .6])
        if args.noir:
            send("noir", [])
        # A low side view with the floor at the configured scan line.
        row = int(h * args.line)
        xs = np.where(mask[max(0, row-4):row+5].sum(axis=0) >= 5)[0]
        contact = 6 <= len(xs) < w*.45 and not drift
        send("touch", [(float(np.median(xs)), row)] if contact and not active else [])
        if args.capture and contact and not active and saved < 100:
            # Preserve coarse shape and contact pixels without retaining the image.
            binary = mask.astype(np.uint8)*255
            silhouette = cv2.resize(binary, (80, 60), interpolation=cv2.INTER_AREA)
            floor = np.zeros_like(binary)
            floor[max(0, row-4):row+5] = binary[max(0, row-4):row+5]
            np.savez_compressed(args.capture / f"event-{time.time_ns()}.npz",
                                silhouette=silhouette, floor=floor, light=light)
            saved += 1
        active = contact


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument("--line", type=float, default=.9)
    parser.add_argument("--map", default="floor.npy")
    parser.add_argument("--setup", action="store_true")
    parser.add_argument("--pose", help="MediaPipe pose_landmarker_lite.task")
    parser.add_argument("--pipe", action="store_true", help="send JSON lines over SSH")
    parser.add_argument("--capture", type=Path, help="opt in to saving up to 100 silhouette and touch masks")
    parser.add_argument("--noir", action="store_true")
    args = parser.parse_args()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    run()
