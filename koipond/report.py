"""Bundle everything needed to diagnose or tune the pond:  koi-pond report

Makes ~/koi-pond-report-<host>-<time>.tar.gz containing the recent logs (the whole study, if
there was one), config, calibration, a stats summary, system info and the service journal.
Camera images are left out unless you pass --with-images. It's kept under 25 MB (--max-mb) so
it can be attached to a chat: if the logs are bigger, detections and pictures are thinned out
evenly, and README.txt inside says so. Nothing is sent anywhere; you choose who gets the file.
"""
from __future__ import annotations

import gzip
import io
import json
import os
import socket
import subprocess
import tarfile
import time
import zlib
from datetime import date, timedelta
from pathlib import Path

from . import __version__, stats, study
from . import config as config_mod

SYSTEM_COMMANDS = [
    "cat /proc/device-tree/model; echo",
    "cat /etc/os-release",
    "uname -a",
    "uptime",
    "free -m",
    "df -h /var/lib /",
    "vcgencmd get_throttled; vcgencmd measure_temp",
    "cat /proc/cmdline",
    "grep -v '^#' /boot/firmware/config.txt 2>/dev/null || grep -v '^#' /boot/config.txt",
    "ls -l /dev/dri; cat /sys/class/drm/*-HDMI-A-*/status",
    "timeout 20 rpicam-hello --list-cameras",
    "dpkg-query -W python3-picamera2 imx500-all imx500-models python3-pygame python3-numpy 'libcamera0*' 'rpicam-apps*'",
    "systemctl status koi-pond --no-pager",
    "journalctl -k -b --no-pager 2>/dev/null | grep -iE 'voltage|throttl|thermal|oom|imx500' | tail -60",
    "id",
    "python3 --version",
]


def _run(cmd, timeout=30):
    try:
        r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=timeout)
        return (r.stdout + r.stderr).strip()
    except Exception as e:  # noqa: BLE001
        return f"(failed: {e})"


def _add_text(tar, name, text):
    _add_bytes(tar, name, text.encode())


def _add_bytes(tar, name, data):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mtime = int(time.time())
    tar.addfile(info, io.BytesIO(data))


def _est(p):
    """Roughly how many bytes a file will take in the (gzipped) report."""
    try:
        size = p.stat().st_size
    except OSError:
        return 0
    if p.suffix == ".gz" or p.suffix in (".jpg", ".png"):
        return size
    return size // 8 if p.suffix == ".jsonl" else size


def _moment(name):
    """camera-20261219-001718-123.jpg -> 2026121900171 (5-second bucket): a camera picture and the
    projected frame taken together share one."""
    parts = name.split("-")
    try:
        t = time.mktime(time.strptime(parts[1] + parts[2][:6], "%Y%m%d%H%M%S"))
        return int(t // 5)
    except (IndexError, ValueError):
        return name


PRIVATE = {"plug": ("password", "host"), "alerts": ("ntfy",)}    # settings that never leave the Pi in a report


def _public_config(text):
    """config.toml without the smart plug's password and address (lines under [plug]) or the
    alerts' ntfy topic."""
    out, section = [], None
    for line in text.splitlines(keepends=True):
        head = line.strip()
        if head.startswith("[") and not head.startswith("[["):
            section = head.strip("[]").split("]")[0].strip()
        key = head.split("=", 1)[0].strip() if "=" in head and not head.startswith("#") else None
        if key in PRIVATE.get(section, ()):
            line = f'{key} = "(removed from the report)"\n'
        out.append(line)
    return "".join(out)


def _public_events(path):
    """An events log with the plug's password and address taken out of session_start's config.
    Sessions logged before 2.8.2 recorded the whole config, credentials included."""
    opener = gzip.open if path.name.endswith(".gz") else open
    out = io.BytesIO()
    try:
        with opener(path, "rb") as f:
            for line in f:
                if b'"session_start"' in line and any(f'"{s}"'.encode() in line for s in PRIVATE):
                    try:
                        r = json.loads(line)
                        changed = False
                        for section, keys in PRIVATE.items():
                            part = (r.get("config") or {}).get(section)
                            if isinstance(part, dict) and any(k in part for k in keys):
                                for k in keys:
                                    part.pop(k, None)
                                changed = True
                        if changed:
                            line = (json.dumps(r, separators=(",", ":"), default=str) + "\n").encode()
                    except (ValueError, AttributeError):
                        line = b""     # (can't check it: leave it out rather than risk it)
                out.write(line)
    except (OSError, EOFError, zlib.error):
        pass
    return out.getvalue()


def _thinned(path, keep_every):
    """The file's lines, keeping one in every `keep_every` (works for .jsonl and .jsonl.gz)."""
    opener = gzip.open if path.name.endswith(".gz") else open
    out = io.BytesIO()
    try:
        with opener(path, "rb") as f:
            for i, line in enumerate(f):
                if i % keep_every == 0:
                    out.write(line)
    except (OSError, EOFError, zlib.error):
        pass   # a file cut short: keep what was read
    return out.getvalue()


def main(args):
    cfg_path = Path(args.config or os.environ.get("KOI_CONFIG") or config_mod.DEFAULT_PATH)
    state = config_mod.state_dir()
    logs = state / "logs"
    host = socket.gethostname()
    stamp = time.strftime("%Y%m%d-%H%M")
    out = Path(args.out) if args.out else Path.home() / f"koi-pond-report-{host}-{stamp}.tar.gz"
    root = f"koi-pond-report-{host}-{stamp}"
    st = study.read(state)
    days = getattr(args, "days", None)
    if not days:   # the whole study if there was one in the last 60 days, else 2 weeks
        days = 14
        if st and time.time() - st["started"] < 60 * 86400:
            days = max(1, int((time.time() - st["started"]) // 86400) + 1)
    since = (date.today() - timedelta(days=max(1, days) - 1)).isoformat()
    cap = float(getattr(args, "max_mb", None) or 25) * 2**20
    with_images = getattr(args, "with_images", False)

    files = [p for p in sorted(logs.glob("*-????-??-??.jsonl*")) if p.name.split("-", 1)[1][:10] >= since]
    dets = [p for p in files if p.name.startswith("detections-")]
    rest = [p for p in files if p not in dets]
    pics = []
    if with_images:
        day0 = since.replace("-", "")
        pics = [p for p in sorted((logs / "snapshots").glob("*"))
                if p.name.split("-")[1:2] >= [day0] and ".part." not in p.name]   # (not one being written)
    budget = cap - sum(_est(p) for p in rest) - 2 * 2**20     # (text files, tar overhead)
    det_size = sum(_est(p) for p in dets)
    pic_size = sum(_est(p) for p in pics)
    notes = []
    # Split what's left: detections first up to 40% of it (or all they need), pictures the rest
    det_share = max(0.0, budget * (0.4 if pics else 1.0))
    if det_size > det_share and pics:
        det_share = max(det_share, budget - pic_size)
    keep_every = 1 if det_size <= max(1.0, det_share) else int(-(-det_size // max(1.0, det_share)))
    if keep_every > 1:
        notes.append(f"detections: one record in every {keep_every} kept, to fit (the Pi has them all)")
    chosen = pics
    pic_share = max(0.0, budget - min(det_size, det_share))
    if pics and pic_size > pic_share:
        moments = {}
        for p in pics:
            moments.setdefault(_moment(p.name), []).append(p)
        keys = sorted(moments, key=str)
        per = pic_size / max(1, len(keys))
        n = max(0, int(pic_share // max(1.0, per)))
        pick = [keys[int(i * len(keys) / n)] for i in range(n)] if n else []
        chosen = [p for k in pick for p in moments[k]]
        notes.append(f"pictures: {n} of {len(keys)} moments, spread evenly, to fit")

    n_logs = 0
    with tarfile.open(out, "w:gz") as tar:
        for p in rest:
            if p.name.startswith("events-"):
                name = p.name[:-3] if p.name.endswith(".gz") else p.name
                _add_bytes(tar, f"{root}/logs/{name}", _public_events(p))
            else:
                tar.add(p, f"{root}/logs/{p.name}")
            n_logs += 1
        for p in dets:
            if keep_every == 1:
                tar.add(p, f"{root}/logs/{p.name}")
            else:
                name = p.name[:-3] if p.name.endswith(".gz") else p.name
                _add_bytes(tar, f"{root}/logs/{name}", _thinned(p, keep_every))
            n_logs += 1
        for p in chosen:
            tar.add(p, f"{root}/snapshots/{p.name}")
        try:
            _add_text(tar, f"{root}/config.toml", _public_config(cfg_path.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError):
            pass
        for src, name in ((state / "calibration.json", "calibration.json"),
                          (state / study.FILE, "study.json"), (state / "people.json", "people.json")):
            if src.is_file():
                tar.add(src, f"{root}/{name}")
        summary = stats.summarise(logs, days)
        _add_text(tar, f"{root}/stats.txt", stats.format_text(summary))
        _add_text(tar, f"{root}/stats.json", json.dumps(summary, indent=2, default=str))
        _add_text(tar, f"{root}/system.txt",
                  "\n\n".join(f"$ {c}\n{_run(c)}" for c in SYSTEM_COMMANDS))
        _add_text(tar, f"{root}/journal.txt",
                  _run("journalctl -u koi-pond -n 3000 --no-pager -o short-iso 2>&1 || "
                       "echo '(no journal access - add yourself to the adm group)'", timeout=60))
        _add_text(tar, f"{root}/README.txt", "\n".join([
            f"Koi Pond report from {host}, {time.strftime('%Y-%m-%d %H:%M %Z')}, version {__version__}",
            f"Covers {days} day(s), from {since}. {study.describe(st)}.",
            f"{n_logs} log files (see docs/DATA.md for every field), "
            + (f"{len(chosen)} pictures" if with_images else "no pictures (add --with-images)") + ".",
            *notes, ""]))
    size = out.stat().st_size
    print(f"Report: {out} ({size / 2**20:.1f} MB, {n_logs} log files, last {days} days"
          f"{f', {len(chosen)} pictures' if with_images else ', no pictures'})")
    for n in notes:
        print("  " + n)
    if size > cap * 1.1:
        print(f"  It's bigger than {cap / 2**20:.0f} MB: try --days {max(1, days // 2)} if it won't attach.")
    print("Copy it to your computer with:")
    print(f"  scp {os.environ.get('USER', 'pi')}@{host}.local:{out} .")
    return 0
