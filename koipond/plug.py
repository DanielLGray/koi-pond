"""A Shelly smart plug for the projector, over the local network (no cloud account).

  * Measures the projector's power: logged with the pond's metrics.
  * night_off: switches the projector off when the pond has gone dark for the night (after
    off_after_minutes), and back on when night hours end, a grown-up skips the night, or someone
    wakes the pond. Only enable this on a projector that supports direct power-off and starts
    automatically when power returns.

Gen1 plugs (Shelly Plug / Plug S): /relay/0 and /meter/0. Gen2 and later (Plus Plug, Gen3, Gen4):
/rpc/Switch.GetStatus and /rpc/Switch.Set. Leave the plug's own password off for Gen2+ (their
digest login isn't supported here); Gen1 can use one (user admin).

Also a command: python3 -m koipond.plug status|on|off (koi-pond plug ...).
"""
from __future__ import annotations

import base64
import json
import logging
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

log = logging.getLogger("koipond.plug")


class Shelly:
    def __init__(self, host, password="", timeout=3.0):
        host = host.strip()
        self.base = host.rstrip("/") if host.startswith(("http://", "https://")) else f"http://{host}"
        self.password = password
        self.timeout = timeout
        self.gen = None

    def _get(self, path):
        req = urllib.request.Request(self.base + path)
        if self.password and self.gen == 1:
            token = base64.b64encode(f"admin:{self.password}".encode()).decode()
            req.add_unredirected_header("Authorization", "Basic " + token)
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            body = r.read(65536)
        data = json.loads(body)
        if not isinstance(data, dict) or "error" in data:
            raise ValueError("unexpected answer from the plug")
        return data

    def _generation(self):
        if self.gen is None:
            info = self._get("/shelly")
            self.gen = int(info.get("gen", 1)) if isinstance(info.get("gen", 1), int) else 1
        return self.gen

    def status(self):
        """{"on": bool, "watts": float or None}"""
        if self._generation() >= 2:
            s = self._get("/rpc/Switch.GetStatus?id=0")
            if not isinstance(s.get("output"), bool):
                raise ValueError("missing switch status")
            watts = s.get("apower")
            temp = (s.get("temperature") or {}).get("tC") if isinstance(s.get("temperature"), dict) else None
            return {"on": bool(s.get("output")), "watts": _num(watts), "plug_temp_c": _num(temp)}
        relay = self._get("/relay/0")
        if not isinstance(relay.get("ison"), bool):
            raise ValueError("missing relay status")
        try:
            watts = self._get("/meter/0").get("power")
        except (OSError, ValueError):
            watts = None
        return {"on": bool(relay.get("ison")), "watts": _num(watts), "plug_temp_c": None}

    def set(self, on):
        if self._generation() >= 2:
            reply = self._get("/rpc/Switch.Set?id=0&on=" + ("true" if on else "false"))
            if not isinstance(reply.get("was_on"), bool):
                raise ValueError("switch did not acknowledge the request")
        else:
            reply = self._get("/relay/0?turn=" + ("on" if on else "off"))
            if reply.get("ison") is not on:
                raise ValueError("relay did not switch")


def _num(v):
    return round(float(v), 1) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


class Plug:
    """Talks to the plug from a thread: a slow or missing plug never holds up the picture."""

    def __init__(self, cfg, shelly=None, marker=None):
        self.cfg = cfg
        # A file that says "the pond switched the projector off for the night": if the pond restarts
        # (or the Pi was off) before morning, it still knows to switch it back on
        self.marker = Path(marker) if marker else None
        self.shelly = shelly or Shelly(cfg["host"], cfg.get("password", ""))
        self.poll_every = max(5.0, float(cfg["poll_seconds"]))
        self.off_after = float(cfg["off_after_minutes"]) * 60.0
        self.state = {"on": None, "watts": None, "plug_temp_c": None}
        self.last_ok = 0.0
        self.errors = 0
        self.error = ""
        self.want = None          # what the pond last asked for (None: leave it alone)
        self.sent = None          # what we last told the plug
        self.night_since = None   # when the pond went dark for the night
        self.switched = []        # (when, on) - for the log
        self.restore = self.marker is not None and self.marker.exists()
        if self.restore:
            self.want = self.sent = False
        self._wake = threading.Event()
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name="plug", daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self._stop.set()
        self._wake.set()

    def night(self, dark_for_night, now=None):
        """Called every frame with whether the pond is dark for the night (not just resting, and not
        woken). Decides what the plug should be; the thread does the talking."""
        if not self.cfg["night_off"]:
            return
        now = time.monotonic() if now is None else now
        if dark_for_night:
            if self.night_since is None:
                self.night_since = now
            want = False if now - self.night_since >= self.off_after else self.want
        else:
            self.night_since = None
            want = True if self.want is False or self.sent is False else self.want
        if want is not None and want != self.want:
            self.want = want
            self._wake.set()

    def _switch(self, on):
        # Only restore power if the pond turned it off. Check immediately before the night
        # switch, since a person may have switched it off since our last status poll.
        if not on and not self.restore:
            if not self.shelly.status()["on"]:
                self.sent = False
                return
            if self.want is not False or self._stop.is_set():
                return
            # Write first. A restart or lost reply after the relay opens must not strand the
            # projector, and if storage is unavailable it's safer to leave the power on.
            if self.marker is not None:
                self.marker.write_text(f"{time.time():.0f}\n")
            self.restore = True
        elif on and not self.restore:
            self.sent = True
            return
        self.sent = None   # even a timeout can mean the relay switched but the reply was lost
        self.shelly.set(on)
        if on:
            if self.marker is not None:
                self.marker.unlink(missing_ok=True)
            self.restore = False
        self.sent = on
        self.switched.append((time.time(), on))
        log.info("Smart plug: projector %s", "on" if on else "off (night)")

    def _run(self):
        next_poll = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            try:
                # night() can change the request while the network call is in flight.
                requested = self.want
                if requested is not None and requested != self.sent:
                    self._switch(requested)
                    next_poll = 0.0
                if now >= next_poll:
                    self.state = self.shelly.status()
                    self.last_ok = time.monotonic()
                    self.error = ""
                    next_poll = now + self.poll_every
            except Exception as e:  # noqa: BLE001 - offline, wrong address, timeout...
                self.errors += 1
                # Both the journal and health metrics can be bundled for sharing.
                msg = f"can't reach the plug ({type(getattr(e, 'reason', e)).__name__})"
                if msg != self.error:
                    log.warning("Smart plug: %s - retrying", msg)
                self.error = msg
                next_poll = now + max(self.poll_every, 30.0)
            self._wake.wait(max(0.5, next_poll - time.monotonic()))
            self._wake.clear()

    def take_switches(self):
        out, self.switched = self.switched, []
        return out

    def health(self, now=None):
        now = time.monotonic() if now is None else now
        h = dict(self.state, silent_s=round(min(now - self.last_ok, 86400), 1) if self.last_ok else None,
                 errors=self.errors, night_off=bool(self.cfg["night_off"]), poll_seconds=self.poll_every)
        if self.error:
            h["error"] = self.error
        return h


def main(argv=None):
    import argparse
    import sys

    from . import config as config_mod

    ap = argparse.ArgumentParser(prog="koi-pond plug", description="The projector's Shelly smart plug.")
    ap.add_argument("action", nargs="?", default="status", choices=("status", "on", "off"))
    ap.add_argument("--config")
    args = ap.parse_args(argv)
    cfg = config_mod.load(args.config)["plug"]
    if not cfg["host"]:
        raise SystemExit("No plug set up: put its address under [plug] host = \"...\" in the config.")
    shelly = Shelly(cfg["host"], cfg.get("password", ""))
    try:
        if args.action != "status":
            shelly.set(args.action == "on")
        s = shelly.status()
    except (OSError, ValueError) as e:
        raise SystemExit(f"Couldn't reach the plug at {cfg['host']}: {e}")
    watts = "?" if s["watts"] is None else f"{s['watts']:.0f} W"
    print(f"Projector plug ({cfg['host']}, Shelly gen {shelly.gen}): {'on' if s['on'] else 'off'}, {watts}")
    if args.action == "off" and cfg["enabled"]:
        print("(The pond may switch it back on: it does when night hours end or someone wakes it.)",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
