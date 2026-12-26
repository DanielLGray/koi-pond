"""What's plugged in: the pond finds its optional devices by itself ([devices] auto).

At start-up it looks for, and uses, each optional device whose `enabled` is "auto" (the default):

  * the LD2450 radar and the floor lidar (LD06/LD19, RPLIDAR) on USB serial adapters: each adapter
    is listened to at each device's speed until one of them answers, so both can be plugged in at
    once (what each by-id name turned out to be is remembered: plugged.json)
  * a light sensor on I2C (BH1750, TSL2591), if I2C is on
  * a USB microphone (hearing.py), and a USB speaker for the wired sound ([audio] output = "auto":
    a USB speaker when there is one, else the Pi's own sound output, as before)

`enabled = true` uses a device as configured even if it isn't found (it keeps trying); `enabled =
false` keeps it off even when it's plugged in. The floor camera needs nothing: the pond always
listens for it.

While it runs, it checks every 30 seconds what's plugged in (USB serial adapters, sound cards, I2C).
When that changes - something plugged in or out - it restarts at the next quiet moment (the floor
empty for a minute, or resting), so the new device is found and used. `koi-pond devices` shows what
it found.
"""
from __future__ import annotations

import glob
import json
import logging
import os
import re
import subprocess
import time

log = logging.getLogger("koipond.detect")

FILE = "plugged.json"       # in the state folder: what was found, and what each serial adapter turned out to be
CARD = re.compile(r"^card (\d+): (\S+) \[(.*?)\], device (\d+):")
# A microphone or webcam with a headphone socket also lists as a card that plays: not a speaker
NOT_A_SPEAKER = re.compile(r"mic|cam|brio|yeti|snowball|at2020|headset", re.I)


def serial_ports():
    """USB serial adapters, by their stable by-id names where there are any (each once)."""
    out, seen = [], set()
    for pattern in ("/dev/serial/by-id/*", "/dev/ttyUSB*", "/dev/ttyACM*"):
        for p in sorted(glob.glob(pattern)):
            real = os.path.realpath(p)
            if real not in seen:
                seen.add(real)
                out.append(p)
    return out


def probe_serial(port, serial_mod=None, listen_s=0.7, first=None):
    """What answers on this serial port: "radar", "ld06", "rplidar", or None. first: what it was
    last time, asked first (a device moved to another adapter is still found)."""
    if serial_mod is None:
        import serial as serial_mod      # python3-serial (the installer adds it)
    from .lidar import LDReader
    from .radar import BAUD as RADAR_BAUD, FrameReader

    def listen(baud, reader):
        try:
            link = serial_mod.Serial(port, baud, timeout=0.1)
        except (OSError, ValueError) as e:
            log.debug("Couldn't open %s at %d (%s)", port, baud, e)
            return False
        try:
            end = time.monotonic() + listen_s
            while time.monotonic() < end:
                if reader.feed(link.read(256)):
                    return True
            return False
        except (OSError, ValueError) as e:     # (a busy or odd device: not one of ours)
            log.debug("Couldn't read %s at %d (%s)", port, baud, e)
            return False
        finally:
            try:
                link.close()
            except (OSError, ValueError):
                pass

    def rplidar():
        for baud in (115200, 460800, 256000):
            if _rp_probe(port, serial_mod, baud):
                return True
        return False

    tries = {"radar": lambda: listen(RADAR_BAUD, FrameReader()), "ld06": lambda: listen(230400, LDReader()),
             "rplidar": rplidar}
    order = ([first] if first in tries else []) + [k for k in tries if k != first]
    for kind in order:
        if tries[kind]():
            return kind
    return None


def _rp_probe(port, serial_mod, baud):
    """True if an RPLIDAR answers on this port at this speed (its scan stopped again after)."""
    from .lidar import Lidar
    try:
        link = serial_mod.Serial(port, baud, timeout=0.1)
    except (OSError, ValueError):
        return False
    try:
        if Lidar._handshake(link, "rplidar"):
            try:                       # (stop the scan it just started: it's only a look)
                from .lidar import RP_STOP, rp_command
                link.write(rp_command(RP_STOP))
            except (OSError, ValueError, ImportError):
                pass
            return True
    except (OSError, ValueError):
        pass
    finally:
        try:
            link.close()
        except (OSError, ValueError):
            pass
    return False


def light_sensor(bus=1):
    """"tsl2591", "bh1750", or None (no I2C, or nothing answered)."""
    if not os.path.exists(f"/dev/i2c-{int(bus)}"):
        return None
    from .lightsensor import I2CBus, detect as chip
    try:
        b = I2CBus(bus)
    except OSError:
        return None
    try:
        return chip(b).name
    except OSError:
        return None
    finally:
        try:
            b.close()
        except OSError:
            pass


def usb_card(kind, run=subprocess.run):
    """The ALSA device of a USB sound card for "playback" (aplay -l) or "capture" (arecord -l)."""
    tool = "aplay" if kind == "playback" else "arecord"
    try:
        out = run([tool, "-l"], capture_output=True, text=True, timeout=10).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        m = CARD.match(line.strip())
        if m and "usb" in line.lower():
            if kind == "playback" and NOT_A_SPEAKER.search(line):
                continue
            return f"plughw:CARD={m.group(2)},DEV={m.group(4)}"
    return None


def fingerprint():
    """What's plugged in, cheaply: serial adapters, sound cards, I2C. Changes when something is
    plugged in or out."""
    try:
        cards = open("/proc/asound/cards").read()
    except OSError:
        cards = ""
    return (tuple(serial_ports()), cards.strip(), os.path.exists("/dev/i2c-1"))


def wants(value):
    """An `enabled` setting: True, False, or "auto" (find out)."""
    return "auto" if value == "auto" else bool(value)


def scan(cfg, state=None, serial_mod=None, run=subprocess.run, ports=None):
    """Look for every device set to "auto". Returns {"radar": port, "lidar": (port, model),
    "light": chip, "microphone": device, "output": device} (only what was found)."""
    found = {}
    known = {}
    path = None if state is None else state / FILE
    if path is not None:
        try:
            known = {k: v for k, v in json.loads(path.read_text()).get("serial", {}).items()
                     if v in ("radar", "ld06", "rplidar")}
        except (OSError, ValueError, AttributeError):
            known = {}
    want_radar = wants(cfg["radar"]["enabled"]) == "auto" and cfg["radar"]["port"] in ("", "auto")
    want_lidar = wants(cfg["lidar"]["enabled"]) == "auto" and cfg["lidar"]["port"] in ("", "auto")
    # ("auto" with a port of its own: there if that port is)
    if wants(cfg["radar"]["enabled"]) == "auto" and not want_radar and os.path.exists(cfg["radar"]["port"]):
        found["radar"] = cfg["radar"]["port"]
    if wants(cfg["lidar"]["enabled"]) == "auto" and not want_lidar and os.path.exists(cfg["lidar"]["port"]):
        found["lidar"] = (cfg["lidar"]["port"], cfg["lidar"]["model"])
    if want_radar or want_lidar:
        try:
            if serial_mod is None:
                import serial as serial_mod
        except ImportError:
            serial_mod = None
            log.info("python3-serial isn't installed: not looking for a radar or a lidar")
        for port in (serial_ports() if ports is None else ports):
            if serial_mod is None:
                break
            if port in (found.get("radar"), (found.get("lidar") or ("",))[0]):
                continue                    # (set in the config)
            try:
                # (what it was last time is asked first: quick, and still right if it was moved)
                kind = probe_serial(port, serial_mod, first=known.get(port))
            except Exception as e:  # noqa: BLE001 - one odd adapter mustn't stop the others being found
                log.debug("Couldn't look at %s (%s)", port, e)
                kind = None
            if kind:
                known[port] = kind          # (nothing answering isn't kept: it may be switched on later)
            else:
                known.pop(port, None)
            if kind == "radar" and "radar" not in found:
                found["radar"] = port
            elif kind in ("ld06", "rplidar") and "lidar" not in found:
                found["lidar"] = (port, kind)
    if wants(cfg["light"]["enabled"]) == "auto":
        chip = light_sensor(int(cfg["light"]["bus"]))
        if chip:
            found["light"] = chip
    if wants(cfg["audio"]["microphone"]) == "auto":
        from .hearing import find_microphone
        dev = find_microphone(cfg["audio"]["microphone_device"], run)
        if dev:
            found["microphone"] = dev
    if cfg["audio"]["output"] == "auto":
        dev = usb_card("playback", run)
        if dev:
            found["output"] = dev
    if path is not None:
        try:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"serial": {k: v for k, v in known.items() if "/by-id/" in k},
                                       "found": {k: (list(v) if isinstance(v, tuple) else v) for k, v in found.items()},
                                       "t": round(time.time())}))
            os.replace(tmp, path)
        except OSError:
            pass
    for name, what in found.items():
        log.info("Found %s: %s", name, what)
    return found


class Watch:
    """Something plugged in or out (every 30 s): restart at a quiet moment to use it."""
    EVERY = 30.0

    def __init__(self, now, finger=fingerprint):
        self.finger = finger
        self.last = finger()
        self.next = now + self.EVERY
        self.changed = None         # when a change was noticed (monotonic)

    def poll(self, now):
        """True once something has been plugged in or out (and stays true)."""
        if self.changed is None and now >= self.next:
            self.next = now + self.EVERY
            fp = self.finger()
            if fp != self.last:
                self.changed = now
                log.info("Something was plugged in or out: restarting to use it at the next quiet moment")
        return self.changed is not None
