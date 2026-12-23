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
import tempfile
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


def _public_config(text):
    """Rebuild known public settings from parsed TOML. Never copy source lines or comments."""
    if config_mod.tomllib is None:
        return "# Config omitted because TOML parsing is unavailable.\n"
    try:
        raw = config_mod.tomllib.loads(text)
    except (ValueError, RecursionError, OverflowError):
        return "# Config omitted because TOML parsing failed.\n"

    def encode(value):
        if isinstance(value, list):
            return "[" + ", ".join(encode(v) for v in value) + "]"
        if type(value) not in (bool, int, float, str):
            raise ValueError("unsupported config value")
        return json.dumps(value, ensure_ascii=False, allow_nan=False).replace("\x7f", "\\u007f")

    out = []
    for section, defaults in config_mod.DEFAULTS.items():
        settings = raw.get(section)
        if not isinstance(settings, dict):
            continue
        out.append(f"[{section}]\n")
        for key in defaults:
            if key not in settings or key in config_mod.PRIVATE_SETTINGS.get(section, ()):
                continue
            try:
                out.append(f"{key} = {encode(settings[key])}\n")
            except (ValueError, RecursionError):
                continue
    return "".join(out)


def _public_records(path):
    """Remove sensitive settings from older log records, including escaped JSON keys."""
    opener = gzip.open if path.name.endswith(".gz") else open
    try:
        with opener(path, "rb") as f:
            for line in f:
                try:
                    if path.name.startswith("metrics-") and b'"plug"' not in line and b'\\u' not in line:
                        yield line
                        continue
                    record = json.loads(line)
                    if not isinstance(record, dict):
                        continue
                    if "config" in record:
                        config = record["config"]
                        if not isinstance(config, dict):
                            continue
                        for section, keys in config_mod.PRIVATE_SETTINGS.items():
                            part = config.get(section)
                            if not isinstance(part, dict):
                                config.pop(section, None)
                                continue
                            for key in keys:
                                part.pop(key, None)
                    plug = record.get("plug")
                    if isinstance(plug, dict):
                        for key in config_mod.PRIVATE_SETTINGS["plug"]:
                            plug.pop(key, None)
                        if plug.get("error"):
                            plug["error"] = "plug unavailable"
                    if "config" in record or plug is not None:
                        line = (json.dumps(record, separators=(",", ":")) + "\n").encode()
                except (ValueError, RecursionError):
                    continue
                yield line
    except (OSError, EOFError, zlib.error):
        pass


def _add_public_log(tar, name, path):
    # Study metrics can span tens of megabytes per day on a Pi.
    with tempfile.SpooledTemporaryFile(max_size=2**20) as out:
        out.writelines(_public_records(path))
        info = tarfile.TarInfo(name)
        info.size = out.tell()
        info.mtime = int(time.time())
        out.seek(0)
        tar.addfile(info, out)


def _public_journal(text):
    """Older versions recorded endpoints in connection failures and config warnings."""
    markers = ("can't reach the plug at ", "Couldn't send the alert (", "Config alerts.", "Config plug.")
    return "\n".join(line for line in text.splitlines() if not any(m in line for m in markers))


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
            if p.name.startswith(("events-", "metrics-")):
                name = p.name[:-3] if p.name.endswith(".gz") else p.name
                _add_public_log(tar, f"{root}/logs/{name}", p)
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
                  "\n\n".join(f"$ {c}\n{_public_journal(_run(c))}" for c in SYSTEM_COMMANDS))
        _add_text(tar, f"{root}/journal.txt",
                  _public_journal(_run("journalctl -u koi-pond -n 3000 --no-pager -o short-iso 2>&1 || "
                                       "echo '(no journal access - add yourself to the adm group)'", timeout=60)))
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
