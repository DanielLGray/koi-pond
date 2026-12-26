"""Local data logging, so you can see how the pond behaves over days and tune it.

Everything stays on the Pi, in <state>/logs (/var/lib/koi-pond/logs for the service):

  events-YYYY-MM-DD.jsonl      sessions, visitors, camera status, calibration, warnings and errors
  metrics-YYYY-MM-DD.jsonl     every N s: fps + frame timing, CPU temp, throttling, memory, camera rates
  detections-YYYY-MM-DD.jsonl  raw camera detections (rate-limited), including weak ones
  snapshots/                   camera / projection images (opt-in, or on request)

How it's built:
  * One JSON object per line. Every record has v (schema version), ts (unix time),
    sid (session id) and type. See docs/DATA.md for every field.
  * Writes happen in batches on a background thread, so the render loop never waits on the SD card.
  * Files are per day and gzipped once the day is over. The oldest are deleted to stay under
    max_mb / keep_days.
  * A marker file catches sessions that ended without a clean shutdown (power cut, crash, out of memory).
  * No images unless you turn them on, and nothing is uploaded anywhere.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import platform
import queue
import shutil
import threading
import time
import traceback
from pathlib import Path

SCHEMA = 1
log = logging.getLogger("koipond.datalog")
FLUSH_SECONDS = 10.0
TMP_PREFIX = ".compressing-"   # (never matches the logs' *-YYYY-MM-DD.jsonl* names)


def today():
    return time.strftime("%Y-%m-%d")


def _stat(p):
    """(mtime, size), or None if it vanished meanwhile (someone tidied up, or a report ran)."""
    try:
        st = p.stat()
        return st.st_mtime, st.st_size
    except OSError:
        return None


def _jsonable(o):
    if hasattr(o, "item"):  # numpy scalars
        return o.item()
    if isinstance(o, (set, tuple)):
        return list(o)
    return str(o)


class DataLog:
    def __init__(self, cfg, directory, enabled=None):
        self.cfg = cfg
        self.dir = Path(directory)
        self.enabled = bool(cfg.get("enabled", True)) if enabled is None else bool(enabled)
        self.sid = time.strftime("%Y%m%d-%H%M%S-") + os.urandom(2).hex()
        self.dropped = 0
        self.write_errors = 0
        self._q = queue.Queue(maxsize=20000)
        self._open = {}  # stream -> (day, file)
        self._last_err_log = 0.0
        self._thread = None
        if self.enabled:
            try:
                (self.dir / "snapshots").mkdir(parents=True, exist_ok=True)
            except OSError as e:
                log.error("Data logging is off: can't create %s (%s)", self.dir, e)
                self.enabled = False
        if self.enabled:
            self._thread = threading.Thread(target=self._run, name="datalog", daemon=True)
            self._thread.start()

    # ------------------------------------------------------------------ producer side (any thread)
    def record(self, stream, rtype, **fields):
        if not self.enabled:
            return
        rec = {"v": SCHEMA, "ts": round(time.time(), 3), "sid": self.sid, "type": rtype}
        rec.update(fields)
        try:
            self._q.put_nowait((stream, rec))
        except queue.Full:
            self.dropped += 1

    def event(self, rtype, **fields):
        self.record("events", rtype, **fields)

    def metric(self, **fields):
        self.record("metrics", "metrics", **fields)

    def detection(self, **fields):
        self.record("detections", "detections", **fields)

    # ------------------------------------------------------------------ sessions
    def begin_session(self):
        """Mark this session as running. Returns the previous session id if it never ended cleanly."""
        if not self.enabled:
            return None
        marker = self.dir / ".running"
        prev = None
        try:
            if marker.exists():
                prev = marker.read_text().strip() or "unknown"
            marker.write_text(self.sid)
        except OSError:
            pass
        self._job("__maintain__")  # gzip old days + prune, on the writer thread
        return prev

    def _job(self, name):
        """Ask the writer thread to do some housekeeping. Never blocks: a failing SD card can
        stall the writer for minutes, and the camera or render loop must not wait for it."""
        try:
            self._q.put_nowait((name, None))
        except queue.Full:
            self.dropped += 1

    def end_session(self):
        if self.enabled:
            try:
                (self.dir / ".running").unlink()
            except OSError:
                pass

    def close(self, timeout=5.0):
        if self._thread:
            try:
                self._q.put(None, timeout=timeout)
            except queue.Full:   # the writer is stuck (a dying SD card): don't hang the shutdown too
                pass
            self._thread.join(timeout)
            self._thread = None

    # ------------------------------------------------------------------ snapshots
    def _image_path(self, kind):
        import pygame

        ext = "jpg" if pygame.image.get_extended() else "bmp"
        t = time.time()   # (with milliseconds: two pictures in the same second mustn't overwrite each other)
        base = f"{kind}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(t))}-{int(t * 1000) % 1000:03d}"
        p = self.dir / "snapshots" / f"{base}.{ext}"
        n = 1
        while p.exists() and n < 100:
            n += 1
            p = self.dir / "snapshots" / f"{base}-{n}.{ext}"
        return p

    def camera_snapshot(self, gray, detections, reason):
        """Save a camera frame (grey JPEG) with its detections in the event log. Any thread."""
        if not self.enabled:
            return None
        try:
            import numpy as np
            import pygame

            rgb = np.repeat(np.ascontiguousarray(gray)[..., None], 3, axis=2).transpose(1, 0, 2)
            path = self._image_path("camera")
            _save_whole(lambda f: pygame.image.save(pygame.surfarray.make_surface(rgb), f), path)
        except Exception as e:  # noqa: BLE001
            log.warning("Camera snapshot failed: %s", e)
            return None
        self.event("snapshot", kind="camera", file=path.name, reason=reason, det=detections)
        self._job("__prune_snapshots__")
        return path

    def pond_snapshot(self, surface, reason, state=None, half=False):
        """Save what the projector is showing, plus a dump of the simulation state. Main thread.
        half: at half size (a study's pictures when someone arrives: a full-size JPEG takes long
        enough on a Pi to make the picture stutter just as a child walks in)."""
        if not self.enabled:
            return None
        try:
            import pygame

            path = self._image_path("pond")
            if half:
                w, h = surface.get_size()
                surface = pygame.transform.scale(surface, (max(1, w // 2), max(1, h // 2)))
            _save_whole(lambda f: pygame.image.save(surface, f), path)
        except Exception as e:  # noqa: BLE001
            log.warning("Pond snapshot failed: %s", e)
            return None
        self.event("snapshot", kind="pond", file=path.name, reason=reason, state=state or {},
                   **({"scale": 0.5} if half else {}))
        self._job("__prune_snapshots__")
        return path

    # ------------------------------------------------------------------ writer thread
    def _run(self):
        buf, n = {}, 0
        last = time.monotonic()
        while True:
            try:
                item = self._q.get(timeout=1.0)
            except queue.Empty:
                item = ()
            if item is None:
                self._flush(buf)
                self._close_all()
                return
            # Nothing may kill this thread: if it died, logging would silently stop for good
            # (the queue fills and every record after that is dropped).
            try:
                if item:
                    stream, rec = item
                    if stream == "__maintain__":
                        self._maintain()
                        continue
                    if stream == "__prune_snapshots__":
                        self._prune_snapshots()
                        continue
                    buf.setdefault(stream, []).append(rec)
                    n += 1
                if n and (n >= 500 or time.monotonic() - last >= FLUSH_SECONDS):
                    self._flush(buf)
                    buf, n = {}, 0
                    last = time.monotonic()
            except Exception as e:  # noqa: BLE001
                buf, n = {}, 0
                last = time.monotonic()
                self.write_errors += 1
                self._complain("Data logging hiccup (carrying on): %r", e)

    def _complain(self, msg, *args):
        if time.monotonic() - self._last_err_log > 600:
            self._last_err_log = time.monotonic()
            log.error(msg, *args)

    def _flush(self, buf):
        day = today()
        for stream, recs in buf.items():
            lines = []
            for r in recs:
                try:
                    lines.append(json.dumps(r, separators=(",", ":"), default=_jsonable) + "\n")
                except (TypeError, ValueError, RecursionError):   # one odd record: skip just that one
                    self.write_errors += 1
            try:
                f = self._file(stream, day)
                f.write("".join(lines))
                f.flush()
                if stream == "events":  # rare and the most valuable after a crash
                    os.fsync(f.fileno())
            except OSError as e:
                self.write_errors += 1
                bad = self._open.pop(stream, None)   # reopen next time (the folder may have gone)
                if bad:
                    try:
                        bad[1].close()
                    except OSError:
                        pass
                self._complain("Can't write logs to %s: %s", self.dir, e)

    def _file(self, stream, day):
        cur = self._open.get(stream)
        if cur and cur[0] == day:
            try:
                gone = os.fstat(cur[1].fileno()).st_nlink == 0
            except OSError:
                gone = True
            if not gone:
                return cur[1]
            # Deleted under us (someone cleared the logs folder): writes would vanish, so reopen
            cur[1].close()
            del self._open[stream]
            cur = None
        if cur:  # the day rolled over
            cur[1].close()
            del self._open[stream]
            self._compress(self.dir / f"{stream}-{cur[0]}.jsonl")
            self._tidy_tmp()
            self._prune()
        self.dir.mkdir(parents=True, exist_ok=True)   # someone may have cleared the logs folder
        f = open(self.dir / f"{stream}-{day}.jsonl", "a", encoding="utf-8")
        self._open[stream] = (day, f)
        return f

    def _close_all(self):
        for _, f in self._open.values():
            try:
                f.flush()
                os.fsync(f.fileno())
                f.close()
            except OSError:
                pass
        self._open.clear()

    def _compress(self, path):
        """Append path's contents to path.gz (multi-member gzip is valid) and delete it."""
        # Built whole beside it and swapped in: a full card or a power cut half way through used
        # to leave a cut-off part in the .gz, and every part after it (the plain file compressed
        # again on the next start) was hidden from every reader - the whole day, usually.
        gz = Path(str(path) + ".gz")
        tmp = path.parent / f"{TMP_PREFIX}{os.getpid()}"
        try:
            with open(tmp, "wb") as out:
                if gz.exists():
                    with open(gz, "rb") as old:
                        shutil.copyfileobj(old, out)
                with open(path, "rb") as src, gzip.GzipFile(gz.name, "wb", fileobj=out) as dst:
                    shutil.copyfileobj(src, dst)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, gz)
            path.unlink()
        except OSError as e:
            try:
                tmp.unlink()
            except OSError:
                pass
            log.warning("Couldn't compress %s: %s", path, e)

    def _tidy_tmp(self):
        """A compression cut short by a power cut leaves its file: gone after an hour."""
        for p in self.dir.glob(TMP_PREFIX + "*"):
            try:
                if time.time() - p.stat().st_mtime > 3600:
                    p.unlink()
            except OSError:
                pass

    def _maintain(self):
        day = today()
        for p in sorted(self.dir.glob("*-????-??-??.jsonl")):
            if p.stem.split("-", 1)[1] < day:
                self._compress(p)
        self._tidy_tmp()
        self._prune()
        self._prune_snapshots()

    RESERVE = 1024 ** 3   # always leave this much of the SD card free

    def budget_mb(self):
        return budget_mb(self.cfg, self.dir)

    def _prune(self):
        keep_days = float(self.cfg.get("keep_days", 180))
        budget = self.budget_mb() * 1024 * 1024
        open_now = {self.dir / f"{s}-{d}.jsonl" for s, (d, _) in self._open.items()}
        files = [p for p in self.dir.glob("*-????-??-??.jsonl*") if p not in open_now]
        files += [p for p in (self.dir / "snapshots").glob("*") if ".part." not in p.name]   # (not one being written)
        found = [(_stat(p), p) for p in files]
        files = sorted((st[0], st[1], p) for st, p in found if st)
        total = sum(s for _, s, _ in files) + sum((_stat(p) or (0, 0))[1] for p in open_now)
        try:   # the card filling up with other things: give way, so the system always has room
            free = shutil.disk_usage(self.dir).free
        except OSError:
            free = None
        if free is not None and free < self.RESERVE:
            budget = min(budget, max(0, total - (self.RESERVE - free)))
        cutoff = time.time() - keep_days * 86400
        for mtime, size, p in files:
            if mtime < cutoff or total > budget:
                try:
                    p.unlink()
                    total -= size
                except OSError:
                    pass

    def _prune_snapshots(self):
        keep = int(self.cfg.get("snapshot_keep", 300))
        found = [(_stat(p), p) for p in (self.dir / "snapshots").glob("*") if ".part." not in p.name]
        snaps = [p for _, p in sorted((st[0], p) for st, p in found if st)]
        for p in snaps[: max(0, len(snaps) - keep)]:
            try:
                p.unlink()
            except OSError:
                pass


class DataLogHandler(logging.Handler):
    """Copies WARNING+ log messages (with tracebacks) into the events log."""

    def __init__(self, dlog):
        super().__init__(logging.WARNING)
        self.dlog = dlog

    def emit(self, record):
        if record.name.startswith("koipond.datalog"):
            return  # never log about logging (no feedback loops)
        try:
            fields = {"level": record.levelname, "logger": record.name, "msg": record.getMessage()}
            if record.exc_info:
                fields["exc"] = "".join(traceback.format_exception(*record.exc_info))[-4000:]
            self.dlog.event("log", **fields)
        except Exception:  # noqa: BLE001
            self.handleError(record)


# ---------------------------------------------------------------------------- measurements
def _save_whole(save, path):
    """Write a picture under a temporary name, then rename it: something copying the folder at
    that moment (the nightly copy to a PC) never gets half a picture."""
    tmp = path.with_name(path.stem + ".part" + path.suffix)    # (the suffix tells pygame the format)
    try:
        save(str(tmp))
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def budget_mb(cfg, log_dir):
    """datalog.max_mb, or with 0 ("auto") 2% of the SD card: 200 MB to 4 GB (~2.5 GB on 128 GB)."""
    mb = float(cfg.get("max_mb", 0) or 0)
    if mb > 0:
        return mb
    d = Path(log_dir)
    while not d.exists() and d != d.parent:   # (before the first run the folder may not exist yet)
        d = d.parent
    try:
        total = shutil.disk_usage(d).total / (1024 * 1024)
    except OSError:
        return 200.0
    return max(200.0, min(4000.0, 0.02 * total))


class FrameStats:
    """Frame timings for one metrics window."""

    SLOW_MS = 50.0

    def __init__(self):
        self.reset()

    def reset(self):
        self.frames = []
        self.work = [0.0, 0.0, 0.0]

    def add(self, frame_ms, update_ms, draw_ms, present_ms):
        self.frames.append(frame_ms)
        self.work[0] += update_ms
        self.work[1] += draw_ms
        self.work[2] += present_ms

    def summary(self, window_s):
        f = sorted(self.frames)
        n = len(f)
        if not n:
            return {"frames": 0, "fps": 0.0}
        pick = lambda q: round(f[min(n - 1, int(q * n))], 1)  # noqa: E731
        # Over the time actually spent drawing at full speed: resting frames aren't counted, so a
        # window that was half resting doesn't look like the Pi struggling
        secs = min(window_s, sum(f) / 1000.0) if sum(f) > 0 else window_s
        return {
            "frames": n,
            "fps": round(n / max(secs, 1e-6), 1),
            "frame_ms": {"p50": pick(0.5), "p95": pick(0.95), "max": round(f[-1], 1)},
            "work_ms": {"update": round(self.work[0] / n, 2), "draw": round(self.work[1] / n, 2),
                        "present": round(self.work[2] / n, 2)},
            "slow_frames": sum(1 for x in f if x > self.SLOW_MS),
        }


def _read(path, default=None):
    try:
        with open(path) as fh:
            return fh.read().strip()
    except OSError:
        return default


class Health:
    """Pi health: temperature, throttling/under-voltage, memory, CPU."""

    def __init__(self, proc="/proc", sys_block="/sys/block"):
        self.proc, self.sys_block = proc, sys_block
        self._cpu = self._cpu_s()
        self._t = time.monotonic()
        self._sys = self._sys_cpu()        # the whole Pi, camera process included
        self._disk = self._written()
        self._hwmon = sorted(Path("/sys/class/hwmon").glob("hwmon*/in0_lcrit_alarm"))
        self._throttled = None   # bits OR-ed over the window
        self._undervolt = False

    def poll(self):
        """Call about once a second. The kernel's voltage monitor clears the firmware's
        'has occurred' bits every couple of seconds, so a 15 s sample alone would miss short dips."""
        thr = _read("/sys/devices/platform/soc/soc:firmware/get_throttled")
        if thr:
            try:
                self._throttled = (self._throttled or 0) | int(thr, 16)
            except ValueError:
                pass
        if self._hwmon and any(_read(p) == "1" for p in self._hwmon):
            self._undervolt = True

    @staticmethod
    def _cpu_s():
        t = os.times()
        return t.user + t.system

    def _sys_cpu(self):
        """(busy, total) jiffies for all cores, from /proc/stat."""
        line = (_read(f"{self.proc}/stat", "") or "").split("\n", 1)[0].split()
        if len(line) < 5 or line[0] != "cpu":
            return None
        try:
            v = [int(x) for x in line[1:]]
        except ValueError:
            return None
        idle = v[3] + (v[4] if len(v) > 4 else 0)
        return sum(v) - idle, sum(v)

    def _written(self):
        """Sectors written to the SD card so far (512 bytes each), or None."""
        st = _read(f"{self.sys_block}/mmcblk0/stat")
        try:
            return int(st.split()[6]) if st else None
        except (IndexError, ValueError):
            return None

    def _wifi(self):
        """Wi-Fi signal in dBm (e.g. -55; below about -75 is weak), from /proc/net/wireless."""
        for line in (_read(f"{self.proc}/net/wireless", "") or "").splitlines()[2:]:
            parts = line.replace(":", " ").split()
            try:
                return int(float(parts[3]))
            except (IndexError, ValueError):
                continue
        return None

    def sample(self):
        out = {}
        t = _read("/sys/class/thermal/thermal_zone0/temp")
        if t and t.lstrip("-").isdigit():
            out["temp_c"] = round(int(t) / 1000.0, 1)
        self.poll()
        if self._throttled is not None:
            out["throttled"] = self._throttled
        if self._hwmon:
            out["undervolt"] = self._undervolt
        self._throttled, self._undervolt = None, False
        mem = _read("/proc/meminfo", "")
        for line in mem.splitlines():
            if line.startswith("MemAvailable:"):
                out["mem_avail_mb"] = int(line.split()[1]) // 1024
        statm = _read("/proc/self/statm")
        if statm:
            out["rss_mb"] = round(int(statm.split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1048576, 1)
        now, cpu = time.monotonic(), self._cpu_s()
        if now > self._t:
            out["cpu_pct"] = round(100.0 * (cpu - self._cpu) / (now - self._t), 1)
        self._cpu, self._t = cpu, now
        try:
            out["load1"] = round(os.getloadavg()[0], 2)
        except OSError:
            pass
        s = self._sys_cpu()
        if s and self._sys and s[1] > self._sys[1]:
            out["sys_cpu_pct"] = round(100.0 * (s[0] - self._sys[0]) / (s[1] - self._sys[1]), 1)
        self._sys = s
        w = self._written()
        if w is not None and self._disk is not None and w >= self._disk:
            out["sd_write_mb"] = round((w - self._disk) * 512 / 2**20, 2)
        self._disk = w
        wifi = self._wifi()
        if wifi is not None:
            out["wifi_dbm"] = wifi
        return out


def git_commit(app_dir):
    git = Path(app_dir) / ".git"
    head = _read(git / "HEAD")
    if not head:
        return None
    if not head.startswith("ref:"):
        return head[:12]
    ref = head.split(None, 1)[1]
    sha = _read(git / ref)
    if not sha:
        for line in (_read(git / "packed-refs", "") or "").splitlines():
            if line.endswith(" " + ref):
                sha = line.split()[0]
    return sha[:12] if sha else None


def session_info(cfg, extra=None):
    """Everything needed to make sense of a session later."""
    from . import __version__

    # Session events travel with the logs to the training PC. Never include plug credentials
    # or the local address, and leave the live configuration alone.
    if "plug" in cfg:
        public = ("enabled", "poll_seconds", "night_off", "off_after_minutes")
        cfg = dict(cfg, plug={k: cfg["plug"][k] for k in public if k in cfg["plug"]})
    if "alerts" in cfg:     # (an ntfy topic is as good as a password: anyone who knows it can read the notes)
        cfg = dict(cfg, alerts={"on": bool(cfg["alerts"].get("ntfy")),
                                "every_minutes": cfg["alerts"].get("every_minutes")})
    if isinstance(cfg.get("audio"), dict) and "speaker" in cfg["audio"]:     # (a device's address: only whether)
        cfg = dict(cfg, audio=dict(cfg["audio"], speaker=bool(cfg["audio"]["speaker"])))
    info = {
        "version": __version__,
        "commit": git_commit(Path(__file__).resolve().parent.parent),
        "python": platform.python_version(),
        "kernel": platform.release(),
        "arch": platform.machine(),
        "model": (_read("/proc/device-tree/model") or "").rstrip("\x00") or None,
        "boot_id": _read("/proc/sys/kernel/random/boot_id"),
        "uptime_s": round(float((_read("/proc/uptime") or "0").split()[0])),
        "clock_synced": Path("/run/systemd/timesync/synchronized").exists(),
        "config": cfg,
    }
    for line in (_read("/etc/os-release", "") or "").splitlines():
        if line.startswith("PRETTY_NAME="):
            info["os"] = line.split("=", 1)[1].strip('"')
    try:
        import numpy
        import pygame

        info["pygame"] = pygame.version.ver
        info["sdl"] = ".".join(map(str, pygame.get_sdl_version()))
        info["numpy"] = numpy.__version__
    except Exception:  # noqa: BLE001
        pass
    try:
        from importlib.metadata import version

        info["picamera2"] = version("picamera2")
    except Exception:  # noqa: BLE001
        info["picamera2"] = None
    info.update(extra or {})
    return info
