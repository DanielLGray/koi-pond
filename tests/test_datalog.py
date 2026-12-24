"""Data logging: files, rotation, budgets, crash markers, stats and reports."""
import gzip
import json
import logging
import os
import sys
import tarfile
import time
import types

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["SDL_VIDEODRIVER"] = "dummy"

from koipond import config, datalog, stats  # noqa: E402

CFG = dict(config.DEFAULTS["datalog"])


def read(path):
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt") as f:
        return [json.loads(line) for line in f]


def wait_for(cond, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end and not cond():
        time.sleep(0.02)
    return cond()


def test_records_have_schema_fields(tmp_path):
    d = datalog.DataLog(CFG, tmp_path)
    d.event("hello", x=np.float32(1.5))
    d.metric(fps=30.0)
    d.close()
    ev = read(next(tmp_path.glob("events-*.jsonl")))[0]
    assert {"v", "ts", "sid", "type"} <= ev.keys() and ev["type"] == "hello" and ev["x"] == 1.5
    assert read(next(tmp_path.glob("metrics-*.jsonl")))[0]["fps"] == 30.0


def test_disabled_writes_nothing(tmp_path):
    d = datalog.DataLog(CFG, tmp_path / "x", enabled=False)
    d.event("hello")
    d.close()
    assert not (tmp_path / "x").exists()


def test_day_rollover_gzips_yesterday(tmp_path, monkeypatch):
    monkeypatch.setattr(datalog, "FLUSH_SECONDS", 0.0)
    day = ["2026-01-01"]
    monkeypatch.setattr(datalog, "today", lambda: day[0])
    d = datalog.DataLog(CFG, tmp_path)
    d.event("one")
    assert wait_for(lambda: (tmp_path / "events-2026-01-01.jsonl").exists())
    day[0] = "2026-01-02"
    d.event("two")
    d.close()
    assert not (tmp_path / "events-2026-01-01.jsonl").exists()
    assert read(tmp_path / "events-2026-01-01.jsonl.gz")[0]["type"] == "one"
    assert read(tmp_path / "events-2026-01-02.jsonl")[0]["type"] == "two"


def test_budget_and_age_pruning(tmp_path):
    old = tmp_path / "metrics-2020-01-01.jsonl.gz"
    old.write_bytes(b"x" * 1000)
    os.utime(old, (time.time() - 90 * 86400,) * 2)
    big = tmp_path / "detections-2026-01-01.jsonl.gz"
    big.write_bytes(b"x" * 400_000)
    os.utime(big, (time.time() - 3600,) * 2)
    d = datalog.DataLog(dict(CFG, keep_days=30, max_mb=0.2), tmp_path)
    d.begin_session()
    d.close()
    assert not old.exists(), "older than keep_days"
    assert not big.exists(), "over the size budget"


def test_unclean_shutdown_detected(tmp_path):
    a = datalog.DataLog(CFG, tmp_path)
    a.begin_session()
    a.close()  # no end_session(): like a power cut
    b = datalog.DataLog(CFG, tmp_path)
    assert b.begin_session() == a.sid
    b.end_session()
    b.close()
    c = datalog.DataLog(CFG, tmp_path)
    assert c.begin_session() is None
    c.close()


def test_warnings_and_tracebacks_go_to_events(tmp_path):
    d = datalog.DataLog(CFG, tmp_path)
    h = datalog.DataLogHandler(d)
    lg = logging.getLogger("koipond.testing")
    lg.addHandler(h)
    try:
        lg.info("not logged")
        try:
            1 / 0
        except ZeroDivisionError:
            lg.exception("boom")
    finally:
        lg.removeHandler(h)
        d.close()
    ev = read(next(tmp_path.glob("events-*.jsonl")))
    assert len(ev) == 1 and ev[0]["msg"] == "boom" and "ZeroDivisionError" in ev[0]["exc"]


def test_snapshots_saved_and_capped(tmp_path):
    d = datalog.DataLog(dict(CFG, snapshot_keep=2), tmp_path)
    for _ in range(3):
        assert d.camera_snapshot(np.full((48, 64), 128, np.uint8), [], "test")
        time.sleep(1.05)  # file names have 1 s resolution
    d.close()
    assert len(list((tmp_path / "snapshots").glob("camera-*"))) == 2


def test_frame_stats_and_health():
    f = datalog.FrameStats()
    for ms in [33.0] * 95 + [80.0] * 5:
        f.add(ms, 1.0, 2.0, 3.0)
    s = f.summary(3.3)
    assert s["frames"] == 100 and s["slow_frames"] == 5 and s["frame_ms"]["p95"] == 80.0
    assert s["work_ms"] == {"update": 1.0, "draw": 2.0, "present": 3.0}
    h = datalog.Health()
    sum(i * i for i in range(200000))
    assert "cpu_pct" in h.sample()


def _write(path, recs):
    with open(path, "w") as f:
        for r in recs:
            f.write(json.dumps(dict({"v": 1, "sid": "s1"}, **r)) + "\n")
        f.write('{"truncated": \n')  # half-written line after a power cut


def test_stats_summary_and_suggestions(tmp_path):
    day = time.strftime("%Y-%m-%d")
    now = time.time()
    cfg = config.load("/nonexistent")
    _write(tmp_path / f"events-{day}.jsonl", [
        {"ts": now - 7200, "type": "session_start", "version": "1.1.0", "commit": "abc", "config": cfg,
         "calibration": {"rms_error_px": 2.1}},
        {"ts": now - 7000, "type": "previous_session_unclean", "previous_sid": "s0"},
        *[{"ts": now - 6000 + i, "type": "visitor", "dwell_s": 0.8 if i % 2 else 12.0,
           "calm_s": 0 if i % 2 else 4.0, "max_feeding": 0 if i % 2 else 3} for i in range(30)],
        {"ts": now - 10, "type": "log", "level": "WARNING", "logger": "x", "msg": "camera hiccup"},
        {"ts": now - 5, "type": "session_end", "reason": "signal", "runtime_s": 7195},
    ])
    _write(tmp_path / f"metrics-{day}.jsonl", [
        {"ts": now - 6000 + i * 15, "type": "metrics", "frames": 300, "fps": 20.0, "target_fps": 30,
         "frame_ms": {"p50": 50, "p95": 70, "max": 120}, "work_ms": {"update": 3, "draw": 25, "present": 12},
         "slow_frames": 40, "camera": {"fps": 15, "inference_hz": 15, "errors": 0},
         "sys": {"temp_c": 82.0, "throttled": 0x50005, "mem_avail_mb": 150}} for i in range(10)])
    _write(tmp_path / f"detections-{day}.jsonl", [
        {"ts": now - 100, "type": "detections", "det": [{"c": 0, "s": 0.32, "use": False}] * 3 +
         [{"c": 0, "s": 0.6, "use": True}]} for _ in range(20)])
    s = stats.summarise(tmp_path, 7)
    assert s["sessions"]["count"] == 1 and s["sessions"]["unclean_shutdowns"] == 1
    assert s["visitors"]["count"] == 30 and s["visitors"]["very_short_pct"] == 50.0
    assert s["health"]["undervolt_seen"] and "under-voltage occurred" in s["health"]["throttle_flags"]
    assert s["detections"]["by_class"]["person"]["near_miss"] == 60
    tips = " ".join(s["suggestions"])
    for want in ("Under-voltage", "got hot", "frame rate", "clean shutdown", "camera.threshold = 0.3",
                 "under 1.5 s"):
        assert want in tips, want
    text = stats.format_text(s)
    assert "Suggestions" in text and "camera hiccup" in text


def test_stats_reads_gzip_and_skips_old_days(tmp_path):
    with gzip.open(tmp_path / "events-2001-01-01.jsonl.gz", "wt") as f:
        f.write(json.dumps({"ts": 1, "type": "visitor", "dwell_s": 3}) + "\n")
    with gzip.open(tmp_path / f"events-{time.strftime('%Y-%m-%d')}.jsonl.gz", "wt") as f:
        f.write(json.dumps({"ts": time.time(), "type": "visitor", "dwell_s": 3}) + "\n")
    assert stats.summarise(tmp_path, 7)["visitors"]["count"] == 1


def test_report_bundle(tmp_path, monkeypatch):
    from koipond import report

    state = tmp_path / "state"
    (state / "logs").mkdir(parents=True)
    monkeypatch.setenv("STATE_DIRECTORY", str(state))
    (state / "calibration.json").write_text("{}")
    _write(state / "logs" / f"events-{time.strftime('%Y-%m-%d')}.jsonl",
           [{"ts": time.time(), "type": "visitor", "dwell_s": 3}])
    monkeypatch.setattr(report, "SYSTEM_COMMANDS", ["echo hi"])
    out = tmp_path / "r.tar.gz"
    report.main(types.SimpleNamespace(config="/nonexistent", days=7, with_images=False, out=str(out)))
    names = tarfile.open(out).getnames()
    for want in ("stats.txt", "stats.json", "system.txt", "journal.txt", "calibration.json", "logs/events-"):
        assert any(want in n for n in names), want


def test_the_report_leaves_the_plug_password_and_address_behind(tmp_path, monkeypatch):
    """The report is for sharing; the config and sessions logged before 2.8.2 had the Shelly's
    password and address in them."""
    import gzip
    from koipond import report

    state = tmp_path / "state"
    (state / "logs").mkdir(parents=True)
    monkeypatch.setenv("STATE_DIRECTORY", str(state))
    conf = tmp_path / "config.toml"
    conf.write_text('[camera]\nthreshold = 0.3\n\n[plug]\nenabled = true\nhost = "192.168.1.50"\n'
                    'password = "hunter2"   # gen1\npoll_seconds = 15\n\n[rest]\nnight = ""\n'
                    '\n[alerts]\nntfy = "koi-secret-topic"\n')
    day = time.strftime('%Y-%m-%d')
    old = {"ts": time.time(), "type": "session_start",
           "config": {"plug": {"enabled": True, "host": "192.168.1.50", "password": "hunter2"},
                      "alerts": {"ntfy": "koi-secret-topic", "every_minutes": 360},
                      "camera": {"threshold": 0.3}}}
    _write(state / "logs" / f"events-{day}.jsonl", [old, {"ts": time.time(), "type": "visitor", "dwell_s": 3}])
    yesterday = time.strftime('%Y-%m-%d', time.localtime(time.time() - 86400))
    with gzip.open(state / "logs" / f"events-{yesterday}.jsonl.gz", "wt") as f:
        f.write(json.dumps(old) + "\n")
    with gzip.open(state / "logs" / f"metrics-{yesterday}.jsonl.gz", "wt") as f:
        f.write(json.dumps({"type": "metrics", "ts": time.time(),
                            "plug": {"error": "can't reach the plug at 192.168.1.50"}}) + "\n")
    monkeypatch.setattr(report, "_run", lambda *a, **kw: "Smart plug: can't reach the plug at 192.168.1.50\n"
                        "Couldn't send the alert (https://ntfy.sh/koi-secret-topic)")
    monkeypatch.setattr(report, "SYSTEM_COMMANDS", ["echo hi"])
    out = tmp_path / "r.tar.gz"
    report.main(types.SimpleNamespace(config=str(conf), days=7, with_images=False, out=str(out)))
    tar = tarfile.open(out)
    everything = b"".join(tar.extractfile(m).read() for m in tar.getmembers() if m.isfile())
    assert b"hunter2" not in everything and b"192.168.1.50" not in everything
    assert b"koi-secret-topic" not in everything, "the alerts topic is as good as a password"
    cfg = next(tar.extractfile(m).read().decode() for m in tar.getmembers() if m.name.endswith("/config.toml"))
    assert "threshold = 0.3" in cfg and "poll_seconds = 15" in cfg and 'night = ""' in cfg
    ev = next(tar.extractfile(m).read().decode() for m in tar.getmembers() if m.name.endswith(f"events-{day}.jsonl"))
    first = json.loads(ev.splitlines()[0])
    assert first["config"]["plug"] == {"enabled": True} and first["config"]["camera"]["threshold"] == 0.3
    assert '"visitor"' in ev
    assert any(m.name.endswith(f"events-{yesterday}.jsonl") for m in tar.getmembers()), "(unzipped in the report)"


# ---------------------------------------------------------------------------- v2.2.3: failures
def _lines(path):
    return [json.loads(x) for x in open(path)] if path.exists() else []


def test_writer_survives_anything_and_keeps_logging(tmp_path, monkeypatch):
    """If the writer thread died, logging would silently stop for good."""
    d = datalog.DataLog(CFG, tmp_path)
    calls = {"n": 0}
    real = d._prune_snapshots

    def boom():
        calls["n"] += 1
        raise RuntimeError("unexpected")
    monkeypatch.setattr(d, "_prune_snapshots", boom)
    d._job("__prune_snapshots__")
    assert wait_for(lambda: calls["n"] == 1)
    monkeypatch.setattr(d, "_prune_snapshots", real)
    loop = {}
    loop["self"] = loop
    d.event("odd", data=loop)            # a circular record can't be written: skip just it
    d.event("after", n=1)
    d.close()
    assert calls["n"] == 1 and d._thread is None
    ev = _lines(tmp_path / f"events-{datalog.today()}.jsonl")
    assert [e["type"] for e in ev] == ["after"]


def test_logging_comes_back_after_the_folder_is_cleared(tmp_path):
    import shutil

    d = datalog.DataLog(CFG, tmp_path / "logs")
    d.event("one")
    d._flush({"events": [{"type": "warm"}]})
    shutil.rmtree(tmp_path / "logs")         # `sudo rm -rf .../logs` while it runs
    d._flush({"events": [{"type": "lost?"}]})
    d._flush({"events": [{"type": "two"}]})
    d.close()
    ev = _lines(tmp_path / "logs" / f"events-{datalog.today()}.jsonl")
    assert "two" in [e["type"] for e in ev]


def test_disk_full_is_survived(tmp_path, monkeypatch):
    import builtins
    import errno

    d = datalog.DataLog(CFG, tmp_path)
    real_open = builtins.open
    full = {"on": True}

    def fake_open(path, mode="r", *a, **kw):
        if full["on"] and str(path).startswith(str(tmp_path)) and "a" in mode:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_open(path, mode, *a, **kw)
    monkeypatch.setattr(builtins, "open", fake_open)
    d._flush({"events": [{"type": "while-full"}]})
    assert d.write_errors == 1
    full["on"] = False
    d._flush({"events": [{"type": "space-again"}]})
    d.close()
    assert [e["type"] for e in _lines(tmp_path / f"events-{datalog.today()}.jsonl")] == ["space-again"]


def test_a_stuck_writer_never_blocks_the_pond(tmp_path):
    d = datalog.DataLog(CFG, tmp_path)
    d.enabled = True
    d._q = __import__("queue").Queue(maxsize=3)      # pretend the SD card hung and the queue filled
    for _ in range(5):
        d.event("x")
    t = time.monotonic()
    d._job("__prune_snapshots__")
    d.begin_session()
    assert time.monotonic() - t < 0.5 and d.dropped >= 2


def test_pruning_copes_with_files_vanishing(tmp_path, monkeypatch):
    d = datalog.DataLog(CFG, tmp_path)
    (tmp_path / "snapshots" / "a.jpg").write_bytes(b"x")
    real_stat = type(tmp_path).stat

    def flaky(self, *a, **kw):
        if self.name == "a.jpg":
            raise FileNotFoundError(self)
        return real_stat(self, *a, **kw)
    monkeypatch.setattr(type(tmp_path), "stat", flaky)
    d._prune()
    d._prune_snapshots()
    d.close()


def test_stats_on_a_month_of_metrics_fits_a_pi_3(tmp_path):
    """It used to keep every record: a month of metrics took over a gigabyte."""
    import resource

    d = tmp_path / "logs"
    d.mkdir()
    rec = {"v": 1, "ts": 1.8e9, "sid": "s", "type": "metrics", "frames": 900, "fps": 59.5, "target_fps": 60,
           "window_s": 15, "scene": "koi", "frame_ms": {"p50": 16.6, "p95": 18, "p99": 25, "max": 40},
           "work_ms": {"update": 2, "draw": 3, "present": 4}, "sys": {"temp_c": 55, "mem_avail_mb": 2000,
           "rss_mb": 150, "cpu_pct": 60, "throttled": 0}, "camera": {"fps": 15, "inference_hz": 15, "errors": 0},
           "gauges": {"feeding": {"avg": 1, "max": 3}}, "counters": {"ripples": 10}, "input": {"keys": 2}}
    line = json.dumps(rec) + "\n"
    import datetime as dt
    for k in range(10):
        day = (dt.date.today() - dt.timedelta(days=k)).isoformat()
        (d / f"metrics-{day}.jsonl").write_text(line * 5760)
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    s = stats.summarise(d, 10)
    grew_mb = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) / 1024
    assert s["performance"]["windows"] == 57600 and s["play"]["keys"] == 115200
    assert grew_mb < 60, grew_mb


def test_report_rebuilds_public_toml_and_fails_closed(tmp_path, monkeypatch):
    from koipond import report
    import tomllib

    for private in ('alerts.ntfy = "hidden"\nplug.password = "hidden"',
                    '[alerts]\n"ntfy" = "hidden"\n["plug"]\n"host" = "hidden"',
                    'alerts = { ntfy = "hidden" }\nplug = { host = "hidden" }',
                    '[plug]\npassword = """line one\nhidden\nend"""'):
        text = private + '\n[scene]\nplaylist = ["koi", "space"] # hidden\n[radar]\nfloor = [[1, 2]]\n'
        tomllib.loads(text)
        public = report._public_config(text)
        assert "hidden" not in public
        parsed = tomllib.loads(public)
        assert parsed["scene"]["playlist"] == ["koi", "space"]
        assert parsed["radar"]["floor"] == [[1, 2]]
    assert "hidden" not in report._public_config('[plug]\npassword = "hidden')
    monkeypatch.setattr(config, "tomllib", None)
    assert "hidden" not in report._public_config(text)

    p = tmp_path / "events.jsonl"
    p.write_text('{"type":"session_start","config":{"pl\\u0075g":{"password":"hidden"}}}\n'
                 '{"type":"session_start","config":{"alerts":{"ntfy":"hidden"\n')
    assert b"hidden" not in b"".join(report._public_records(p))


def test_a_card_filling_up_while_compressing_leaves_no_broken_part(tmp_path, monkeypatch):
    import gzip as gz_mod
    import shutil

    from koipond import datalog
    dl = datalog.DataLog({"enabled": True}, tmp_path)
    old = tmp_path / "events-2026-01-01.jsonl"
    gz = tmp_path / "events-2026-01-01.jsonl.gz"
    with gz_mod.open(gz, "wt") as f:
        f.write('{"type": "a"}\n')
    old.write_text("".join(f'{{"type": "b", "n": {i}}}\n' for i in range(5000)))
    real = shutil.copyfileobj

    def full(src, dst, *a):
        dst.write(src.read(1000))
        dst.flush()
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(datalog.shutil, "copyfileobj", full)
    dl._compress(old)
    assert old.exists()                                    # kept, to be tried again
    with gz_mod.open(gz, "rt") as f:
        assert f.read() == '{"type": "a"}\n'              # the earlier part still reads, alone
    monkeypatch.setattr(datalog.shutil, "copyfileobj", real)
    dl._compress(old)
    with gz_mod.open(gz, "rt") as f:
        lines = f.read().splitlines()
    assert len(lines) == 5001 and not old.exists()
    dl.close()


def test_a_power_cut_while_compressing_hides_nothing(tmp_path, monkeypatch):
    """Cut off half way (no exception handler runs), then started again: every record reads."""
    import gzip as gz_mod
    import os
    import time as time_mod

    from koipond import datalog

    class PowerCut(BaseException):
        pass

    dl = datalog.DataLog({"enabled": True}, tmp_path)
    old = tmp_path / "events-2026-01-01.jsonl"
    gz = tmp_path / "events-2026-01-01.jsonl.gz"
    old.write_text("".join(f'{{"type": "b", "n": {i}}}\n' for i in range(5000)))
    real = datalog.shutil.copyfileobj

    def cut(src, dst, *a):
        if not isinstance(dst, gz_mod.GzipFile):
            return real(src, dst, *a)
        dst.write(src.read(100000))
        dst.flush()                                         # (some of it on the card)
        raise PowerCut
    monkeypatch.setattr(datalog.shutil, "copyfileobj", cut)
    try:
        dl._compress(old)
    except PowerCut:
        pass
    assert old.exists()
    for left in tmp_path.glob(".compressing-*"):
        os.utime(left, (time_mod.time() - 7200,) * 2)
    monkeypatch.setattr(datalog.shutil, "copyfileobj", real)
    dl._maintain()
    with gz_mod.open(gz, "rt") as f:
        assert len(f.read().splitlines()) == 5000
    assert not old.exists() and not list(tmp_path.glob(".compressing-*"))
    from koipond import stats
    assert sum(1 for _ in stats.iter_records(tmp_path, 100000, streams=("events",))) == 5000
    dl.close()
