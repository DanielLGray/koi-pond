#!/usr/bin/env python3
"""Check the AI Camera's work with a big detector on your own GPU.

    python3 analyze.py ~/koi-pond-data/koipond            (after pull.sh has copied the logs)

Reads what pull.sh copied from the Pi (logs/, logs/snapshots/, config.toml, people.json) and
writes analysis/ next to it:

  summary.txt    one page of numbers to paste into a chat with Claude (no pictures in it)
  summary.json   the same, for programs
  review/        pictures where the camera and the big detector disagree, boxes drawn on them:
                 green = the big detector, red = the camera (with its score)
  heatmap.png    where people spent their time on the floor
  cache.jsonl    the big detector's answer per picture, so each picture is only looked at once

How it works: in a study with --pictures, each camera picture is saved together with what the
AI Camera detected in that same frame. A much larger model (YOLO11x by default) runs on the
picture here, on your GPU, and is taken as the answer to check against. For each possible
camera.threshold it counts what the camera would have got right, missed and made up, and
suggests the setting that balances those best. The big model isn't perfect either, especially
looking straight down, so look through review/ before trusting a big change.

Needs: pip install ultralytics (setup.sh does it). Runs on the CPU too, just slowly.
"""
from __future__ import annotations

import argparse
import bisect
import gzip
import json
import math
import os
import re
import sys
import time
import zlib
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))     # the koi-pond repo, for koipond.stats

# The pond's class ids (the AI Camera's COCO layout) -> the big model's (YOLO, 80 classes)
POND_TO_YOLO = {0: 0, 16: 15, 17: 16, 36: 32, 33: 29, 87: 77}
YOLO_TO_POND = {v: k for k, v in POND_TO_YOLO.items()}
NAMES = {0: "person", 16: "cat", 17: "dog", 36: "sports ball", 33: "frisbee", 87: "teddy bear"}
THRESHOLDS = [round(0.10 + 0.05 * i, 2) for i in range(15)]      # 0.10 .. 0.80
CAM_W, CAM_H = 640, 480


# ---------------------------------------------------------------------------- reading the logs
# Everything read is checked on the way in (a damaged log line, a hand-edited file): a bad value
# drops that one detection or box, never the night's whole analysis.
def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _det(d):
    """A camera detection as logged ({c, s, cam: [x, y], r}), cleaned, or None."""
    if not isinstance(d, dict) or not isinstance(d.get("cam"), list) or len(d["cam"]) != 2:
        return None
    if not all(_num(v) for v in d["cam"]) or not _num(d.get("s")) or not 0 <= d["s"] <= 1:
        return None
    c = d.get("c")
    c = 0 if c in (101, 102) else c
    c = c if isinstance(c, int) and not isinstance(c, bool) else -3
    r = d["r"] if _num(d.get("r")) and d["r"] > 0 else 30.0
    return {**d, "c": 0 if c == -1 else c, "motion": c == -1 or bool(d.get("motion")),
            "cam": [float(d["cam"][0]), float(d["cam"][1])], "r": r}


def _box(b):
    """A reference box [x1, y1, x2, y2, class, confidence], cleaned, or None."""
    if not isinstance(b, list) or len(b) != 6 or not all(_num(v) for v in b):
        return None
    if b[2] <= b[0] or b[3] <= b[1] or not 0 <= b[5] <= 1:
        return None
    return [float(v) for v in b[:4]] + [int(b[4]), float(b[5])]


def _boxes(bs):
    return [x for x in (_box(b) for b in (bs if isinstance(bs, list) else [])) if x]


def _lines(path):
    opener = gzip.open if path.name.endswith(".gz") else open
    try:
        with opener(path, "rt", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    yield r
    except (OSError, EOFError, zlib.error):
        return


def read_events(logs, since=None):
    """Every event record (oldest file first), optionally only from `since` (YYYY-MM-DD) on."""
    for p in sorted(Path(logs).glob("events-????-??-??.jsonl*")):
        if since and p.name[7:17] < since:
            continue
        yield from _lines(p)


def camera_pictures(logs, since=None):
    """[(event, path)] for each camera picture that still exists, with the detections the
    camera reported in that same frame."""
    out = []
    seen = set()
    snaps = Path(logs) / "snapshots"
    for e in read_events(logs, since):
        if e.get("type") == "snapshot" and e.get("kind") == "camera" and isinstance(e.get("file"), str):
            p = snaps / Path(e["file"]).name
            # A rotated log can temporarily exist as both .jsonl and .jsonl.gz.
            # Only the pond's snapshot files belong in a dataset.
            if not re.fullmatch(r"camera-\d{8}-\d{6}-\d{3}(?:-\d+)?\.(?:jpg|bmp)", p.name):
                continue
            if p.name not in seen and p.is_file():
                seen.add(p.name)
                # (motion mode marks whatever moves as class -1: _det compares it as a person)
                det = [x for x in (_det(d) for d in (e.get("det") if isinstance(e.get("det"), list) else []))
                       if x]
                out.append(({**e, "det": det}, p))
    return out


def noir_evidence(events, pictures):
    """{picture name: {"kind", "cam"}} for the pictures the pond took because its floor camera caught
    the AI Camera out (reason "mistake"): from the camera_mistake event just before each - "miss"
    (legs the camera saw nobody on: "cam" is points along the legs' line of sight) or "phantom"
    (someone counted where the floor camera saw no legs: "cam" is that one point), camera pixels."""
    marks = sorted((float(e["ts"]), e) for e in events if e.get("type") == "camera_mistake"
                   and type(e.get("ts")) in (int, float) and math.isfinite(e["ts"]))
    times = [t for t, _ in marks]
    out = {}
    for e, p in pictures:
        ts = e.get("ts")
        if e.get("reason") != "mistake" or type(ts) not in (int, float) or not math.isfinite(ts):
            continue
        i = bisect.bisect_right(times, ts) - 1
        if i < 0 or ts - times[i] > 3.0:
            continue
        m = marks[i][1]
        cam = m.get("cam")
        if m.get("kind") not in ("miss", "phantom") or not isinstance(cam, list) or not 1 <= len(cam) <= 16:
            continue
        try:
            pts = [(float(x), float(y)) for x, y in cam]
        except (TypeError, ValueError):
            continue
        if all(math.isfinite(v) and -CAM_W <= v <= 2 * CAM_W for pt in pts for v in pt):
            out[p.name] = {"kind": m["kind"], "cam": pts}
    return out


def noir_agrees(evidence, boxes, sure=0.5, pad=0.3):
    """Does the big detector agree with the floor camera? A miss: it has a sure person on the legs'
    line of sight. A phantom: it has no sure person there."""
    people = [b for b in boxes if b[4] == 0 and b[5] >= sure]

    def inside(pt, b):
        w, h = b[2] - b[0], b[3] - b[1]
        return b[0] - pad * w <= pt[0] <= b[2] + pad * w and b[1] - pad * h <= pt[1] <= b[3] + pad * h

    hit = any(inside(pt, b) for pt in evidence["cam"] for b in people)
    return hit if evidence["kind"] == "miss" else not hit


def model_label(start):
    """Which detector a session ran: "motion detector", or the AI Camera model's file name."""
    cfg = start.get("config") if isinstance(start.get("config"), dict) else {}
    cam = cfg.get("camera") if isinstance(cfg.get("camera"), dict) else {}
    if start.get("camera") == "motion" or cam.get("detector") == "motion":
        return "motion detector"
    m = cam.get("model")
    name = Path(m).name if isinstance(m, str) and m else "stock model"
    return name + (" (YOLO, trained here)" if cam.get("yolo") is True else "")


def dark_at(events, all_events):
    """For each event, was the floor dark then (night hours, projector off)? From the pond's rest
    records; each start-up begins awake."""
    marks = sorted((e["ts"], "awake" if e.get("type") == "session_start" else e.get("state"))
                   for e in all_events if e.get("type") in ("session_start", "rest") and _num(e.get("ts")))
    times = [t for t, _ in marks]
    out = []
    for e in events:
        i = bisect.bisect_right(times, e["ts"]) - 1 if _num(e.get("ts")) else -1
        out.append(i >= 0 and marks[i][1] in ("night", "projector_off"))
    return out


def current_model(starts, labels=()):
    """What the camera runs now: the model of the last start-up (else of the last picture)."""
    timed = [s for s in starts if _num(s.get("ts"))]
    return model_label(max(timed, key=lambda s: s["ts"])) if timed else (labels[-1] if labels else "unknown")


def label_by_time(events, starts):
    """For each event, the detector of the session it happened in (the last start before it)."""
    marks = sorted((s["ts"], model_label(s)) for s in starts if _num(s.get("ts")))
    times = [t for t, _ in marks]
    out = []
    for e in events:
        i = bisect.bisect_right(times, e["ts"]) - 1 if _num(e.get("ts")) else -1
        out.append(marks[i][1] if i >= 0 else (marks[0][1] if marks else "unknown"))
    return out


# ---------------------------------------------------------------------------- the big detector
class YoloDetector:
    """The reference: a large YOLO model, on the GPU when there is one."""

    def __init__(self, model="yolo11x.pt", device=None, conf=0.25, models_dir=None):
        from ultralytics import YOLO

        self.name = model
        self.conf = conf
        self.device = device
        models_dir = Path(models_dir or Path(os.environ.get("KOI_VENV", Path.home() / "koi-gpu")) / "models")
        models_dir.mkdir(parents=True, exist_ok=True)
        if Path(model).exists():           # a file of your own: keep its path from where you are
            model = str(Path(model).resolve())
        here = os.getcwd()
        os.chdir(models_dir)              # (Ultralytics downloads the weights into the current folder)
        try:
            self.model = YOLO(model)
        finally:
            os.chdir(here)

    def __call__(self, paths):
        """[[x1, y1, x2, y2, pond class, confidence], ...] per picture."""
        out = []
        for r in self.model.predict([str(p) for p in paths], conf=self.conf, device=self.device,
                                    classes=sorted(YOLO_TO_POND), imgsz=640, verbose=False, stream=True):
            boxes = []
            for b in r.boxes:
                x1, y1, x2, y2 = (float(v) for v in b.xyxy[0].tolist())
                boxes.append([round(x1, 1), round(y1, 1), round(x2, 1), round(y2, 1),
                              YOLO_TO_POND.get(int(b.cls), -2), round(float(b.conf), 3)])
            out.append(boxes)
        return out


def load_cache(path, model):
    cache = {}
    for r in _lines(path) if path.exists() else []:
        if r.get("classes") == 2 and r.get("model") == model and isinstance(r.get("file"), str) and isinstance(r.get("boxes"), list):
            cache[r["file"]] = _boxes(r["boxes"])
    return cache


def _detect_batch(detector, paths):
    try:
        return list(zip(paths, detector(paths), strict=True))
    except Exception as exc:
        # CUDA/driver failures are not corrupt images. Do not mark the cycle complete.
        message = str(exc).lower()
        gpu = any(word in message for word in ("cuda", "cudnn", "cublas"))
        if isinstance(exc, MemoryError) or (gpu and (len(paths) == 1 or "out of memory" not in message)):
            raise RuntimeError("GPU inference failed") from exc
        if len(paths) == 1:
            return []
    # Release the failed call's traceback before retrying with smaller batches.
    mid = len(paths) // 2
    return _detect_batch(detector, paths[:mid]) + _detect_batch(detector, paths[mid:])


def run_detector(detector, pictures, cache_path, batch=16, log=print):
    """Look at every picture not in the cache yet; append each answer to the cache as it comes."""
    cache = load_cache(cache_path, detector.name)
    todo = [p for _, p in pictures if p.name not in cache]
    if todo:
        log(f"Looking at {len(todo)} new picture(s) with {detector.name}...")
    t0 = time.monotonic()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    broken = []
    with open(cache_path, "a", encoding="utf-8") as f:
        for i in range(0, len(todo), batch):
            part = todo[i:i + batch]
            answers = _detect_batch(detector, part)
            completed = {p for p, _ in answers}
            broken.extend(p.name for p in part if p not in completed)
            for p, boxes in answers:
                boxes = _boxes(boxes)
                cache[p.name] = boxes
                f.write(json.dumps({"classes": 2, "file": p.name, "model": detector.name, "boxes": boxes}) + "\n")
            f.flush()
    if todo:
        log(f"  done in {time.monotonic() - t0:.0f} s"
            + (f"; {len(broken)} picture(s) couldn't be read: {', '.join(broken[:5])}" if broken else ""))
    return cache


# ---------------------------------------------------------------------------- comparing
def _cam_box(d):
    """The camera's detection as a box: centre (cx, cy), and r = (w + h) / 4 -> a square of side 2r."""
    cx, cy = d["cam"]
    r = float(d.get("r") or 30)
    return cx - r, cy - r, cx + r, cy + r


def _iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _matches(d, box):
    """Does the camera's detection d point at the reference box? Its centre inside the box (with
    a little slack), or the boxes overlapping enough. The camera only reports a centre and a size,
    so this is deliberately forgiving."""
    cx, cy = d["cam"]
    w, h = box[2] - box[0], box[3] - box[1]
    if box[0] - 0.1 * w <= cx <= box[2] + 0.1 * w and box[1] - 0.1 * h <= cy <= box[3] + 0.1 * h:
        return True
    return _iou(_cam_box(d), box) >= 0.3


def match(det, ref, cls=0, threshold=0.0, ref_conf=0.0):
    """Greedy one-to-one matching, strongest camera detection first.
    Returns (true positives [(d, box)], false alarms [d], misses [box]).
    Boxes the big detector is unsure of (under ref_conf) count neither way: the camera finding one
    isn't "made up", and the camera missing one isn't a miss."""
    cams = sorted((d for d in det if d.get("c") == cls and d["s"] >= threshold), key=lambda d: -d["s"])
    refs = sorted((b for b in ref if b[4] == cls), key=lambda b: -b[5])     # sure ones get matched first
    used, tp, fp = set(), [], []
    for d in cams:
        best = None
        for i, b in enumerate(refs):
            if i not in used and _matches(d, b):
                if best is None or (b[5] >= ref_conf, _iou(_cam_box(d), b)) > \
                        (refs[best][5] >= ref_conf, _iou(_cam_box(d), refs[best])):
                    best = i
        if best is None:
            fp.append(d)
        else:
            used.add(best)
            if refs[best][5] >= ref_conf:
                tp.append((d, refs[best]))
    return tp, fp, [b for i, b in enumerate(refs) if i not in used and b[5] >= ref_conf]


def sweep(pairs, cls=0, ref_conf=0.5, thresholds=THRESHOLDS):
    """Precision / recall / F1 of the camera at each threshold, over all pictures."""
    rows = []
    for t in thresholds:
        tp = fp = fn = 0
        for e, ref in pairs:
            a, b, c = match(e["det"], ref, cls, t, ref_conf)
            tp, fp, fn = tp + len(a), fp + len(b), fn + len(c)
        p = tp / (tp + fp) if tp + fp else None
        r = tp / (tp + fn) if tp + fn else None
        f1 = 2 * p * r / (p + r) if p and r else 0.0
        rows.append({"threshold": t, "tp": tp, "fp": fp, "fn": fn,
                     "precision": None if p is None else round(p, 3),
                     "recall": None if r is None else round(r, 3), "f1": round(f1, 3)})
    return rows


def best_threshold(rows, floor):
    """The threshold with the best F1, among those the logs can speak for (detections weaker
    than the logging floor weren't recorded, so lower thresholds can't be judged)."""
    ok = [r for r in rows if r["threshold"] >= floor - 1e-9 and r["tp"] + r["fn"] > 0]
    if not ok:
        return None
    top = max(r["f1"] for r in ok)
    return min((r for r in ok if r["f1"] >= top - 1e-9), key=lambda r: r["threshold"])


def size_band(box):
    """How big someone looks from the ceiling: small (a child, or near the edge), medium, large."""
    s = math.sqrt(max(0.0, (box[2] - box[0]) * (box[3] - box[1]))) / CAM_H
    return "small" if s < 0.18 else "medium" if s < 0.30 else "large"


def hotspots(points, cell=80, top=3):
    """Where on the camera picture something keeps happening: the busiest cells of a grid."""
    c = Counter((int(x // cell), int(y // cell)) for x, y in points)
    return [{"x": (i + 0.5) * cell, "y": (j + 0.5) * cell, "count": n} for (i, j), n in c.most_common(top)]


def two_groups(values):
    """1-D 2-means: the natural split between kids and grown-ups by how big they look."""
    v = sorted(x for x in values if _num(x) and x > 0)
    if len(v) < 10:
        return None
    lo, hi = v[len(v) // 4], v[(3 * len(v)) // 4]
    for _ in range(50):
        cut = (lo + hi) / 2
        a, b = [x for x in v if x < cut], [x for x in v if x >= cut]
        if not a or not b:
            return None
        nlo, nhi = sum(a) / len(a), sum(b) / len(b)
        if abs(nlo - lo) < 1e-6 and abs(nhi - hi) < 1e-6:
            break
        lo, hi = nlo, nhi
    return {"kid_size": round(lo, 3), "adult_size": round(hi, 3), "line": round((lo + hi) / 2, 3),
            "kids": sum(1 for x in v if x < (lo + hi) / 2), "adults": sum(1 for x in v if x >= (lo + hi) / 2)}


# ---------------------------------------------------------------------------- pictures for a person to look at
def draw_review(pic, det, ref, out, threshold, title):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return False
    img = Image.open(pic).convert("RGB")
    d = ImageDraw.Draw(img)
    for b in ref:
        d.rectangle(b[:4], outline=(40, 220, 90), width=3)
        d.text((b[0] + 3, b[1] + 2), f"{NAMES.get(b[4], b[4])} {b[5]:.2f}", fill=(40, 220, 90))
    for c in det:
        x0, y0, x1, y1 = _cam_box(c)
        strong = c["s"] >= threshold
        d.ellipse((x0, y0, x1, y1), outline=(255, 60, 60) if strong else (255, 170, 60), width=3 if strong else 1)
        d.text((c["cam"][0] - 12, c["cam"][1] - 6), f"{c['s']:.2f}", fill=(255, 90, 90))
    d.rectangle((0, 0, img.width, 16), fill=(0, 0, 0))
    d.text((4, 2), title, fill=(255, 255, 255))
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, quality=85)
    return True


def contact_sheet(files, out, cols=5, w=256):
    try:
        from PIL import Image
    except ImportError:
        return False
    if not files:
        return False
    h = w * 3 // 4
    rows = math.ceil(len(files) / cols)
    sheet = Image.new("RGB", (cols * w, rows * h), (20, 20, 20))
    for i, f in enumerate(files):
        with Image.open(f) as im:
            sheet.paste(im.convert("RGB").resize((w, h)), ((i % cols) * w, (i // cols) * h))
    sheet.save(out, quality=82)
    return True


def heatmap(visitors, size, out, cell=20):
    """Where people spent their time, from the study's visitor paths (or where they came and went)."""
    W, H = size
    gw, gh = max(1, W // cell), max(1, H // cell)
    grid = [[0.0] * gw for _ in range(gh)]
    n = 0
    for v in visitors:
        path = v.get("path") if isinstance(v.get("path"), list) else []
        pts = [(p[1], p[2]) for p in path if isinstance(p, list) and len(p) == 3 and _num(p[1]) and _num(p[2])]
        if not pts:
            pts = [tuple(v[k]) for k in ("start", "end")
                   if isinstance(v.get(k), list) and len(v[k]) == 2 and all(_num(x) for x in v[k])]
        for x, y in pts:
            if 0 <= x < W and 0 <= y < H:
                grid[min(gh - 1, int(y) // cell)][min(gw - 1, int(x) // cell)] += 1
                n += 1
    if not n:
        return None
    try:
        from PIL import Image
    except ImportError:
        return n
    top = max(max(r) for r in grid) or 1.0
    img = Image.new("RGB", (gw, gh))
    for j in range(gh):
        for i in range(gw):
            t = math.sqrt(grid[j][i] / top)
            img.putpixel((i, j), (int(255 * min(1, 2 * t)), int(255 * max(0, 2 * t - 1)), int(80 * (1 - t))))
    img.resize((W // 2, H // 2), Image.NEAREST).save(out)
    return n


# ---------------------------------------------------------------------------- the whole analysis
def _read_toml(path):
    try:
        import tomllib
    except ImportError:            # Python 3.10
        try:
            import tomli as tomllib
        except ImportError:
            return {}
    try:
        return tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def analyse(data, detector=None, since=None, review=30, log=print):
    """One analysis at a time per data folder (the nightly run and one started by hand would
    otherwise write the same cache and review pictures at once)."""
    out = Path(data) / "analysis"
    out.mkdir(parents=True, exist_ok=True)
    with open(out / ".lock", "w", encoding="utf-8") as lock:
        try:
            import fcntl
        except ImportError:      # (not Linux: no locking)
            return _analyse(data, detector, since, review, log)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            log("Another analysis of this folder is running - waiting for it to finish...")
            fcntl.flock(lock, fcntl.LOCK_EX)
        return _analyse(data, detector, since, review, log)


def _analyse(data, detector=None, since=None, review=30, log=print):
    data = Path(data)
    logs = data / "logs"
    out = data / "analysis"
    cfg = _read_toml(data / "config.toml")
    cam = cfg.get("camera") or {}
    thr = cam.get("threshold", 0.40)
    thr = float(thr) if _num(thr) and 0 < thr < 1 else 0.40
    res = {"made": time.strftime("%Y-%m-%d %H:%M"), "data": str(data), "camera_threshold": thr}

    pictures = camera_pictures(logs, since)
    events = list(read_events(logs, since))
    starts = [e for e in events if e.get("type") == "session_start"]
    # The threshold the pond really ran with last (its start-up record has the whole effective
    # config), rather than the config file, which may be older or leave it at the default
    for e in reversed(starts):
        c = e.get("config") if isinstance(e.get("config"), dict) else {}
        t = (c.get("camera") or {}).get("threshold") if isinstance(c.get("camera"), dict) else None
        if _num(t) and 0 < t < 1:
            thr = float(t)
            res["camera_threshold"] = thr
            break
    # Pictures from different camera models (the stock one, then one trained here) can't share one
    # table: check the latest model's, and give the others one line each to compare against
    # ("current" = what the camera runs now: the model of the last start-up, pictures or not)
    # Pictures taken while the floor was dark (night hours, projector off) are left out: the pond
    # wasn't playing then, and a dark room's grainy pictures make both detectors guess
    dark = dark_at([e for e, _ in pictures], events)
    res["dark_pictures_left_out"] = sum(dark)
    pictures = [pic for pic, d in zip(pictures, dark) if not d]
    labels = label_by_time([e for e, _ in pictures], starts)
    current = current_model(starts, labels)
    others = defaultdict(list)
    for pic, lab in zip(pictures, labels):
        if lab != current:
            others[lab].append(pic)
    pictures = [pic for pic, lab in zip(pictures, labels) if lab == current]
    res["camera_model"] = current
    res["pictures"] = len(pictures)
    # The weakest score logged: the highest floor among the sessions (a picture from before a
    # study only has detections down to 0.15, so 0.10 can't be judged on it)
    floor = max([float(e["config"]["datalog"].get("detection_floor", 0.15)) for e in starts
                 if isinstance(e.get("config"), dict) and isinstance(e["config"].get("datalog"), dict)
                 and _num(e["config"]["datalog"].get("detection_floor", 0.15))] or [0.15])
    res["logged_down_to"] = floor

    if detector is not None and (pictures or others):
        cache = run_detector(detector, pictures + [p for ps in others.values() for p in ps],
                             out / "cache.jsonl", log=log)
        res["other_models"] = []
        for lab, ps in sorted(others.items()):
            rows = sweep([(e, cache[p.name]) for e, p in ps if p.name in cache], 0)
            res["other_models"].append({"model": lab, "pictures": len(ps), "best": best_threshold(rows, floor)})
    if pictures and detector is not None:
        trio = [(e, cache[p.name], p) for e, p in pictures if p.name in cache]
        pairs = [(e, ref) for e, ref, _ in trio]
        res["reference_model"] = detector.name
        grid = sorted(set(THRESHOLDS) | {round(thr, 3)})       # (the current setting is always a row)
        rows = sweep(pairs, 0, thresholds=grid)
        best = best_threshold(rows, floor)
        now = next(r for r in rows if r["threshold"] == round(thr, 3))
        res["motion_detector"] = any(d.get("motion") for e, _ in pairs for d in e["det"])
        res["people"] = {"by_threshold": rows, "best": best, "at_current": now}
        # Who gets missed, and where the false alarms are
        missed, found, fps = Counter(), Counter(), []
        bad = []
        # Most pictures are taken because the camera saw someone, which flatters it: pictures
        # taken on a timer (a study's every-5-minutes ones) show what it misses outright
        timed = [(e, ref) for e, ref, _ in trio if e.get("reason") == "timer"]
        if len(timed) >= 20:
            r = sweep(timed, 0, thresholds=[round(thr, 3)])
            res["people_on_timer_pictures"] = {"pictures": len(timed), **r[0]}
        # Misses as things stand; made-up people at the suggested threshold too, if it's lower
        # (a lower threshold brings out whatever on the floor looks a bit like a person)
        focus = min(thr, best["threshold"]) if best else thr
        res["people"]["false_alarms_at"] = focus
        for e, ref, p in trio:
            tp, _, fn = match(e["det"], ref, 0, thr, 0.5)
            _, fp, _ = match(e["det"], ref, 0, focus, 0.5)
            for _, b in tp:
                found[size_band(b)] += 1
            for b in fn:
                missed[size_band(b)] += 1
            fps += [tuple(d["cam"]) for d in fp]
            if fp or fn:
                bad.append((len(fn) * 2 + len(fp), max([d["s"] for d in fp] or [0]), e, ref, p, fn, fp))
        res["people"]["missed_by_size"] = {k: {"missed": missed[k], "found": found[k],
                                               "recall": round(found[k] / (found[k] + missed[k]), 3)
                                               if found[k] + missed[k] else None}
                                           for k in ("small", "medium", "large")}
        res["people"]["false_alarm_hotspots"] = hotspots(fps)
        pets = {}
        for c in (16, 17):
            r = sweep(pairs, c, thresholds=[round(thr, 3)])
            if r[0]["tp"] + r[0]["fn"] + r[0]["fp"]:
                pets[NAMES[c]] = r[0]
        res["pets_at_current"] = pets
        # Pictures to look at: the worst disagreements first
        bad.sort(key=lambda t: (-t[0], -t[1]))
        drawn = []
        rv = out / "review"
        if rv.exists():
            for f in rv.glob("*.jpg"):
                f.unlink()
        for k, (_, _, e, ref, p, fn, fp) in enumerate(bad[:review]):
            what = ("missed" if fn else "false-alarm")
            f = rv / f"{k + 1:03d}-{what}-{p.stem}.jpg"
            title = f"{p.name}: missed {len(fn)} at {thr}, made up {len(fp)} at {focus}"
            if draw_review(p, e["det"], ref, f, focus, title):
                drawn.append(f)
        if contact_sheet(drawn, rv / "000-overview.jpg"):
            res["review_pictures"] = len(drawn)
    elif not pictures and others:
        res["note"] = (f"No pictures from {current} yet (the camera's model changed): the line(s) below are "
                       "from before. Run a study with pictures to check the new one.")
    elif not pictures:
        res["note"] = ("No camera pictures yet. Run a study with pictures on the Pi: "
                       "koi-pond study 14 --pictures")

    # From the logs alone (no GPU needed)
    visitors = [e for e in events if e.get("type") == "visitor"]
    # (box sizes differ between models too: the kid/grown-up split uses the current model's visitors)
    visitors = [v for v, lab in zip(visitors, label_by_time(visitors, starts)) if lab == current]
    res["visitors"] = len(visitors)
    # Sizes differ between the AI and motion detectors: use the one with more visitors
    ai = [v.get("size_med") for v in visitors if v.get("cls") == 0]
    mo = [v.get("size_med") for v in visitors if v.get("cls") == -1]
    res["kid_adult_split"] = two_groups(ai if len(ai) >= len(mo) else mo)
    # The line the pond actually used (its last start), else what teaching learned
    lines = [e.get("adult_threshold") for e in starts if _num(e.get("adult_threshold"))]
    res["learned_line"] = lines[-1] if lines else None
    if res["learned_line"] is None:
        try:
            learned = json.loads((data / "people.json").read_text(encoding="utf-8"))
            key = ("yolo" if "(YOLO" in current else "ai") if len(ai) >= len(mo) else "motion"
            d = learned.get(key) or {}
            res["learned_line"] = d.get("threshold") if _num(d.get("threshold")) else None
        except (OSError, ValueError, AttributeError):
            pass
    # The pond's picture size (visitor paths are in its pixels): the last start says, else 1280x720
    size = (1280, 720)
    for e in starts:
        c = e.get("display", {}).get("canvas") if isinstance(e.get("display"), dict) else None
        if isinstance(c, list) and len(c) == 2 and all(_num(x) and 64 <= x <= 8192 for x in c):
            size = (int(c[0]), int(c[1]))
    res["heatmap_points"] = heatmap(visitors, size, out / "heatmap.png")
    short = [v for v in visitors if _num(v.get("dwell_s")) and v["dwell_s"] < 1.5]
    res["flicker_pct"] = round(100 * len(short) / len(visitors), 1) if visitors else None
    try:
        from koipond import stats
        dates = [m.group(0) for p in logs.glob("*-????-??-??.jsonl*")
                 for m in [re.search(r"\d{4}-\d{2}-\d{2}", p.name)] if m]
        first = time.mktime(time.strptime(min(dates), "%Y-%m-%d")) if dates else time.time()
        # (at most the last 30 days: months of copied logs would make every night's run slow)
        days = min(30, max(1, int((time.time() - first) // 86400) + 1))
        res["stats_text"] = stats.format_text(stats.summarise(logs, days=days))
    except Exception as e:  # noqa: BLE001 - the pond's own summary is a bonus
        res["stats_text"] = f"(couldn't run koi-pond stats here: {e})"
    (out / "summary.json").write_text(json.dumps({k: v for k, v in res.items() if k != "stats_text"},
                                                 indent=2, default=str))
    (out / "summary.txt").write_text(summary_text(res), encoding="utf-8")
    return res


def summary_text(res):
    L = []
    w = L.append
    w(f"Koi Pond GPU check - {res['made']}")
    w(f"{res['pictures']} camera pictures, {res['visitors']} visitors in the logs, with {res.get('camera_model')}. "
      f"Camera threshold now: {res['camera_threshold']}. Weak detections logged down to {res['logged_down_to']}.")
    for o in res.get("other_models") or []:
        b = o.get("best")
        w(f"Also in these logs: {o['model']}, {o['pictures']} pictures"
          + (f": best F1 {b['f1']:.2f} at threshold {b['threshold']} (found {b['tp']}, missed {b['fn']}, "
             f"made up {b['fp']})." if b else "."))
    if res.get("note"):
        w(res["note"])
    if res.get("dark_pictures_left_out"):
        w(f"({res['dark_pictures_left_out']} pictures taken while the floor was dark - night hours or the projector "
          "off - are left out.)")
    pe = res.get("people")
    if pe:
        w("")
        w(f"People: the AI Camera vs {res.get('reference_model')} (taken as right, 0.5+ confidence)")
        w("  threshold  found  missed  made-up  precision  recall  F1")
        for r in pe["by_threshold"]:
            mark = " <- now" if pe["at_current"] is r else (" <- best" if pe["best"] is r else "")
            w(f"  {r['threshold']:9.2f}  {r['tp']:5d}  {r['fn']:6d}  {r['fp']:7d}  {_f(r['precision']):>9}  "
              f"{_f(r['recall']):>6}  {r['f1']:.2f}{mark}")
        b, n = pe["best"], pe["at_current"]
        if res.get("motion_detector"):
            w("(The camera was in motion mode for some of these: its scores mean little, so look at found / "
              "missed / made-up rather than the threshold.)")
        if b and n and b is not n:
            w(f"Suggestion: camera.threshold = {b['threshold']} (F1 {n['f1']:.2f} -> {b['f1']:.2f}: "
              f"misses {n['fn']} -> {b['fn']}, made-up {n['fp']} -> {b['fp']}).")
        elif b:
            w(f"The current threshold is already the best here (F1 {b['f1']:.2f}).")
        ms = [f"{k} {_f(v['recall'], pct=True)} ({v['found']}/{v['found'] + v['missed']})"
              for k, v in pe["missed_by_size"].items() if v["found"] + v["missed"]]
        if ms:
            w("Found, by how big people look from the ceiling: " + ", ".join(ms))
        else:
            w("The big detector saw nobody (sure of it) in these pictures, so there's nothing to score yet.")
        tp = res.get("people_on_timer_pictures")
        if tp and tp.get("recall") is not None:
            w(f"On the {tp['pictures']} pictures taken on a timer (not because the camera saw someone): "
              f"found {tp['tp']}, missed {tp['fn']} ({_f(tp['recall'], pct=True)} found).")
        hs = pe["false_alarm_hotspots"]
        if hs and hs[0]["count"] >= 3:
            w(f"At {pe['false_alarms_at']}, made-up people cluster at (camera pixels, 640x480): " + ", ".join(
                f"({h['x']:.0f}, {h['y']:.0f}) x{h['count']}" for h in hs) + " - something on the floor there?")
    pets = res.get("pets_at_current")
    if pets:
        w("Pets at the current threshold: " + ", ".join(
            f"{k} found {v['tp']}, missed {v['fn']}, made-up {v['fp']}" for k, v in pets.items()))
    if res.get("review_pictures"):
        w(f"{res['review_pictures']} disagreements drawn in analysis/review/ (000-overview.jpg first).")
    w("")
    ka = res.get("kid_adult_split")
    if ka:
        w(f"Kids and grown-ups by size: two groups around {ka['kid_size']} and {ka['adult_size']} "
          f"({ka['kids']} / {ka['adults']} visitors); the natural line is {ka['line']}"
          + (f"; the pond's line is {res['learned_line']:.3f}." if isinstance(res.get("learned_line"), (int, float))
             else "."))
    if res.get("flicker_pct") is not None:
        w(f"Visits shorter than 1.5 s (flicker): {res['flicker_pct']}%")
    if res.get("heatmap_points"):
        w("Where people go: analysis/heatmap.png")
    w("")
    w("---- koi-pond stats (the Pi's own summary of these logs) ----")
    w(res.get("stats_text", ""))
    return "\n".join(L) + "\n"


def _f(v, pct=False):
    if v is None:
        return "-"
    return f"{100 * v:.0f}%" if pct else f"{v:.2f}"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("data", help="the folder pull.sh copies into, e.g. ~/koi-pond-data/koipond")
    ap.add_argument("--model", default="yolo11x.pt", help="the big detector (default yolo11x.pt)")
    ap.add_argument("--device", default=None, help="0 for the first GPU, cpu for the CPU (default: GPU if any)")
    ap.add_argument("--since", help="only logs from this day on (YYYY-MM-DD)")
    ap.add_argument("--review", type=int, default=30, help="how many disagreement pictures to draw")
    ap.add_argument("--no-gpu-check", action="store_true", help="skip the pictures, just the log summary")
    ap.add_argument("--quiet", action="store_true", help="don't print the summary (the nightly run)")
    a = ap.parse_args(argv)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import gpushare
    gpushare.limit_memory(a.device)   # (leave room on the card for whatever else starts on it)
    if a.since and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", a.since):
        ap.error("--since wants a day like 2026-12-19")
    det = None
    if not a.no_gpu_check and camera_pictures(Path(a.data) / "logs", a.since):
        det = YoloDetector(a.model, a.device)
    res = analyse(a.data, det, a.since, a.review)
    if not a.quiet:
        print((Path(a.data) / "analysis" / "summary.txt").read_text(encoding="utf-8"))
    return 0 if res else 1


if __name__ == "__main__":
    sys.exit(main())
