import numpy as np

from .imx500 import NetworkIntrinsics


class IMX500:
    camera_num = 0

    def __init__(self, model):
        self.network_intrinsics = NetworkIntrinsics()

    def get_outputs(self, md, add_batch=False):
        # a person in the middle, a weak cat, and a chair (not a wanted class)
        boxes = np.array([[0.4, 0.45, 0.6, 0.55], [0.1, 0.1, 0.2, 0.2], [0.7, 0.7, 0.9, 0.9]], np.float32)
        return [boxes[None], np.array([[0.8, 0.2, 0.9]], np.float32), np.array([[0, 16, 61]], np.float32)]

    def get_input_size(self):
        return (320, 320)

    def convert_inference_coords(self, coords, md, picam2):
        y0, x0, y1, x1 = coords
        return (int(x0 * 640), int(y0 * 480), int((x1 - x0) * 640), int((y1 - y0) * 480))
