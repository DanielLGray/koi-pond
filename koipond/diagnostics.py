"""Build a new, closed-schema troubleshooting summary. Never serialize input records."""
import argparse
import json
import math
import statistics
import subprocess
from array import array
from collections import Counter, defaultdict
import time
from pathlib import Path

from . import __version__, stats

EVENTS = ("camera_stall", "camera_process_exit", "no_display", "previous_session_unclean", "camera_moved",
          "keystone", "lidar_mapped", "calm_mode", "fusion_tuned", "fusion_drift", "low_camera_relearn",
          "low_camera_mapped", "camera_tuned", "walk", "camera_mistake", "game_level", "favorite")
# What the pond noticed looking after itself (care.py, checkup.py, safety.py): fixed names only
CARE = ("lens_smudged", "lens_blocked", "floor_camera_quiet", "floor_camera_dark", "floor_camera_power",
        "floor_camera_clock", "checkup_ok", "checkup_problems", "learned_rollback", "speaker_playing",
        "speaker_not_connected", "speaker_unavailable")
ALIGN = ("align_ok", "align_realigned", "align_failed", "align_stopped")   # aligncheck.py's checks
SENSORS = ("touch", "hand", "foot", "shake", "noir")
DISAGREE = 0.08   # the two cameras a twelfth of the floor apart on the same people, in a window
GPU_STAGES = ("pull", "analysis", "training", "cycle")
GPU_STATES = ("waiting_for_labels", "waiting_for_dataset", "waiting_for_batch", "missing_environment",
              "retry_delayed", "waiting_for_analysis", "gpu_busy", "low_disk", "out_of_memory")
REPORT_EVENTS = (*EVENTS, *ALIGN, *CARE, "calibration_failed", "setup_failed", "alignment_check_failed", "clock_sync_unconfirmed",
                 "camera_network_stopped")


def number(value, ceiling=1000000):
    return type(value) in (int, float) and 0 <= value <= ceiling


def table(value):
    return value if isinstance(value, dict) else {}


def summarize(records):
    readings = defaultdict(lambda: array("d"))
    flags = Counter()
    stall_days = Counter()      # (are the camera's stalls every day, or one bad night?)
    totals = Counter()          # (the low camera and the AI Camera together, summed over the windows)
    heard = Counter()           # (the microphone: claps, shouts, singing - how many, nothing else)
    fusion_settings = {}        # (and the settings they were using last)
    camera_thresholds = {}      # (the NoIR's tuned thresholds for people, last)
    low_camera_maps = Counter()       # (the low cameras' own maps, last)
    exit_codes = Counter()      # (how camera processes ended: -15 stopped, -9 killed, "not stopped"...)
    windows = active = 0
    mapping = None

    def sample(key, value, limit):
        if number(value, limit):
            readings[key].append(value)

    for stream, row in records:
        kind = row.get("type")
        if stream == "events":
            if kind == "alignment":
                sample("alignment_max_px", row.get("max_px"), 8192)
                if row.get("state") in ("drift", "incomplete"):
                    flags["alignment_check_failed"] += 1
            if kind in EVENTS:
                flags[kind] += 1
            if kind == "camera_stall":
                if number(row.get("ts"), 10**10):
                    stall_days[time.strftime("%Y-%m-%d", time.localtime(row["ts"]))] += 1
                if number(row.get("frames_without_results")) and row["frames_without_results"] > 0:
                    flags["camera_network_stopped"] += 1     # frames kept coming; the AI network didn't
            if kind == "camera_process_exit":
                code = row.get("code")
                if code is None:
                    exit_codes["not stopped"] += 1           # still running after a kill: the driver hung
                elif type(code) is int and -64 <= code <= 255:
                    exit_codes[str(code)] += 1
                sample("camera_process_lived_s", row.get("lived_s"), 10**8)
            if kind == "setup" and row.get("ok") is False and not row.get("skipped"):
                flags["setup_failed"] += 1
            if kind == "calibration" and row.get("ok") is False:
                flags["calibration_failed"] += 1
            if kind == "align_check":
                flags["align_stopped" if row.get("aborted") else "align_realigned" if row.get("moved") is True
                      else "align_ok" if row.get("ok") is True else "align_failed"] += 1
            if kind == "session_start" and row.get("clock_synced") is False:
                flags["clock_sync_unconfirmed"] += 1
            if kind == "lens" and row.get("state") in ("smudged", "blocked"):
                flags["lens_" + row["state"]] += 1
            if kind == "floor_camera" and isinstance(row.get("problems"), list):
                for p in row["problems"]:
                    if p in ("floor_quiet", "floor_dark", "floor_power", "floor_clock"):
                        flags["floor_camera_" + p[6:]] += 1
            if kind == "speaker" and row.get("state") in ("playing", "not connected", "unavailable"):
                flags["speaker_" + row["state"].replace(" ", "_")] += 1
            if kind == "checkup":
                flags["checkup_ok" if row.get("ok") is True else "checkup_problems"] += 1
                if row.get("rolled_back") is True:
                    flags["learned_rollback"] += 1
            continue
        if stream != "metrics" or kind != "metrics":
            continue
        windows += 1
        if type(row.get("mapping_loaded")) is bool:
            mapping = row["mapping_loaded"]
        sys = table(row.get("sys"))
        sample("touch_error_px", table(table(row.get("gauges")).get("touch_error_px")).get("max"), 8192)
        sample("temperature_c", sys.get("temp_c"), 130)
        sample("cpu_percent", sys.get("sys_cpu_pct"), 100)
        sample("available_ram_mb", sys.get("mem_avail_mb"), 1048576)
        bits = sys.get("throttled")
        bits = bits if type(bits) is int and 0 <= bits < 2**32 else 0
        if sys.get("undervolt") is True or bits & 1:
            flags["low_voltage"] += 1
        if bits & 14:
            flags["frequency_or_thermal_limit"] += 1
        if bits & 0xf0000:
            flags["firmware_history_flag"] += 1
        for field in ("dropped", "write_errors"):
            value = table(row.get("log")).get(field)
            if number(value) and value:
                flags["log_" + field] += 1
        if number(row.get("microphone_clips")) and row["microphone_clips"]:
            flags["microphone_clipping_seen"] += 1

        # Radar, light sensor, smart plug: numbers and whether each was heard from - no positions
        for device in ("radar", "light", "plug"):
            info = table(row.get(device))
            if not info:
                continue
            silent = info.get("silent_s")
            poll = info.get("poll_seconds") if device == "plug" else None
            limit = max(30, 2 * poll) if number(poll, 3600) else 30
            if info.get("error") or not number(silent, limit):
                flags[device + "_unavailable"] += 1
            elif device == "light":
                sample("room_lux", info.get("lux"), 200000)
            elif device == "plug":
                sample("projector_watts", info.get("watts"), 5000)
        hearing = table(row.get("hearing"))
        if hearing:             # (the microphone: whether it listened, and how many of each - nothing it heard)
            if hearing.get("state") != "listening":
                flags["microphone_not_listening"] += 1
            for k in ("clap", "shout", "voice"):
                if number(hearing.get(k), 10**6):
                    heard[k] += hearing[k]
        if table(row.get("radar")):
            flags["radar_windows_someone_there"] += table(row.get("radar")).get("present") is True

        cam = table(row.get("camera"))
        for field in ("errors", "dropped_estimate"):
            value = cam.get(field)
            if number(value) and value:
                flags["camera_" + field] += 1
        if cam.get("status") not in ("off", "demo"):
            sample("requested_camera_fps", cam.get("requested_fps"), 240)
            sample("camera_fps", cam.get("fps"), 240)
            sample("inference_hz", cam.get("inference_hz"), 240)
        # (keys are a kind of event, or "kind@source" when a helper names itself: "touch@noir".
        # Only the kind is reported - the closed list below - never the source's name.)
        sensor_flags = set()
        for key, info in table(row.get("sensors")).items():
            name = key.split("@", 1)[0] if isinstance(key, str) else None
            if name not in SENSORS:
                continue
            info = table(info)
            silence = info.get("silent_s")
            recent = number(silence, 3)
            if info.get("timed") is True or recent:
                sample(name + "_to_present_ms", info.get("present_ms"), 5000)
                sample(name + "_to_present_p95_ms", info.get("present_p95_ms"), 5000)
            if not recent:
                if name != "shake" and number(silence) and silence > 3:
                    sensor_flags.add(name + "_silent")
                continue
            for key in ("drift", "throttled"):
                if info.get(key) is True:
                    sensor_flags.add(name + "_" + key)
        flags.update(sensor_flags)
        # The low camera and the AI Camera together (koipond/fusion.py): how far apart they put
        # the same people, as a share of the floor's short side
        fusion = table(row.get("fusion"))
        if number(fusion.get("pairs"), 10**6) and fusion["pairs"] >= 5:
            for key, field in (("fusion_gap_pct", "side_med"), ("fusion_gap_p90_pct", "side_p90")):
                if number(fusion.get(field), 1):
                    sample(key, 100 * fusion[field], 100)
            if number(fusion.get("side_med"), 1) and fusion["side_med"] > DISAGREE and fusion["pairs"] >= 10:
                flags["fusion_disagree"] += 1
        for field in ("pairs", "corrected", "held", "touches", "placed"):
            if number(fusion.get(field), 10**6):
                totals["fusion_" + field] += fusion[field]
        tuned = table(fusion.get("tuned"))
        if tuned:       # (the settings the two cameras were using: the last window's win)
            settings = {k: tuned[k] for k, top in (("side", 1), ("pair", 1), ("hold_s", 60), ("gain", 2))
                        if number(tuned.get(k), top)}
            if type(tuned.get("offset_ms")) is int and -1000 <= tuned["offset_ms"] <= 1000:
                settings["offset_ms"] = tuned["offset_ms"]
            fusion_settings = settings
        ref = table(fusion.get("referee"))
        if ref:         # (the AI Camera's threshold for people, as the NoIR tuned it)
            camera_thresholds = {k: ref[k] for k in ("bright", "dim") if number(ref.get(k), 1)}
        maps = table(fusion.get("maps"))
        if maps:        # (each low camera's own map: what it is, never which camera)
            low_camera_maps = Counter()
            for info in maps.values():
                info = table(info)
                if info.get("map") in ("pond", "learning"):
                    low_camera_maps[info["map"]] += 1
                if info.get("how") in ("walk", "people"):
                    low_camera_maps["from_" + info["how"]] += 1
        if not number(row.get("frames")) or not row["frames"]:
            continue
        active += 1
        sample("render_fps", row.get("fps"), 240)
        sample("target_fps", row.get("target_fps"), 240)
        sample("frame_p95_ms", table(row.get("frame_ms")).get("p95"), 60000)
        for key in ("update", "draw", "present"):
            sample(key + "_ms", table(row.get("work_ms")).get(key), 60000)
        if number(row.get("fps"), 240) and number(row.get("target_fps"), 240):
            if row["fps"] < .85 * row["target_fps"]:
                flags["below_85_percent_target"] += 1

    measures = {}
    for key, values in readings.items():
        values = sorted(values)
        measures[key] = dict(median=round(statistics.median(values), 1),
                             p95=round(values[math.ceil(.95*len(values))-1], 1),
                             min=round(values[0], 1), max=round(values[-1], 1))
    checks = []
    if not windows:
        checks.append("No metrics. Check logging, service health and the selected period.")
    elif not active:
        checks.append("No full-speed frames. Repeat during active projection.")
    if flags["low_voltage"]:
        checks.append("Check Pi power supply and cable under USB load.")
    if flags["frequency_or_thermal_limit"] or measures.get("temperature_c", {}).get("max", 0) >= 80:
        checks.append("Check cooling and power before increasing compute load.")
    if flags["below_85_percent_target"]:
        checks.append("Compare draw, update and present costs. Check resolution and display refresh.")
    if exit_codes["not stopped"]:
        checks.append("A camera process couldn't be stopped (stuck in the camera driver): restart the Pi "
                      "(sudo reboot). If it keeps happening, check the camera cable.")
    if flags["camera_network_stopped"]:
        checks.append("The AI Camera kept sending pictures but its network stopped: update the Pi "
                      "(sudo apt update && sudo apt full-upgrade) for newer IMX500 firmware.")
    elif flags["camera_stall"] or flags["camera_process_exit"] or flags["camera_errors"] or flags["camera_dropped_estimate"]:
        checks.append("Check camera cable, configured FPS, inference rate and CPU load.")
    if flags["clock_sync_unconfirmed"]:
        checks.append("Verify device clock sync before interpreting remote latency.")
    if flags["radar_unavailable"]:
        checks.append("Check the radar's USB serial adapter and wiring (koi-pond devices).")
    if flags["light_unavailable"]:
        checks.append("Check the light sensor wiring and that I2C is on (sudo raspi-config nonint do_i2c 0).")
    if flags["plug_unavailable"]:
        checks.append("Check the smart plug's address and Wi-Fi (koi-pond plug).")
    if any(k.endswith("_drift") for k in flags):
        checks.append("Recheck lighting and refresh the sensor background.")
    if any(k.endswith("_silent") for k in flags):
        checks.append("Check the camera helper, USB connection, SSH relay and clock sync.")
    if any(k.endswith("_throttled") for k in flags):
        checks.append("Check cooling and power on the camera Pi.")
    if abs(fusion_settings.get("offset_ms", 0)) >= 150:
        checks.append(f"The low floor camera's Pi seems about {abs(fusion_settings['offset_ms'])} ms "
                      f"{'ahead of' if fusion_settings['offset_ms'] > 0 else 'behind'} the pond's clock: "
                      "check both are synced (timedatectl).")
    if flags["low_camera_relearn"]:
        checks.append("The NoIR moved (it stopped lining up with the AI Camera), so it's learning where the "
                      "floor is again. Check its mount, then run koi-pond walk to set it up straight away.")
    if flags["fusion_disagree"] >= 3:
        checks.append("The AI Camera and the low floor camera put people in different places. Recalibrate "
                      "(koi-pond calibrate), then set the low camera's map up again (--setup).")
    if flags["lens_smudged"] or flags["lens_blocked"]:
        checks.append("A camera lens looked smudged or covered: wipe both lenses gently with a soft cloth "
                      "(koi-pond checkup says which).")
    if flags["floor_camera_quiet"]:
        checks.append("The floor camera went quiet: check its Pi's power and Wi-Fi, and its service there "
                      "(systemctl --user status koi-noir).")
    if flags["floor_camera_dark"]:
        checks.append("The floor camera's picture was too dark to see feet: check the infrared light.")
    if flags["floor_camera_power"]:
        checks.append("The floor camera's Pi was short of power or too hot: give the infrared light its own supply.")
    if flags["floor_camera_clock"]:
        checks.append("The floor camera's Pi had the wrong time: connect it to the internet (timedatectl).")
    if flags["speaker_not_connected"] >= 3:
        checks.append("The Bluetooth speaker keeps dropping out or isn't there: keep it within a few metres of "
                      "the Pi, and use Ethernet or 5 GHz Wi-Fi on the Pi (Bluetooth shares its radio with 2.4 GHz).")
    if flags["speaker_unavailable"]:
        checks.append("The Bluetooth speaker can't be used: run koi-pond speaker pair again (it installs what's missing).")
    if flags["learned_rollback"]:
        checks.append("The learned settings were put back to an earlier day's after the cameras did worse: "
                      "if it happens again, run koi-pond walk.")
    if flags["setup_failed"] or flags["calibration_failed"]:
        checks.append("Setup or calibration failed. Check focus, floor clearance and camera coverage.")
    if flags["alignment_check_failed"]:
        checks.append("Clear the floor, run koi-pond verify and realign if drift persists.")
    if mapping is False:
        checks.append("The last mapping was a rough fallback. Recalibrate with the floor clear.")
    if flags["align_failed"] >= 3:
        checks.append("Alignment checks keep missing the dots. Recalibrate with the floor clear and the room dim.")
    if flags["align_realigned"] + flags["camera_moved"] >= 3:
        checks.append("The camera or projector keeps moving. Check both mounts are tight.")
    if flags["microphone_not_listening"]:
        checks.append("The microphone wasn't listening for a while: check it's plugged in (arecord -l lists it; "
                      "koi-pond microphone).")
    if flags["microphone_clipping_seen"]:
        checks.append("Check microphone gain and speaker feedback.")
    if flags["log_dropped"] or flags["log_write_errors"]:
        checks.append("Check storage space, SD card health and logging rate.")
    return dict(last_mapping_loaded=mapping, metric_windows=windows, full_speed_windows=active, measurements=measures,
                flagged_windows={k: v for k, v in flags.items() if k not in REPORT_EVENTS},
                events={k: flags[k] for k in REPORT_EVENTS if flags[k]},
                camera_stalls_by_day=dict(sorted(stall_days.items())),
                camera_exits_by_code=dict(sorted(exit_codes.items())),
                fusion=dict(sorted(totals.items())),
                heard=dict(sorted(heard.items())),
                fusion_settings=fusion_settings,
                camera_thresholds=camera_thresholds,
                low_camera_maps=dict(sorted(low_camera_maps.items())),
                suggested_checks=checks)


def calibration(path):
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
            return {"state": "unavailable"}
        data = table(json.loads(path.read_bytes()))
    except (OSError, ValueError, RecursionError):
        return {"state": "unreadable"}
    result = {"state": "file_present"}
    for key, maximum in (("rms_error_px", 5000), ("dots_seen", 12), ("dots_used", 12), ("contrast", 100)):
        if number(data.get(key), maximum):
            result[key] = round(data[key], 1)
    if data.get("adjusted_why") in ("alignment check", "camera moved"):     # (fixed words only)
        result["adjusted_by"] = data["adjusted_why"]
    return result


def gpu_health(folder):
    counts = Counter()
    last = {}
    elapsed = defaultdict(list)
    path = folder / "gpu-health.log"
    try:
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as f:
                f.seek(max(0, path.stat().st_size - 131072))
                for line in f:
                    fields = line.decode("ascii", "replace").split()
                    if len(fields) != 3:
                        continue
                    stage, outcome, seconds = fields
                    if stage not in GPU_STAGES or outcome not in ("ok", "failed", *GPU_STATES):
                        continue
                    if not seconds.isdigit() or len(seconds) > 6:
                        continue
                    counts[stage + "_" + outcome] += 1
                    last[stage] = outcome
                    if outcome == "ok":
                        elapsed[stage].append(int(seconds))
    except OSError:
        pass
    result = dict(recent_stage_counts=dict(counts), last_outcome=last,
                  median_seconds={k: round(statistics.median(v)) for k, v in elapsed.items()})
    try:
        output = subprocess.run(["nvidia-smi", "-i", "0", "--query-gpu=temperature.gpu,utilization.gpu,"
                                 "memory.used,memory.total", "--format=csv,noheader,nounits"],
                                capture_output=True, timeout=4, check=True).stdout
        values = [int(v) for v in output.split(b",")]
        if len(values) == 4 and all(number(v, lim) for v, lim in zip(values, (130, 100, 1048576, 1048576))):
            result["gpu0_now"] = dict(zip(("temp_c", "busy_percent", "vram_used_mib", "vram_total_mib"), values))
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    from .live import gpu_fields, read
    progress = gpu_fields(read(folder / "gpu-progress.json", 86400))
    if progress:
        result["training_status"] = progress
    checks = []
    if last.get("training") == "out_of_memory":
        checks.append("CUDA ran out of memory even at batch size one. Check other GPU jobs and peak usage.")
    if last.get("training") == "low_disk":
        checks.append("Free space on the training PC. Review archived candidates.")
    if not counts:
        checks.append("No recent job records. Confirm the timer is installed and the data folder is correct.")
    if last.get("pull") == "failed":
        checks.append("Check SSH key access, rsync and Pi log permissions before debugging CUDA.")
    if last.get("analysis") == "missing_environment":
        checks.append("Run GPU setup and check the Python environment used by the timer.")
    if "retry_delayed" in last.values():
        checks.append("Repeated failures delayed the next GPU attempt. Check the last error in the timer logs.")
    if "gpu0_now" not in result:
        checks.append("GPU telemetry unavailable. Verify nvidia-smi and driver access on the Linux PC.")
    if last.get("training") == "waiting_for_labels":
        checks.append("Training needs confident person labels in both splits. Collect examples across hours.")
    if last.get("training") == "failed":
        checks.append("Check for confident labels in both splits, then GPU memory and CUDA support.")
    if last.get("training") in ("waiting_for_dataset", "waiting_for_batch"):
        checks.append("Training is waiting for enough eligible frames. This is an expected idle state.")
    if "gpu_busy" in last.values():
        checks.append("GPU work is giving way to another program (Adstrip, a game). Expected; see gpushare.py.")
    result["suggested_checks"] = checks
    return result


def export(logs, days, gpu=None):
    records = stats.iter_records(logs, days, streams=("metrics", "events"))
    report = dict(schema="koi-diagnostics-v1", reporter_version=__version__, requested_days=days,
                  pi=summarize(records), calibration=calibration(logs.parent / "calibration.json"))
    if gpu is not None:
        report["linux"] = gpu_health(gpu)
    return json.dumps(report, allow_nan=False, indent=2, sort_keys=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("data", type=Path, help="Linux data folder populated by pull.sh")
    parser.add_argument("--days", type=int, default=7, choices=range(1, 31))
    args = parser.parse_args()
    print(export(args.data / "logs", args.days, args.data))
