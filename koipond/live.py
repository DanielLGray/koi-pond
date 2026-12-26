"""Small local status files on tmpfs, independent of picture studies and the log writer."""
import json
import os
from pathlib import Path
import sys
import time

GPU_STATES = {"analysis", "training", "validating", "ready", "retry_delayed", "failed",
              "waiting_for_analysis", "waiting_for_labels", "waiting_for_dataset",
              "waiting_for_batch", "gpu_busy", "low_disk", "out_of_memory", "copying"}
LIMITS = {"epoch": 10000, "epochs": 10000, "batch": 1024, "eta_s": 604800,
          "peak_allocated_mib": 1048576, "peak_reserved_mib": 1048576,
          "free_mib": 10**10, "candidates": 10**6, "fresh": 10**7, "eligible": 10**7,
          "camera_f1": 1, "candidate_f1": 1, "compared": 10**7}


def gpu_fields(data):
    if not isinstance(data, dict) or not isinstance(data.get("stage"), str) or data["stage"] not in GPU_STATES:
        return {}
    return {"stage": data["stage"], **{k: data[k] for k, maximum in LIMITS.items()
            if type(data.get(k)) in (int, float) and 0 <= data[k] <= maximum}}


def runtime():
    return Path(os.environ.get("RUNTIME_DIRECTORY", "/run/koi-pond").split(":")[0])


def write(path, data):
    from .config import write_private
    try:
        write_private(path, json.dumps(data, allow_nan=False).encode())
        return True
    except (ValueError, OSError):
        return False


def read(path, ttl):
    try:
        if path.is_symlink() or not 0 <= time.time() - path.stat().st_mtime <= ttl or path.stat().st_size > 4096:
            return {}
        raw = json.loads(path.read_bytes())
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def report(*, scenes, rest, status, check, shared, hz, fps, cfg, light, plug, sound,
           sensors, study, now, stamp, mode, ears=None):
    from .datalog import _read
    temp = _read("/sys/class/thermal/thermal_zone0/temp") or ""
    recent = stamp and now - stamp < 1
    if status not in ("ai", "motion", "off", "starting camera", "no picamera2"):
        status = "unavailable"
    if status in ("ai", "motion") and not recent:
        status = "waiting for frames"
    helpers = {}
    if sensors and isinstance(getattr(sensors, "last", None), dict):
        for key, at in sensors.last.items():
            kind = key.split("@")[0]
            if kind == "shake":
                continue
            health = sensors.metrics.get(key, {})
            label = ("silent" if time.time()-at > 3 else "lighting changed" if health.get("drift")
                     else "throttled" if health.get("throttled") else "online")
            if helpers.get(kind, "online") == "online":
                helpers[kind] = label
    power = plug.health(now) if plug else {}
    lighting = light.health(now) if light else {}
    write(runtime() / "live.json", dict(
        scene=scenes.selected, cooldown=max(0, round(scenes.unlock-now, 1)), rest=rest.state,
        mode=mode, fps=round(fps, 1), temperature=round(int(temp)/1000, 1) if temp.lstrip("-").isdigit() else None,
        camera=status, inference_hz=round(max(0, hz), 1), drops=shared.counters["dropped_estimate"],
        confidence=getattr(shared, "confidence", None) if recent else None,
        calibrated=check.mapper.calibrated, alignment=check.result, helpers=helpers,
        audio=cfg["audio"]["enabled"], volume=cfg["audio"]["volume"], sensitivity=cfg["audio"]["sensitivity"],
        mic=bool(sound and now - sound.last < 1), click_next=cfg["input"]["click_next"],
        pictures=bool(cfg["datalog"].get("enabled") and cfg["datalog"]["snapshots"]),
        study=study, watts=None if power.get("error") else power.get("watts"),
        speaker=getattr(getattr(sound, "speaker", None), "state", None),
        hearing=None if ears is None else {"state": ears.state, "level": round(ears.level, 2),
                                           "last": ears.last_event, **ears.total},
        lux=None if lighting.get("error") else lighting.get("lux")))


if __name__ == "__main__":
    try:
        raw = sys.stdin.buffer.read(4097)
        payload = gpu_fields(json.loads(raw)) if len(raw) <= 4096 else {}
    except (ValueError, RecursionError):
        payload = {}
    if not payload or not write(runtime() / "gpu.json", payload):
        raise SystemExit("GPU status unavailable. Check the service user and running pond.")
