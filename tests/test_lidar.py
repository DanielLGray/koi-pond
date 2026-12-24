"""The floor lidar: both kinds of stream, finding legs in a room, and learning where the picture is."""
import math
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from koipond import lidar as L  # noqa: E402
from koipond.geometry import apply  # noqa: E402

POND = (960, 540)


def room_scan(legs=(), n=720, walls=(3000.0, 4000.0)):
    """One turn in a 6 x 4 m room (the lidar at the middle of one wall, looking in), with round legs
    (x, y, radius mm) standing in it: [(angle, distance, quality)]."""
    out = []
    for i in range(n):
        a = 360.0 * i / n
        dx, dy = math.sin(math.radians(a)), math.cos(math.radians(a))
        best = 9000.0
        # walls: x = +-3000, y = 4000 (and y = -50 behind: the wall it's on)
        for d in ((walls[0] / dx) if dx > 1e-9 else None, (-walls[0] / dx) if dx < -1e-9 else None,
                  (walls[1] / dy) if dy > 1e-9 else None, (-50 / dy) if dy < -1e-9 else None):
            if d and d > 0:
                best = min(best, d)
        for lx, ly, r in legs:
            # ray-circle
            b = dx * lx + dy * ly
            c = lx * lx + ly * ly - r * r
            disc = b * b - c
            if disc >= 0 and b - math.sqrt(disc) > 0:
                best = min(best, b - math.sqrt(disc))
        out.append((a, best, 40))
    return out


def rp_bytes(scan):
    data = bytearray(L.RP_SCAN_DESCRIPTOR)
    for i, (a, d, q) in enumerate(scan):
        s = 1 if i == 0 else 0
        aq = int(round(a * 64))
        dq = int(round(d * 4))
        data += bytes([(q << 2) | ((1 - s) << 1) | s, ((aq & 0x7F) << 1) | 1, aq >> 7, dq & 0xFF, dq >> 8])
    return bytes(data)


def ld_bytes(scan):
    data = bytearray()
    for k in range(0, len(scan) - 11, 12):
        pts = scan[k:k + 12]
        start, end = int(round(pts[0][0] * 100)), int(round(pts[-1][0] * 100))
        p = bytearray([L.LD_HEADER, L.LD_VERLEN, 0x10, 0x0E, start & 0xFF, start >> 8])
        for _, d, q in pts:
            d = int(d)
            p += bytes([d & 0xFF, d >> 8, 200])
        p += bytes([end & 0xFF, end >> 8, 0, 0])
        p.append(L.ld_crc(p))
        data += p
    return bytes(data)


def test_rplidar_samples_parse_and_resync():
    scan = room_scan()
    r = L.RPReader()
    got = r.feed(b"\x00\x13garbage" + rp_bytes(scan)[:1000])
    got += r.feed(rp_bytes(scan)[1000:])
    assert len(got) == len(scan) and got[0][0] is True and not any(g[0] for g in got[1:])
    assert all(abs(g[2] - s[0]) < 0.02 and abs(g[3] - s[1]) < 0.3 for g, s in zip(got, scan))
    assert L.rp_command(L.RP_SCAN) == b"\xa5\x20"
    assert L.rp_command(L.RP_MOTOR, b"\x94\x02") == bytes([0xA5, 0xF0, 2, 0x94, 2, 0xA5 ^ 0xF0 ^ 2 ^ 0x94 ^ 2])


def test_ld06_packets_parse_and_bad_ones_are_skipped():
    scan = room_scan()
    stream = bytearray(ld_bytes(scan))
    stream[47 * 3 + 10] ^= 0xFF                     # one damaged packet
    r = L.LDReader()
    got = r.feed(b"\x54\x2c\x00" + bytes(stream[:500])) + r.feed(bytes(stream[500:]))
    assert len(got) == len(scan) - 12 and r.bad >= 1
    assert abs(got[0][0] - scan[0][0]) < 0.02 and got[0][1] == int(scan[0][1])


def test_legs_are_found_against_the_room():
    room = L.Room()
    for _ in range(25):
        assert room.sweep(room_scan()) == []          # an empty room: nothing in front
    legs = room.sweep(room_scan([(-300, 1500, 50), (-120, 1550, 50), (900, 2600, 45)]))
    assert len(legs) == 3
    ppl = L.Room.people(legs)
    assert len(ppl) == 2
    a = min(ppl, key=lambda p: p[0])
    assert abs(a[0] - (-210)) < 60 and abs(a[1] - 1525) < 60, a


def test_something_left_standing_fades_into_the_room():
    room = L.Room()
    for _ in range(25):
        room.sweep(room_scan())
    chair = [(500, 2000, 150)]
    assert room.sweep(room_scan(chair))
    room.FADE = 0.05                                     # (quickly, for the test)
    for _ in range(200):
        room.sweep(room_scan(chair))
    assert room.sweep(room_scan(chair)) == []


def _true_map():
    # lidar mm -> pond px: the picture is 2.4 x 1.35 m, its top-left corner 1.2 m to the left of the
    # lidar and 1.0 m out; the lidar is turned a little
    a = math.radians(4)
    R = np.array([[math.cos(a), -math.sin(a), 0], [math.sin(a), math.cos(a), 0], [0, 0, 1]])
    S = np.diag([960 / 2400, 540 / 1350, 1.0])
    T = np.array([[1, 0, 1200.0], [0, 1, -1000.0], [0, 0, 1]])
    return S @ T @ R


def test_the_mapping_is_learned_from_one_person_walking_about(tmp_path):
    M = _true_map()
    Minv = np.linalg.inv(M)
    fit = L.FloorFit(POND, tmp_path / "lidar.json")
    rng = np.random.default_rng(3)
    made = 0
    for k in range(600):
        px, py = rng.uniform(30, 930), rng.uniform(30, 510)
        lx, ly = apply(Minv, px, py)
        cam = (px + rng.normal(0, 8), py + rng.normal(0, 8))
        if k % 9 == 0:                                   # now and then a wrong pairing
            cam = (rng.uniform(0, 960), rng.uniform(0, 540))
        if fit.offer((lx, ly), cam):
            made += 1
            if made == 1:
                first = len(fit.pairs)
    assert made >= 3 and fit.source == "learned" and first <= 60
    assert len(fit.pairs) == fit.MAX_PAIRS, "then it stops collecting"
    for px, py in ((100, 100), (480, 270), (900, 500)):
        lx, ly = apply(Minv, px, py)
        qx, qy = fit.to_pond(lx, ly)
        assert math.hypot(qx - px, qy - py) < 12
    again = L.FloorFit(POND, tmp_path / "lidar.json")
    assert again.source == "learned" and np.allclose(again.H, fit.H)


def test_floor_corners_from_the_config():
    from koipond.scenes.test import corner_points
    M = _true_map()
    Minv = np.linalg.inv(M)
    corners = [list(apply(Minv, *c)) for c in corner_points(POND)]
    fit = L.FloorFit(POND, None, corners)
    assert fit.source == "config"
    assert not fit.offer((0, 0), (10, 10)), "a mapping from the config isn't relearned"
    assert np.allclose(fit.to_pond(*apply(Minv, 300, 200)), (300, 200), atol=0.5)


def test_learned_and_manual_lidar_follow_saved_keystone(tmp_path):
    from koipond.keystone import Keystone
    from koipond.scenes.test import corner_points

    path = tmp_path / "lidar.json"
    corners = corner_points(POND)
    ks = Keystone(tmp_path)
    manual = L.FloorFit(POND, None, corners)
    manual.use_keystone(ks)
    learned = L.FloorFit(POND, path)
    learned.use_keystone(ks)
    samples = [(x, y) for x in range(100, 950, 100) for y in range(50, 510, 80)]
    learned.pairs = [(p, p) for p in samples]
    assert learned.fit()
    ks.corners = [[.1, 0], [.9, 0], [.9, 1], [.1, 1]]
    ks.save()
    for fit in (L.FloorFit(POND, None, corners), L.FloorFit(POND, path)):
        fit.use_keystone(Keystone(tmp_path))
        assert np.allclose(fit.to_pond(160, 270), (80, 270))
    # A fit refined after the adjustment already includes that adjustment.
    learned.reshape(ks.from_corners(ks.original))
    assert learned.fit()
    refined = L.FloorFit(POND, path)
    refined.use_keystone(Keystone(tmp_path))
    assert np.allclose(refined.to_pond(160, 270), (80, 270))
    ks.reset()
    ks.save()
    restored = L.FloorFit(POND, path)
    restored.use_keystone(Keystone(tmp_path))
    assert np.allclose(restored.to_pond(160, 270), (160, 270))


class FakeSerial:
    def __init__(self, data):
        self.data = bytearray(data)
        self.closed = False
        self.dtr = True

    def read(self, n):
        if not self.data:
            time.sleep(0.01)
            return b""
        out = bytes(self.data[:n])
        del self.data[:n]
        return out

    def write(self, b):
        pass

    def close(self):
        self.closed = True


def test_the_device_thread_reads_sweeps_snaps_and_learns(tmp_path):
    M = _true_map()
    Minv = np.linalg.inv(M)
    child = apply(Minv, 480, 300)
    scans = [room_scan() for _ in range(25)] + [room_scan([(child[0] - 90, child[1], 45),
                                                            (child[0] + 90, child[1], 45)])] * 5
    stream = b"".join(rp_bytes(s)[(0 if i == 0 else 7):] for i, s in enumerate(scans)) + rp_bytes(room_scan())[7:]
    dev = L.Lidar({"max_range_m": 6.0, "floor": []}, POND, tmp_path / "lidar.json",
                  opener=lambda: (FakeSerial(stream), "rplidar"))
    dev.start()
    try:
        end = time.monotonic() + 5
        while dev.sweeps < 30 and time.monotonic() < end:
            time.sleep(0.02)
        assert dev.sweeps >= 30
        dev.last_sweep = time.monotonic()     # (fresh, for the checks below)
        assert len(dev.legs_mm()) == 2 and len(dev.people_mm()) == 1
        assert dev.present(), "someone in front, even before it knows the picture"
        assert dev.feet() == [], "no positions on the picture until it's mapped"
        dev.fit.H, dev.fit.source = M, "config"
        feet = dev.feet()
        assert len(feet) == 2 and all(abs(f[1] - 300) < 30 for f in feet)
        snapped = dev.snap([(470, 340, 30, 0, 0.2), (100, 100, 30, 0, 0.2), (480, 300, 20, 36, 0.0)], 80)
        assert abs(snapped[0][0] - 480) < 25 and abs(snapped[0][1] - 300) < 25, "moved onto the legs"
        assert snapped[1][:2] == (100, 100), "nobody near: left alone"
        assert snapped[2][:2] == (480, 300), "a ball isn't a person"
        h = dev.status()
        assert h["mapped"] == "config" and len(h["legs"]) == 2
    finally:
        dev.stop()


def test_a_port_that_fails_mid_handshake_is_closed(monkeypatch):
    opened = []

    class Port:
        def __init__(self, *a, **k):
            self.closed = False
            opened.append(self)

        def read(self, n):
            raise OSError("device disconnected")

        def close(self):
            self.closed = True

    import types

    import pytest
    fake = types.ModuleType("serial")
    fake.Serial = Port
    monkeypatch.setitem(sys.modules, "serial", fake)
    li = L.Lidar({"port": "/dev/ttyUSB9", "model": "ld06"}, (960, 540))
    with pytest.raises(OSError):
        li._open_serial()
    assert opened and all(p.closed for p in opened)
