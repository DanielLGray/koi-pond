class NetworkIntrinsics:
    task = "object detection"
    postprocess = None
    bbox_normalization = False
    bbox_order = "yx"
    labels = None
    ignore_dash_labels = None

    def update_with_defaults(self):
        pass
