"""Sharing the GPU politely with everything else on the PC.

The koi pond's GPU work (checking the camera's pictures with a big detector, training a model
for it) is never urgent. Other programs on the same card are: Adstrip's podcast runs (Whisper
and a local LLM), a game. So before any GPU step the pond's scripts ask, and wait or skip when:

  * a program it gives way to is running or about to start: Adstrip's adstrip.service (running,
    or starting and waiting for the GPU itself), or its timer firing within the next half hour,
    so a long training run doesn't make Adstrip skip a slot
  * the card is busy: 50% load or more, or under 3 GB of memory free, in 2 of 3 readings a
    second apart (the same test Adstrip uses, so neither starts on top of the other)

and while running, the pond's PyTorch processes cap themselves at 60% of the card's memory, so
something starting later still has room (a step that needs more halves its batches instead).

Settings (environment variables; `systemctl --user edit koi-pond-nightly.service` to change):
  KOI_GPU_YIELD_TO          services to give way to, space-separated (default: adstrip.service;
                            "" = none)
  KOI_GPU_LEAD_MINUTES      don't start when their timer fires within this long (default 30)
  KOI_GPU_BUSY_PERCENT      busy from this load (default 50; 0 = don't look at load)
  KOI_GPU_MIN_FREE_MIB      busy under this much free memory (default 3000; 0 = don't look)
  KOI_GPU_MEMORY_FRACTION   the share of the card's memory a pond process may use (default 0.6)
  KOI_GPU_INDEX             which GPU (default 0)

Command line:  python3 gpushare.py [--wait MINUTES]   exit 0 = go ahead, 75 = busy (says why)
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from subprocess import DEVNULL, SubprocessError
from subprocess import run as _run   # (bound now: tests that replace subprocess.run don't see these calls)

BUSY = 75     # EX_TEMPFAIL


def _int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def settings():
    return {
        "yield_to": os.environ.get("KOI_GPU_YIELD_TO", "adstrip.service").split(),
        "lead_s": 60 * max(0, _int("KOI_GPU_LEAD_MINUTES", 30)),
        "busy_percent": max(0, min(100, _int("KOI_GPU_BUSY_PERCENT", 50))),
        "min_free_mib": max(0, _int("KOI_GPU_MIN_FREE_MIB", 3000)),
        "index": max(0, _int("KOI_GPU_INDEX", 0)),
    }


def _systemctl(*args):
    """systemctl's answer for system units, then for this user's; "" if there's no systemctl."""
    if not shutil.which("systemctl"):
        return []
    out = []
    for scope in ((), ("--user",)):
        try:
            r = _run(["systemctl", *scope, *args], capture_output=True, text=True, timeout=5,
                     stdin=DEVNULL, env={**os.environ, "LC_ALL": "C"})
            out.append(r.stdout.strip())
        except (OSError, SubprocessError):
            out.append("")
    return out


def neighbour(units, lead_s, now=None):
    """Why to give way to one of `units` now, or None."""
    now = time.time() if now is None else now
    for unit in units:
        states = _systemctl("is-active", unit)
        if any(s in ("active", "activating", "reloading", "deactivating") for s in states):
            return f"{unit} is running"
        if lead_s and unit.endswith(".service"):
            timer = unit[: -len(".service")] + ".timer"
            for value in _systemctl("show", timer, "-p", "NextElapseUSecRealtime", "--value", "--timestamp=unix"):
                value = value.strip().lstrip("@")
                try:
                    when = float(value)
                except ValueError:
                    continue
                if 0 <= when - now <= lead_s:
                    return f"{timer} starts in {round((when - now) / 60)} min"
    return None


def sample(index):
    """(load %, free MiB) from nvidia-smi, each None if it can't be read."""
    if not shutil.which("nvidia-smi"):
        return None, None
    try:
        r = _run(["nvidia-smi", "-i", str(index), "--query-gpu=utilization.gpu,memory.free",
                  "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5,
                 stdin=DEVNULL, check=True, env={**os.environ, "LC_ALL": "C"})
        load, free = (f.strip() for f in r.stdout.strip().splitlines()[0].split(","))
        return (int(load) if load.isdecimal() else None), (int(free) if free.isdecimal() else None)
    except (OSError, SubprocessError, ValueError, IndexError):
        return None, None


def card_busy(s, pause=1.0):
    """Why the card is busy, or None. Two busy readings out of three, so a desktop redraw or a
    short blip doesn't count."""
    if not (s["busy_percent"] or s["min_free_mib"]):
        return None
    votes, seen = 0, []
    for i in range(3):
        if i:
            time.sleep(pause)
        load, free = sample(s["index"])
        if load is None and free is None:
            if not seen:
                return None              # no nvidia-smi or no reading: nothing to go on
            continue
        seen.append(f"{'?' if load is None else load}% load, {'?' if free is None else free} MiB free")
        if (s["busy_percent"] and load is not None and load >= s["busy_percent"]) or \
                (s["min_free_mib"] and free is not None and free < s["min_free_mib"]):
            votes += 1
    return f"the GPU is in use ({'; '.join(seen)})" if votes >= 2 else None


def busy_reason(s=None, pause=1.0):
    """Why not to start GPU work now, or None to go ahead."""
    s = settings() if s is None else s
    return neighbour(s["yield_to"], s["lead_s"]) or card_busy(s, pause)


def wait_until_free(max_minutes, log=print, every=60.0, s=None):
    """Wait up to max_minutes for the GPU to be free. True = go ahead."""
    end = time.monotonic() + 60 * max_minutes
    said = None
    while True:
        why = busy_reason(s)
        if why is None:
            return True
        if why != said:
            log(f"Waiting for the GPU: {why}")
            said = why
        if time.monotonic() + every > end:
            log(f"Still busy after {max_minutes} min ({why}): skipping the GPU work this time")
            return False
        time.sleep(every)


def limit_memory(device=None):
    """Keep this process to its share of the card's memory (KOI_GPU_MEMORY_FRACTION), so whatever
    starts next on it still fits. Asking for more then fails like a smaller card would, and the
    detector halves its batches."""
    if str(device).lower() == "cpu":
        return
    try:
        share = float(os.environ.get("KOI_GPU_MEMORY_FRACTION", "0.6"))
    except ValueError:
        share = 0.6
    if not 0.05 <= share < 1.0:
        return
    try:
        import torch
        if torch.cuda.is_available():
            index = int(device) if str(device).isdecimal() else 0
            torch.cuda.set_per_process_memory_fraction(share, index)
    except Exception:  # noqa: BLE001 - a missing or old torch: run without the cap
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(description="Is the GPU free for the koi pond's work?")
    ap.add_argument("--wait", type=float, default=0, help="minutes to wait for it (default: just check)")
    a = ap.parse_args(argv)
    if a.wait > 0:
        return 0 if wait_until_free(a.wait, log=lambda m: print(m, flush=True)) else BUSY
    why = busy_reason()
    if why:
        print(f"GPU busy: {why}", flush=True)
        return BUSY
    return 0


if __name__ == "__main__":
    sys.exit(main())
