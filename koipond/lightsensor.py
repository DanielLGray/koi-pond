"""A room-light sensor on the Pi's I2C pins: BH1750 or TSL2591 (found by itself).

The camera can't measure the room: it adjusts its own exposure. This does, in lux. The pond logs
it, and (light.adapt) dims the projection a little in a dark room - where full brightness glares -
and gives it everything in a bright one. Point the sensor away from the projection (at the ceiling,
or out into the room): if it sees the picture, dimming the picture dims its reading, and so on down.

Reads /dev/i2c-N directly (no extra packages). Enable I2C first: sudo raspi-config nonint do_i2c 0.
"""
from __future__ import annotations

import fcntl
import logging
import math
import os
import threading
import time
from collections import deque

log = logging.getLogger("koipond.light")

I2C_SLAVE = 0x0703
BH1750 = (0x23, 0x5C)
TSL2591 = 0x29
TSL_CMD = 0xA0                  # command bit + normal operation
TSL_GAINS = [(0x00, 1.0), (0x10, 25.0), (0x20, 428.0)]      # low, medium, high
TSL_ATIME = 0x01                # 200 ms integration
TSL_ATIME_MS = 200.0


class I2CBus:
    def __init__(self, bus=1):
        self.fd = os.open(f"/dev/i2c-{int(bus)}", os.O_RDWR)
        self.addr = None

    def _at(self, addr):
        if addr != self.addr:
            fcntl.ioctl(self.fd, I2C_SLAVE, addr)
            self.addr = addr

    def write(self, addr, data):
        self._at(addr)
        os.write(self.fd, bytes(data))

    def read(self, addr, n):
        self._at(addr)
        data = os.read(self.fd, n)
        if len(data) != n:
            raise OSError("short read")
        return data

    def close(self):
        os.close(self.fd)


class BH1750Chip:
    name = "bh1750"

    def __init__(self, bus, addr):
        self.bus, self.addr = bus, addr
        bus.write(addr, [0x01])        # power on
        bus.write(addr, [0x10])        # continuous, 1 lx resolution, 120 ms
        self.ready = time.monotonic() + 0.2

    def lux(self):
        if time.monotonic() < self.ready:
            return None
        hi, lo = self.bus.read(self.addr, 2)
        return ((hi << 8) | lo) / 1.2


class TSL2591Chip:
    """Wide range (0.0002 - 88000 lx); picks its own gain."""
    name = "tsl2591"

    def __init__(self, bus):
        self.bus = bus
        bus.write(TSL2591, [TSL_CMD | 0x12])
        if bus.read(TSL2591, 1)[0] != 0x50:
            raise OSError("not a TSL2591")
        self.gain = 1                   # medium
        bus.write(TSL2591, [TSL_CMD | 0x00, 0x03])     # power on + light sensing
        self._set_gain()

    def _set_gain(self):
        self.bus.write(TSL2591, [TSL_CMD | 0x01, TSL_GAINS[self.gain][0] | TSL_ATIME])
        self.ready = time.monotonic() + 2 * TSL_ATIME_MS / 1000

    def _read16(self, reg):
        self.bus.write(TSL2591, [TSL_CMD | reg])
        lo, hi = self.bus.read(TSL2591, 2)
        return (hi << 8) | lo

    def lux(self):
        if time.monotonic() < self.ready:
            return None
        full, ir = self._read16(0x14), self._read16(0x16)
        if (full >= 0xFFFF or ir >= 0xFFFF or full > 60000) and self.gain > 0:
            self.gain -= 1                              # too bright for this gain
            self._set_gain()
            return None
        if full < 100 and self.gain < len(TSL_GAINS) - 1:
            self.gain += 1                              # too dark to read well
            self._set_gain()
            return None
        if full <= 0:
            return 0.0
        cpl = TSL_ATIME_MS * TSL_GAINS[self.gain][1] / 408.0
        return max(0.0, (full - ir) * (1.0 - ir / full) / cpl)


def detect(bus, kind="auto"):
    if kind in ("auto", "tsl2591"):
        try:
            return TSL2591Chip(bus)
        except OSError:
            if kind == "tsl2591":
                raise
    for addr in BH1750:
        try:
            bus.read(addr, 2)
            return BH1750Chip(bus, addr)
        except OSError:
            continue
    raise OSError("no light sensor answered on I2C (BH1750 at 0x23/0x5C, TSL2591 at 0x29)")


def adapt_level(lux, cfg):
    """How bright to project for this much room light: min_brightness in the dark, rising (on a
    log scale) to full at bright_lux."""
    lo = max(0.01, float(cfg["dark_lux"]))
    hi = max(lo * 1.01, float(cfg["bright_lux"]))
    floor = max(0.3, min(1.0, float(cfg["min_brightness"])))
    if lux is None or not math.isfinite(lux):
        return 1.0
    f = (math.log10(max(lux, lo)) - math.log10(lo)) / (math.log10(hi) - math.log10(lo))
    return floor + (1.0 - floor) * max(0.0, min(1.0, f))


class LightSensor:
    """Reads once a second in a thread; lux is the median of the last five readings."""
    every_s, retry_s = 1.0, 10.0

    def __init__(self, cfg, bus_factory=None):
        self.cfg = cfg
        self.chip = None
        self.readings = deque(maxlen=5)
        self.lux = None
        self.last = 0.0
        self.errors = 0
        self.error = ""
        self.level = 1.0                # smoothed adapt level
        self._bus_factory = bus_factory or (lambda: I2CBus(cfg["bus"]))
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name="light", daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self._stop.set()

    def _run(self):
        while not self._stop.is_set():
            bus = None
            try:
                bus = self._bus_factory()
                self.chip = detect(bus, self.cfg["sensor"])
                log.info("Light sensor: %s", self.chip.name)
                self.readings.clear()
                while not self._stop.is_set():
                    value = self.chip.lux()
                    if value is not None:
                        self.readings.append(value)
                        self.lux = sorted(self.readings)[len(self.readings) // 2]
                        self.last = time.monotonic()
                        self.error = ""
                    self._stop.wait(self.every_s)
            except Exception as e:  # noqa: BLE001 - not wired, I2C off, unplugged...
                self.errors += 1
                if isinstance(e, FileNotFoundError) and "i2c" in str(e):
                    msg = "I2C is off (sudo raspi-config nonint do_i2c 0, then reboot)"
                elif isinstance(e, PermissionError):
                    msg = "no permission for I2C (koi-pond update adds the i2c group; then reboot)"
                else:
                    msg = str(e)[:160]
                if msg != self.error:
                    log.warning("Light sensor: %s - retrying every 10 s", msg)
                self.error = msg
            finally:
                self.chip = None
                if bus is not None:
                    try:
                        bus.close()
                    except OSError:
                        pass
            self._stop.wait(self.retry_s)

    def brightness(self, dt, now=None, *, fallback=1.0):
        """The projection's brightness for the room's light, eased over ~20 s (no pumping)."""
        now = time.monotonic() if now is None else now
        if not self.cfg["adapt"] or self.lux is None:
            self.level = fallback
            return self.level
        want = fallback if self.error or now - self.last > 30 else adapt_level(self.lux, self.cfg)
        self.level += (want - self.level) * min(1.0, dt / 20.0)
        return self.level

    def health(self, now=None):
        now = time.monotonic() if now is None else now
        chip = self.chip
        h = {"lux": None if self.lux is None else round(self.lux, 1),
             "sensor": chip.name if chip else None,
             "silent_s": round(min(now - self.last, 86400), 1) if self.last else None,
             "brightness": round(self.level, 3), "errors": self.errors}
        if self.error:
            h["error"] = self.error
        return h
