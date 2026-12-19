"""v2.4.0: study mode, extra measurements, a report that fits a chat upload."""
import gzip
import json
import math
import os
import random
import sys
import tarfile
import time
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["SDL_VIDEODRIVER"] = "dummy"
import numpy as np  # noqa: E402
import pytest  # noqa: E402

from koipond import app, config, datalog, report, stats, study  # noqa: E402
from koipond.camera import light_info  # noqa: E402
from koipond.inputs import input_device_names  # noqa: E402
from koipond.tracker import PeopleTracker  # noqa: E402

GB = 1024 ** 3


def fake_disk(monkeypatch, gb):
    monkeypatch.setattr(study.shutil, "disk_usage",
                        lambda p: types.SimpleNamespace(total=gb * GB, used=0, free=gb * GB))


def test_study_starts_stops_and_describes_itself(tmp_path):
    now = 1.8e9
    assert study.read(tmp_path) is None and study.describe(None) == "Study mode: off"
    st = study.start(tmp_path, 14, True, now=now)
    assert st["until"] == now + 14 * 86400 and st["pictures"]
    assert study.active(tmp_path, now + 3600) and not study.active(tmp_path, now + 15 * 86400)
    assert "with pictures" in study.describe(st, now + 3600) and "12.5 days left" in study.describe(st, now + 1.5 * 86400)
    for bad in (0, -1, 61, float("nan")):
        with pytest.raises(ValueError):
            study.start(tmp_path, bad, False)
    study.stop(tmp_path, now=now + 86400)
    assert not study.active(tmp_path, now + 86400 + 1)
    assert "ended" in study.describe(study.read(tmp_path), now + 2 * 86400)
    (tmp_path / study.FILE).write_text("{not json")
    assert study.read(tmp_path) is None


def test_study_turns_the_logging_up_and_keeps_room_for_the_report(tmp_path, monkeypatch):
    fake_disk(monkeypatch, 128)
    now = 1.8e9
    study.start(tmp_path, 14, False, now=now)
    cfg = config.load("/nonexistent")
    assert study.apply(cfg, tmp_path, tmp_path / "logs", now=now + 60)
    d = cfg["datalog"]
    assert d["detections_hz"] == 10 and d["detection_floor"] == 0.10 and d["metrics_seconds"] == 5
    assert not d["snapshots"], "pictures only when asked for"
    assert 12000 < d["max_mb"] < 13500, "10% of a 128 GB card"
    study.start(tmp_path, 14, True, now=now)
    cfg = config.load("/nonexistent")
    study.apply(cfg, tmp_path, tmp_path / "logs", now=now + 60)
    assert cfg["datalog"]["snapshots"] and cfg["datalog"]["snapshot_minutes"] == 5
    cfg = config.load("/nonexistent")                        # ended 10 days ago: room kept, logging normal
    assert study.apply(cfg, tmp_path, tmp_path / "logs", now=now + 24 * 86400) is None
    assert cfg["datalog"]["max_mb"] > 12000 and cfg["datalog"]["detections_hz"] == 2.0
    cfg = config.load("/nonexistent")                        # 31 days after: back to normal entirely
    study.apply(cfg, tmp_path, tmp_path / "logs", now=now + 46 * 86400)
    assert cfg["datalog"]["max_mb"] == 0
    cfg = config.load("/nonexistent")                        # a size chosen by hand is kept
    cfg["datalog"]["max_mb"] = 700
    study.apply(cfg, tmp_path, tmp_path / "logs", now=now + 60)
    assert cfg["datalog"]["max_mb"] == 700
    fake_disk(monkeypatch, 8)
    assert study.budget_mb(tmp_path) == 1000
    fake_disk(monkeypatch, 1000)
    assert study.budget_mb(tmp_path) == 20000


def test_visitor_paths_are_bounded():
    t = PeopleTracker(match_dist=200)
    t.paths = True
    now = 0.0
    for i in range(3000):                                    # 100 s of walking at 30 fps
        now += 1 / 30
        t.update([(100 + i * 0.2, 200, 30, 0, 0.3)], now)
    for _ in range(40):
        now += 1 / 30
        t.update([], now)
    p = t.departed[0].summary()["path"]
    assert 60 <= len(p) < 240 and p[0][0] == 0.0 and p[-1][0] > 95
    assert all(b[0] > a[0] for a, b in zip(p, p[1:]))
    t2 = PeopleTracker()
    t2.update([(1, 1, 3)], 0.0)
    assert "path" not in t2.people[0].summary(), "only in study mode"


def test_light_readings():
    assert light_info({"Lux": 210.55, "ExposureTime": 9876, "AnalogueGain": 1.234, "Junk": "x"}) == \
        {"lux": 210.6, "exposure_us": 9876, "gain": 1.23}
    assert light_info({"Lux": float("nan")}) == {}
    assert light_info(None, np.full((48, 64), 77, np.uint8)) == {"mean": 77.0}


def test_health_extras(tmp_path):
    (tmp_path / "net").mkdir()
    (tmp_path / "stat").write_text("cpu  100 0 100 800 0 0 0 0 0 0\ncpu0 1 2 3 4\n")
    (tmp_path / "net" / "wireless").write_text(
        "Inter-| sta-|   Quality        |   Discarded packets\n face | tus | link level noise |  nwid\n"
        " wlan0: 0000   60.  -58.  -256        0      0      0      0      0        0\n")
    blk = tmp_path / "block" / "mmcblk0"
    blk.mkdir(parents=True)
    blk.joinpath("stat").write_text("10 0 100 5 20 0 2048 9 0 0 0\n")
    h = datalog.Health(proc=str(tmp_path), sys_block=str(tmp_path / "block"))
    (tmp_path / "stat").write_text("cpu  250 0 250 1300 0 0 0 0 0 0\n")
    blk.joinpath("stat").write_text("10 0 100 5 40 0 2048000 9 0 0 0\n")
    s = h.sample()
    assert s["sys_cpu_pct"] == 37.5 and s["wifi_dbm"] == -58
    assert abs(s["sd_write_mb"] - (2048000 - 2048) * 512 / 2**20) < 0.01


def test_input_device_names(tmp_path):
    f = tmp_path / "devices"
    f.write_text('I: Bus=0005\nN: Name="Logitech M650"\nP: Phys=\n\nI: Bus=0019\nN: Name="vc4-hdmi-0"\n'
                 'N: Name="Logitech M650"\n')
    assert input_device_names(str(f)) == ["Logitech M650", "vc4-hdmi-0"]
    assert input_device_names(str(tmp_path / "nope")) == []


def test_snapshots_taken_together_dont_overwrite_each_other(tmp_path):
    d = datalog.DataLog({"enabled": True}, tmp_path)
    names = set()
    for _ in range(50):
        p = d._image_path("camera")
        p.write_bytes(b"x")
        names.add(p.name)
    d.close()
    assert len(names) == 50


def test_stats_counts_scores_in_bins_and_reads_light(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    day = time.strftime("%Y-%m-%d")
    t0 = time.time()
    dets = [{"type": "detections", "ts": t0, "det": [{"c": 0, "s": s, "use": s >= 0.4} for s in (0.31, 0.32, 0.55, 0.9)]}]
    (logs / f"detections-{day}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in dets * 1000))
    light = [{"type": "light", "ts": t0 - 3600 * k, "lux": 10.0 * k} for k in range(1, 5)] + [{"type": "light", "ts": t0}]
    (logs / f"camera-{day}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in light))
    (logs / f"events-{day}.jsonl").write_text(
        json.dumps({"type": "config", "ts": t0, "camera": {"threshold": 0.4}}) + "\n"
        + json.dumps({"type": "input_devices", "ts": t0, "removed": ["Logitech M650"], "added": []}) + "\n")
    s = stats.summarise(logs, days=2)
    p = s["detections"]["by_class"]["person"]
    assert p["n"] == 4000 and p["near_miss"] == 2000 and p["score_median"] == 0.32
    assert p["hist"] == {"0.3": 2000, "0.5": 1000, "0.9": 1000}
    assert len(s["light"]["lux_median_by_hour"]) >= 1
    assert s["input_devices"] == {"changes": 1, "dropped_out": {"Logitech M650": 1}}
    assert "Light      room light" in stats.format_text(s)


def _junk(n, rng):
    return "".join(json.dumps({"type": "detections", "ts": 1.8e9 + i, "det": [{"c": 0, "s": rng.random(),
                   "cam": [rng.randrange(640), rng.randrange(480)], "x": rng.getrandbits(64)}]}) + "\n" for i in range(n))


def test_report_covers_the_study_and_fits_a_chat_upload(tmp_path, monkeypatch):
    state = tmp_path / "state"
    logs = state / "logs"
    (logs / "snapshots").mkdir(parents=True)
    monkeypatch.setenv("STATE_DIRECTORY", str(state))
    monkeypatch.setattr(report, "SYSTEM_COMMANDS", ["echo hi"])
    study.start(state, 14, True, now=time.time() - 3 * 86400)
    rng = random.Random(4)
    for k in range(4):
        day = time.strftime("%Y-%m-%d", time.localtime(time.time() - k * 86400))
        with gzip.open(logs / f"detections-{day}.jsonl.gz", "wt") as f:
            f.write(_junk(12000, rng))                        # ~1 MB each, hard to compress
        (logs / f"events-{day}.jsonl").write_text(json.dumps({"type": "session_start", "ts": time.time()}) + "\n")
    for i in range(120):                                       # 60 moments: a camera and a pond picture each
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() - i * 600))
        (logs / "snapshots" / f"pond-{stamp}-100.jpg").write_bytes(os.urandom(30000))
        (logs / "snapshots" / f"camera-{stamp}-400.jpg").write_bytes(os.urandom(30000))
    out = tmp_path / "r.tar.gz"
    report.main(types.SimpleNamespace(config="/nonexistent", days=None, with_images=True, out=str(out), max_mb=4))
    size = out.stat().st_size
    assert size < 4.4 * 2**20, size
    tar = tarfile.open(out)
    names = tar.getnames()
    readme = tar.extractfile(next(n for n in names if n.endswith("README.txt"))).read().decode()
    assert "Covers 4 day(s)" in readme and "Study mode: on" in readme
    assert "detections: one record in every" in readme and "pictures:" in readme
    pics = sorted(n.rsplit("/", 1)[1] for n in names if "/snapshots/" in n)
    assert 10 <= len(pics) < 240 and len(pics) % 2 == 0, "pictures come in camera + pond pairs"
    cams = [p.split("-", 1)[1][:15] for p in pics if p.startswith("camera-")]
    ponds = [p.split("-", 1)[1][:15] for p in pics if p.startswith("pond-")]
    assert cams == ponds
    assert sum(1 for n in names if "/logs/detections-" in n) == 4 and any("study.json" in n for n in names)
    out2 = tmp_path / "r2.tar.gz"                             # roomy: everything goes in, nothing thinned
    report.main(types.SimpleNamespace(config="/nonexistent", days=None, with_images=False, out=str(out2), max_mb=25))
    readme2 = tarfile.open(out2).extractfile(next(n for n in tarfile.open(out2).getnames()
                                                    if n.endswith("README.txt"))).read().decode()
    assert "one record in every" not in readme2 and "no pictures" in readme2


def test_app_in_study_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    study.start(tmp_path, 3, False)
    a = types.SimpleNamespace(config="/nonexistent", windowed=False, no_camera=True, demo=False, debug=False,
                              no_log=False, fps=None, frames=30, screenshot=None, scene="koi")
    assert app.run(a) == 0
    ev = [json.loads(x) for f in sorted((tmp_path / "logs").glob("events-*.jsonl")) for x in open(f)]
    start = next(e for e in ev if e["type"] == "session_start")
    assert start["study"]["days"] == 3 and start["config"]["datalog"]["detections_hz"] == 10
    assert isinstance(start["input_devices"], list)
    a.demo = True                                              # pretend visitors stay out of a study
    assert app.run(a) == 0
    ev = [json.loads(x) for f in sorted((tmp_path / "logs").glob("events-*.jsonl")) for x in open(f)]
    starts = [e for e in ev if e["type"] == "session_start"]
    assert starts[-1]["study"] is None and starts[-1]["config"]["datalog"]["detections_hz"] == 2.0


FAKES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fakes")


@pytest.fixture
def fake_picamera2(monkeypatch):
    monkeypatch.syspath_prepend(FAKES)  # the spawned camera process inherits sys.path
    for m in [m for m in sys.modules if m.startswith("picamera2")]:
        monkeypatch.delitem(sys.modules, m)
    yield


def test_camera_process_logs_light_and_visitor_pictures(fake_picamera2, tmp_path):
    from koipond.camera import CameraProcess
    from koipond.tracker import SharedDetections
    from koipond.geometry import Mapper

    cfg = config.load("/nonexistent")
    dlog = datalog.DataLog(cfg["datalog"], tmp_path)
    shared = SharedDetections()
    cam = CameraProcess(cfg["camera"], Mapper((640, 480), (960, 540)), shared, dlog=dlog, dcfg=cfg["datalog"])
    cam.start()
    try:
        end = time.monotonic() + 15
        while shared.snapshot()[1] == 0 and time.monotonic() < end:
            time.sleep(0.05)
        cam.snapshot_request.set(2)
        while cam.snapshot_request.is_set() and time.monotonic() < end:
            time.sleep(0.05)
    finally:
        cam.stop()
        cam.join(5)
    dlog.close()
    light = [json.loads(x) for x in open(next(tmp_path.glob("camera-*.jsonl")))]
    assert light[0]["type"] == "light" and light[0]["lux"] == 123.4 and light[0]["exposure_us"] == 10000
    events = [json.loads(x) for x in open(next(tmp_path.glob("events-*.jsonl")))]
    assert any(e["type"] == "snapshot" and e["kind"] == "camera" and e["reason"] == "visitor" for e in events)


def test_the_pond_goes_back_to_normal_when_a_study_ends(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    study.start(tmp_path, 1, False)
    st = study.read(tmp_path)
    clock = {"t": st["until"] - 30}
    real_time = time.time
    monkeypatch.setattr(app.time, "time", lambda: clock["t"])
    p = tmp_path / "c.toml"
    p.write_text("[rest]\nafter_minutes = 0.01\nnight = \"\"\n")
    real_mono = time.monotonic
    base = real_mono()
    # every frame moves both clocks a minute on: the study ends, then the pond rests, then restarts
    monkeypatch.setattr(app.time, "monotonic", lambda: base + 60 * (clock["t"] - st["until"] + 30) / 60)

    calls = {"n": 0}
    import pygame
    real_flip = pygame.display.flip

    def flip():
        calls["n"] += 1
        clock["t"] += 60
        return real_flip()
    monkeypatch.setattr(pygame.display, "flip", flip)
    a = types.SimpleNamespace(config=str(p), windowed=False, no_camera=True, demo=False, debug=False,
                              no_log=False, fps=None, frames=400, screenshot=None, scene="koi")
    assert app.run(a) == 0
    monkeypatch.setattr(app.time, "time", real_time)
    ev = [json.loads(x) for f in sorted((tmp_path / "logs").glob("events-*.jsonl")) for x in open(f)]
    assert any(e["type"] == "study_end" for e in ev)
    assert ev[-1]["type"] == "session_end" and ev[-1]["reason"] == "study_over" and ev[-1]["frames"] < 400


def test_pictures_are_written_whole(tmp_path, monkeypatch):
    import pygame

    d = datalog.DataLog({"enabled": True, "snapshot_keep": 5}, tmp_path)
    seen = []
    real = pygame.image.save

    def save(surf, name):
        seen.append(name)
        assert ".part." in name, "written under a temporary name first"
        return real(surf, name)
    monkeypatch.setattr(pygame.image, "save", save)
    p = d.camera_snapshot(np.full((48, 64), 100, np.uint8), [], "timer")
    q = d.pond_snapshot(pygame.Surface((32, 24)), "visitor")
    assert p.exists() and q.exists() and p.suffix == ".jpg"
    monkeypatch.setattr(pygame.image, "save", lambda s, n: (_ for _ in ()).throw(pygame.error("disk full")))
    assert d.camera_snapshot(np.zeros((8, 8), np.uint8), [], "timer") is None
    d.close()
    assert not list((tmp_path / "snapshots").glob("*.part.*")), "no half-written leftovers"
    ev = [json.loads(x) for x in open(next(tmp_path.glob("events-*.jsonl")))]
    assert [e["reason"] for e in ev if e["type"] == "snapshot"] == ["timer", "visitor"]


def test_a_study_survives_a_reboot_with_a_clock_from_before_it(tmp_path):
    st = study.start(tmp_path, 14, True, now=1.8e9)
    assert study.active(tmp_path, now=1.8e9 - 600), "fake-hwclock put the clock back 10 minutes"
    cfg = config.load("/nonexistent")
    assert study.apply(cfg, tmp_path, tmp_path / "logs", now=1.8e9 - 600) and cfg["datalog"]["snapshot_always"]
    assert not study.active(tmp_path, now=st["until"] + 1)


def test_visitor_pictures_of_the_floor_are_half_size(tmp_path):
    import pygame

    d = datalog.DataLog({"enabled": True}, tmp_path)
    p = d.pond_snapshot(pygame.Surface((640, 360)), "visitor", half=True)
    q = d.pond_snapshot(pygame.Surface((640, 360)), "request")
    d.close()
    assert pygame.image.load(str(p)).get_size() == (320, 180) and pygame.image.load(str(q)).get_size() == (640, 360)


def test_study_pictures_outlive_the_study(tmp_path, monkeypatch):
    fake_disk(monkeypatch, 128)
    study.start(tmp_path, 2, True, now=1.8e9)
    cfg = config.load("/nonexistent")
    study.apply(cfg, tmp_path, tmp_path / "logs", now=1.8e9 + 5 * 86400)     # ended 3 days ago
    assert cfg["datalog"]["snapshot_keep"] >= 20000 and not cfg["datalog"]["snapshots"]
    cfg = config.load("/nonexistent")
    study.apply(cfg, tmp_path, tmp_path / "logs", now=1.8e9 + 40 * 86400)
    assert cfg["datalog"]["snapshot_keep"] == 300


def test_study_warns_when_nothing_would_be_logged(tmp_path, monkeypatch, capsys):
    from koipond import __main__ as cli

    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    p = tmp_path / "c.toml"
    p.write_text("[datalog]\nenabled = false\n[camera]\nenabled = false\n")
    monkeypatch.setattr(sys, "argv", ["koipond", "--config", str(p), "study", "3", "--pictures"])
    assert cli.main() == 0
    out = capsys.readouterr().out
    assert "Study mode: on" in out and "logging is switched off" in out and "camera is switched off" in out


def test_a_trained_model_keeps_its_own_kid_and_grown_up_sizes(tmp_path):
    """Sizes taught with the stock model mustn't be used for a YOLO model trained on the PC."""
    from koipond import people

    (tmp_path / "people.json").write_text(json.dumps({"ai": {"adult": 0.5, "kid": 0.3}}))
    stock = math.sqrt(0.5 * 0.3)
    k = people.Kinds(config.load("/nonexistent")["people"], tmp_path, "yolo")
    assert abs(k.threshold - stock) > 0.01, "the stock model's line isn't used for the trained one"
    k.set_detector("ai")
    assert abs(k.threshold - stock) < 1e-9
