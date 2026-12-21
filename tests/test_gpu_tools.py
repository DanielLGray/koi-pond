"""v2.5.0: the GPU check on a PC (tools/gpu), with a stand-in for the big detector."""
import json
import os
import random
import subprocess
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools" / "gpu"))
import pytest  # noqa: E402

import analyze  # noqa: E402
import train  # noqa: E402
from koipond import camera, config  # noqa: E402

try:
    from PIL import Image
except ImportError:
    Image = None


class FakeDetector:
    name = "fake-big-model"

    def __init__(self, answers):
        self.answers = answers
        self.seen = 0

    def __call__(self, paths):
        self.seen += len(paths)
        return [self.answers.get(Path(p).name, []) for p in paths]


def make_study(root, n=60, seed=3):
    """A copied study: pictures where people sit at known places. The camera finds most of them
    but often scores them 0.30-0.38 (under its 0.40 threshold), and keeps making up a "person"
    on a rug at (560, 420) with 0.28-0.34."""
    rng = random.Random(seed)
    logs = root / "logs"
    (logs / "snapshots").mkdir(parents=True)
    (root / "config.toml").write_text("[camera]\nthreshold = 0.40\n[display]\nwidth = 1280\nheight = 720\n")
    (root / "people.json").write_text(json.dumps({"ai": {"adult": 0.36, "kid": 0.21, "threshold": 0.2749}}))
    ev = [{"type": "session_start", "ts": 1.8e9, "config": {"datalog": {"detection_floor": 0.10}},
           "display": {"canvas": [1280, 720]}}]
    answers = {}
    for i in range(n):
        name = f"camera-20261219-{10 + i // 30:02d}{i % 30:02d}00-{i:03d}.jpg"
        p = logs / "snapshots" / name
        if Image:
            Image.new("L", (640, 480), 90).save(p)
        else:
            p.write_bytes(b"jpeg")
        ref, det = [], []
        for k in range(rng.choice((1, 1, 2))):
            x, y, s = rng.uniform(80, 500), rng.uniform(80, 380), rng.uniform(50, 120)
            ref.append([round(x, 1), round(y, 1), round(x + s, 1), round(y + 1.6 * s, 1), 0, 0.85])
            roll = rng.random()
            if roll < 0.45:
                score = rng.uniform(0.45, 0.9)
            elif roll < 0.9:
                score = rng.uniform(0.30, 0.38)
            else:
                continue                                   # missed outright
            det.append({"c": 0, "s": round(score, 3), "cam": [x + s / 2, y + 0.8 * s], "r": 1.3 * s / 2})
        if i % 3 == 0:
            det.append({"c": 0, "s": round(rng.uniform(0.28, 0.34), 3), "cam": [560, 420], "r": 30})
        answers[name] = ref
        ev.append({"type": "snapshot", "kind": "camera", "file": name, "det": det, "ts": 1.8e9 + i,
                   "reason": "timer" if i % 2 else "visitor"})
    for i in range(30):
        size = rng.gauss(0.20, 0.02) if i % 2 else rng.gauss(0.40, 0.03)
        ev.append({"type": "visitor", "cls": 0, "dwell_s": 0.8 if i < 3 else 20, "size_med": size,
                   "path": [[t, 300 + 10 * t, 360] for t in range(20)]})
    (logs / "events-2026-12-19.jsonl").write_text("".join(json.dumps(e) + "\n" for e in ev))
    return answers


def test_matching_and_threshold_sweep():
    ref = [[100, 100, 200, 260, 0, 0.9], [400, 100, 480, 230, 0, 0.9], [10, 10, 30, 30, 16, 0.8]]
    det = [{"c": 0, "s": 0.8, "cam": [150, 180], "r": 50}, {"c": 0, "s": 0.35, "cam": [440, 160], "r": 40},
           {"c": 0, "s": 0.5, "cam": [600, 400], "r": 30}]
    tp, fp, fn = analyze.match(det, ref, 0, 0.4)
    assert len(tp) == 1 and [d["cam"] for d in fp] == [[600, 400]] and fn == [ref[1]]
    tp, fp, fn = analyze.match(det, ref, 0, 0.3)
    assert len(tp) == 2 and len(fp) == 1 and not fn
    twice = [{"c": 0, "s": 0.9, "cam": [150, 180], "r": 50}, {"c": 0, "s": 0.8, "cam": [152, 182], "r": 50}]
    tp, fp, _ = analyze.match(twice, ref[:1], 0, 0.1)
    assert len(tp) == 1 and len(fp) == 1, "one box can't be found twice"
    unsure = [[100, 100, 200, 260, 0, 0.3]]                    # the big detector isn't sure
    assert analyze.match(det[:1], unsure, 0, 0.4, 0.5) == ([], [], []), "neither found nor made up"
    assert analyze.match([], unsure, 0, 0.4, 0.5)[2] == [], "nor missed"
    rows = analyze.sweep([({"det": det}, ref)], 0)
    assert [r["threshold"] for r in rows][:3] == [0.1, 0.15, 0.2] and rows[-1]["threshold"] == 0.8
    best = analyze.best_threshold(rows, 0.10)
    assert best["threshold"] <= 0.35 and best["tp"] == 2
    assert analyze.best_threshold(rows, 0.5)["threshold"] >= 0.5, "can't judge below what was logged"


def test_two_groups_and_hotspots():
    g = analyze.two_groups([0.2, 0.21, 0.19, 0.22, 0.18, 0.41, 0.4, 0.39, 0.42, 0.38, 0.2])
    assert 0.18 < g["kid_size"] < 0.22 and 0.38 < g["adult_size"] < 0.42 and g["kids"] == 6
    assert analyze.two_groups([0.3] * 5) is None
    hs = analyze.hotspots([(560, 420)] * 7 + [(100, 100)] * 2)
    assert hs[0]["count"] == 7 and abs(hs[0]["x"] - 560) <= 40


def test_whole_analysis_with_a_stand_in_detector(tmp_path):
    answers = make_study(tmp_path)
    det = FakeDetector(answers)
    res = analyze.analyse(tmp_path, det, review=8, log=lambda *a: None)
    pe = res["people"]
    assert res["pictures"] == 60 and res["logged_down_to"] == 0.10
    assert pe["at_current"]["threshold"] == 0.4 and pe["best"]["threshold"] in (0.25, 0.3)
    assert pe["best"]["f1"] > pe["at_current"]["f1"]
    assert pe["false_alarm_hotspots"][0]["count"] >= 3
    assert res["people_on_timer_pictures"]["pictures"] == 30
    assert 0.25 < res["kid_adult_split"]["line"] < 0.35 and res["learned_line"] == 0.2749
    assert res["flicker_pct"] == 10.0
    text = (tmp_path / "analysis" / "summary.txt").read_text()
    assert "Suggestion: camera.threshold = " in text and "<- now" in text and "<- best" in text
    assert "made-up people cluster at" in text and "koi-pond stats" in text
    assert json.loads((tmp_path / "analysis" / "summary.json").read_text())["pictures"] == 60
    if Image:
        rv = sorted((tmp_path / "analysis" / "review").glob("*.jpg"))
        assert rv[0].name == "000-overview.jpg" and len(rv) == 9
        assert (tmp_path / "analysis" / "heatmap.png").exists()
    # Run again: every picture comes from the cache, nothing is looked at twice
    seen = det.seen
    analyze.analyse(tmp_path, det, review=0, log=lambda *a: None)
    assert det.seen == seen == 60


def test_no_pictures_yet(tmp_path):
    (tmp_path / "logs").mkdir()
    res = analyze.analyse(tmp_path, None, log=lambda *a: None)
    assert res["pictures"] == 0 and "koi-pond study 14 --pictures" in (tmp_path / "analysis" / "summary.txt").read_text()


def test_training_set_keeps_the_pond_class_numbers(tmp_path):
    answers = make_study(tmp_path, n=48)
    pics = analyze.camera_pictures(tmp_path / "logs")
    cache = dict(answers)
    first = pics[0][1].name
    cache[first] = cache[first] + [[300, 300, 360, 380, 16, 0.9]]                 # a cat
    unsure = pics[1][1].name
    cache[unsure] = [[10, 10, 60, 90, 0, 0.3]]                                    # the teacher isn't sure
    yaml, counts = train.build_dataset(pics, cache, tmp_path / "ds")
    assert counts["train"] + counts["val"] == 47 and counts["left_out_unsure"] == 1 and counts["val"] > 0
    text = yaml.read_text()
    assert "  0: 'person'\n" in text and "  16: 'cat'\n" in text and "  36: 'sports ball'\n" in text
    lab = next((tmp_path / "ds" / "labels").rglob(Path(first).stem + ".txt")).read_text().splitlines()
    assert any(ln.startswith("16 ") for ln in lab) and all(len(ln.split()) == 5 for ln in lab)
    vals = [float(v) for ln in lab for v in ln.split()[1:]]
    assert all(0 <= v <= 1 for v in vals)
    img = next((tmp_path / "ds" / "images").rglob(first))
    assert img.is_symlink()
    # A box sticking out of the picture is cut to fit; one hour of pictures still gets a check set
    first_hour = pics[0][1].name.split("-")[2][:2]
    one = [(e, p) for e, p in pics if p.name.split("-")[2][:2] == first_hour]
    hour = {p.name: [[-30, 400, 90, 520, 0, 0.9]] for _, p in one}
    yaml2, c2 = train.build_dataset(one, hour, tmp_path / "ds2")
    assert c2["val"] > 0 and c2["train"] > 0
    lab = next((tmp_path / "ds2" / "labels").rglob("*.txt")).read_text().split()
    assert all(0 <= float(v) <= 1 for v in lab[1:])


def test_the_pond_reads_a_yolo_models_labels(tmp_path):
    (tmp_path / "labels.txt").write_text("".join(n + "\n" for n in train.NAMES))
    intr = types.SimpleNamespace(bbox_normalization=False, bbox_order="yx", postprocess=None, labels=None,
                                 ignore_dash_labels=True)
    camera.yolo_intrinsics(intr, {"model": str(tmp_path / "network.rpk"), "labels": ""})
    assert intr.bbox_normalization and intr.bbox_order == "xy" and not intr.ignore_dash_labels
    assert camera.class_ids(intr, ["person", "cat", "dog", "sports ball"]) == {0, 16, 17, 36}
    c = config.load("/nonexistent")["camera"]
    assert c["yolo"] is False and c["labels"] == ""


@pytest.mark.parametrize("script", ["setup.sh", "pull.sh", "nightly.sh", "install-timer.sh", "export.sh"])
def test_scripts_are_executable(script):
    assert os.access(ROOT / "tools" / "gpu" / script, os.X_OK)


def test_analysis_edge_cases(tmp_path):
    """Motion-mode detections, an off-grid threshold, the line the pond really used, a broken
    picture, and logs from before a study (a higher logging floor)."""
    answers = make_study(tmp_path, n=30)
    logs = tmp_path / "logs"
    (tmp_path / "config.toml").write_text("[camera]\nthreshold = 0.3\n")     # (stale: the pond ran 0.42)
    ev = [json.loads(x) for x in (logs / "events-2026-12-19.jsonl").read_text().splitlines()]
    ev.insert(0, {"type": "session_start", "ts": 1.7e9, "adult_threshold": 0.31,
                  "config": {"datalog": {"detection_floor": 0.15}, "camera": {"threshold": 0.42}}})
    for e in ev:
        if e.get("type") == "snapshot" and e["file"].endswith("005-005.jpg") or e.get("file", "").endswith("-006.jpg"):
            for d in e["det"]:
                d["c"] = -1                                       # the motion detector's "something"
    (logs / "events-2026-12-19.jsonl").write_text("".join(json.dumps(e) + "\n" for e in ev))

    class Flaky(FakeDetector):
        def __call__(self, paths):
            if any(Path(p).name.endswith("-007.jpg") for p in paths):
                raise RuntimeError("Image Not Found")
            return super().__call__(paths)

    det = Flaky(answers)
    res = analyze.analyse(tmp_path, det, review=0, log=lambda *a: None)
    rows = res["people"]["by_threshold"]
    assert any(r["threshold"] == 0.42 for r in rows) and res["people"]["at_current"]["threshold"] == 0.42
    assert res["logged_down_to"] == 0.15 and res["people"]["best"]["threshold"] >= 0.15
    assert res["learned_line"] == 0.31 and res["motion_detector"]
    assert det.seen == 29, "the broken picture is skipped (and tried again next time)"
    assert "motion mode" in (tmp_path / "analysis" / "summary.txt").read_text()
    res = analyze.analyse(tmp_path, FakeDetector(answers), review=0, log=lambda *a: None)
    assert res["pictures"] == 30


def test_each_camera_model_gets_its_own_numbers(tmp_path):
    """The stock model, then a model trained here: the check covers the new one, and gives the old
    one a line to compare against (the guide's "compare with the stock model")."""
    answers = make_study(tmp_path, n=40)
    logs = tmp_path / "logs"
    ev = [json.loads(x) for x in (logs / "events-2026-12-19.jsonl").read_text().splitlines()]
    snaps = [e for e in ev if e.get("type") == "snapshot"]
    ev[0]["config"]["camera"] = {"model": "/usr/share/imx500-models/stock.rpk"}
    switch = snaps[20]["ts"] - 0.5
    ev.insert(1, {"type": "session_start", "ts": switch, "config": {"datalog": {"detection_floor": 0.10},
                  "camera": {"model": "/home/pi/koi-model/network.rpk", "yolo": True}}})
    for e in snaps[20:]:                                   # the trained model finds everyone, sure of it
        e["det"] = [{"c": 0, "s": 0.8, "cam": [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2], "r": 40}
                    for b in answers[e["file"]]]
    (logs / "events-2026-12-19.jsonl").write_text("".join(json.dumps(e) + "\n" for e in ev))
    res = analyze.analyse(tmp_path, FakeDetector(answers), review=0, log=lambda *a: None)
    assert res["camera_model"] == "network.rpk (YOLO, trained here)" and res["pictures"] == 20
    assert res["people"]["at_current"]["fn"] == 0 and res["people"]["at_current"]["fp"] == 0
    other = res["other_models"][0]
    assert other["model"] == "stock.rpk" and other["pictures"] == 20 and other["best"]["f1"] < 1
    assert "Also in these logs: stock.rpk, 20 pictures: best F1" in (tmp_path / "analysis" / "summary.txt").read_text()
    labels = analyze.label_by_time([{"ts": 0}, {"ts": switch + 1}, {}], [ev[0], ev[1]])
    assert labels == ["stock.rpk", "network.rpk (YOLO, trained here)", "stock.rpk"]


@pytest.mark.parametrize("host,name", [("pi@koipond.local", "koipond"), ("koipond", "koipond"),
                                       ("pi@192.168.1.50", "192.168.1.50"), ("me@raspberrypi", "raspberrypi")])
def test_pi_folder_names(host, name):
    import subprocess
    out = subprocess.run(["bash", "-c", f". {ROOT}/tools/gpu/common.sh; pi_name {host}"],
                         capture_output=True, text=True).stdout.strip()
    assert out == name


def test_just_switched_model_with_no_pictures_yet(tmp_path):
    answers = make_study(tmp_path, n=20)
    logs = tmp_path / "logs"
    with open(logs / "events-2026-12-19.jsonl", "a") as f:
        f.write(json.dumps({"type": "session_start", "ts": 1.9e9, "config": {
            "camera": {"model": "/home/pi/koi-model/network.rpk", "yolo": True}}}) + "\n")
    res = analyze.analyse(tmp_path, FakeDetector(answers), review=0, log=lambda *a: None)
    assert res["camera_model"] == "network.rpk (YOLO, trained here)" and res["pictures"] == 0
    assert res["other_models"][0]["pictures"] == 20
    text = (tmp_path / "analysis" / "summary.txt").read_text()
    assert "No pictures from network.rpk (YOLO, trained here) yet" in text and "Also in these logs" in text


def test_pictures_from_dark_hours_are_left_out(tmp_path):
    answers = make_study(tmp_path, n=30)
    logs = tmp_path / "logs"
    ev = [json.loads(x) for x in (logs / "events-2026-12-19.jsonl").read_text().splitlines()]
    snaps = [e for e in ev if e.get("type") == "snapshot"]
    ev += [{"type": "rest", "state": "night", "ts": snaps[10]["ts"] - 0.5},
           {"type": "rest", "state": "awake", "ts": snaps[20]["ts"] - 0.5}]
    (logs / "events-2026-12-19.jsonl").write_text("".join(json.dumps(e) + "\n" for e in ev))
    res = analyze.analyse(tmp_path, FakeDetector(answers), review=0, log=lambda *a: None)
    assert res["dark_pictures_left_out"] == 10 and res["pictures"] == 20
    assert "10 pictures taken while the floor was dark" in (tmp_path / "analysis" / "summary.txt").read_text()


def test_duplicate_snapshot_cannot_cross_splits(tmp_path):
    answers = make_study(tmp_path, 2)
    logs = tmp_path / "logs"
    events = next(logs.glob("events-*.jsonl"))
    events.write_bytes(events.read_bytes() * 2)
    pictures = analyze.camera_pictures(logs)
    assert len(pictures) == 2
    root = tmp_path / "dataset"
    train.build_dataset(pictures * 2, answers, root)
    splits = [{p.name for p in (root / "images" / part).iterdir()} for part in ("train", "val")]
    assert splits[0].isdisjoint(splits[1])
    assert splits[0] | splits[1] == set(answers)


def test_cuda_failure_is_not_a_corrupt_picture(tmp_path):
    class Broken:
        name = "broken"

        def __call__(self, paths):
            raise RuntimeError("CUDA out of memory")

    with pytest.raises(RuntimeError, match="GPU inference"):
        analyze.run_detector(Broken(), [({}, tmp_path / "pic.jpg")], tmp_path / "cache")


def test_busy_pull_stops_cycle(tmp_path):
    import fcntl
    with (tmp_path / ".pull.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        r = subprocess.run([str(ROOT / "tools/gpu/nightly.sh"), "unused", "auto"],
                                         env=dict(os.environ, KOI_DATA=str(tmp_path)), timeout=4)
    assert r.returncode == 75
    lines = (tmp_path / "gpu-health.log").read_text()
    assert "pull failed" in lines and "training" not in lines


def test_gpu_retries_smaller_batches_and_keeps_order():
    def limited(paths):
        if len(paths) > 2:
            raise RuntimeError("CUDA out of memory")
        return [str(p) for p in paths]

    paths = [Path(str(i)) for i in range(9)]
    assert analyze._detect_batch(limited, paths) == [(p, str(p)) for p in paths]


def test_validation_limits_batch_size():
    class Model:
        def predict(self, paths, **kwargs):
            assert len(paths) <= 4
            return [types.SimpleNamespace(boxes=[]) for _ in paths]

    assert train.predictions_as_camera(Model(), list(range(11))) == [[]]*11
