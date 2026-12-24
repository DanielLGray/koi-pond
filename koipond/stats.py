"""Summarise the pond's logs:  koi-pond stats [--days 7] [--json]

Reads the JSONL files written by datalog.py. It only needs the standard library, so it
runs on the Pi or on any computer you copy a report to.
"""
from __future__ import annotations

import gzip
import json
import statistics
import time
import zlib
from array import array
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

THROTTLE_BITS = {
    0: "under-voltage now", 1: "CPU frequency capped now", 2: "throttled now", 3: "soft temperature limit now",
    16: "under-voltage occurred", 17: "CPU frequency capped occurred", 18: "throttling occurred",
    19: "soft temperature limit occurred",
}
COCO_NAMES = {0: "person", 1: "bicycle", 2: "car", 15: "bird", 16: "cat", 17: "dog", 18: "horse",
              33: "frisbee", 36: "sports ball", 87: "teddy bear", -1: "motion"}


def class_name(c):
    return COCO_NAMES.get(c, f"class {c}")


_NUMBERS = {"ts", "runtime_s", "dwell_s", "calm_s", "max_feeding", "max_speed", "distance_px", "frames", "fps",
            "target_fps", "window_s", "slow_frames", "seconds", "presses", "size_med", "size_lo", "size_hi",
            "size_n", "rms_error_px", "dots_seen", "contrast", "adult_threshold", "old", "new", "temp", "ms",
            "fails", "samples", "size", "threshold", "r", "cls", "code"}
_TABLES = {"sys", "camera", "frame_ms", "work_ms", "input", "log", "config", "calibration", "gauges", "counters",
           "rest"}
_TEXT = {"type", "level", "msg", "logger", "scene", "reason", "kind", "mode", "what", "place", "error", "status",
         "pond"}


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf")


def clean(r):
    """Drop fields with the wrong type, so one odd record (an old version, a damaged disk, an edit by
    hand) can't stop the whole summary. Returns None if it isn't a record at all."""
    if not isinstance(r, dict) or not isinstance(r.get("type"), str):
        return None
    for k in list(r):
        v = r[k]
        if (k in _NUMBERS and not _num(v)) or (k in _TABLES and not isinstance(v, dict)) or \
                (k in _TEXT and not isinstance(v, str)) or (k == "sid" and not isinstance(v, str)):
            del r[k]
    if "ts" in r and not 0 <= r["ts"] < 1e10:     # (a damaged one: the clock functions can't take it)
        del r["ts"]
    for k in ("frame_ms", "work_ms", "log", "input", "sys", "camera", "counters", "rest"):
        if k in r:   # tables of numbers (plus the camera's status words and the under-voltage flag)
            r[k] = {kk: vv for kk, vv in r[k].items()
                    if _num(vv) or (kk == "status" and isinstance(vv, str)) or (kk == "undervolt" and isinstance(vv, bool))}
    if "gauges" in r:
        r["gauges"] = {kk: vv for kk, vv in r["gauges"].items()
                       if isinstance(vv, dict) and _num(vv.get("avg")) and _num(vv.get("max"))}
    if not isinstance(r.get("kinds_seen", []), list):
        del r["kinds_seen"]
    if not isinstance(r.get("det", []), list):
        del r["det"]
    elif "det" in r:
        r["det"] = [d for d in r["det"] if isinstance(d, dict)]
    return r


def iter_records(log_dir, days, streams=None):
    """Yield (stream, record) from the last `days` days of logs, oldest file first."""
    since = (date.today() - timedelta(days=max(1, days) - 1)).isoformat()
    bad = 0
    for p in sorted(Path(log_dir).glob("*-????-??-??.jsonl*")):
        stream, rest = p.name.split("-", 1)
        if streams is not None and (stream not in streams or p.is_symlink() or not p.is_file() or
                                    rest[10:] not in (".jsonl", ".jsonl.gz")):
            continue
        if rest[:10] < since or (streams is not None and rest[:10] > date.today().isoformat()):
            continue
        opener = gzip.open if p.name.endswith(".gz") else open
        try:
            with opener(p, "rt", encoding="utf-8", errors="replace") as f:
                for line in f:
                    try:
                        r = clean(json.loads(line))
                    except (ValueError, RecursionError):
                        r = None  # a half-written last line after a power cut
                    if r is None:
                        bad += 1
                    else:
                        yield stream, r
        except (OSError, EOFError, zlib.error):   # a .gz cut short or damaged
            continue


class _Metrics:
    """The metrics windows, boiled down as they're read. Keeping the records themselves took
    over a gigabyte for a month of logs - more than a Pi 3 has, with the pond running alongside."""

    def __init__(self):
        self.n = 0
        self.fps = array("d")
        self.target = 0
        self.frames = 0
        self.slow = 0
        self.p95 = array("d")
        self.frame_max = None
        self.work = {k: array("d") for k in ("update", "draw", "present")}
        self.throttled = 0
        self.temps = array("d")
        self.undervolt = False
        self.mem_min = None
        self.rss_max = None
        self.cpu = array("d")
        self.sys_cpu = array("d")
        self.wifi = array("d")
        self.sd_mb = 0.0
        self.sd_s = 0.0          # seconds covered by the SD write counts
        self.log_errors = 0
        self.log_dropped = 0
        self.cam_fps = array("d")
        self.cam_hz = array("d")
        self.cam_errors = 0
        self.scene_s = Counter()
        self.play = Counter()
        self.rest = Counter()

    def add(self, m):
        self.n += 1
        frames = m.get("frames", 0) if _num(m.get("frames")) else 0
        self.frames += frames
        if frames and _num(m.get("fps")):
            self.fps.append(m["fps"])
        if _num(m.get("target_fps")):
            self.target = max(self.target, m["target_fps"])
        if _num(m.get("slow_frames")):
            self.slow += m["slow_frames"]
        fm = m.get("frame_ms") or {}
        if _num(fm.get("p95")):
            self.p95.append(fm["p95"])
        if _num(fm.get("max")):
            self.frame_max = fm["max"] if self.frame_max is None else max(self.frame_max, fm["max"])
        wm = m.get("work_ms") or {}
        for k, a in self.work.items():
            if _num(wm.get(k)):
                a.append(wm[k])
        s = m.get("sys") or {}
        if _num(s.get("throttled")):
            self.throttled |= int(s["throttled"])
        if _num(s.get("temp_c")):
            self.temps.append(s["temp_c"])
        self.undervolt = self.undervolt or bool(s.get("undervolt"))
        if _num(s.get("mem_avail_mb")):
            self.mem_min = s["mem_avail_mb"] if self.mem_min is None else min(self.mem_min, s["mem_avail_mb"])
        if _num(s.get("rss_mb")):
            self.rss_max = s["rss_mb"] if self.rss_max is None else max(self.rss_max, s["rss_mb"])
        if _num(s.get("cpu_pct")):
            self.cpu.append(s["cpu_pct"])
        if _num(s.get("sys_cpu_pct")):
            self.sys_cpu.append(s["sys_cpu_pct"])
        if _num(s.get("wifi_dbm")):
            self.wifi.append(s["wifi_dbm"])
        if _num(s.get("sd_write_mb")) and _num(m.get("window_s")):
            self.sd_mb += s["sd_write_mb"]
            self.sd_s += m["window_s"]
        lg = m.get("log") or {}
        self.log_errors = max(self.log_errors, lg.get("write_errors", 0) if _num(lg.get("write_errors")) else 0)
        self.log_dropped = max(self.log_dropped, lg.get("dropped", 0) if _num(lg.get("dropped")) else 0)
        c = m.get("camera") or {}
        if _num(c.get("fps")) and c["fps"]:
            self.cam_fps.append(c["fps"])
        if _num(c.get("inference_hz")) and c["inference_hz"]:
            self.cam_hz.append(c["inference_hz"])
        if _num(c.get("errors")):
            self.cam_errors += c["errors"]
        if _num(m.get("window_s")):   # (time the scene was actually showing: not the dark hours)
            rs = m.get("rest") or {}
            dark = sum(rs.get(k, 0) for k in ("night", "projector_off") if _num(rs.get(k, 0)))
            self.scene_s[m.get("scene", "koi") if isinstance(m.get("scene", "koi"), str) else "?"] += \
                max(0.0, m["window_s"] - dark)
        self.play.update(m.get("input") or {})
        self.rest.update({k: v for k, v in (m.get("rest") or {}).items() if v > 0})


def _median(xs):
    return round(statistics.median(xs), 2) if xs else None


def _pct(n, d):
    return round(100.0 * n / d, 1) if d else None


def summarise(log_dir, days=7):
    first = last = None
    sessions = {}
    unclean = 0
    no_display = 0
    snapshots = 0
    calibrations = []
    visitors = []
    warnings = Counter()
    cam_status = Counter()
    fps_changes = []
    camera_exits = 0
    camera_stalls = 0
    metrics = _Metrics()
    # Scores are counted in 0.01-wide bins, not kept one by one: a study logs millions of them
    det = defaultdict(lambda: {"n": 0, "used": 0, "bins": Counter()})
    det_records = 0
    config = {}
    mashes, mouse_sessions, modes, lessons, weather = [], [], [], [], []
    light = defaultdict(lambda: array("d"))   # hour of the day -> the camera's lux readings
    devices = []
    checks, knocks, dnn_ms = [], [], []       # alignment checks, camera knocks, IMX500 network time
    extras = Counter()                          # phone page, calm mode, keystone, lidar

    for stream, r in iter_records(log_dir, days):
        ts = r.get("ts")
        if ts:
            first = ts if first is None else min(first, ts)
            last = ts if last is None else max(last, ts)
        t = r.get("type")
        sid = r.get("sid")
        if stream == "events":
            if t == "session_start":
                sessions.setdefault(sid, {})["start"] = r
                config = r.get("config") or config
            elif t == "session_end":
                sessions.setdefault(sid, {})["end"] = r
            elif t == "previous_session_unclean":
                unclean += 1
            elif t == "visitor":
                visitors.append(r)
            elif t == "log":
                warnings[(r.get("level"), (r.get("msg") or "")[:140])] += 1
            elif t == "camera_status":
                cam_status[str(r.get("status")).split(":")[0]] += 1
            elif t == "calibration":
                calibrations.append(r)
            elif t == "no_display" or (t == "projector" and r.get("on") is False):
                no_display += 1
            elif t == "snapshot":
                snapshots += 1
            elif t == "fps_change":
                fps_changes.append(r)
            elif t == "input_devices":
                devices.append(r)
            elif t == "camera_process_exit":
                camera_exits += 1
            elif t == "camera_stall":
                camera_stalls += 1
            elif t == "mash":
                mashes.append(r)
            elif t == "mouse":
                mouse_sessions.append(r)
            elif t == "mode":
                modes.append(r)
            elif t == "teach":
                lessons.append(r)
            elif t == "weather":
                weather.append(r)
            elif t == "align_check":
                checks.append(r)
            elif t == "camera_moved":
                knocks.append(r)
            elif t == "phone":
                extras["phone_actions"] += 1
            elif t == "calm_mode" and r.get("on"):
                extras["calm_starts"] += 1
            elif t == "keystone" and r.get("what") == "done":
                extras["keystone_changes"] += 1
            elif t == "lidar_mapped":
                extras["lidar_mapped"] += 1
        elif stream == "metrics":
            metrics.add(r)
            lg = r.get("lag")
            if isinstance(lg, dict) and _num(lg.get("ahead_ms")):
                extras["lag_n"] += 1
                extras["ahead_ms_sum"] += lg["ahead_ms"]
            gl = r.get("glare")
            if isinstance(gl, dict):
                extras["glare_metrics"] += 1
                extras["glare_busy"] += bool(gl.get("patches"))
                extras["glare_off"] += not gl.get("on", True)
            if r.get("calm") and _num(r.get("window_s")):
                extras["calm_s"] += r["window_s"]
        elif stream == "camera":
            if r.get("type") == "light" and _num(r.get("lux")) and _num(r.get("ts")):
                light[time.localtime(r["ts"]).tm_hour].append(r["lux"])
            elif r.get("type") == "kpi" and _num(r.get("dnn_ms")):
                dnn_ms.append(r["dnn_ms"])
        elif stream == "detections":
            det_records += 1
            for d in r.get("det", []):
                cls = d.get("c")
                c = det[cls if isinstance(cls, (int, str)) and not isinstance(cls, bool) else "?"]
                c["n"] += 1
                c["used"] += bool(d.get("use"))
                if _num(d.get("s")):
                    c["bins"][max(0, min(100, int(d["s"] * 100 + 1e-9)))] += 1

    out = {"period": {"days": days, "from": _iso(first), "to": _iso(last)}}

    # Sessions
    ends = [s["end"] for s in sessions.values() if "end" in s]
    starts = [s["start"] for s in sessions.values() if "start" in s]
    out["sessions"] = {
        "count": len(starts),
        "runtime_h": round(sum(e.get("runtime_s", 0) for e in ends) / 3600, 1),
        "end_reasons": dict(Counter(e.get("reason") for e in ends)),
        "unclean_shutdowns": unclean,
        "versions": sorted({f"{s.get('version')} ({s.get('commit')})" for s in starts}),
        "no_display_events": no_display,
        "snapshots": snapshots,
    }

    # Performance + health
    M = metrics
    fps = list(M.fps)
    target = M.target
    throttled = M.throttled
    out["performance"] = {
        "windows": M.n,
        "target_fps": target,
        "fps_median": _median(fps),
        "fps_worst_10pct": round(sorted(fps)[len(fps) // 10], 1) if fps else None,
        "below_90pct_of_target_pct": _pct(sum(1 for f in fps if f < 0.9 * target), len(fps)) if target else None,
        "frame_p95_ms_median": _median(list(M.p95)),
        "frame_max_ms": M.frame_max,
        "slow_frames_pct": _pct(M.slow, M.frames),
        "work_ms_median": {k: _median(list(a)) for k, a in M.work.items()},
        "fps_drops": sum(1 for f in fps_changes if f.get("new", 0) < f.get("old", 0)),
        "fps_drops_by_scene": dict(Counter(f.get("scene") for f in fps_changes if f.get("new", 0) < f.get("old", 0))),
    }
    out["rest"] = {k: round(v / 3600, 1) for k, v in M.rest.most_common()}
    by_hour = {h: round(statistics.median(v), 1) for h, v in sorted(light.items()) if v}
    out["light"] = {"lux_median_by_hour": by_hour,
                    "brightest_hour": max(by_hour, key=by_hour.get) if by_hour else None,
                    "darkest_hour": min(by_hour, key=by_hour.get) if by_hour else None}
    gone = Counter(d for r in devices for d in (r.get("removed") or []) if isinstance(d, str))
    out["input_devices"] = {"changes": len(devices), "dropped_out": dict(gone.most_common(5))}
    from . import study as study_mod

    out["study"] = study_mod.describe(study_mod.read(Path(log_dir).parent))
    temps = list(M.temps)
    out["health"] = {
        "temp_c_median": _median(temps),
        "temp_c_max": max(temps) if temps else None,
        "throttle_flags": [v for b, v in THROTTLE_BITS.items() if throttled >> b & 1],
        "undervolt_seen": M.undervolt or bool(throttled & (1 | 1 << 16)),
        "mem_avail_mb_min": M.mem_min,
        "rss_mb_max": M.rss_max,
        "cpu_pct_median": _median(list(M.cpu)),
        "system_cpu_pct_median": _median(list(M.sys_cpu)),
        "sd_written_mb_per_day": round(M.sd_mb * 86400 / M.sd_s, 1) if M.sd_s >= 3600 else None,
        "wifi_dbm_median": _median(list(M.wifi)),
        "input_device_changes": len(devices),
        "log_write_errors": M.log_errors,
        "log_dropped": M.log_dropped,
    }
    out["camera"] = {
        "status_changes": dict(cam_status),
        "fps_median": _median(list(M.cam_fps)),
        "inference_hz_median": _median(list(M.cam_hz)),
        "errors": M.cam_errors,
        "process_restarts": camera_exits,
        "stalls": camera_stalls,
        "calibrations": [{"ok": c.get("ok"), "rms_error_px": c.get("rms_error_px"), "dots_seen": c.get("dots_seen"),
                          "at": _iso(c.get("ts"))} for c in calibrations[-3:]],
        "network_ms_median": _median(dnn_ms),
    }
    # Staying lined up (aligncheck.py, camera.ShiftWatch)
    done = [c for c in checks if not c.get("aborted")]
    errs = [c["error_px"] for c in done if _num(c.get("error_px"))]
    out["alignment"] = {
        "checks": len(done), "stopped_by_someone": sum(1 for c in checks if c.get("aborted")),
        "realigned": sum(1 for c in done if c.get("moved")),
        "failed": sum(1 for c in done if not c.get("ok")),
        "error_px_median": _median(errs),
        "last": ({"at": _iso(done[-1].get("ts")), "ok": done[-1].get("ok"), "moved": done[-1].get("moved"),
                  "error_px": done[-1].get("error_px"), "why": done[-1].get("why")} if done else None),
        "camera_knocks": len(knocks),
        "projector_lag_ms": _median([c["display_lag_ms"] for c in done if _num(c.get("display_lag_ms"))]),
    }
    out["extras"] = {
        "drawn_ahead_ms_mean": round(extras["ahead_ms_sum"] / extras["lag_n"], 1) if extras["lag_n"] else None,
        "glare_shield_active_pct": _pct(extras["glare_busy"], extras["glare_metrics"]) if extras["glare_metrics"] else None,
        "glare_shield_off": bool(extras["glare_off"]) and extras["glare_off"] == extras["glare_metrics"],
        "calm_hours": round(extras["calm_s"] / 3600, 1), "calm_starts": extras["calm_starts"],
        "phone_actions": extras["phone_actions"], "keystone_changes": extras["keystone_changes"],
        "lidar_mapped": extras["lidar_mapped"],
    }

    # Time and visitors per scene
    scenes = {}
    for name, secs in M.scene_s.items():
        scenes.setdefault(name, {"hours": 0.0, "visitors": 0})["hours"] += secs / 3600
    for v in visitors:
        scenes.setdefault(v.get("scene", "koi"), {"hours": 0.0, "visitors": 0})["visitors"] += 1
    out["scenes"] = {k: {"hours": round(v["hours"], 2), "visitors": v["visitors"]} for k, v in scenes.items()}

    # Visitors (people who walked through while the floor was dark, at night or with the projector
    # off, are counted apart: there was nothing for them to play with)
    dark = [v for v in visitors if v.get("pond") in ("night", "projector_off")]
    visitors = [v for v in visitors if v.get("pond") not in ("night", "projector_off")]
    dwell = [v.get("dwell_s", 0) for v in visitors]
    calm = [v for v in visitors if v.get("calm_s", 0) > 0]
    n_days = max(1, len({_iso(v["ts"])[:10] for v in visitors if v.get("ts")}))
    out["visitors"] = {
        "count": len(visitors),
        "per_active_day": round(len(visitors) / n_days, 1) if visitors else 0,
        "dwell_s_median": _median(dwell),
        "very_short_pct": _pct(sum(1 for d in dwell if d < 1.5), len(dwell)),
        "stood_still_pct": _pct(len(calm), len(visitors)),
        "koi_came_pct_of_still": _pct(sum(1 for v in calm if v.get("max_feeding", 0) > 0), len(calm)),
        "koi_per_still_visitor_median": _median([v.get("max_feeding", 0) for v in calm]),
        "while_dark": len(dark),
    }

    # Detections
    config = {k: v for k, v in config.items() if isinstance(v, dict)}   # only its tables are used
    thr = config.get("camera", {}).get("threshold", 0.4)
    thr = float(thr) if _num(thr) else 0.4
    by_class = {}
    for c, d in sorted(det.items(), key=lambda kv: -kv[1]["n"]):
        bins = d["bins"]
        by_class[class_name(c)] = {
            "n": d["n"], "used": d["used"], "score_median": _bin_median(bins),
            "hist": _hist(bins),
            "near_miss": sum(k for b, k in bins.items() if thr - 0.15 - 1e-9 <= b / 100 < thr - 1e-9),
        }
    out["detections"] = {"records": det_records, "threshold": thr, "by_class": by_class}

    # Playing: keyboard and mouse
    play = M.play
    out["play"] = {**dict(play), "mash_sessions": len(mashes),
                   "longest_mash_s": max((m.get("seconds", 0) for m in mashes), default=0),
                   "mouse_sessions": len(mouse_sessions)}

    # Kids and grown-ups
    humans = [v for v in visitors + dark if v.get("cls") in (0, -1)]   # (sizes are good in the dark too)
    sized = [v["size_med"] for v in humans if v.get("size_med") and v.get("size_n", 0) >= 6]
    thr_now = next((st.get("adult_threshold") for st in reversed(starts) if st.get("adult_threshold")), None)
    out["people"] = {
        "adults": sum(1 for v in humans if v.get("kind") == "adult"),
        "kids": sum(1 for v in humans if v.get("kind") == "kid"),
        "unknown": sum(1 for v in humans if not v.get("kind")),
        "both_kinds": sum(1 for v in humans if len(v.get("kinds_seen") or []) > 1),
        "sizes": len(sized), "size_hist": _size_hist(sized), "threshold": thr_now,
        "mode": next((st.get("people_mode") for st in reversed(starts) if st.get("people_mode")), "auto"),
        "split": split_sizes(sized), "mode_changes": [m.get("mode") for m in modes][-5:],
        "lessons": [{k: x.get(k) for k in ("what", "ok", "size", "threshold", "samples", "error")} for x in lessons[-4:]],
    }
    ok = [x for x in weather if x.get("ok")]
    bad = [x for x in weather if not x.get("ok")]
    out["weather"] = {"fetched": len(ok), "failed": len(bad), "last_error": bad[-1].get("error") if bad else None,
                      "place": ok[-1].get("place") if ok else None}
    out["warnings"] = [{"level": k[0], "msg": k[1], "count": n} for k, n in warnings.most_common(10)]
    out["calibration_now"] = (starts[-1].get("calibration") if starts else None)
    out["suggestions"] = suggestions(out, config)
    return out


def split_sizes(sizes):
    """Two groups (kids, grown-ups) in the sizes people looked, if the data has them: the split
    that leaves the least spread (in log size) inside each group."""
    import math

    xs = sorted(math.log(s) for s in sizes if s > 0)
    n = len(xs)
    if n < 10:
        return None
    best = None
    for i in range(3, n - 2):
        a, b = xs[:i], xs[i:]
        ma, mb = sum(a) / len(a), sum(b) / len(b)
        cost = sum((x - ma) ** 2 for x in a) + sum((x - mb) ** 2 for x in b)
        if best is None or cost < best[0]:
            best = (cost, i, ma, mb)
    _, i, ma, mb = best
    kid, adult = math.exp(xs[i // 2]), math.exp(xs[i + (n - i) // 2])
    return {"kid": round(kid, 3), "adult": round(adult, 3), "kids_n": i, "adults_n": n - i,
            "separated": mb - ma > math.log(1.5), "threshold": round(math.sqrt(kid * adult), 3)}


def _size_hist(sizes):
    edges = (0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.7)
    out = [0] * (len(edges) + 1)
    for s in sizes:
        out[sum(1 for e in edges if s >= e)] += 1
    return out


def _hist(bins):
    tenths = Counter()
    for b, k in bins.items():
        tenths[min(9, b // 10)] += k
    return {f"{b / 10:.1f}": tenths[b] for b in sorted(tenths)}


def _bin_median(bins):
    n = sum(bins.values())
    if not n:
        return None
    seen = 0
    for b in sorted(bins):
        seen += bins[b]
        if seen * 2 >= n:
            return round(b / 100, 2)
    return None


def _iso(ts):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else None


def suggestions(s, config):
    tips = []
    h, p, v, c = s["health"], s["performance"], s["visitors"], s["camera"]
    if h["undervolt_seen"]:
        tips.append("Under-voltage was detected: use a proper 5 V 2.5 A supply and a short, thick cable.")
    if (h["temp_c_max"] or 0) >= 80 or any("temperature" in f or "throttl" in f for f in h["throttle_flags"]):
        tips.append(f"The Pi got hot (max {h['temp_c_max']} C) and slowed down: add a heatsink or airflow, "
                    "and keep it out of the projector's exhaust.")
    if p["fps_drops"] >= 3:
        worst = max(p["fps_drops_by_scene"].items(), key=lambda kv: kv[1])[0] if p["fps_drops_by_scene"] else "?"
        tips.append(f"The frame rate had to drop {p['fps_drops']} times (most in '{worst}'): set display.fps = 30, "
                    "or check the temperature and power supply below.")
    if c.get("stalls"):
        tips.append(f"The camera hung {c['stalls']} time(s) and was restarted. Often power: use the official "
                    "supply, check 'koi-pond doctor' for under-voltage, and re-seat the ribbon cable.")
    if c.get("process_restarts"):
        tips.append(f"The camera process crashed and was restarted {c['process_restarts']} time(s): re-seat the "
                    "ribbon cable and look at 'koi-pond logs' around those times.")
    if (p["below_90pct_of_target_pct"] or 0) > 20:
        tips.append(f"Below the target frame rate {p['below_90pct_of_target_pct']}% of the time: try "
                    "display.fps = 24, fewer fish, or send 720p (reinstall with KOI_HDMI=1280x720@60).")
    if h["mem_avail_mb_min"] is not None and h["mem_avail_mb_min"] < 60:
        tips.append(f"Free memory dropped to {h['mem_avail_mb_min']} MB: close other programs on the Pi.")
    if s["sessions"]["unclean_shutdowns"]:
        tips.append(f"{s['sessions']['unclean_shutdowns']} session(s) ended without a clean shutdown "
                    "(power cut, crash or out of memory). Check 'koi-pond logs' around those times.")
    if c["errors"]:
        tips.append(f"{c['errors']} camera errors: re-seat the ribbon cable and run 'koi-pond doctor'.")
    if h["log_write_errors"] or h["log_dropped"]:
        tips.append("Some log writes failed or were dropped: is the SD card full or failing? (df -h)")
    person = s["detections"]["by_class"].get("person")
    thr = s["detections"]["threshold"]
    if person and person["n"] >= 50 and person["near_miss"] > 0.3 * person["n"]:
        tips.append(f"{_pct(person['near_miss'], person['n'])}% of person detections scored just under the "
                    f"threshold ({thr}). Try camera.threshold = {max(0.2, round(thr - 0.1, 2))}.")
    if v["count"] >= 20 and (v["very_short_pct"] or 0) > 40:
        tips.append(f"{v['very_short_pct']}% of visitors lasted under 1.5 s: detections are flickering or "
                    "false. Raise camera.threshold a little, or look at 'koi-pond preview'.")
    if s["sessions"]["runtime_h"] >= 2 and v["count"] == 0 and not v.get("while_dark") and \
            (config.get("camera") or {}).get("enabled", True):
        tips.append("No visitors were detected at all: walk under the camera while running "
                    "'koi-pond test-camera', or try camera.detector = \"motion\".")
    if v["count"] >= 10 and v["stood_still_pct"] and (v["koi_came_pct_of_still"] or 0) < 30:
        tips.append("Koi rarely reach people standing still: raise behaviour.curiosity or lower calm_seconds.")
    pe = s.get("people") or {}
    sp = pe.get("split")
    thr_now = pe.get("threshold")
    if pe.get("mode", "auto") != "auto":   # kid/adult forced: the camera's split isn't used
        sp = None
        pe = {}
    if sp and sp["separated"] and thr_now and sp["kids_n"] >= 5 and sp["adults_n"] >= 5 \
            and abs(sp["threshold"] - thr_now) / thr_now > 0.2:
        tips.append(f"People looked like two groups, ~{sp['kid']} (kids?) and ~{sp['adult']} (grown-ups?), but the "
                    f"kid/grown-up line is at {thr_now}. Run 'koi-pond teach adult' and 'koi-pond teach kid', or set "
                    f"people.adult_size = {sp['threshold']}.")
    elif pe.get("sizes", 0) >= 30 and (not pe.get("adults") or not pe.get("kids")) and not pe.get("lessons"):
        tips.append("Everyone was counted as the same kind (all kids or all grown-ups): teach it your room with "
                    "'koi-pond teach adult' then 'koi-pond teach kid'.")
    if pe.get("both_kinds", 0) > 0.2 * max(1, pe.get("adults", 0) + pe.get("kids", 0)) and pe.get("both_kinds", 0) >= 5:
        tips.append(f"{pe['both_kinds']} visitors flipped between kid and grown-up: 'koi-pond teach' would make the "
                    "split clearer.")
    we = s.get("weather") or {}
    if we.get("failed", 0) >= 3 and not we.get("fetched"):
        tips.append(f"The weather badge never got the weather ({we.get('last_error')}). Check the internet "
                    "connection, or set weather.place (try 'koi-pond weather').")
    if (s.get("extras") or {}).get("glare_shield_off"):
        tips.append("The glare shield is off because the calibration doesn't say where the camera is: set "
                    "glare.projector_at to where the projector is (see docs/ROOM.md).")
    al = s.get("alignment") or {}
    if al.get("failed", 0) >= 3 and al["failed"] > al.get("checks", 0) / 2:
        tips.append(f"{al['failed']} of {al['checks']} alignment checks couldn't find the dots: has the camera or "
                    "projector moved a long way, or is the room bright then? Run 'koi-pond calibrate' (or "
                    "'koi-pond setup') with the floor clear.")
    if al.get("realigned", 0) >= 3:
        tips.append(f"The pond realigned itself {al['realigned']} times: something keeps moving. Tighten the "
                    "camera and projector mounts.")
    if (al.get("stopped_by_someone", 0) >= 10 and not al.get("checks")
            and (config.get("align") or {}).get("enabled", True)):
        tips.append("Alignment checks never got to finish: the floor is rarely empty for long. Lower "
                    "align.empty_seconds, or run 'koi-pond align' when the room is free.")
    cal = s.get("calibration_now")
    if s["sessions"]["count"] and not cal:
        tips.append("The camera has never been calibrated: run 'koi-pond calibrate'.")
    elif cal and (cal.get("rms_error_px") or 0) > 8:
        tips.append(f"Calibration error is high ({cal['rms_error_px']} px): run 'koi-pond calibrate' again.")
    if cal and cal.get("contrast") and cal["contrast"] < 6:
        tips.append(f"Measured contrast on the floor is only {cal['contrast']:.0f}:1: dim the room, make the image "
                    "smaller (mount lower or zoom in), or put a light matte mat down. Then 'koi-pond calibrate' again.")
    li = s.get("light") or {}
    lux = li.get("lux_median_by_hour") or {}
    if lux and li.get("brightest_hour") is not None and lux[li["brightest_hour"]] >= 150:
        hb = li["brightest_hour"]
        tips.append(f"The room is brightest around {hb:02d}:00 ({lux[hb]:g} lux to the camera), when the projection "
                    "is hardest to see: a curtain then helps, or pick a bolder scene (trains, race) for that time.")
    if (h.get("wifi_dbm_median") or 0) < -75:
        tips.append(f"The Wi-Fi signal is weak ({h['wifi_dbm_median']} dBm): the weather badge may miss updates.")
    dv = s.get("input_devices") or {}
    if sum((dv.get("dropped_out") or {}).values()) >= 10:
        tips.append("A keyboard or mouse dropped out often (" + ", ".join(dv["dropped_out"]) + "): put the Pi "
                    "where it can see it, or swap the batteries. Bluetooth from inside a metal case is weak.")
    return tips


def format_text(s):
    L = []
    w = L.append
    per, ses, perf, h, cam, vis = (s["period"], s["sessions"], s["performance"], s["health"],
                                    s["camera"], s["visitors"])
    w(f"Koi Pond stats - last {per['days']} day(s): {per['from']} -> {per['to']}")
    w("")
    w(f"Sessions   {ses['count']} started, {ses['runtime_h']} h running, ends: {ses['end_reasons'] or '-'}, "
      f"unclean shutdowns: {ses['unclean_shutdowns']}, projector-off events: {ses['no_display_events']}")
    w(f"           versions: {', '.join(ses['versions']) or '-'}")
    if not perf["windows"]:
        w("Frame rate no metrics yet (logged every datalog.metrics_seconds)")
    else:
        w(f"Frame rate median {perf['fps_median']} (target {perf['target_fps']}), worst 10%: "
          f"{perf['fps_worst_10pct']}, below 90% of target: {perf['below_90pct_of_target_pct']}% of the time")
        w(f"           frame p95 {perf['frame_p95_ms_median']} ms, max {perf['frame_max_ms']} ms, slow frames "
          f"{perf['slow_frames_pct']}%, work ms {perf['work_ms_median']}")
    if s.get("study") and "on until" in s["study"]:
        w(s["study"])
    if s.get("rest"):
        names = {"awake": "awake", "resting": "resting (dimmed)", "night": "night (dark)",
                 "projector_off": "projector off"}
        w("Hours      " + ", ".join(f"{names.get(k, k)} {v} h" for k, v in s["rest"].items()))
    w(f"Health     temp median {h['temp_c_median']} C / max {h['temp_c_max']} C, throttling: "
      f"{', '.join(h['throttle_flags']) or 'none'}, min free RAM {h['mem_avail_mb_min']} MB, "
      f"process RSS max {h['rss_mb_max']} MB, CPU {h['cpu_pct_median']}%"
      + (f" (whole Pi {h['system_cpu_pct_median']}%)" if h.get("system_cpu_pct_median") is not None else ""))
    extra = []
    if h.get("sd_written_mb_per_day") is not None:
        extra.append(f"SD card writes {h['sd_written_mb_per_day']} MB/day")
    if h.get("wifi_dbm_median") is not None:
        extra.append(f"Wi-Fi {h['wifi_dbm_median']} dBm")
    dv = s.get("input_devices") or {}
    if dv.get("changes"):
        extra.append(f"input devices changed {dv['changes']}x (dropped out: {dv['dropped_out'] or '-'})")
    if extra:
        w("           " + ", ".join(extra))
    li = s.get("light") or {}
    if li.get("lux_median_by_hour"):
        w("Light      room light (camera lux) by hour: " + " ".join(f"{h:02d}h {v:g}" for h, v in
                                                            li["lux_median_by_hour"].items())
          + f"; brightest at {li['brightest_hour']:02d}h")
    if perf.get("fps_drops"):
        w(f"           frame rate dropped {perf['fps_drops']} time(s): {perf['fps_drops_by_scene']}")
    w(f"Camera     {cam['fps_median']} fps, {cam['inference_hz_median']} inferences/s, errors {cam['errors']}, "
      f"process restarts {cam['process_restarts']}, hangs {cam.get('stalls', 0)}, "
      f"status changes {cam['status_changes'] or '-'}")
    if cam.get("network_ms_median") is not None:
        w(f"           AI Camera network time {cam['network_ms_median']} ms per picture (median)")
    for cal in cam["calibrations"]:
        w(f"           calibration {cal['at']}: ok={cal['ok']} rms={cal['rms_error_px']} px "
          f"dots={cal['dots_seen']}")
    al = s.get("alignment") or {}
    if al.get("checks") or al.get("camera_knocks") or al.get("stopped_by_someone"):
        last = al.get("last") or {}
        w(f"Alignment  {al['checks']} check(s): {al['realigned']} realigned, {al['failed']} couldn't see the dots, "
          f"{al['stopped_by_someone']} stopped by someone stepping on; typical error {al['error_px_median']} px; "
          f"camera knocked {al['camera_knocks']} time(s)"
          + (f"; last {last['at']}: " + ("realigned" if last.get("moved") else "lined up" if last.get("ok")
                                         else f"failed ({last.get('why')})") if last else ""))
    ex = s.get("extras") or {}
    bits = []
    if al.get("projector_lag_ms") is not None:
        bits.append(f"projector lag {al['projector_lag_ms']} ms")
    if ex.get("drawn_ahead_ms_mean") is not None:
        bits.append(f"people drawn {ex['drawn_ahead_ms_mean']} ms ahead")
    if ex.get("glare_shield_active_pct") is not None:
        bits.append(f"glare shield busy {ex['glare_shield_active_pct']}% of the time"
                    + (" (off: no camera position)" if ex.get("glare_shield_off") else ""))
    if ex.get("calm_hours"):
        bits.append(f"calm mode {ex['calm_hours']} h")
    for key, words in (("phone_actions", "phone page actions"), ("keystone_changes", "keystone changes"),
                       ("lidar_mapped", "lidar mappings learned")):
        if ex.get(key):
            bits.append(f"{ex[key]} {words}")
    if bits:
        w("Extras     " + ", ".join(bits))
    if s.get("scenes"):
        w("Scenes     " + ", ".join(f"{k} {v['hours']} h / {v['visitors']} visitors"
                                   for k, v in sorted(s["scenes"].items(), key=lambda kv: -kv[1]["hours"])))
    w(f"Visitors   {vis['count']} ({vis['per_active_day']}/day"
      + (f"; {vis['while_dark']} more while it was dark" if vis.get("while_dark") else "")
      + f"), median stay {vis['dwell_s_median']} s, "
      f"under 1.5 s: {vis['very_short_pct']}%, stood still: {vis['stood_still_pct']}%, koi came to "
      f"{vis['koi_came_pct_of_still']}% of those (median {vis['koi_per_still_visitor_median']} koi)")
    pl = s.get("play") or {}
    if pl.get("keys") or pl.get("clicks") or pl.get("scrolls") or pl.get("mouse_px"):
        w(f"Play       keys {pl.get('keys', 0)} ({pl.get('keys_dropped', 0)} over the limit), mashing sessions "
          f"{pl['mash_sessions']} (longest {pl['longest_mash_s']} s), clicks {pl.get('clicks', 0)}, right "
          f"{pl.get('right_clicks', 0)}, wheel {pl.get('scrolls', 0)}, mouse sessions {pl['mouse_sessions']}, "
          f"grown-up menu opened {pl.get('admin_opens', 0)}x")
    pe = s.get("people") or {}
    if pe.get("adults") or pe.get("kids") or pe.get("unknown"):
        sp = pe.get("split")
        w(f"People     grown-ups {pe['adults']}, kids {pe['kids']}, not sure {pe['unknown']} (line at "
          f"{pe['threshold']}); sizes {pe['size_hist']}" + (f"; groups ~{sp['kid']} / ~{sp['adult']}" if sp else ""))
        for x in pe.get("lessons") or []:
            w(f"           taught {x['what']}: ok={x['ok']} size={x.get('size')} -> line {x.get('threshold')}")
    we = s.get("weather") or {}
    if we.get("fetched") or we.get("failed"):
        w(f"Weather    fetched {we['fetched']}x ({we.get('place') or '?'}), failed {we['failed']}x"
          + (f" - last error: {we['last_error']}" if we.get("last_error") else ""))
    w(f"Detections {s['detections']['records']} logged frames, threshold {s['detections']['threshold']}")
    for name, d in list(s["detections"]["by_class"].items())[:6]:
        w(f"           {name:<10} n={d['n']:<6} used={d['used']:<6} median score {d['score_median']}  "
          f"just under threshold: {d['near_miss']}  scores {d['hist']}")
    L[:] = [line.replace("None", "-") for line in L]  # tidy missing values (before free-text warnings)
    if s["warnings"]:
        w("Warnings")
        for x in s["warnings"]:
            w(f"           {x['count']:>4} x {x['level']}: {x['msg']}")
    w("")
    if s["suggestions"]:
        w("Suggestions")
        for t in s["suggestions"]:
            w(f"  - {t}")
    else:
        w("No problems spotted.")
    return "\n".join(L)


def main(args):
    from . import config as config_mod

    log_dir = Path(args.logs) if getattr(args, "logs", None) else config_mod.state_dir() / "logs"
    s = summarise(log_dir, args.days)
    print(json.dumps(s, indent=2, default=str) if args.json else format_text(s))
    return 0
