"""Radar (HLK-LD2450), light sensor (BH1750 / TSL2591) and Shelly smart plug."""
import base64
import json
import os
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

from koipond import config, lightsensor, plug, radar  # noqa: E402
from koipond.rest import Rest  # noqa: E402
from koipond.scenes.test import corner_points  # noqa: E402

CFG = config.load("/nonexistent")


def wait_until(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


# ------------------------------------------------------------------ radar
def enc(v):
    """The LD2450's sign-magnitude: top bit set = positive."""
    return struct.pack("<H", (abs(v) | 0x8000) if v >= 0 else abs(v))


def frame(*targets):
    body = b""
    for i in range(3):
        if i < len(targets):
            x, y, s = targets[i]
            body += enc(x) + enc(y) + enc(s) + struct.pack("<H", 360)
        else:
            body += bytes(8)
    return radar.HEADER + body + radar.FOOTER


def test_decodes_the_datasheet_example():
    raw = radar.HEADER + bytes.fromhex("0E03B186 10004001") + bytes(16) + radar.FOOTER
    assert radar.parse_frame(raw) == [(-782, 1713, -16)]
    assert radar.parse_frame(frame()) == []
    assert radar.parse_frame(raw[:-1] + b"\x00") is None          # bad tail


def test_frames_come_out_of_a_messy_stream():
    r = radar.FrameReader()
    stream = b"\x01\x02garbage" + frame((100, 2000, 0)) + frame((-300, 1500, 12))[:13]
    out = r.feed(stream)
    assert out == [[(100, 2000, 0)]]
    out = r.feed(frame((-300, 1500, 12))[13:] + radar.HEADER + b"\x00" * 26 + b"XX" + frame((5, 900, -3)))
    assert out == [[(-300, 1500, 12)], [(5, 900, -3)]] and r.bad >= 1   # a torn frame is skipped


class FakeSerial:
    def __init__(self, data, chunk=7):
        self.data, self.chunk, self.closed = bytearray(data), chunk, False

    def read(self, n):
        if not self.data:
            time.sleep(0.01)
            return b""
        out = bytes(self.data[:min(n, self.chunk)])
        del self.data[:len(out)]
        return out

    def close(self):
        self.closed = True


def rcfg(**kw):
    return dict(CFG["radar"], enabled=True, **kw)


def test_radar_presence_and_hold():
    link = FakeSerial(frame((200, 2500, 30)) * 3)
    r = radar.Radar(rcfg(hold_seconds=60.0), opener=lambda: link).start()
    try:
        assert wait_until(lambda: r.frames == 3)
        now = time.monotonic()
        assert r.present(now) and r.present(now + 59) and not r.present(now + 61)
        s = r.status(now)
        assert s["targets"] == [{"x_mm": 200, "y_mm": 2500, "speed_cm_s": 30}] and s["people"] == 1
    finally:
        r.stop()


def test_radar_ignores_people_beyond_its_range():
    r = radar.Radar(rcfg(max_range_m=3.0), opener=lambda: FakeSerial(b""))
    r._frame([(0, 4500, 0)], now=10.0)
    assert not r.present(10.0)
    r._frame([(1000, 2500, 0)], now=11.0)
    assert r.present(11.0)


def test_no_hold_still_counts_a_live_radar_frame():
    r = radar.Radar(rcfg(hold_seconds=0))
    r._frame([(200, 1000, 1)], now=5)
    assert r.present(5.03)
    r._frame([], now=5.1)
    assert not r.present(5.12)


def test_radar_floor_respects_max_range_and_reports_actual_presence():
    size = (960, 540)
    floor = [[-1500, 3700], [1500, 3700], [1500, 1000], [-1500, 1000]]
    r = radar.Radar(rcfg(max_range_m=3.0, floor=floor, hold_seconds=0))
    r._frame([(0, 3500, 0)], now=10)
    assert not r.present(10, size) and not r.on_floor(size, 10)
    r._frame([(2400, 1200, 0)], now=11)
    assert not r.present(11, size) and not r.health(11)["present"]


def test_radar_floor_maps_positions_and_only_counts_the_floor():
    # The radar 1 m in front of the middle of the floor's bottom edge, looking up it
    size = (1280, 720)
    floor = [[-1500, 3700], [1500, 3700], [1500, 1000], [-1500, 1000]]       # corners 1-4, in mm
    r = radar.Radar(rcfg(floor=floor, hold_seconds=0.0), opener=lambda: FakeSerial(b""))
    r._frame([(-1500, 3700, 0)], now=5.0)
    (px, py), = r.on_floor(size, now=5.0)
    cx, cy = corner_points(size)[0]
    assert abs(px - cx) < 1 and abs(py - cy) < 1
    assert r.present(5.0, size)
    r._frame([(2900, 2000, 0)], now=6.0)            # someone on the sofa, well off the floor
    assert r.present(6.0) and not r.present(6.0, size)


def test_radar_keystone_applies_once_after_restart(tmp_path):
    from koipond.keystone import Keystone
    ks = Keystone(tmp_path)
    cfg = rcfg(floor=corner_points(ks.size))
    r = radar.Radar(cfg)
    r.use_keystone(ks)
    ks.corners = [[.1, 0], [.9, 0], [.9, 1], [.1, 1]]
    ks.save()
    for reader in (r, radar.Radar(cfg)):
        reader.use_keystone(Keystone(tmp_path))
        reader._frame([(160, 270, 0)], now=5)
        (x, y), = reader.on_floor(ks.size, now=5)
        assert abs(x-80) < .01 and abs(y-270) < .01


def test_radar_reconnects_and_reports_a_missing_package():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise OSError("no USB serial adapter found")
        return FakeSerial(frame((0, 1000, 0)))
    r = radar.Radar(rcfg(), opener=flaky)
    r.retry_s = 0.05
    r.start()
    try:
        assert wait_until(lambda: r.frames >= 1)
        assert r.errors == 1 and not r.error
    finally:
        r.stop()

    def no_pyserial():
        raise ImportError("No module named 'serial'")
    r2 = radar.Radar(rcfg(), opener=no_pyserial).start()
    r2.thread.join(2)
    assert not r2.thread.is_alive() and "python3-serial" in r2.health()["error"]


def test_finds_a_usb_serial_adapter(monkeypatch):
    monkeypatch.setattr(radar.glob, "glob", lambda p: ["/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0"]
                        if "by-id" in p else [])
    assert radar.find_port().endswith("USB_Serial-if00-port0")
    monkeypatch.setattr(radar.glob, "glob", lambda p: [])
    assert radar.find_port() is None


# ------------------------------------------------------------------ light sensor
class FakeBus:
    def __init__(self, devices):
        self.devices = devices      # addr -> handler(write bytes) / reader
        self.reg = {}
        self.closed = threading.Event()

    def close(self):
        self.closed.set()

    def write(self, addr, data):
        if addr not in self.devices:
            raise OSError("no ACK")
        self.devices[addr].write(bytes(data))

    def read(self, addr, n):
        if addr not in self.devices:
            raise OSError("no ACK")
        return self.devices[addr].read(n)


class FakeBH1750:
    def __init__(self, lux):
        self.lux, self.cmds = lux, []

    def write(self, data):
        self.cmds.append(data)

    def read(self, n):
        raw = int(self.lux * 1.2)
        return bytes([raw >> 8, raw & 0xFF])


class FakeTSL2591:
    def __init__(self, full, ir):
        self.full, self.ir, self.reg, self.gain_writes = full, ir, 0, []

    def write(self, data):
        self.reg = data[0] & 0x1F
        if len(data) > 1 and self.reg == 0x01:
            self.gain_writes.append(data[1] & 0x30)

    def read(self, n):
        if self.reg == 0x12:
            return bytes([0x50])
        v = {0x14: self.full, 0x16: self.ir}[self.reg]
        return bytes([v & 0xFF, v >> 8])


def test_bh1750_reads_lux(monkeypatch):
    dev = FakeBH1750(321.0)
    chip = lightsensor.detect(FakeBus({0x23: dev}))
    assert chip.name == "bh1750" and dev.cmds[:2] == [b"\x01", b"\x10"]
    chip.ready = 0
    assert abs(chip.lux() - 321.0) < 1


def test_tsl2591_reads_lux_and_picks_its_gain():
    dev = FakeTSL2591(full=5000, ir=1000)
    chip = lightsensor.detect(FakeBus({0x29: dev}))
    assert chip.name == "tsl2591"
    chip.ready = 0
    lux = chip.lux()
    cpl = 200 * 25 / 408
    assert abs(lux - (5000 - 1000) * (1 - 1000 / 5000) / cpl) < 0.01
    dev.full = 65535                      # saturated: drops to low gain, no reading this time
    chip.ready = 0
    assert chip.lux() is None and chip.gain == 0 and dev.gain_writes[-1] == 0x00


def test_no_light_sensor_says_so():
    with pytest.raises(OSError, match="no light sensor"):
        lightsensor.detect(FakeBus({}))


def test_brightness_follows_the_room_on_a_log_scale():
    c = CFG["light"]
    assert lightsensor.adapt_level(0.2, c) == pytest.approx(0.7)     # dark room: dimmer, less glare
    assert lightsensor.adapt_level(10.0, c) == pytest.approx(0.85)   # halfway, on a log scale
    assert lightsensor.adapt_level(5000.0, c) == 1.0
    assert lightsensor.adapt_level(None, c) == 1.0


def test_light_sensor_thread_smooths_and_eases():
    dev = FakeBH1750(0.5)
    s = lightsensor.LightSensor(dict(CFG["light"], enabled=True), bus_factory=lambda: FakeBus({0x23: dev}))
    s.every_s = 0.02
    s.start()
    try:
        assert wait_until(lambda: s.lux is not None)
        now = time.monotonic()
        b = [s.brightness(1.0, now) for _ in range(100)]
        assert b[0] > 0.95 and abs(b[-1] - 0.7) < 0.01      # eased down over ~20 s, not at once
        assert s.health()["sensor"] == "bh1750"
    finally:
        s.stop()


def test_light_sensor_retries_when_not_wired():
    def no_bus():
        raise FileNotFoundError("/dev/i2c-1")
    s = lightsensor.LightSensor(dict(CFG["light"], enabled=True), bus_factory=no_bus)
    s.retry_s = 0.02
    s.start()
    try:
        assert wait_until(lambda: s.errors >= 2)
        assert "i2c" in s.health()["error"] and s.brightness(1.0) == pytest.approx(1.0, abs=0.01)
    finally:
        s.stop()


def test_light_sensor_reopens_failed_bus_and_closes_it_on_stop():
    failed, working = FakeBus({}), FakeBus({0x23: FakeBH1750(5)})
    buses = iter([failed, working])
    s = lightsensor.LightSensor(CFG["light"], bus_factory=lambda: next(buses))
    s.every_s = s.retry_s = .01
    s.start()
    try:
        assert wait_until(lambda: s.lux is not None, timeout=1)
    finally:
        s.stop()
    assert failed.closed.wait(1) and working.closed.wait(1)


def test_unavailable_lux_uses_camera_brightness():
    s = lightsensor.LightSensor(CFG["light"])
    assert s.brightness(.03, now=100, fallback=.86) == .86
    s.lux, s.last = 0, 100
    assert s.brightness(20, now=101, fallback=.86) == .7
    assert s.brightness(20, now=131, fallback=.86) == .86


# ------------------------------------------------------------------ smart plug
class FakeShellyHandler(BaseHTTPRequestHandler):
    state = {"on": True, "gen": 2, "watts": 61.5, "password": ""}

    def log_message(self, *a):
        pass

    def reply(self, data, code=200):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        s = self.state
        if s["password"]:
            want = "Basic " + base64.b64encode(f"admin:{s['password']}".encode()).decode()
            if self.headers.get("Authorization") != want and self.path != "/shelly":
                return self.reply({"error": "auth"}, 401)
        if self.path == "/shelly":
            return self.reply({"gen": 2, "id": "shellyplusplugus-1"} if s["gen"] == 2 else {"type": "SHPLG-S"})
        if s["gen"] == 2 and self.path == "/rpc/Switch.GetStatus?id=0":
            return self.reply({"id": 0, "output": s["on"], "apower": s["watts"] if s["on"] else 0.0,
                               "temperature": {"tC": 31.2}})
        if s["gen"] == 2 and self.path.startswith("/rpc/Switch.Set?id=0&on="):
            was = s["on"]
            s["on"] = self.path.endswith("true")
            return self.reply({"was_on": was})
        if s["gen"] == 1 and self.path.startswith("/relay/0"):
            if "turn=" in self.path:
                s["on"] = self.path.endswith("on")
            return self.reply({"ison": s["on"]})
        if s["gen"] == 1 and self.path == "/meter/0":
            return self.reply({"power": s["watts"] if s["on"] else 0.0})
        self.reply({"error": "not found"}, 404)


@pytest.fixture
def shelly_server():
    FakeShellyHandler.state = {"on": True, "gen": 2, "watts": 61.5, "password": ""}
    server = HTTPServer(("127.0.0.1", 0), FakeShellyHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"127.0.0.1:{server.server_address[1]}", FakeShellyHandler.state
    server.shutdown()
    server.server_close()


def test_shelly_gen2_status_and_switching(shelly_server):
    host, state = shelly_server
    s = plug.Shelly(host)
    assert s.status() == {"on": True, "watts": 61.5, "plug_temp_c": 31.2} and s.gen == 2
    s.set(False)
    assert state["on"] is False and s.status()["watts"] == 0.0


def test_shelly_gen1_with_a_password(shelly_server):
    host, state = shelly_server
    state.update(gen=1, password="secret")
    s = plug.Shelly(host, "secret")
    assert s.status()["on"] is True and s.status()["watts"] == 61.5
    s.set(False)
    assert state["on"] is False
    with pytest.raises(OSError):
        plug.Shelly(host, "wrong").status()


@pytest.mark.parametrize("gen,reply", [(1, {"ison": True}), (2, {})])
def test_a_missing_or_wrong_switch_ack_is_a_failure(gen, reply, monkeypatch):
    client = plug.Shelly("fake")
    client.gen = gen
    monkeypatch.setattr(client, "_get", lambda path: reply)
    with pytest.raises(ValueError):
        client.set(False)


class FakeShelly:
    def __init__(self):
        self.on, self.sets, self.gen = True, [], 2

    def status(self):
        return {"on": self.on, "watts": 60.0 if self.on else 0.0, "plug_temp_c": None}

    def set(self, on):
        self.sets.append(on)
        self.on = on


def pcfg(**kw):
    return dict(CFG["plug"], enabled=True, host="x", **kw)


def test_projector_off_for_the_night_and_back_in_the_morning():
    fake = FakeShelly()
    p = plug.Plug(pcfg(night_off=True, off_after_minutes=2.0), shelly=fake).start()
    try:
        p.night(False, now=0.0)
        p.night(True, now=10.0)             # dark for the night...
        p.night(True, now=100.0)
        time.sleep(0.2)
        assert fake.sets == []               # ...not for two minutes yet
        p.night(True, now=131.0)
        assert wait_until(lambda: fake.sets == [False])
        p.night(True, now=500.0)
        p.night(False, now=30000.0)          # morning (or a grown-up woke it)
        assert wait_until(lambda: fake.sets == [False, True])
        assert [on for _, on in p.take_switches()] == [False, True]
        assert wait_until(lambda: p.health()["on"] is True)
    finally:
        p.stop()


def test_a_restart_overnight_still_switches_the_projector_back_on(tmp_path):
    marker = tmp_path / "plug-night-off"
    fake = FakeShelly()
    p = plug.Plug(pcfg(night_off=True, off_after_minutes=0.0), shelly=fake, marker=marker).start()
    try:
        p.night(True, now=0.0)
        assert wait_until(lambda: fake.sets == [False] and marker.exists())
    finally:
        p.stop()
    # The pond (or the whole Pi) restarts after night hours have ended: the new pond never saw it
    # switch the projector off, but the note says it did
    later = plug.Plug(pcfg(night_off=True), shelly=fake, marker=marker).start()
    try:
        later.night(False, now=5.0)
        assert wait_until(lambda: fake.sets == [False, True])
        assert wait_until(lambda: not marker.exists())
    finally:
        later.stop()


def test_plug_leaves_a_projector_alone_that_it_didnt_switch_off():
    fake = FakeShelly()
    fake.on = False                          # someone switched it off themselves
    p = plug.Plug(pcfg(night_off=True), shelly=fake).start()
    try:
        for t in range(0, 600, 10):
            p.night(False, now=float(t))
        time.sleep(0.2)
        assert fake.sets == []
    finally:
        p.stop()


def test_plug_wake_during_a_slow_switch_off_restores_power(tmp_path):
    fake = FakeShelly()
    started, finish = threading.Event(), threading.Event()
    switch = fake.set

    def slow(on):
        if not on:
            started.set()
            finish.wait(3)
        switch(on)

    fake.set = slow
    marker = tmp_path / "plug-night-off"
    p = plug.Plug(pcfg(night_off=True, off_after_minutes=0), shelly=fake, marker=marker).start()
    try:
        p.night(True)
        assert started.wait(2)
        p.night(False)
        finish.set()
        assert wait_until(lambda: fake.on and fake.sets == [False, True] and not marker.exists())
        assert [v for _, v in p.take_switches()] == [False, True]
    finally:
        finish.set()
        p.stop()


def test_already_off_before_night_is_left_off_in_the_morning(tmp_path):
    fake = FakeShelly()
    fake.on = False
    marker = tmp_path / "plug-night-off"
    p = plug.Plug(pcfg(night_off=True, off_after_minutes=0), shelly=fake, marker=marker)
    p.night(True)
    p.start()
    try:
        assert wait_until(lambda: p.last_ok > 0)
        p.night(False)
        time.sleep(.1)
        assert not fake.sets and not marker.exists()
    finally:
        p.stop()


def test_an_unwritable_marker_does_not_strand_the_projector(tmp_path):
    fake = FakeShelly()
    marker = tmp_path / "missing" / "plug-night-off"
    p = plug.Plug(pcfg(night_off=True, off_after_minutes=0), shelly=fake, marker=marker)
    p.night(True)
    p.start()
    try:
        assert wait_until(lambda: p.errors or fake.sets)
        assert not fake.sets and p.errors
    finally:
        p.stop()


@pytest.mark.parametrize("night,skip,restore", [(False, False, True), (True, False, False), (True, True, True)])
def test_plug_can_restore_power_before_hdmi_appears(tmp_path, monkeypatch, night, skip, restore):
    from koipond import app, display, rest, weather
    from test_rest import run_args

    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    path = tmp_path / "pond.toml"
    path.write_text('[plug]\nenabled = true\nhost = "fake"\nnight_off = true\n[rest]\nnight = "19:00-07:00"\n')
    (tmp_path / "plug-night-off").write_text("1")
    if skip:
        (tmp_path / rest.SKIP_FILE).write_text("tonight")
    monkeypatch.setattr(display, "will_use_kms", lambda *a: True)
    monkeypatch.setattr(display, "connected_outputs", lambda: [])
    monkeypatch.setattr(app, "should_mute_console", lambda *a: False)
    monkeypatch.setattr(weather, "clock_trusted", lambda: True)
    monkeypatch.setattr(Rest, "is_night", lambda *a: night)
    fake = FakeShelly()
    fake.on = False
    monkeypatch.setattr(plug, "Shelly", lambda *a: fake)

    def waiting(outputs, sleep, should_stop, ping):
        ping()
        if restore:
            assert wait_until(lambda: fake.on, timeout=1)
        return []    # stop without starting a real display

    monkeypatch.setattr(rest, "wait_for_projector", waiting)
    assert app.run(run_args(config=str(path), frames=0)) == 0
    assert fake.sets == ([True] if restore else [])


def test_without_night_off_the_plug_only_measures():
    fake = FakeShelly()
    p = plug.Plug(pcfg(night_off=False), shelly=fake).start()
    try:
        p.night(True, now=0.0)
        p.night(True, now=10000.0)
        assert wait_until(lambda: p.health()["watts"] == 60.0)
        assert fake.sets == []
    finally:
        p.stop()


def test_plug_command(shelly_server, tmp_path, capsys):
    host, state = shelly_server
    c = tmp_path / "c.toml"
    c.write_text(f'[plug]\nenabled = true\nhost = "{host}"\n')
    assert plug.main(["off", "--config", str(c)]) == 0
    assert state["on"] is False and "off" in capsys.readouterr().out
    c.write_text('[plug]\nenabled = true\nhost = "127.0.0.1:9"\n')
    with pytest.raises(SystemExit, match="Couldn't reach"):
        plug.main(["status", "--config", str(c)])


# ------------------------------------------------------------------ rest mode and the plug
def test_night_wakes_requires_actual_activity_and_remembers_sensor_wakes(tmp_path):
    settings = dict(CFG["rest"], night_wakes=True)
    r = Rest(settings)
    r._is_night = lambda *args: True
    r.update(.1, 10, False, False)
    assert r.night_dark
    r.update(.1, 11, True, False)
    assert not r.night_dark and r.woken_at_night == 11
    path = tmp_path / "wake"
    r.remember_wake(path, 11, wall=100.7)
    r.remember_wake(path, 11.1, wall=100.8)
    assert float(path.read_text()) == 100.7
    new = Rest(settings)
    new.recall_wake(path, 20, wall=100.9)
    assert new.woken_at_night == pytest.approx(19.8)


def test_rest_knows_its_dark_for_the_night_even_with_the_projector_off():
    rc = dict(CFG["rest"], night="19:00-07:00")
    r = Rest(rc)
    r._is_night = lambda now, wall: True
    r.update(0.1, 100.0, False, False)
    assert r.state == "night" and r.night_dark
    r.projector_off = True                  # (the plug switched it off)
    r.update(0.1, 101.0, False, False)
    assert r.state == "projector_off" and r.night_dark      # still night: the plug stays off
    r.update(0.1, 102.0, False, True)       # a key
    assert not r.night_dark


def test_a_wake_at_night_survives_the_restart_the_projector_causes(tmp_path):
    rc = dict(CFG["rest"], night="19:00-07:00")
    path = tmp_path / "night-woken"
    r = Rest(rc)
    r._is_night = lambda now, wall: True
    r.update(0.1, 50.0, False, True)        # a key at night
    r.remember_wake(path, 50.0, wall=1_000_000.0)
    fresh = Rest(rc)                        # the pond restarts when the projector comes back on
    fresh._is_night = lambda now, wall: True
    fresh.recall_wake(path, 7.0, wall=1_000_030.0)
    fresh.update(0.1, 7.0, False, False)
    assert fresh.state == "awake" and not fresh.night_dark
    stale = Rest(rc)
    stale._is_night = lambda now, wall: True
    stale.recall_wake(path, 7.0, wall=1_000_000.0 + 3600)   # an hour later: long forgotten
    stale.update(0.1, 7.0, False, False)
    assert stale.state == "night"


# ------------------------------------------------------------------ config, status, diagnostics
def test_config_checks_the_new_settings(tmp_path):
    c = tmp_path / "c.toml"
    c.write_text('[radar]\nfloor = [[1, 2], [3]]\n[light]\nsensor = "lux9000"\nbright_lux = 0.5\n'
                 '[plug]\npoll_seconds = 1\n')
    cfg = config.load(str(c))
    assert cfg["radar"]["floor"] == [] and cfg["light"]["sensor"] == "auto"
    assert cfg["light"]["bright_lux"] > cfg["light"]["dark_lux"] and cfg["plug"]["poll_seconds"] == 5
    # (radar and light sensor: used if they're plugged in; the smart plug only when set up)
    assert cfg["radar"]["enabled"] == "auto" and cfg["light"]["enabled"] == "auto" and not cfg["plug"]["enabled"]


def test_plug_credentials_stay_out_of_session_logs_and_config_warnings(tmp_path, caplog):
    from koipond import datalog
    cfg = config.load("/nonexistent")
    cfg["plug"].update(host="private-plug.local", password="private-password", enabled=True)
    record = datalog.session_info(cfg)
    assert "private-" not in json.dumps(record)
    assert record["config"]["plug"]["enabled"] and cfg["plug"]["password"] == "private-password"
    path = tmp_path / "pond.toml"
    path.write_text("[plug]\npassword = 123456789\n")
    assert config.load(str(path))["plug"]["password"] == ""
    assert "123456789" not in caplog.text


def test_devices_command_describes_what_it_sees():
    from koipond.devicestatus import describe
    now = 1000.0
    text = describe({"time": now - 1, "radar": {"port": "/dev/ttyUSB0", "present": True, "frames": 50,
                                                "targets": [{"x_mm": -300, "y_mm": 2100, "speed_cm_s": 5}]},
                     "light": {"sensor": "tsl2591", "lux": 12.5, "brightness": 0.86},
                     "plug": {"on": True, "watts": 61.5, "night_off": True}}, now)
    assert "someone there" in text and "x  -300 mm, y  2100 mm" in text
    assert "12.5 lux" in text and "86%" in text and "on, 61.5 W" in text and "night" in text
    assert "is the pond running" in describe({"time": now - 60}, now)


def test_diagnostics_count_devices_without_positions():
    from koipond import diagnostics
    rows = [("metrics", dict(type="metrics", frames=10, fps=30, target_fps=30,
                             radar={"present": True, "silent_s": 0.1, "frames": 100},
                             light={"lux": 40.0, "silent_s": 0.5}, plug={"watts": 60.0, "silent_s": 3.0})),
            ("metrics", dict(type="metrics", frames=10, fps=30, target_fps=30,
                             radar={"present": False, "silent_s": None, "error": "unplugged"},
                             light={"lux": None, "silent_s": 90.0}, plug={"watts": 0.0, "silent_s": 2.0}))]
    out = diagnostics.summarize(rows)
    assert out["flagged_windows"]["radar_unavailable"] == 1 and out["flagged_windows"]["light_unavailable"] == 1
    assert "room_lux" in out["measurements"] and "projector_watts" in out["measurements"]
    assert "x_mm" not in json.dumps(out)


def test_diagnostics_respect_plug_poll_interval_and_omit_stale_samples():
    from koipond import diagnostics
    rows = [("metrics", dict(type="metrics", plug={"watts": 50, "poll_seconds": 120, "silent_s": 65})),
            ("metrics", dict(type="metrics", plug={"watts": 99, "error": "timeout", "silent_s": 3},
                             light={"lux": 1000, "silent_s": 500}))]
    out = diagnostics.summarize(rows)
    assert out["flagged_windows"]["plug_unavailable"] == 1
    assert out["measurements"]["projector_watts"]["max"] == 50
    assert "room_lux" not in out["measurements"]


# ------------------------------------------------------------------ in the running pond
def test_the_pond_uses_all_three(tmp_path, monkeypatch):
    """Radar presence keeps it awake, the light sensor sets the brightness, the plug is told about
    the night, and `koi-pond devices` gets a status file."""
    from koipond import app
    from test_play import run_args

    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    calls = {"radar": 0, "light": 0, "plug": []}

    class FakeRadar:
        def __init__(self, cfg):
            pass

        def start(self):
            return self

        def stop(self):
            calls["radar_stopped"] = True

        def present(self, now, size=None):
            calls["radar"] += 1
            return True

        def on_floor(self, size, now=None):
            return [(100.0, 100.0)]

        def health(self, now=None):
            return {"present": True, "silent_s": 0.1}

        def status(self, now=None):
            return {"present": True, "targets": [{"x_mm": 1, "y_mm": 2, "speed_cm_s": 0}]}

    class FakeLight:
        def __init__(self, cfg):
            pass

        def start(self):
            return self

        def stop(self):
            pass

        def brightness(self, dt, now=None, *, fallback=1.0):
            calls["light"] += 1
            return 0.8

        def health(self, now=None):
            return {"lux": 3.0, "brightness": 0.8, "silent_s": 0.2}

    class FakePlug:
        def __init__(self, cfg, marker=None):
            calls["marker"] = marker
            calls["night_off"] = cfg["night_off"]

        def start(self):
            return self

        def stop(self):
            pass

        def night(self, dark, now=None):
            calls["plug"].append(dark)

        def take_switches(self):
            return []

        def health(self, now=None):
            return {"on": True, "watts": 60.0, "silent_s": 1.0}

    monkeypatch.setattr(radar, "Radar", FakeRadar)
    monkeypatch.setattr(lightsensor, "LightSensor", FakeLight)
    monkeypatch.setattr(plug, "Plug", FakePlug)
    tints = []
    monkeypatch.setattr(app.Tint, "apply", lambda self, surf, rgb: tints.append(tuple(rgb)))
    c = tmp_path / "c.toml"
    # (metrics every 0.1 s, so a short run writes some whatever the machine's speed)
    monkeypatch.setitem(config.RANGES, ("datalog", "metrics_seconds"), (0.01, 3600))
    monkeypatch.setitem(config.DEFAULTS["datalog"], "metrics_seconds", 0.1)
    c.write_text('[radar]\nenabled = true\n[light]\nenabled = true\n[plug]\nenabled = true\nhost = "x"\nnight_off = true\n'
                 '[weather]\nenabled = false\n')
    assert app.run(run_args(config=str(c), frames=300, scene="test")) == 0
    assert calls["radar"] > 50 and calls["light"] > 50 and len(calls["plug"]) > 50
    assert calls.get("radar_stopped") and tints[-1][0] == pytest.approx(255 * 0.8)
    assert calls["marker"] == tmp_path / "plug-night-off"
    assert calls["night_off"] is False   # a headless demo must not switch the real relay
    status = json.loads((tmp_path / "devices.json").read_text())
    assert (tmp_path / "devices.json").stat().st_mode & 0o077 == 0
    assert set(status) >= {"radar", "light", "plug"}
    rows = [json.loads(line) for f in (tmp_path / "logs").glob("metrics-*.jsonl") for line in open(f)]
    assert any("radar" in r and "light" in r and "plug" in r for r in rows), (len(rows), [sorted(r)[:40] for r in rows[:1]], sorted(p.name for p in (tmp_path / "logs").iterdir()))


def test_strip_contacts_survive_a_flash_of_light():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
    import floor_input as fi

    mask = np.zeros((480, 640), bool)
    mask[420:440, 100:130] = True                       # a foot on the strip
    touches, active = fi.strip_contacts(mask, 430, [])
    assert len(touches) == 1
    flash = np.ones((480, 640), bool)
    touches, active = fi.strip_contacts(flash, 430, active)
    assert touches == [] and active                    # the flash: nothing new, the foot remembered
    touches, active = fi.strip_contacts(mask, 430, active)
    assert touches == []                               # the same foot afterwards isn't a new touch
