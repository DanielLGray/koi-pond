"""Train only from fully reviewed frames, including confirmed empty hard negatives."""
import argparse
import json
from pathlib import Path
import time

import analyze

CLASSES = ["kid", "adult", "hand", "foot", "toy"]


def prepare(root, output):
    """An append-only audit, with the most recent complete annotation winning."""
    records = {}
    for line in (root / "reviews.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        name = r["file"]
        if Path(name).name != name or not name.startswith("camera-") or not name.endswith(".jpg"):
            raise ValueError("Expected a camera snapshot basename")
        if r.get("reason") and r.get("reviewed") is True:
            records[name] = r
    counts = {split: set() for split in ("train", "val")}
    hours = {}
    for name, row in records.items():
        split = row["split"]
        hour = name.split("-")[1] + name.split("-")[2][:2]
        if hours.setdefault(hour, split) != split:
            raise ValueError(f"Keep each hour in one split: {hour}")
        image = root / "logs" / "snapshots" / name
        if not image.is_file():
            raise FileNotFoundError(image)
        labels = []
        for label, x1, y1, x2, y2 in row["boxes"]:
            if not (0 <= x1 < x2 <= analyze.CAM_W and 0 <= y1 < y2 <= analyze.CAM_H):
                raise ValueError(name)
            i = CLASSES.index(label)
            counts[split].add(label)
            labels.append(f"{i} {(x1+x2)/1280} {(y1+y2)/960} {(x2-x1)/640} {(y2-y1)/480}")
        for sub in ("images", "labels"):
            (output / sub / split).mkdir(parents=True, exist_ok=True)
        (output / "images" / split / name).symlink_to(image.resolve())
        (output / "labels" / split / (image.stem + ".txt")).write_text("\n".join(labels))
    for split, found in counts.items():
        if found != set(CLASSES):
            raise ValueError(f"Need {set(CLASSES)-found} examples in {split}")
    yaml = output / "data.yaml"
    yaml.write_text(f"path: {json.dumps(str(output.resolve()))}\ntrain: images/train\nval: images/val\n"
                    f"names: {json.dumps(CLASSES)}\n")
    return yaml


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("data", type=Path)
    parser.add_argument("--epochs", type=int, default=30)
    args = parser.parse_args()
    folder = args.data.resolve() / "reviewed" / str(time.time_ns())
    yaml = prepare(args.data, folder)
    from ultralytics import YOLO
    YOLO("yolo11n.pt").train(data=str(yaml), epochs=args.epochs, device=0, batch=4,
                            imgsz=640, project=str(folder), name="run")
    print(f"Review validation metrics before converting with export.sh {folder}/run/weights/best.pt {yaml}")
