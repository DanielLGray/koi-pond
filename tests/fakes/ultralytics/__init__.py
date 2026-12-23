"""A stand-in for Ultralytics, for tests of tools/gpu without PyTorch or a GPU.

YOLO(name).predict(...) answers from the JSON file named by $FAKE_YOLO_ANSWERS:
{"picture.jpg": [[x1, y1, x2, y2, yolo_class, confidence], ...]}. A picture whose name contains
"broken", or an empty file, raises like a real unreadable image. A model whose file name ends in
best.pt is a "student" trained by train.py and answers with the pond's class numbers.
YOLO(name).train(...) checks the dataset, writes <project>/<name>/weights/best.pt, and records its
arguments in $FAKE_YOLO_LOG (if set).
"""
import json
import os
from pathlib import Path

__version__ = "0.0-fake"
YOLO80_TO_POND = {0: 0, 15: 16, 16: 17, 32: 36}


class _T:
    def __init__(self, v):
        self.v = v

    def tolist(self):
        return list(self.v)

    def __float__(self):
        return float(self.v)

    def __int__(self):
        return int(self.v)

    def __getitem__(self, i):
        return _T(self.v[i]) if isinstance(self.v, list) and isinstance(self.v[i], list) else self.v[i]


class _Box:
    def __init__(self, b):
        self.xyxy = _T([list(b[:4])])
        self.cls = _T(b[4])
        self.conf = _T(b[5])


class _Result:
    def __init__(self, path, boxes):
        self.path = path
        self.boxes = [_Box(b) for b in boxes]
        self.orig_shape = (480, 640)


def _log(what, **kw):
    p = os.environ.get("FAKE_YOLO_LOG")
    if p:
        with open(p, "a") as f:
            f.write(json.dumps({"what": what, **kw}, default=str) + "\n")


class YOLO:
    def __init__(self, model):
        self.name = str(model)
        p = Path(self.name)
        if not p.exists():
            if "/" in self.name:
                raise FileNotFoundError(self.name)
            p.write_bytes(b"fake weights")         # "downloaded" into the current folder
            _log("download", model=self.name, folder=os.getcwd())
        self.student = self.name.endswith("best.pt")

    def predict(self, source, conf=0.25, device=None, classes=None, imgsz=640, verbose=True, stream=False):
        answers = json.loads(Path(os.environ["FAKE_YOLO_ANSWERS"]).read_text())
        _log("predict", model=self.name, n=len(source), device=device, classes=classes)
        if self.student and len(source) > int(os.environ.get("FAKE_STUDENT_LIMIT", "10000")):
            raise RuntimeError("CUDA out of memory in comparison")

        def gen():
            for s in source:
                p = Path(s)
                if "broken" in p.name or not p.exists() or p.stat().st_size == 0:
                    raise FileNotFoundError(f"Image Not Found {s}")
                boxes = [b for b in answers.get(p.name, []) if b[5] >= conf]
                if self.student:
                    boxes = [b[:4] + [YOLO80_TO_POND.get(b[4], 99), b[5]] for b in boxes]
                elif classes is not None:
                    boxes = [b for b in boxes if b[4] in classes]
                yield _Result(s, boxes)
        return gen() if stream else list(gen())

    def train(self, data, epochs=1, imgsz=640, batch=16, device=None, project="runs", name="train",
              exist_ok=False, **kw):
        y = Path(data).read_text()
        root = Path(y.split("path: ", 1)[1].split("\n", 1)[0])
        imgs = {s: sorted((root / "images" / s).iterdir()) for s in ("train", "val")}
        for s, files in imgs.items():
            if not files:
                raise RuntimeError(f"no images in {s}")
            for f in files:
                lab = root / "labels" / s / (f.stem + ".txt")
                assert lab.exists() and f.resolve().exists(), f
                for line in lab.read_text().split("\n"):
                    if line:
                        v = line.split()
                        assert len(v) == 5 and all(0 <= float(x) <= 1 for x in v[1:]), line
        w = Path(project) / name / "weights"
        w.mkdir(parents=True, exist_ok=True)
        (w / "best.pt").write_bytes(b"trained")
        _log("train", data=str(data), epochs=epochs, batch=batch, device=device,
             train=len(imgs["train"]), val=len(imgs["val"]))
        return None

    def export(self, format=None, data=None, **kw):
        _log("export", format=format, data=data)
        out = Path(self.name[:-3] + f"_{format}_model")
        out.mkdir(exist_ok=True)
        (out / "packerOut.zip").write_bytes(b"zip")
        return str(out)
