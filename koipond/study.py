"""Study mode: log much more for a while, to tune the pond from real use.

  koi-pond study 14            two weeks of detailed logs (no pictures)
  koi-pond study 14 --pictures and small grey camera pictures (+ what the projector showed)
  koi-pond study off           back to normal now
  koi-pond report              bundle it into one file (under 25 MB) to share

While it's on:
  * camera detections 10 times a second (not 2), down to weak ones (score 0.10)
  * metrics every 5 s instead of 15
  * each visitor's path across the floor goes into their visitor record
  * with --pictures: a camera picture (and the projected frame) when someone arrives, at most
    every 2 minutes, plus one every 5 minutes (even with nobody seen: that's how the GPU check
    finds the people the camera missed outright)
  * the logs may use up to 10% of the SD card (1-20 GB; about 12 GB on a 128 GB card), and that
    stays allowed for 30 days after the study ends, so there's time to make the report

It switches itself off at the end. Nothing leaves the Pi unless you send the report.
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

FILE = "study.json"           # in the state folder
KEEP_AFTER_DAYS = 30          # the bigger log allowance lasts this long after the study ends


def read(state):
    """The study settings ({"started", "until", "pictures"}), or None. Includes ended studies."""
    try:
        st = json.loads((Path(state) / FILE).read_text())
        if isinstance(st, dict) and isinstance(st.get("until"), (int, float)):
            return st
    except (OSError, ValueError):
        pass
    return None


def active(state, now=None):
    st = read(state)
    now = time.time() if now is None else now
    # (no check against "started": a Pi that rebooted soon after a study began can wake with a
    # clock from before it, and the study would be skipped for that whole run)
    return st if st and now < st["until"] else None


def start(state, days, pictures, now=None):
    now = time.time() if now is None else now
    days = float(days)
    if not 1 <= days <= 60:
        raise ValueError("a study lasts 1 to 60 days")
    st = {"started": now, "until": now + days * 86400, "pictures": bool(pictures), "days": days}
    _write(state, st)
    return st


def stop(state, now=None):
    """End it now (the data stays, with the bigger allowance for KEEP_AFTER_DAYS)."""
    st = read(state)
    if st and st["until"] > (time.time() if now is None else now):
        st["until"] = time.time() if now is None else now
        _write(state, st)
    return st


def _write(state, st):
    p = Path(state) / FILE
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st))
    tmp.replace(p)


def budget_mb(log_dir):
    """10% of the SD card, 1 GB to 20 GB."""
    try:
        total = shutil.disk_usage(Path(log_dir).parent if not Path(log_dir).exists() else log_dir).total
    except OSError:
        return 1000.0
    return max(1000.0, min(20000.0, 0.10 * total / 2**20))


def apply(cfg, state, log_dir, now=None):
    """Turn the logging up in cfg if a study is on (returns it), and keep the bigger allowance for a
    while after one ended so the data is still there for the report."""
    now = time.time() if now is None else now
    st = read(state)
    if not st:
        return None
    lc = cfg["datalog"]
    if now < st["until"] + KEEP_AFTER_DAYS * 86400:
        if float(lc.get("max_mb") or 0) <= 0:
            lc["max_mb"] = budget_mb(log_dir)
        # and its pictures: otherwise the next snapshot after the study (koi-pond snapshot) would
        # prune them down to the usual 300 before they're copied or reported
        if st.get("pictures"):
            lc["snapshot_keep"] = max(int(lc.get("snapshot_keep", 300)), 20000)
    if not now < st["until"]:
        return None
    lc["study_until"] = st["until"]  # also enforced by the separate camera process
    lc["detections_hz"] = 10.0
    lc["detection_floor"] = 0.10
    lc["metrics_seconds"] = 5
    if st.get("pictures"):
        lc["snapshots"] = True
        lc["snapshot_minutes"] = 5.0
        lc["snapshot_keep"] = max(int(lc.get("snapshot_keep", 300)), 20000)
        lc["snapshot_always"] = True     # every 5 minutes even with nobody seen: what does it miss?
    return st


def describe(st, now=None):
    now = time.time() if now is None else now
    if not st:
        return "Study mode: off"
    end = time.strftime("%a %d %b %H:%M", time.localtime(st["until"]))
    if now < st["until"]:
        left = (st["until"] - now) / 86400
        return (f"Study mode: on until {end} ({left:.1f} days left), "
                + ("with pictures" if st.get("pictures") else "no pictures"))
    return f"Study mode: off (the last one ended {end})"
