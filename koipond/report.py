"""Bundle everything needed to diagnose or tune the pond:  koi-pond report

Makes ~/koi-pond-report-<host>-<time>.tar.gz containing the recent logs, config,
calibration, a stats summary, system info and the service journal. Camera images are
left out unless you pass --with-images. Nothing is sent anywhere; you choose who gets
the file.
"""
from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import tarfile
import time
from datetime import date, timedelta
from pathlib import Path

from . import config as config_mod
from . import stats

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
    data = text.encode()
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mtime = int(time.time())
    tar.addfile(info, io.BytesIO(data))


def main(args):
    cfg_path = Path(args.config or os.environ.get("KOI_CONFIG") or config_mod.DEFAULT_PATH)
    state = config_mod.state_dir()
    logs = state / "logs"
    host = socket.gethostname()
    stamp = time.strftime("%Y%m%d-%H%M")
    out = Path(args.out) if args.out else Path.home() / f"koi-pond-report-{host}-{stamp}.tar.gz"
    root = f"koi-pond-report-{host}-{stamp}"
    since = (date.today() - timedelta(days=max(1, args.days) - 1)).isoformat()

    n_logs = 0
    with tarfile.open(out, "w:gz") as tar:
        for p in sorted(logs.glob("*-????-??-??.jsonl*")):
            if p.name.split("-", 1)[1][:10] >= since:
                tar.add(p, f"{root}/logs/{p.name}")
                n_logs += 1
        if args.with_images:
            for p in sorted((logs / "snapshots").glob("*")):
                tar.add(p, f"{root}/snapshots/{p.name}")
        for src, name in ((cfg_path, "config.toml"), (state / "calibration.json", "calibration.json")):
            if src.is_file():
                tar.add(src, f"{root}/{name}")
        summary = stats.summarise(logs, args.days)
        _add_text(tar, f"{root}/stats.txt", stats.format_text(summary))
        _add_text(tar, f"{root}/stats.json", json.dumps(summary, indent=2, default=str))
        _add_text(tar, f"{root}/system.txt",
                  "\n\n".join(f"$ {c}\n{_run(c)}" for c in SYSTEM_COMMANDS))
        _add_text(tar, f"{root}/journal.txt",
                  _run("journalctl -u koi-pond -n 3000 --no-pager -o short-iso 2>&1 || "
                       "echo '(no journal access - add yourself to the adm group)'", timeout=60))
    size_kb = out.stat().st_size // 1024
    print(f"Report: {out} ({size_kb} KB, {n_logs} log files, last {args.days} days"
          f"{', with camera images' if args.with_images else ', no images'})")
    print("Copy it to your computer with:")
    print(f"  scp {os.environ.get('USER', 'pi')}@{host}.local:{out} .")
    return 0
