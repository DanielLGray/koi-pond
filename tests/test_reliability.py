"""Regression tests with synthetic clocks, frames, and camera packets."""
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pygame
import pytest

from koipond import alignment, app, camera, config, controls, diagnostics, live, sensors, study
from koipond.display import Display
from koipond.geometry import Mapper
from koipond.people import Kinds
from koipond.scenes import make_scene, next_scene
from koipond.tracker import PeopleTracker, SharedDetections

ROOT = Path(__file__).resolve().parents[1]
SIZE = (640, 480)


def simulate(monkeypatch, settings, seconds, arrivals=(), fps=1):
    cfg = config.load("/nonexistent")
    frame = np.zeros((480, 640), np.uint8)
    time = NS(index=0)
    now = lambda: time.index / fps
    monkeypatch.setattr(camera, "time", NS(monotonic=now, time=now))
    log = Mock()
    pictures = []
    log.camera_snapshot.side_effect = lambda grey, det, why: pictures.append((now(), why))
    rig = NS(intrinsics=None, imx500=None, metadata=lambda: {}, metadata_and_gray=Mock(return_value=({}, frame)))
    worker = camera.CameraWorker(cfg["camera"], Mapper(SIZE, SIZE), SharedDetections(), dlog=log, dcfg=settings)

    def detect(*args):
        time.index += 1
        if now() in arrivals:
            worker.snapshot_request.set(2)
        if now() >= seconds:
            worker.stop()
        return []

    monkeypatch.setattr(camera, "ai_points", detect)
    worker._loop(rig, True)
    return pictures, rig.metadata_and_gray.call_count


def test_study_deadline_in_worker_and_ipc(tmp_path, monkeypatch):
    cfg = config.load("/nonexistent")
    study.start(tmp_path, 1, True, now=301-86400)
    study.apply(cfg, tmp_path, tmp_path / "logs", now=0)
    lc = cfg["datalog"]
    assert simulate(monkeypatch, lc, 800, [125, 302, 500])[0] == [(126, "visitor")]
    log = Mock()
    process = camera.CameraProcess(cfg["camera"], Mapper(SIZE, SIZE), SharedDetections(), dcfg=lc, dlog=log)
    for reason in ("visitor", "timer", "request"):
        process._handle(("snapshot", None, [], reason))
    log.camera_snapshot.assert_called_once_with(None, [], "request")


def test_periodic_capture_is_independent(monkeypatch):
    pics, _ = simulate(monkeypatch, dict(snapshots=True, snapshot_always=True, snapshot_minutes=5),
                       910, range(120, 910, 120))
    assert [t for t, kind in pics if kind == "timer"] == [301, 602, 902]
    assert sum(kind == "visitor" for t, kind in pics) == 7


def test_periodic_empty_room_is_rate_limited(monkeypatch):
    pics, grabs = simulate(monkeypatch, dict(snapshots=True, snapshot_minutes=.5), 60, fps=30)
    assert not pics and 25 <= grabs <= 31


def test_toy_cannot_assign_kid_history(tmp_path):
    tr = PeopleTracker()
    k = Kinds(config.load("/nonexistent")["people"], tmp_path, "ai")
    for i in range(10):
        tr.update([(100, 80, 30, 36, .08)], i/30)
    for i in range(10, 18):
        people = tr.update([(110, 80, 90, 0, .49)], i/30)
        k.classify(people)
        assert len(people) == 2 and people[-1].kind != "kid"
    assert people[-1].kind == "adult"


@pytest.mark.parametrize("shift,expected", [(0, "aligned"), (20, "drift"), (None, "incomplete")])
def test_idle_check_five_independent_targets(shift, expected):
    canvas = pygame.Surface(SIZE)
    mapper = Mapper(SIZE, SIZE, np.eye(3))
    check = alignment.Check(mapper, 1, 0)
    worker = NS(check=camera.CheckLink(), shared=SharedDetections())
    served = 0
    check.tick(59, canvas, worker, True, True)
    assert not check.active
    for i in range(20):
        result = check.tick(60+i*.7, canvas, worker, True, True)
        if result:
            break
        if worker.check.req.value != served:
            grey = pygame.surfarray.array3d(canvas)[:, :, 0].T
            if shift is None:
                grey[:] = 35
            served = worker.check.req.value
            worker.shared.check_frame(served, np.roll(grey, shift or 0, axis=1))
    assert result["state"] == expected and len(result["errors_px"]) == 5
    assert mapper.to_pond(15, 21) == (15, 21)
    assert not check.active and not worker.check.lock.value


def test_verify_aborts_at_activity():
    check = alignment.Check(Mapper(SIZE, SIZE, np.eye(3)), 0, 0)
    check.requested = True
    surf = pygame.Surface(SIZE)
    worker = NS(check=camera.CheckLink(), shared=SharedDetections())
    check.tick(1, surf, worker, True, False)
    assert worker.check.lock.value
    assert check.tick(2, surf, worker, False, False)["state"] == "interrupted"
    assert not worker.check.lock.value


@pytest.mark.parametrize("depth", [16, 24, 32])
def test_rotated_map_and_carpet(tmp_path, depth):
    p = tmp_path / "calibration.json"
    mapper = Mapper(SIZE, SIZE, np.eye(3))
    mapper.save(p, {"flip": [True, True]})
    assert Mapper.load(p, SIZE, SIZE, (False, True)).to_pond(100, 200) == (540, 200)
    assert Mapper.load(p, SIZE, SIZE, (False, False)).to_pond(100, 200) == (540, 280)
    grey = np.full(SIZE[::-1], 80.)
    grey[:, 320:] += 90
    grid = alignment.regional_gain(grey, np.zeros_like(grey), mapper)
    assert grid[:4] == [255, 255, 217, 217]
    tint = app.Tint()
    tint.configure(dict(grid=grid, flip=[True, True]), (False, True))
    surf = pygame.Surface(SIZE, depth=depth)
    surf.fill("white")
    tint.apply(surf, (255,)*3)
    assert surf.get_at((10, 10))[:3] == pytest.approx((217,)*3, abs=6)
    assert surf.get_at((630, 10))[:3] == (255,)*3


def test_realign_after_orientation_change_is_stable_across_restart(tmp_path):
    from koipond.aligncheck import save_mapping
    p = tmp_path / "calibration.json"
    grid = list(range(220, 232))
    Mapper(SIZE, SIZE, np.eye(3)).save(p, {"flip": [False, False], "grid": grid})
    orientation = (True, True)
    adjusted = Mapper.load(p, SIZE, SIZE, orientation)
    adjusted.H[0][2] -= 5
    save_mapping(adjusted, p, "camera moved")
    assert Mapper.load(p, SIZE, SIZE, orientation).to_pond(100, 200) == (535, 280)
    assert json.loads(p.read_text())["grid"] == grid[::-1]


def test_inverted_output_and_staged_scene():
    d = Display(SIZE, headless=True, flip_x=True, flip_y=True)
    try:
        pygame.draw.rect(d.canvas, (80, 25, 122), (12, 17, 100, 90))
        d.present()
        assert np.array_equal(pygame.surfarray.array2d(d.screen),
                              pygame.surfarray.array2d(d.canvas)[::-1, ::-1])
        cfg = config.load("/nonexistent")
        m = app.SceneManager(SIZE, cfg, 0, Mock(), "space")
        m.draw_fade(d.canvas)
        assert m.switch("piano", "test")
        assert m.scene.name == "space" and m.selected == "piano"
        m.tick(2.5)
        assert m.scene.name == "piano"
        assert next_scene("koi", ["koi", "space"]) == "space"
    finally:
        d.close()


def test_live_privacy_and_expiration(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIRECTORY", str(tmp_path))
    private = {"stage": "training", "epoch": 3, "path": "/private", "eta_s": -1, "batch": "name"}
    live.write(tmp_path/"gpu.json", private)
    assert controls.status()["gpu"] == {"stage": "training", "epoch": 3}
    os.utime(tmp_path/"gpu.json", (0, 0))
    assert controls.status()["gpu"] == {}
    page = controls.render("nonce", "<oops>")
    assert "@TOKEN@" not in page and controls.TOKEN in page and "&lt;oops&gt;" in page
    assert "volume 101" not in controls.ACTIONS and "volume 56" in controls.ACTIONS
    result = diagnostics.summarize([("events", dict(type="setup", ok=False)),
                                    ("events", dict(type="setup", ok=False, skipped=True)),
                                    ("events", dict(type="alignment", state="drift", max_px=32))])
    assert result["events"] == {"setup_failed": 1, "alignment_check_failed": 1}


def test_pose_filter_and_touch_deduplication(monkeypatch):
    assert sensors.smooth([(81, 80)], [(80, 80)], .04, .5, .025, 100) == [(80.5, 80.)]
    assert sensors.fuse([(10, 20)], [(11, 21), (40, 40)], 5) == [(10, 20), (40, 40)]
    sock = Mock()
    monkeypatch.setattr(sensors.socket, "socket", lambda *a: sock)
    monkeypatch.setattr(sensors, "time", NS(time=lambda: 10))
    sock.recv.side_effect = [json.dumps(dict(kind="touch", src=s, time=9.95, points=[[.5, .5]]))
                             for s in ("brio", "noir")] + [BlockingIOError()]
    reader = sensors.Sensors()
    scene = Mock(w=640, h=480)
    reader.poll(scene)
    scene.poke.assert_called_once_with(320, 240)
    test = make_scene("test", SIZE, config.load("/nonexistent"))
    test.press(100, 100, 1)
    test.poke(103, 104)
    window = app._Window()
    window.add([], test)
    window.add([], test)
    assert window.summary()["gauges"]["touch_error_px"] == {"avg": 5, "max": 5}
    assert test.gauges() == {}


@pytest.mark.parametrize("busy", [False, True])
def test_training_retries_only_oom(tmp_path, monkeypatch, busy):
    monkeypatch.syspath_prepend(str(ROOT / "tools/gpu"))
    import auto
    admissions = iter([None, None, "busy" if busy else None, None, None])
    monkeypatch.setattr(auto.gpushare, "busy_reason", lambda: next(admissions))
    monkeypatch.delenv("KOI_STATUS_HOST", raising=False)
    monkeypatch.setattr(auto.analyze, "camera_pictures", lambda _: [({}, Path(str(i))) for i in range(205)])
    batches = []
    def run(cmd, check):
        if "--batch" in cmd:
            batches.append(cmd[cmd.index("--batch")+1])
            if batches[-1] != "1":
                raise subprocess.CalledProcessError(42, cmd)
    monkeypatch.setattr(subprocess, "run", run)
    auto.cycle(tmp_path)
    if busy:
        assert batches == ["4"]
        auto.cycle(tmp_path)
    assert batches == ["4", "2", "1"]
    assert "train.py" in json.loads((tmp_path / "auto.json").read_text())


@pytest.mark.parametrize("code,batches,stage", [(42, [4, 2, 1], "out_of_memory"), (1, [4], "failed")])
def test_training_failure_status(tmp_path, monkeypatch, code, batches, stage):
    monkeypatch.syspath_prepend(str(ROOT / "tools/gpu"))
    import auto
    monkeypatch.setattr(auto.gpushare, "busy_reason", lambda: None)
    monkeypatch.delenv("KOI_STATUS_HOST", raising=False)
    monkeypatch.setattr(auto.analyze, "camera_pictures", lambda _: [({}, Path(str(i))) for i in range(205)])
    seen = []

    def run(cmd, check):
        if "--batch" in cmd:
            seen.append(int(cmd[cmd.index("--batch")+1]))
            raise subprocess.CalledProcessError(code, cmd)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        auto.cycle(tmp_path)
    assert seen == batches
    assert json.loads((tmp_path/"gpu-progress.json").read_bytes())["stage"] == stage
    assert (tmp_path/"gpu-health.log").read_text().splitlines()[-1].startswith("training " + stage + " ")


def test_priority_samples_only_repeat_training_examples(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools/gpu"))
    import train
    pictures = [({"det": []}, tmp_path/f"camera-20260410-{hour:02d}0000-000.jpg") for hour in range(12)]
    cache = {path.name: [[1, 1, 40, 60, 0, .95]] for _, path in pictures}
    root = tmp_path/"dataset"
    _, counts = train.build_dataset(pictures, cache, root, require_people=True, prioritize=True)
    assert counts["priority_examples"] == counts["train"] // 5 == 2
    extra = list((root/"images/train").glob("extra-*"))
    assert len(extra) == 2 and all((p.parent / p.resolve().name).is_symlink() for p in extra)
    assert not list((root/"images/val").glob("extra-*"))
    assert {p.resolve() for p in (root/"images/train").iterdir()}.isdisjoint(
        p.resolve() for p in (root/"images/val").iterdir())


def test_optional_floor_services(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    import floor_service
    brio = floor_service.unit("brio", tmp_path/"brio file.npy", tmp_path/"pose.task")
    assert "Restart=always" in brio and "--line 0" in brio and "ssh" not in brio
    noir = floor_service.unit("noir", tmp_path/"ir.npy", host="pi@pond.local")
    assert "BatchMode=yes" in noir and "--noir --pipe" in noir
    with pytest.raises(ValueError):
        floor_service.unit("noir", tmp_path/"ir.npy", host="-bad")


def test_checkpoint_management_keeps_best_recent_and_pinned(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools/gpu"))
    import storage
    root = tmp_path/"candidates"
    for n in range(5):
        folder = root/str(n)
        weights = folder/"run"/"weights"
        weights.mkdir(parents=True)
        (folder/"result.json").write_text("{}")
        (weights/"last.pt").write_bytes(b"resume")
        (weights/"best.pt").write_bytes(b"best")
    (root/"1"/"KEEP").touch()
    assert storage.redundant(tmp_path, 3) == [root/"0"/"run"/"weights"/"last.pt"]


def test_training_progress_and_peak_memory(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools/gpu"))
    import progress
    monkeypatch.delenv("KOI_STATUS_HOST", raising=False)
    cuda = Mock()
    cuda.is_available.return_value = True
    cuda.max_memory_reserved.return_value = 6500 * 2**20
    cuda.max_memory_allocated.return_value = 6100 * 2**20
    monkeypatch.setitem(sys.modules, "torch", NS(cuda=cuda))
    job = progress.Training(tmp_path, 10, 4)
    job.epoch(NS(epoch=3))
    cuda.max_memory_reserved.return_value = 4000 * 2**20
    job.epoch(NS(epoch=4))
    report = json.loads((tmp_path/"gpu-progress.json").read_bytes())
    assert report["epoch"] == 5 and report["batch"] == 4
    assert report["peak_reserved_mib"] == 6500 and report["peak_allocated_mib"] == 6100
    assert "eta_s" in report


def test_live_controls_change_piano_volume_and_mic_level():
    from koipond.sound import Sound
    cfg = config.load("/nonexistent")
    sound = Sound(cfg["audio"])
    try:
        scene = make_scene("piano", SIZE, cfg)
        sound.configure(dict(enabled=False, sensitivity=50))
        scene.set_volume(sound.volume)
        assert scene.notes and all(note.get_volume() == 0 for note in scene.notes)
        assert sound.music["koi"].get_volume() == 0
        sound.measure(np.full((100, 1), .04), 100, None, None)
        assert sound.level == pytest.approx(.24)
        sound.configure(dict(enabled=True, volume=40))
        assert .39 <= sound.music["koi"].get_volume() <= .41
    finally:
        sound.close()


def test_adaptive_reduction_precedes_fps_change():
    g = app.FpsGovernor(60)
    for _ in range(45):
        g.feed(33., 24.)
    assert g.fps == 60 and g.reduce_effects > 0
    for _ in range(2200):
        g.feed(16., 6.)
    assert g.fps == 60 and g.reduce_effects == 0


def test_lens_samples_cross_from_the_camera_process():
    sent = []
    child = camera._ToParent(NS(send=sent.append))
    child.set_lens(0.7, 31.0, 90.0)
    shared = SharedDetections()
    process = camera.CameraProcess(config.load("/nonexistent")["camera"], Mapper(SIZE, SIZE), shared)
    process._handle(sent[0])
    assert shared.take_lens() == [(0.7, 31.0, 90.0)] and shared.take_lens() == []
