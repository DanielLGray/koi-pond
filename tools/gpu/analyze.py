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
import gzip
import json
import math
import os
import re
import sys
import time
import zlib
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))     # the koi-pond repo, for koipond.stats

# The pond's class ids (the AI Camera's COCO layout) -> the big model's (YOLO, 80 classes)
POND_TO_YOLO = {0: 0, 16: 15, 17: 16, 36: 32}
YOLO_TO_POND = {v: k for k, v in POND_TO_YOLO.items()}
NAMES = {0: "person", 16: "cat", 17: "dog", 36: "sports ball"}
THRESHOLDS = [round(0.10 + 0.05 * i, 2) for i in range(15)]      # 0.10 .. 0.80
CAM_W, CAM_H = 640, 480


# ---------------------------------------------------------------------------- reading the logs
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
    snaps = Path(logs) / "snapshots"
    for e in read_events(logs, since):
        if e.get("type") == "snapshot" and e.get("kind") == "camera" and isinstance(e.get("file"), str):
            p = snaps / Path(e["file"]).name
            if p.is_file():
                det = [d for d in (e.get("det") or []) if isinstance(d, dict) and isinstance(d.get("cam"), list)
                       and len(d["cam"]) == 2 and isinstance(d.get("s"), (int, float))]
                out.append(({**e, "det": det}, p))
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
        if r.get("model") == model and isinstance(r.get("file"), str) and isinstance(r.get("boxes"), list):
            cache[r["file"]] = r["boxes"]
    return cache


def run_detector(detector, pictures, cache_path, batch=16, log=print):
    """Look at every picture not in the cache yet; append each answer to the cache as it comes."""
    cache = load_cache(cache_path, detector.name)
    todo = [p for _, p in pictures if p.name not in cache]
    if todo:
        log(f"Looking at {len(todo)} new picture(s) with {detector.name}...")
    t0 = time.monotonic()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    with open(cache_path, "a") as f:
        for i in range(0, len(todo), batch):
            part = todo[i:i + batch]
            for p, boxes in zip(part, detector(part)):
                cache[p.name] = boxes
                f.write(json.dumps({"file": p.name, "model": detector.name, "boxes": boxes}) + "\n")
            f.flush()
    if todo:
        log(f"  done in {time.monotonic() - t0:.0f} s")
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
    Returns (true positives [(d, box)], false alarms [d], misses [box])."""
    cams = sorted((d for d in det if d.get("c") == cls and d["s"] >= threshold), key=lambda d: -d["s"])
    refs = [b for b in ref if b[4] == cls and b[5] >= ref_conf]
    used, tp, fp = set(), [], []
    for d in cams:
        best = None
        for i, b in enumerate(refs):
            if i not in used and _matches(d, b):
                if best is None or _iou(_cam_box(d), b) > _iou(_cam_box(d), refs[best]):
                    best = i
        if best is None:
            fp.append(d)
        else:
            used.add(best)
            tp.append((d, refs[best]))
    return tp, fp, [b for i, b in enumerate(refs) if i not in used]


def sweep(pairs, cls=0, ref_conf=0.5):
    """Precision / recall / F1 of the camera at each threshold, over all pictures."""
    rows = []
    for t in THRESHOLDS:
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
    v = sorted(x for x in values if isinstance(x, (int, float)) and x > 0)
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
        pts = [(p[1], p[2]) for p in (v.get("path") or []) if isinstance(p, list) and len(p) == 3]
        if not pts:
            pts = [tuple(v[k]) for k in ("start", "end") if isinstance(v.get(k), list) and len(v[k]) == 2]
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
        return tomllib.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}


def analyse(data, detector=None, since=None, review=30, log=print):
    data = Path(data)
    logs = data / "logs"
    out = data / "analysis"
    out.mkdir(parents=True, exist_ok=True)
    cfg = _read_toml(data / "config.toml")
    cam = cfg.get("camera") or {}
    thr = float(cam.get("threshold", 0.40))
    res = {"made": time.strftime("%Y-%m-%d %H:%M"), "data": str(data), "camera_threshold": thr}

    pictures = camera_pictures(logs, since)
    res["pictures"] = len(pictures)
    events = list(read_events(logs, since))
    floor = min([float(e["config"]["datalog"].get("detection_floor", 0.15)) for e in events
                 if e.get("type") == "session_start" and isinstance(e.get("config"), dict)
                 and isinstance(e["config"].get("datalog"), dict)] or [0.15])
    res["logged_down_to"] = floor

    if pictures and detector is not None:
        cache = run_detector(detector, pictures, out / "cache.jsonl", log=log)
        trio = [(e, cache[p.name], p) for e, p in pictures if p.name in cache]
        pairs = [(e, ref) for e, ref, _ in trio]
        res["reference_model"] = detector.name
        rows = sweep(pairs, 0)
        best = best_threshold(rows, floor)
        now = next((r for r in rows if abs(r["threshold"] - thr) < 0.026), None)
        res["people"] = {"by_threshold": rows, "best": best, "at_current": now}
        # Who gets missed, and where the false alarms are
        missed, found, fps = Counter(), Counter(), []
        bad = []
        # Most pictures are taken because the camera saw someone, which flatters it: pictures
        # taken on a timer (a study's every-5-minutes ones) show what it misses outright
        timed = [(e, ref) for e, ref, _ in trio if e.get("reason") == "periodic"]
        if len(timed) >= 20:
            r = [x for x in sweep(timed, 0) if abs(x["threshold"] - thr) < 0.026]
            res["people_on_timer_pictures"] = {"pictures": len(timed), **(r[0] if r else {})}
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
            r = [x for x in sweep(pairs, c) if abs(x["threshold"] - thr) < 0.026]
            if r and (r[0]["tp"] + r[0]["fn"] + r[0]["fp"]):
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
    elif not pictures:
        res["note"] = ("No camera pictures yet. Run a study with pictures on the Pi: "
                       "koi-pond study 14 --pictures")

    # From the logs alone (no GPU needed)
    visitors = [e for e in events if e.get("type") == "visitor"]
    res["visitors"] = len(visitors)
    sizes = [v.get("size_med") for v in visitors if v.get("cls") in (0, -1)]
    res["kid_adult_split"] = two_groups(sizes)
    try:
        res["learned_line"] = json.loads((data / "people.json").read_text()).get("threshold")
    except (OSError, ValueError, AttributeError):
        res["learned_line"] = None
    disp = cfg.get("display") or {}
    size = (int(disp.get("width", 1280) or 1280), int(disp.get("height", 720) or 720))
    pond_sizes = [e.get("display", {}).get("canvas") for e in events if e.get("type") == "session_start"]
    pond_sizes = [s for s in pond_sizes if isinstance(s, list) and len(s) == 2]
    if pond_sizes:
        size = tuple(pond_sizes[-1])
    res["heatmap_points"] = heatmap(visitors, size, out / "heatmap.png")
    short = [v for v in visitors if isinstance(v.get("dwell_s"), (int, float)) and v["dwell_s"] < 1.5]
    res["flicker_pct"] = round(100 * len(short) / len(visitors), 1) if visitors else None
    try:
        from koipond import stats
        dates = [m.group(0) for p in logs.glob("*-????-??-??.jsonl*")
                 for m in [re.search(r"\d{4}-\d{2}-\d{2}", p.name)] if m]
        first = time.mktime(time.strptime(min(dates), "%Y-%m-%d")) if dates else time.time()
        days = max(1, int((time.time() - first) // 86400) + 1)
        res["stats_text"] = stats.format_text(stats.summarise(logs, days=days))
    except Exception as e:  # noqa: BLE001 - the pond's own summary is a bonus
        res["stats_text"] = f"(couldn't run koi-pond stats here: {e})"
    (out / "summary.json").write_text(json.dumps({k: v for k, v in res.items() if k != "stats_text"},
                                                 indent=2, default=str))
    (out / "summary.txt").write_text(summary_text(res))
    return res


def summary_text(res):
    L = []
    w = L.append
    w(f"Koi Pond GPU check - {res['made']}")
    w(f"{res['pictures']} camera pictures, {res['visitors']} visitors in the logs. "
      f"Camera threshold now: {res['camera_threshold']}. Weak detections logged down to {res['logged_down_to']}.")
    if res.get("note"):
        w(res["note"])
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
        if b and n and b is not n:
            w(f"Suggestion: camera.threshold = {b['threshold']} (F1 {n['f1']:.2f} -> {b['f1']:.2f}: "
              f"misses {n['fn']} -> {b['fn']}, made-up {n['fp']} -> {b['fp']}).")
        elif b:
            w(f"The current threshold is already the best here (F1 {b['f1']:.2f}).")
        ms = pe["missed_by_size"]
        w("Found, by how big people look from the ceiling: " + ", ".join(
            f"{k} {_f(v['recall'], pct=True)} ({v['found']}/{v['found'] + v['missed']})" for k, v in ms.items()
            if v["found"] + v["missed"]))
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
          + (f", the pond's learned line is {res['learned_line']:.3f}." if isinstance(res.get("learned_line"), (int, float))
             else " (nothing learned on the Pi yet: koi-pond teach)."))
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
    a = ap.parse_args(argv)
    det = None
    if not a.no_gpu_check and camera_pictures(Path(a.data) / "logs", a.since):
        det = YoloDetector(a.model, a.device)
    res = analyse(a.data, det, a.since, a.review)
    print((Path(a.data) / "analysis" / "summary.txt").read_text())
    return 0 if res else 1


if __name__ == "__main__":
    sys.exit(main())
