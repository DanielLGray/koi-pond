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
import gc
import json
import os
import random
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import analyze  # noqa: E402
from progress import Training, publish, update_peak
from koipond.config import write_private

NAMES = ["-"] * 88
NAMES[0], NAMES[16], NAMES[17], NAMES[36] = "person", "cat", "dog", "sports ball"
NAMES[33], NAMES[87] = "frisbee", "teddy bear"
SURE, UNSURE = 0.5, 0.25     # teacher confidence: a label / too unsure to call either way


def build_dataset(pictures, cache, root, seed=1, require_people=False, prioritize=False, evidence=None):
    """images/{train,val} (links to the pictures) + labels/{train,val} in YOLO format.
    Validation = whole hours of pictures held back (neighbouring pictures look alike, so a random
    split would flatter the model). Pictures with a box the teacher isn't sure about are left out:
    labelling them "nobody" would teach the model to ignore exactly the hard cases.

    evidence: {picture name: what the floor camera saw} (analyze.noir_evidence): pictures the pond
    took when its floor camera caught the AI Camera out. Where the teacher agrees with the floor
    camera, the picture is a hard example the model should learn (twice more, training side only);
    where it doesn't, one of the two is wrong, and the picture is left out."""
    evidence = evidence or {}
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
    noir_hard = []     # (the floor camera's proven cases: always used, twice more)
    for k in keys:
        split = "val" if k in val else "train"
        for e, p in groups[k]:
            boxes = cache[p.name]
            if any(UNSURE <= b[5] < SURE for b in boxes):
                counts["left_out_unsure"] += 1
                continue
            proof = evidence.get(p.name)
            if proof is not None and not analyze.noir_agrees(proof, boxes, SURE):
                counts["left_out_floor_camera_disagrees"] += 1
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
            if proof is not None and split == "train":
                counts["floor_camera_examples"] += 1
                noir_hard.append((p, lines))
            elif prioritize and split == "train":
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
    for p, lines in noir_hard[:max(1, counts["train"] // 4)]:
        for k in (1, 2):
            (root / "images/train" / (f"noir{k}-" + p.name)).symlink_to(p.resolve())
            (root / "labels/train" / (f"noir{k}-" + p.stem + ".txt")).write_text("\n".join(lines))
    yaml = root / "data.yaml"
    yaml.write_text("path: " + str(root.resolve()) + "\ntrain: images/train\nval: images/val\nnames:\n"
                    + "".join(f"  {i}: '{n}'\n" for i, n in enumerate(NAMES)))
    return yaml, dict(counts)


def predictions_as_camera(model, paths, device=None, batch_size=4):
    """The new model's detections, in the same shape the camera logs ({c, s, cam, r})."""
    out = []
    # Ultralytics can load an entire list of paths as a single GPU batch.
    batch_size = max(1, min(4, batch_size))
    for start in range(0, len(paths), batch_size):
        batch = paths[start:start+batch_size]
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
    ap.add_argument("--validate-only", action="store_true",
                    help="Retry the saved candidate comparison without repeating training")
    ap.add_argument("--teacher", default="yolo11x.pt")
    ap.add_argument("--device", default=None)
    a = ap.parse_args(argv)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import gpushare
    gpushare.limit_memory(a.device)   # (leave room on the card for whatever else starts on it)
    data = Path(a.data).expanduser().resolve()
    output = a.output.resolve() if a.output else data / "train"
    if a.validate_only:
        return validate(data, output, a)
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
    # Validate before publishing any candidate or replacing the previous manual dataset.
    root = output / "dataset"
    if (output / "pending-validation.json").exists():
        ap.error("This output has an unfinished comparison. Use --validate-only or choose a new --output.")
    # (pictures the floor camera proved the AI Camera wrong on: hard examples, checked against the teacher)
    evidence = analyze.noir_evidence(events, pictures)
    yaml, counts = build_dataset(pictures, cache, root, require_people=True, prioritize=a.prioritize,
                                 evidence=evidence)
    if yaml is None:
        print("Need confident person labels in both training and validation. Collect more examples.")
        return 3
    print(f"Dataset: {counts.get('train', 0)} training pictures ({counts.get('train_people', 0)} people), "
          f"{counts.get('val', 0)} held back to check ({counts.get('val_people', 0)} people), "
          f"{counts.get('left_out_unsure', 0)} left out (teacher unsure)"
          + (f"; {counts.get('floor_camera_examples', 0)} hard examples from the floor camera, "
             f"{counts.get('left_out_floor_camera_disagrees', 0)} left out (it and the teacher disagree)"
             if evidence else ""))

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
    # Freeze the comparison before loading a second model. A later pull can add pictures
    # or change the camera model. Keep only held-out references and aggregate camera scores.
    val_names = {p.name for p in (root / "images" / "val").iterdir()}
    held = [(e, p) for (e, p), lab in zip(pictures, labels) if p.name in val_names and lab == current]
    cam_rows = analyze.sweep([(e, cache[p.name]) for e, p in held], 0)
    job = dict(held=[(p.name, cache[p.name]) for _, p in held], camera_now=analyze.best_threshold(cam_rows, 0.10),
               pictures_held_back=len(val_names), teacher_models=str(teacher_models), counts=counts,
               batch=a.batch, peak=progress.memory())
    write_private(output / "pending-validation.json", json.dumps(job).encode())
    del student
    gc.collect()
    return validate(data, output, a)


def validate(data, output, a):
    from ultralytics import YOLO

    pending = output / "pending-validation.json"
    job = json.loads(pending.read_text())
    best = output / "run" / "weights" / "best.pt"
    yaml = output / "dataset" / "data.yaml"
    held = job["held"]
    val_dir = yaml.parent / "images" / "val"
    if any(Path(name).name != name or not (val_dir / name).is_file() for name, _ in held):
        raise RuntimeError("A held-back picture is missing from this candidate")
    batch = max(1, min(4, job["batch"], a.batch))
    peak = job["peak"]
    publish(data, "validating", batch=batch, **peak)
    try:
        model = YOLO(str(best))
        new_det = predictions_as_camera(model, [val_dir / name for name, _ in held], a.device, batch)
    except RuntimeError as exc:
        message = str(exc).lower()
        oom = "cuda" in message and "out of memory" in message
        publish(data, "out_of_memory" if oom else "failed", batch=batch, **update_peak(peak))
        if oom:
            write_private(pending, json.dumps(job).encode())
            print("CUDA out of memory during validation. Retry with --validate-only and a smaller --batch.",
                  file=sys.stderr)
            return 42
        raise
    if len(new_det) != len(held):
        raise RuntimeError("Incomplete validation predictions")
    new_rows = analyze.sweep([({"det": d}, boxes) for d, (_, boxes) in zip(new_det, held)], 0)
    cam_best = job["camera_now"]
    new_best = analyze.best_threshold(new_rows, 0.05)
    report = dict(pictures_held_back=job["pictures_held_back"], pictures_compared=len(held),
                  camera_now=cam_best, new_model=new_best, weights=str(best), data_yaml=str(yaml),
                  teacher_models=job["teacher_models"], batch=job["batch"], validation_batch=batch,
                  **job["counts"], **update_peak(peak))
    write_private(output / "result.json", json.dumps(report, indent=2).encode())
    pending.unlink()
    publish(data, "ready", compared=len(held), camera_f1=(cam_best or {}).get("f1"),
            candidate_f1=(new_best or {}).get("f1"), batch=batch, **peak)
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
