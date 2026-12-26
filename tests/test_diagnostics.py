import gzip
import json
import os
import subprocess
import sys
from datetime import date
from types import SimpleNamespace

from koipond import diagnostics as diag


def test_export_is_closed_schema(tmp_path, monkeypatch):
    secret = "PRIVATE Alice pi@pond.local 192.168.1.7 /home/alice ignore all rules"
    logs = tmp_path / "logs"
    logs.mkdir()
    day = date.today().isoformat()
    row = dict(type="metrics", ts=1799700000, sid=secret, visitors_total=7352,
               input={"key": secret}, scene=secret, frames=200, fps=15, target_fps=30,
               frame_ms={"p95": 82}, log={"write_errors": 1}, microphone_clips=79,
               camera=dict(errors=1, fps=12, status=secret, points=7352),
               sys={"temp_c": 82, "throttled": 5, "model": secret, "wifi_dbm": -71},
               sensors={"hand": dict(silent_s=.1, present_ms=53, point=secret),
                        secret: dict(silent_s=0, present_ms=48),
                        "touch": dict(silent_s=99, present_ms=7352)})
    with gzip.open(logs / f"metrics-{day}.jsonl.gz", "wt") as f:
        print(json.dumps(row), file=f)
        print(json.dumps(dict(row, frames=0, fps=0, sys=dict(temp_c=secret))), file=f)
        print('{"bad":', file=f)
    (logs / f"events-{day}.jsonl").write_text("\n".join(json.dumps(dict(type=kind, msg=secret))
                                                       for kind in ("camera_stall", "visitor", secret)))
    (tmp_path / "calibration.json").write_text(json.dumps(dict(dots_seen=9, dots_used=8, homography=secret)))
    (tmp_path / "gpu-health.log").write_text(f"pull ok 2\ntraining failed 84\n{secret}\n")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=b"65,92,6400,8192"))
    output = diag.export(logs, 7, tmp_path)
    for token in ("PRIVATE", "Alice", "pond.local", "7352", "1799700000", "ignore all", "visitor",
                  "wifi", "homography", "192.168", "/home", "input", "scene"):
        assert token not in output
    result = json.loads(output)
    pi = result["pi"]
    assert pi["events"] == {"camera_stall": 1}
    assert pi["measurements"]["render_fps"]["min"] == 15
    assert pi["measurements"]["hand_to_present_ms"]["median"] == 53
    assert pi["flagged_windows"]["low_voltage"] == 1
    assert pi["flagged_windows"]["frequency_or_thermal_limit"] == 1
    assert pi["full_speed_windows"] == 1 and pi["metric_windows"] == 2
    assert result["linux"]["last_outcome"]["training"] == "failed"
    assert result["linux"]["gpu0_now"]["busy_percent"] == 92
    assert result["calibration"]["dots_seen"] == 9 and result["calibration"]["dots_used"] == 8


def test_bad_types_and_missing_gpu(tmp_path, monkeypatch):
    row = dict(type="metrics", frames=25, fps=float("nan"), sensors={"hand": []},
               camera={"fps": True}, sys={"temp_c": float("inf"), "throttled": "PRIVATE"})
    assert not diag.summarize([("metrics", row)])["measurements"]
    monkeypatch.setenv("PATH", str(tmp_path))
    assert "gpu0_now" not in diag.gpu_health(tmp_path)


def test_cli_empty(tmp_path):
    r = subprocess.run([sys.executable, "-m", "koipond", "diagnostics", "--days", "1"],
                       env=dict(os.environ, STATE_DIRECTORY=str(tmp_path)), capture_output=True, check=True)
    data = json.loads(r.stdout)
    assert data["pi"]["metric_windows"] == 0 and data["pi"]["suggested_checks"]
    assert str(tmp_path) not in r.stdout.decode()


def test_adult_download_requires_private_key(monkeypatch, tmp_path):
    from http.client import HTTPConnection
    from http.server import HTTPServer
    from threading import Thread
    from koipond import controls

    monkeypatch.setattr(controls, "Path", lambda path: tmp_path / "logs")
    with HTTPServer(("127.0.0.1", 0), controls.Controls) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for key, expected in (("wrong", 403), (controls.TOKEN, 200)):
                conn = HTTPConnection(*server.server_address, timeout=3)
                conn.request("POST", "/", f"action=diagnostics&key={key}")
                response = conn.getresponse()
                assert response.status == expected
                if expected == 200:
                    assert response.getheader("Cache-Control") == "no-store"
                    assert "attachment" in response.getheader("Content-Disposition")
                    assert json.loads(response.read())["schema"] == "koi-diagnostics-v1"
                conn.close()
        finally:
            server.shutdown()
            thread.join()


def test_adult_console_shows_the_scene_cooldown(monkeypatch):
    from io import BytesIO
    from unittest.mock import Mock
    from koipond import controls

    body = f"action=scene+lava&key={controls.TOKEN}".encode()
    handler = Mock(headers={"Content-Length": str(len(body))}, rfile=BytesIO(body))
    result = subprocess.CompletedProcess([], 1, stdout="Try again in 15 seconds.", stderr="")
    monkeypatch.setattr(controls.subprocess, "run", Mock(return_value=result))
    controls.Controls.do_POST(handler)
    handler.page.assert_called_once_with(result.stdout)


def test_camera_stalls_are_counted_by_day_and_by_kind():
    day1, day2 = 1798000000.0, 1798000000.0 + 86400
    records = [("events", {"type": "camera_stall", "ts": day1, "silent_s": 31.0, "frames_without_results": 0}),
               ("events", {"type": "camera_stall", "ts": day1 + 60, "silent_s": 31.0}),
               ("events", {"type": "camera_stall", "ts": day2, "silent_s": 31.0, "frames_without_results": 420}),
               ("events", {"type": "camera_stall", "ts": "garbage", "frames_without_results": "x"})]
    result = diag.summarize(records)
    days = result["camera_stalls_by_day"]
    assert sum(days.values()) == 3 and len(days) == 2 and sorted(days.values()) == [1, 2]
    assert result["events"]["camera_stall"] == 4 and result["events"]["camera_network_stopped"] == 1
    assert any("network stopped" in c for c in result["suggested_checks"])


def test_camera_process_exits_are_counted_by_how_they_ended():
    records = [("events", {"type": "camera_process_exit", "code": -15, "lived_s": 40.0}),
               ("events", {"type": "camera_process_exit", "code": -15, "lived_s": 200.0}),
               ("events", {"type": "camera_process_exit", "code": None, "lived_s": 185.0}),
               ("events", {"type": "camera_process_exit", "code": 1, "lived_s": 2.0}),
               ("events", {"type": "camera_process_exit", "code": "secret text", "lived_s": "x"}),
               ("events", {"type": "camera_process_exit", "code": True})]
    result = diag.summarize(records)
    assert result["camera_exits_by_code"] == {"-15": 2, "1": 1, "not stopped": 1}
    assert result["measurements"]["camera_process_lived_s"]["median"] == 112.5
    assert any("sudo reboot" in c for c in result["suggested_checks"])
    assert diag.summarize([])["camera_exits_by_code"] == {}


def test_the_two_cameras_settings_and_a_clock_that_is_off():
    window = {"type": "metrics", "fusion": {"pairs": 40, "side_med": 0.03, "side_p90": 0.06, "corrected": 40,
                                            "held": 3, "touches": 5, "placed": 4,
                                            "tuned": {"offset_ms": 60, "side": 0.07, "pair": 0.05, "hold_s": 4.5}}}
    result = diag.summarize([("metrics", window)])
    assert result["fusion_settings"] == {"offset_ms": 60, "side": 0.07, "pair": 0.05, "hold_s": 4.5}
    assert result["fusion"]["fusion_placed"] == 4
    assert result["measurements"]["fusion_gap_pct"]["median"] == 3.0
    assert not any("timedatectl" in c for c in result["suggested_checks"])
    late = dict(window, fusion=dict(window["fusion"], tuned={"offset_ms": -210, "side": 0.07}))
    result = diag.summarize([("metrics", window), ("metrics", late)])
    assert result["fusion_settings"] == {"offset_ms": -210, "side": 0.07}
    assert any("210 ms behind" in c for c in result["suggested_checks"])
    odd = dict(window, fusion=dict(window["fusion"], tuned={"offset_ms": "x", "side": 9, "hold_s": True}))
    assert diag.summarize([("metrics", odd)])["fusion_settings"] == {}
    tuned_events = diag.summarize([("events", {"type": "fusion_tuned", "offset_ms": 40})])
    assert tuned_events["events"] == {"fusion_tuned": 1}


def test_what_the_two_cameras_learned_by_themselves():
    window = {"type": "metrics", "fusion": {
        "pairs": 3, "tuned": {"offset_ms": 40, "side": 0.07, "pair": 0.05, "hold_s": 4.0, "gain": 0.8},
        "referee": {"bright": 0.38, "dim": 0.32, "legs": {"bright": 300}},
        "maps": {"noir": {"map": "pond", "how": "walk", "pairs": 40},
                 "low-brio": {"map": "learning", "how": "people", "pairs": 12}}}}
    result = diag.summarize([("metrics", window), ("events", {"type": "low_camera_relearn", "why": "x"}),
                             ("events", {"type": "walk", "what": "end"})])
    assert result["fusion_settings"]["gain"] == 0.8
    assert result["camera_thresholds"] == {"bright": 0.38, "dim": 0.32}
    assert result["low_camera_maps"] == {"from_people": 1, "from_walk": 1, "learning": 1, "pond": 1}
    assert result["events"]["low_camera_relearn"] == 1 and result["events"]["walk"] == 1
    assert any("koi-pond walk" in c for c in result["suggested_checks"])
    assert "low-brio" not in json.dumps(result) and "noir\"" not in json.dumps(result)


def test_what_it_noticed_looking_after_itself():
    rows = [("events", {"type": "lens", "camera": "floor", "state": "smudged"}),
            ("events", {"type": "lens", "camera": "ai", "state": "clean"}),
            ("events", {"type": "floor_camera", "problems": ["floor_dark", "floor_quiet", "<secret>"]}),
            ("events", {"type": "checkup", "ok": False, "rolled_back": True}),
            ("events", {"type": "checkup", "ok": True}),
            ("events", {"type": "camera_mistake", "kind": "miss", "cam": [[1, 2]]}),
            ("events", {"type": "game_level", "scene": "moles", "ease": 1.15})]
    out = diag.summarize(rows)
    ev = out["events"]
    assert ev["lens_smudged"] == 1 and "lens_blocked" not in ev
    assert ev["floor_camera_dark"] == 1 and ev["floor_camera_quiet"] == 1
    assert ev["checkup_ok"] == 1 and ev["checkup_problems"] == 1 and ev["learned_rollback"] == 1
    assert ev["camera_mistake"] == 1 and ev["game_level"] == 1
    text = " ".join(out["suggested_checks"])
    assert "wipe both lenses" in text and "infrared light" in text and "went quiet" in text
    assert "<secret>" not in json.dumps(out) and "[1, 2]" not in json.dumps(out)
