#!/usr/bin/env python3
"""Optional: teach a small detector your own floor, for the AI Camera.

    python3 train.py ~/koi-pond-data/koipond [--epochs 60]

The AI Camera's stock model learned people from photos taken from the side. This trains YOLO11n
(the size the camera can run) on your own study pictures, looking straight down at your floor,
with the big detector's answers as the labels ("teacher and student"). It then checks whether the
new model agrees with the big detector better than the camera does now, on pictures it never
trained on. If it does, export.sh turns it into a file for the camera.

Labels use the pond's class numbers (0 person, 16 cat, 17 dog, 36 sports ball), so everything on
the Pi (stats, pets, kid/grown-up sizes) carries on unchanged with the new model.

Needs a study with pictures (several hundred at least; a few thousand is better) and setup.sh.
On a GTX 1070 Ti, 60 epochs over 3000 pictures take roughly an hour.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import analyze  # noqa: E402
from progress import Training, publish

NAMES = ["-"] * 88
NAMES[0], NAMES[16], NAMES[17], NAMES[36] = "person", "cat", "dog", "sports ball"
NAMES[33], NAMES[87] = "frisbee", "teddy bear"
SURE, UNSURE = 0.5, 0.25     # teacher confidence: a label / too unsure to call either way


def build_dataset(pictures, cache, root, seed=1, require_people=False, prioritize=False):
    """images/{train,val} (links to the pictures) + labels/{train,val} in YOLO format.
    Validation = whole hours of pictures held back (neighbouring pictures look alike, so a random
    split would flatter the model). Pictures with a box the teacher isn't sure about are left out:
    labelling them "nobody" would teach the model to ignore exactly the hard cases."""
    root = Path(root)
    groups = defaultdict(list)
    seen = set()
    for e, p in pictures:
        if p.name in cache and p.name not in seen:
            seen.add(p.name)
            groups[p.name.split("-")[1] + p.name.split("-")[2][:2]].append((e, p))   # date + hour
    keys = sorted(groups)
    rnd = random.Random(seed)
    if len(keys) < 2:     # (all within one hour: split the pictures themselves instead)
        only = groups.pop(keys[0]) if keys else []
        for i, item in enumerate(only):
            groups[f"{keys[0]}-{i % 6}"].append(item)
        keys = sorted(groups)
    val = set(rnd.sample(keys, max(1, len(keys) // 6))) if len(keys) > 1 else set()
    counts = defaultdict(int)
    planned = []
    hard = []
    for k in keys:
        split = "val" if k in val else "train"
        for e, p in groups[k]:
            boxes = cache[p.name]
            if any(UNSURE <= b[5] < SURE for b in boxes):
                counts["left_out_unsure"] += 1
                continue
            lines = []
            for x1, y1, x2, y2, cls, conf in boxes:
                if conf >= SURE and 0 <= cls < len(NAMES) and NAMES[cls] != "-":
                    # (inside the picture: YOLO drops a whole picture over a box that sticks out)
                    x1, x2 = max(0.0, x1), min(float(analyze.CAM_W), x2)
                    y1, y2 = max(0.0, y1), min(float(analyze.CAM_H), y2)
                    if x2 - x1 < 2 or y2 - y1 < 2:
                        continue
                    cx, cy = (x1 + x2) / 2 / analyze.CAM_W, (y1 + y2) / 2 / analyze.CAM_H
                    w, h = (x2 - x1) / analyze.CAM_W, (y2 - y1) / analyze.CAM_H
                    lines.append(f"{cls} {cx:.5f} {cy:.5f} {w:.5f} {h:.5f}")
            planned.append((split, p, lines))
            if prioritize and split == "train":
                # Only oversample the training side. A teacher disagreement is not ground truth.
                _, fp, fn = analyze.match(e["det"], boxes, 0, .4, SURE)
                if fp or fn:
                    hard.append((p, lines))
            counts[split] += 1
            counts[f"{split}_people"] += sum(1 for ln in lines if ln.startswith("0 "))
    if require_people and not (counts["train_people"] and counts["val_people"]):
        return None, dict(counts)
    for split in ("train", "val"):
        for sub in ("images", "labels"):
            d = root / sub / split
            d.mkdir(parents=True, exist_ok=True)
            for f in d.iterdir():
                f.unlink()
    for split, p, lines in planned:
        img = root / "images" / split / p.name
        img.symlink_to(p.resolve())
        (root / "labels" / split / (p.stem + ".txt")).write_text("\n".join(lines) + ("\n" if lines else ""))
    # Bound the extra work. Never replicate a validation example.
    rnd.shuffle(hard)
    hard = hard[:counts["train"] // 5]
    counts["priority_examples"] = len(hard)
    for p, lines in hard:
        (root / "images/train" / ("extra-" + p.name)).symlink_to(p.resolve())
        (root / "labels/train" / ("extra-" + p.stem + ".txt")).write_text("\n".join(lines))
    yaml = root / "data.yaml"
    yaml.write_text("path: " + str(root.resolve()) + "\ntrain: images/train\nval: images/val\nnames:\n"
                    + "".join(f"  {i}: '{n}'\n" for i, n in enumerate(NAMES)))
    return yaml, dict(counts)


def predictions_as_camera(model, paths, device=None):
    """The new model's detections, in the same shape the camera logs ({c, s, cam, r})."""
    out = []
    # Ultralytics can load an entire list of paths as a single GPU batch.
    for start in range(0, len(paths), 4):
        batch = paths[start:start+4]
        for r in model.predict([str(p) for p in batch], conf=0.05, device=device, imgsz=640, verbose=False, stream=True):
            det = []
            for b in r.boxes:
                x1, y1, x2, y2 = (float(v) for v in b.xyxy[0].tolist())
                det.append({"c": int(b.cls), "s": round(float(b.conf), 3), "cam": [(x1 + x2) / 2, (y1 + y2) / 2],
                            "r": ((x2 - x1) + (y2 - y1)) / 4})
            out.append(det)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("data", help="the folder pull.sh copies into, e.g. ~/koi-pond-data/koipond")
    ap.add_argument("--output", type=Path)
    ap.add_argument("--prioritize", action="store_true")
    ap.add_argument("--epochs", type=int, default=60)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--teacher", default="yolo11x.pt")
    ap.add_argument("--device", default=None)
    a = ap.parse_args(argv)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import gpushare
    gpushare.limit_memory(a.device)   # (leave room on the card for whatever else starts on it)
    data = Path(a.data).expanduser().resolve()
    pictures = analyze.camera_pictures(data / "logs")
    # (not the ones from dark hours: a dark room's grainy pictures make poor labels)
    dark = analyze.dark_at([e for e, _ in pictures], list(analyze.read_events(data / "logs")))
    pictures = [pic for pic, d in zip(pictures, dark) if not d]
    if len(pictures) < 200:
        print(f"Only {len(pictures)} camera pictures so far: a study with --pictures for a week or two gives "
              "enough (a few hundred at least).")
        return 1
    teacher = analyze.YoloDetector(a.teacher, a.device)
    cache = analyze.run_detector(teacher, pictures, data / "analysis" / "cache.jsonl")
    del teacher                      # (free the GPU's memory for the training)
    try:
        import torch
        torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001
        pass
    # The camera's own detections to compare with: those of the model it runs now
    events = list(analyze.read_events(data / "logs"))
    starts = [e for e in events if e.get("type") == "session_start"]
    labels = analyze.label_by_time([e for e, _ in pictures], starts)
    current = analyze.current_model(starts, labels)
    output = a.output.resolve() if a.output else data / "train"
    # Validate before publishing any candidate or replacing the previous manual dataset.
    root = output / "dataset"
    yaml, counts = build_dataset(pictures, cache, root, require_people=True, prioritize=a.prioritize)
    if yaml is None:
        print("Need confident person labels in both training and validation. Collect more examples.")
        return 3
    print(f"Dataset: {counts.get('train', 0)} training pictures ({counts.get('train_people', 0)} people), "
          f"{counts.get('val', 0)} held back to check ({counts.get('val_people', 0)} people), "
          f"{counts.get('left_out_unsure', 0)} left out (teacher unsure)")

    from ultralytics import YOLO

    here = os.getcwd()
    os.chdir(teacher_models := Path(os.environ.get("KOI_VENV", Path.home() / "koi-gpu")) / "models")
    try:
        student = YOLO("yolo11n.pt")
    finally:
        os.chdir(here)
    progress = Training(data, a.epochs, a.batch)
    if hasattr(student, "add_callback"):
        student.add_callback("on_fit_epoch_end", progress.epoch)
    try:
        student.train(data=str(yaml), epochs=a.epochs, imgsz=640, batch=a.batch, device=a.device,
                      project=str(output), name="run", exist_ok=True, plots=False, verbose=False)
    except RuntimeError as exc:
        message = str(exc).lower()
        oom = "cuda" in message and "out of memory" in message
        publish(data, "out_of_memory" if oom else "failed", batch=a.batch, **progress.memory())
        if oom:
            print("CUDA out of memory during training", file=sys.stderr)
            return 42
        raise
    publish(data, "validating", batch=a.batch, **progress.memory())
    best = output / "run" / "weights" / "best.pt"
    model = YOLO(str(best))

    # Would it beat the camera? Both against the big detector, on the held-back pictures only
    val_names = {p.name for p in (root / "images" / "val").iterdir()}
    held = [(e, p) for (e, p), lab in zip(pictures, labels) if p.name in val_names and lab == current]
    cam_rows = analyze.sweep([(e, cache[p.name]) for e, p in held], 0)
    new_det = predictions_as_camera(model, [p for _, p in held], a.device) if held else []
    if len(new_det) != len(held):
        raise RuntimeError("Incomplete validation predictions")
    new_rows = analyze.sweep([({"det": d}, cache[p.name]) for d, (_, p) in zip(new_det, held)], 0)
    cam_best = analyze.best_threshold(cam_rows, 0.10)
    new_best = analyze.best_threshold(new_rows, 0.05)
    report = {"pictures_held_back": len(val_names), "pictures_compared": len(held), "camera_now": cam_best, "new_model": new_best,
              "weights": str(best), "data_yaml": str(yaml), "teacher_models": str(teacher_models), **counts}
    report.update(batch=a.batch, **progress.memory())
    (output / "result.json").write_text(json.dumps(report, indent=2))
    publish(data, "ready", compared=len(held), camera_f1=(cam_best or {}).get("f1"),
            candidate_f1=(new_best or {}).get("f1"), batch=a.batch, **progress.peak)
    print()
    if not held:
        print("No validation pictures from the current camera model. Cannot compare models yet.")
    elif cam_best and new_best:
        print(f"On {len(held)} pictures it never trained on, against the big detector:")
        print(f"  the AI Camera now:  F1 {cam_best['f1']:.2f} (found {cam_best['tp']}, missed {cam_best['fn']}, "
              f"made up {cam_best['fp']}) at threshold {cam_best['threshold']}")
        print(f"  the new model:      F1 {new_best['f1']:.2f} (found {new_best['tp']}, missed {new_best['fn']}, "
              f"made up {new_best['fp']}) at threshold {new_best['threshold']}")
        better = new_best["f1"] > cam_best["f1"] + 0.02
        print("  -> worth trying on the camera." if better else
              "  -> not clearly better: keep the stock model (more pictures may change that).")
        print("  (Once on the camera the model runs in 8-bit, which usually costs a little accuracy.)")
    print(f"\nNext, to make the camera's file:\n  {HERE}/export.sh {best} {yaml}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
