"""tools/gpu end to end, with a stand-in for Ultralytics (tests/fakes/ultralytics): the real
YoloDetector, analyze.py and train.py command lines, and nightly.sh copying from a pretend Pi."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FAKES = ROOT / "tests" / "fakes"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools" / "gpu"))
sys.path.insert(0, str(ROOT / "tests"))
import analyze  # noqa: E402
import test_gpu_tools as T  # noqa: E402
import train  # noqa: E402

pytestmark = pytest.mark.skipif(T.Image is None, reason="needs Pillow for real picture files")


@pytest.fixture
def fake_yolo(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(FAKES))
    for m in [m for m in sys.modules if m.startswith("ultralytics")]:
        monkeypatch.delitem(sys.modules, m)
    log = tmp_path / "yolo.log"
    monkeypatch.setenv("FAKE_YOLO_LOG", str(log))
    monkeypatch.setenv("KOI_VENV", str(tmp_path / "venv"))
    return log


def study(root, n, monkeypatch):
    answers = T.make_study(root, n=n)
    (root / "logs" / "snapshots" / "camera-20261219-235959-999.jpg").write_bytes(b"")     # cut short
    ev = root / "logs" / "events-2026-12-19.jsonl"
    with open(ev, "a") as f:
        f.write(json.dumps({"type": "snapshot", "kind": "camera", "file": "camera-20261219-235959-999.jpg",
                            "det": [], "ts": 1.9e9, "reason": "timer"}) + "\n")
    path = root / "answers.json"
    path.write_text(json.dumps(answers))
    monkeypatch.setenv("FAKE_YOLO_ANSWERS", str(path))
    return answers


def calls(log):
    return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


def test_analyze_command_with_the_real_detector_code(tmp_path, monkeypatch, fake_yolo):
    data = tmp_path / "data"
    study(data, 40, monkeypatch)
    assert analyze.main([str(data), "--quiet"]) == 0
    c = calls(fake_yolo)
    dl = [x for x in c if x["what"] == "download"]
    assert dl and Path(dl[0]["folder"]) == tmp_path / "venv" / "models", "weights go to the models folder"
    pr = [x for x in c if x["what"] == "predict"]
    assert pr[0]["classes"] == [0, 15, 16, 29, 32, 77] and sum(x["n"] for x in pr) >= 40
    s = json.loads((data / "analysis" / "summary.json").read_text())
    assert s["pictures"] == 41 and s["reference_model"] == "yolo11x.pt"
    cached = analyze.load_cache(data / "analysis" / "cache.jsonl", "yolo11x.pt")
    assert len(cached) == 40, "the cut-short picture isn't cached: it's tried again next time"
    before = len([x for x in calls(fake_yolo) if x["what"] == "predict"])
    analyze.main([str(data), "--quiet"])
    again = [x for x in calls(fake_yolo) if x["what"] == "predict"][before:]
    assert sum(x["n"] for x in again) == 1, "next night: only the unreadable one is retried"


def test_train_command(tmp_path, monkeypatch, fake_yolo, capsys):
    data = tmp_path / "data"
    study(data, 220, monkeypatch)
    assert train.main([str(data), "--epochs", "2"]) == 0
    tr = [x for x in calls(fake_yolo) if x["what"] == "train"]
    assert tr and tr[0]["epochs"] == 2 and tr[0]["val"] > 0 and tr[0]["train"] > tr[0]["val"]
    res = json.loads((data / "train" / "result.json").read_text())
    assert res["camera_now"] and res["new_model"] and Path(res["weights"]).exists()
    out = capsys.readouterr().out
    assert "On " in out and "the new model:" in out and "export.sh" in out


def test_train_needs_enough_pictures(tmp_path, monkeypatch, fake_yolo, capsys):
    data = tmp_path / "data"
    study(data, 30, monkeypatch)
    assert train.main([str(data)]) == 1
    assert "Only 31 camera pictures" in capsys.readouterr().out


def test_nightly_copy_and_check(tmp_path, monkeypatch, fake_yolo):
    """nightly.sh against a pretend Pi: ssh and rsync replaced, the venv's python = this python
    with the stand-in Ultralytics."""
    pi = tmp_path / "pi"
    study(pi / "state", 30, monkeypatch)
    shutil.move(str(pi / "state" / "config.toml"), str(tmp_path / "config.toml"))
    with (tmp_path / "config.toml").open("a") as out:
        out.write('\n[plug]\npassword = "private-password"\nhost = "private-plug.local"\n')
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "ssh").write_text('#!/bin/bash\nwhile [ $# -gt 0 ]; do case "$1" in -o) shift 2;; -*) shift;; *) break;; '
                              'esac; done\nshift\nexec sh -c "$*"\n')
    (bin_ / "rsync").write_text('#!/bin/bash\nsrc=${@: -2:1}; dst=${@: -1}; src=${src#*:}\n'
                                'if [ -d "$src" ]; then mkdir -p "$dst"; cp -a "$src". "$dst"; '
                                'else [ -e "$src" ] || exit 23; cp -a "$src" "$dst"; fi\n')
    venv = tmp_path / "venv" / "bin"
    venv.mkdir(parents=True)
    (venv / "python").write_text(f'#!/bin/bash\nPYTHONPATH="{FAKES}" exec "{sys.executable}" "$@"\n')
    for f in (*bin_.iterdir(), venv / "python"):
        f.chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", KOI_PI_STATE=str(pi / "state"),
               KOI_PI_CONFIG=str(tmp_path / "config.toml"), KOI_DATA=str(tmp_path / "data"))
    r = subprocess.run([str(ROOT / "tools" / "gpu" / "nightly.sh"), "pi@koipond.local"], env=env,
                       capture_output=True, text=True, timeout=120)
    log = (tmp_path / "data" / "nightly.log").read_text()
    assert r.returncode == 0, log
    assert "analysis written" in log and "FAILED" not in log
    health = (tmp_path / "data" / "gpu-health.log").read_text()
    assert "pull ok" in health and "analysis ok" in health and "cycle ok" in health
    assert "koipond.local" not in health and str(tmp_path) not in health
    s = (tmp_path / "data" / "analysis" / "summary.txt").read_text()
    assert "camera pictures" in s and (tmp_path / "data" / "config.toml").exists()
    copied = (tmp_path / "data" / "config.toml").read_text()
    assert "threshold" in copied and "private-" not in copied and "private-" not in log


def test_command_line_details(tmp_path, monkeypatch, fake_yolo):
    data = tmp_path / "data"
    study(data, 20, monkeypatch)
    with pytest.raises(SystemExit):
        analyze.main([str(data), "--since", "19/12/2026"])
    own = tmp_path / "mine.pt"
    own.write_bytes(b"x")
    monkeypatch.chdir(tmp_path)
    assert analyze.main([str(data), "--quiet", "--model", "mine.pt"]) == 0, "a relative path to your own model"
    s = json.loads((data / "analysis" / "summary.json").read_text())
    assert s["reference_model"].endswith("mine.pt")


def test_nobody_in_the_pictures(tmp_path, monkeypatch, fake_yolo):
    data = tmp_path / "data"
    study(data, 10, monkeypatch)
    (data / "answers.json").write_text("{}")
    assert analyze.main([str(data), "--quiet"]) == 0
    assert "saw nobody" in (data / "analysis" / "summary.txt").read_text()


def test_auto_training(tmp_path, monkeypatch, fake_yolo):
    import auto
    data = tmp_path / "data"
    study(data, 220, monkeypatch)
    monkeypatch.setenv("PYTHONPATH", str(FAKES) + os.pathsep + os.getenv("PYTHONPATH", ""))
    auto.cycle(data)
    auto.cycle(data)
    trained = [x for x in calls(fake_yolo) if x["what"] == "train"]
    assert len(trained) == 1 and trained[0]["epochs"] == 10
    assert len(list(data.glob("candidates/*/result.json"))) == 1
    assert not (data / "train").exists()


def test_validation_retries_after_gpu_busy_without_retraining(tmp_path, monkeypatch, fake_yolo):
    import auto
    data = tmp_path / "data"
    study(data, 220, monkeypatch)
    monkeypatch.setenv("PYTHONPATH", str(FAKES) + os.pathsep + os.getenv("PYTHONPATH", ""))
    monkeypatch.setenv("FAKE_STUDENT_LIMIT", "1")
    admissions = iter([None, None, "another job", None, None])
    monkeypatch.setattr(auto.gpushare, "busy_reason", lambda: next(admissions))
    auto.cycle(data)
    output, = (data / "candidates").iterdir()
    pending = output / "pending-validation.json"
    assert pending.is_file() and not (output / "result.json").exists()
    original = json.loads((data / "auto.json").read_text())["candidate"]["names"]
    assert "gpu_busy" in (data / "gpu-health.log").read_text()
    # New input after the failed comparison shouldn't count as already trained.
    pictures = analyze.camera_pictures(data / "logs")
    monkeypatch.setattr(analyze, "camera_pictures", lambda _: pictures + [(pictures[0][0], Path("extra.jpg"))])
    auto.cycle(data)
    assert json.loads((data / "auto.json").read_text())["train.py"] == original
    assert not pending.exists()
    report = json.loads((output / "result.json").read_text())
    assert report["batch"] == 4 and report["validation_batch"] == 1
    assert report["pictures_compared"] > 0 and report["new_model"]
    assert len([x for x in calls(fake_yolo) if x["what"] == "train"]) == 1
    sizes = [x["n"] for x in calls(fake_yolo) if x["what"] == "predict" and x["model"].endswith("best.pt")]
    assert sizes[:3] == [4, 2, 1] and sum(sizes[2:]) == report["pictures_compared"]


def test_validation_starts_with_training_batch_and_can_resume_at_one(tmp_path, monkeypatch, fake_yolo):
    data = tmp_path / "data"
    study(data, 220, monkeypatch)
    monkeypatch.setenv("FAKE_STUDENT_LIMIT", "0")
    assert train.main([str(data), "--batch", "1"]) == 42
    monkeypatch.delenv("FAKE_STUDENT_LIMIT")
    assert train.main([str(data), "--validate-only"]) == 0
    log = calls(fake_yolo)
    assert len([x for x in log if x["what"] == "train"]) == 1
    assert {x["n"] for x in log if x["what"] == "predict" and x["model"].endswith("best.pt")} == {1}


def test_failed_cycle_retries_training_only(tmp_path, monkeypatch):
    import auto
    monkeypatch.setattr(analyze, "camera_pictures", lambda logs: [({"ts": i}, Path(str(i))) for i in range(210)])
    ran = []

    def fail(cmd, check):
        ran.append(Path(cmd[1]).name)
        if len(ran) == 2:
            raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        auto.cycle(tmp_path)
    auto.cycle(tmp_path)
    assert ran == ["analyze.py", "train.py", "train.py"]
    health = (tmp_path / "gpu-health.log").read_text()
    assert "training failed" in health and "training ok" in health


def test_reviewed_masks_and_hard_negatives(tmp_path):
    import reviewed
    snaps = tmp_path / "logs" / "snapshots"
    snaps.mkdir(parents=True)
    rows = []
    for hour, split in enumerate(("train", "val", "train")):
        file = f"camera-20261219-{hour:02d}0000-000.jpg"
        (snaps / file).touch()
        boxes = [[label, 1, 2, 80, 90] for label in reviewed.CLASSES] if hour < 2 else []
        rows.append(dict(file=file, split=split, reviewed=True, reason="spotlight", boxes=boxes))
    path = tmp_path / "reviews.jsonl"
    path.write_text("".join(json.dumps(r)+"\n" for r in rows))
    out = tmp_path / "out"
    assert reviewed.prepare(tmp_path, out).is_file()
    assert (out / "labels/train/camera-20261219-020000-000.txt").read_text() == ""


def test_auto_waits_for_changed_data_when_labels_insufficient(tmp_path, monkeypatch, fake_yolo):
    import auto
    data = tmp_path / "data"
    study(data, 220, monkeypatch)
    (data / "answers.json").write_text("{}")
    monkeypatch.setenv("PYTHONPATH", str(FAKES) + os.pathsep + os.getenv("PYTHONPATH", ""))
    auto.cycle(data)
    before = calls(fake_yolo)
    auto.cycle(data)
    assert before == calls(fake_yolo)
    assert not (data / "candidates").exists()
    assert "waiting_for_labels" in (data / "gpu-health.log").read_text()
    assert "train.py" not in json.loads((data / "auto.json").read_text())


def test_no_comparison_when_camera_just_changed(tmp_path, monkeypatch, fake_yolo):
    data = tmp_path / "data"
    study(data, 220, monkeypatch)
    with next((data / "logs").glob("events-*.jsonl")).open("a") as f:
        print(json.dumps({"type": "session_start", "ts": 2e9, "camera": "motion"}), file=f)
    assert train.main([str(data), "--epochs", "1"]) == 0
    report = json.loads((data / "train/result.json").read_text())
    assert report["pictures_compared"] == 0 < report["pictures_held_back"]
    assert report["camera_now"] is None and report["new_model"] is None
