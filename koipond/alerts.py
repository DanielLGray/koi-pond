"""Telling a grown-up's phone when the pond needs one.

Through ntfy (https://ntfy.sh): free, no account. Install the ntfy app on the phone, subscribe to a
topic name that nobody would guess (koi-pond alerts makes one up), and put the same name in the
config's alerts.ntfy. The pond then sends a short note when:

  * the camera stops sending pictures, or gets stuck (the pond restarts to fix it - you hear only
    if it keeps happening, or once)
  * the alignment check keeps failing: the camera can't find the picture any more
  * the pond keeps restarting (crashing)
  * the Pi is short of power or too hot (a weak power supply makes everything slow)
  * an update didn't start properly and was rolled back (koi-pond update), or one overnight made
    things worse and was undone
  * the floor camera went quiet, or its picture is too dark (the infrared light), or its Pi is short
    of power or has the wrong time; a camera lens looks smudged or covered (care.py)
  * every morning, the night's checkup (checkup.py): quietly when all is well

Each kind of note comes at most every alerts.every_minutes (6 hours by default), also across
restarts. The notes hold fixed words only: no pictures, nothing about who was there.

    python3 -m koipond.alerts test            send a test note
    python3 -m koipond.alerts send KIND TEXT  (for scripts: koi-pond update uses it)
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request

log = logging.getLogger("koipond.alerts")

FILE = "alerts.json"          # in the state folder: when each kind was last sent
TITLES = {
    "camera": "Koi pond: camera problem",
    "align": "Koi pond: camera can't find the picture",
    "crash": "Koi pond keeps restarting",
    "power": "Koi pond: power or heat problem",
    "update": "Koi pond: update rolled back",
    "test": "Koi pond: test",
    "floor_quiet": "Koi pond: floor camera quiet",
    "floor_dark": "Koi pond: floor camera can't see",
    "floor_power": "Koi pond: floor camera's power",
    "floor_clock": "Koi pond: floor camera's clock",
    "lens": "Koi pond: a camera lens needs a wipe",
    "morning": "Koi pond: last night's checkup",
}
PRIORITY = {"crash": "high", "update": "high"}


class Alerts:
    def __init__(self, cfg, state=None, post=None):
        self.topic = (cfg.get("ntfy") or "").strip()
        self.server = (cfg.get("server") or "https://ntfy.sh").rstrip("/")
        self.every = 60.0 * float(cfg.get("every_minutes", 360))
        self.path = None if state is None else state / FILE
        self._post = post or self._http
        self.sent = []               # (kind, text) - for tests and the status page
        self._lock = threading.Lock()

    @property
    def on(self):
        return bool(self.topic)

    def _last(self):
        try:
            return json.loads(self.path.read_text()) if self.path else {}
        except (OSError, ValueError):
            return {}

    def due(self, kind, now=None):
        now = time.time() if now is None else now
        last = self._last().get(kind)
        return not isinstance(last, (int, float)) or not 0 <= now - last < self.every

    def send(self, kind, text, now=None, wait=False, priority=None):
        """Send a note (in the background), unless this kind was sent too recently. True if sent.
        priority: ntfy's ("low": no sound), else the kind's own."""
        if not self.on:
            return False
        now = time.time() if now is None else now
        with self._lock:
            if kind not in ("test", "morning") and not self.due(kind, now):    # (the checkup: once a day itself)
                return False
            last = self._last()
            last[kind] = now
            if self.path is not None:
                try:
                    tmp = self.path.with_suffix(".tmp")
                    tmp.write_text(json.dumps(last))
                    tmp.replace(self.path)
                except OSError:
                    pass
        self.sent.append((kind, text))
        log.info("Alert (%s): %s", kind, text)
        t = threading.Thread(target=self._deliver, args=(kind, text, priority), name="alert", daemon=True)
        t.start()
        if wait:
            t.join(15)
        return True

    def _deliver(self, kind, text, priority=None):
        try:
            self._post(f"{self.server}/{self.topic}", text, TITLES.get(kind, "Koi pond"),
                       priority or PRIORITY.get(kind, "default"))
        except Exception as e:  # noqa: BLE001 - no internet: nothing to be done about it here
            log.warning("Couldn't send the alert (%s)", type(e).__name__)

    @staticmethod
    def _http(url, text, title, priority):
        req = urllib.request.Request(url, data=text.encode("utf-8"), method="POST",
                                     headers={"Title": title, "Priority": priority, "Tags": "fish"})
        with urllib.request.urlopen(req, timeout=10) as r:
            r.read(256)


def count_start(state, now=None, window=600.0):
    """Note a start; returns how many starts there were in the last `window` seconds (a crash loop
    shows up as many)."""
    now = time.time() if now is None else now
    path = state / "starts.json"
    try:
        starts = [float(t) for t in json.loads(path.read_text()) if now - float(t) < window]
    except (OSError, ValueError, TypeError):
        starts = []
    starts.append(now)
    try:
        path.write_text(json.dumps(starts[-50:]))
    except OSError:
        pass
    return len(starts)


def main(argv=None):
    import argparse
    import os
    from pathlib import Path

    from . import config
    ap = argparse.ArgumentParser(prog="koi-pond alerts")
    ap.add_argument("what", choices=("test", "send"))
    ap.add_argument("kind", nargs="?", default="test")
    ap.add_argument("text", nargs="*")
    a = ap.parse_args(argv)
    cfg = config.load()
    state = Path(os.environ.get("STATE_DIRECTORY") or "/var/lib/koi-pond")
    al = Alerts(cfg["alerts"], state if state.is_dir() else None)
    if not al.on:
        print("No alerts set up: put an ntfy topic in the config's [alerts] ntfy (koi-pond alerts shows how).")
        return 1
    if a.what == "test":
        al.send("test", "Test from the koi pond: alerts work.", wait=True)
        print(f"Sent a test note to {al.server}/{al.topic}")
        return 0
    al.send(a.kind, " ".join(a.text) or "Something needs a look.", wait=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
