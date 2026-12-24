import os
import numpy as np

from .imx500 import NetworkIntrinsics


class IMX500:
    camera_num = 0

    def __init__(self, model):
        self.network_intrinsics = NetworkIntrinsics()

    calls = 0

    def get_outputs(self, md, add_batch=False):
        # FAKE_IMX500_SILENT_AFTER=n: after n results the network stops (frames keep coming)
        IMX500.calls += 1
        if IMX500.calls > int(os.environ.get("FAKE_IMX500_SILENT_AFTER", "0") or 0) > 0:
            return None
        rnd = os.environ.get("FAKE_IMX500_RANDOM")
        if rnd:     # (chaos runs: people wandering, phantoms, clutter, odd boxes)
            import random
            r = IMX500._rng = getattr(IMX500, "_rng", None) or random.Random(int(rnd))
            n = r.randint(0, 12)
            boxes = [[r.uniform(-.1, 1), r.uniform(-.1, 1), r.uniform(0, 1.1), r.uniform(0, 1.1)] for _ in range(n)]
            boxes = [[y0, x0, max(y0, y1), max(x0, x1)] for y0, x0, y1, x1 in boxes]
            scores = [r.choice([.12, .18, .27, .32, .44, .5, .8]) for _ in range(n)]
            classes = [r.choice([0, 0, 0, 16, 17, 33, 36, 87, 71, 72, 61]) for _ in range(n)]
            return [np.array(boxes or np.zeros((0, 4)), np.float32)[None], np.array(scores, np.float32)[None],
                    np.array(classes, np.float32)[None]]
        # a person in the middle, a weak cat, and a chair (not a wanted class)
        boxes = np.array([[0.4, 0.45, 0.6, 0.55], [0.1, 0.1, 0.2, 0.2], [0.7, 0.7, 0.9, 0.9]], np.float32)
        return [boxes[None], np.array([[0.8, 0.2, 0.9]], np.float32), np.array([[0, 16, 61]], np.float32)]

    def get_input_size(self):
        return (320, 320)

    def convert_inference_coords(self, coords, md, picam2):
        y0, x0, y1, x1 = coords
        return (int(x0 * 640), int(y0 * 480), int((x1 - x0) * 640), int((y1 - y0) * 480))
