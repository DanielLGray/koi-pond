"""The phone page and phone alerts."""
import json
import os
import socket
import stat
import sys
import time
import types
import urllib.error
import urllib.request

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from koipond import alerts, phone  # noqa: E402
from koipond.scenes import SCENES, TITLES  # noqa: E402


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    s = phone.PhoneServer(tmp_path, free_port(), SCENES, TITLES, host="127.0.0.1").start()
    yield s
    s.stop()


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def post(url, data, raw=None):
    body = raw if raw is not None else json.dumps(data).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_the_secret_is_private_and_kept(tmp_path):
    k = phone.key(tmp_path)
    assert len(k) >= 20 and phone.key(tmp_path) == k
    assert stat.S_IMODE((tmp_path / phone.KEY_FILE).stat().st_mode) == 0o600
    assert phone.key(tmp_path, new=True) != k


def test_the_page_needs_the_link(server):
    base = f"http://127.0.0.1:{server.port}"
    code, body, headers = get(f"{base}/{server.key}")
    assert code == 200 and b"Koi pond" in body
    csp = headers["Content-Security-Policy"]
    assert "default-src 'none'" in csp and "nonce-" in csp and headers["Referrer-Policy"] == "no-referrer"
    nonce = csp.split("nonce-")[1].split("'")[0]
    assert f'nonce="{nonce}"'.encode() in body
    assert get(f"{base}/")[0] == 404
    wrong = server.key[:-1] + ("x" if server.key[-1] != "x" else "y")   # (1 in 64 keys ends in x)
    assert get(f"{base}/{wrong}")[0] == 404
    assert post(f"{base}/nope/do", {"action": "next"})[0] == 404


def test_requests_are_checked_and_queued(server):
    base = f"http://127.0.0.1:{server.port}/{server.key}"
    assert post(f"{base}/do", {"action": "scene", "arg": "trains"})[0] == 202
    assert post(f"{base}/do", {"action": "calm", "arg": "on"})[0] == 202
    assert post(f"{base}/do", {"action": "keystone", "arg": "left"})[0] == 202
    assert post(f"{base}/do", {"action": "scene", "arg": "../../etc"})[0] == 400
    assert post(f"{base}/do", {"action": "shell", "arg": "rm"})[0] == 400
    assert post(f"{base}/do", None, raw=b"x" * 2000)[0] == 400
    assert post(f"{base}/do", None, raw=b"not json")[0] == 400
    assert server.take() == [("scene", "trains"), ("calm", "on"), ("keystone", "left")]
    server.status = {"scene": "koi", "people": 2}
    code, body, _ = get(f"{base}/status")
    assert code == 200 and json.loads(body) == {"scene": "koi", "people": 2}


def test_too_many_at_once_are_turned_away(server):
    base = f"http://127.0.0.1:{server.port}/{server.key}"
    codes = [post(f"{base}/do", {"action": "next"})[0] for _ in range(server.RATE + 4)]
    assert 429 in codes and codes[0] == 202


def test_a_new_link_takes_over_at_once(server, tmp_path):
    old = server.key
    new = phone.key(tmp_path, new=True)
    time.sleep(0.01)
    assert get(f"http://127.0.0.1:{server.port}/{new}")[0] == 200
    assert get(f"http://127.0.0.1:{server.port}/{old}")[0] == 404


def test_a_busy_port_doesnt_stop_the_pond(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        busy = s.getsockname()[1]
        assert phone.PhoneServer(tmp_path, busy, SCENES, TITLES, host="127.0.0.1").start() is None


# ----------------------------------------------------------------------------- alerts
def test_connections_that_send_nothing_cant_pile_up(tmp_path, monkeypatch):
    monkeypatch.setattr(phone._Server, "MAX", 3)
    monkeypatch.setattr(phone.PhoneServer, "TIMEOUT", 0.6)
    s = phone.PhoneServer(tmp_path, free_port(), SCENES, TITLES, host="127.0.0.1").start()
    try:
        idle = [socket.create_connection(("127.0.0.1", s.port)) for _ in range(3)]
        time.sleep(0.2)
        extra = socket.create_connection(("127.0.0.1", s.port))
        extra.settimeout(2)
        assert extra.recv(10) == b""                   # turned away at once, not queued
        extra.close()
        url = f"http://127.0.0.1:{s.port}/{s.key}/status"
        end, ok = time.monotonic() + 5, False         # the idle ones time out and free their places
        while not ok and time.monotonic() < end:
            try:
                ok = urllib.request.urlopen(url, timeout=1).status == 200
            except OSError:
                time.sleep(0.1)
        assert ok
        for c in idle:
            c.close()
    finally:
        s.stop()


def test_wrong_links_slow_down_only_for_a_while(tmp_path, monkeypatch):
    s = phone.PhoneServer(tmp_path, free_port(), SCENES, TITLES, host="127.0.0.1")
    clock = [1100.0]
    slept = []
    # (the module's own clock: patching the time module itself would change it for every thread)
    monkeypatch.setattr(phone, "time", types.SimpleNamespace(monotonic=lambda: clock[0], sleep=slept.append,
                                                              time=time.time))
    s.bad = [999.0] * 50                               # a favicon or a mistyped link, many times, over a minute ago
    s.start()
    try:
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(f"http://127.0.0.1:{s.port}/favicon.ico", timeout=3)
        assert slept and slept[-1] == pytest.approx(0.05)
    finally:
        s.stop()


def test_alerts_are_sent_once_in_a_while(tmp_path):
    sent = []
    a = alerts.Alerts({"ntfy": "koi-test-123", "server": "https://ntfy.example", "every_minutes": 60}, tmp_path,
                      post=lambda url, text, title, prio: sent.append((url, text, title, prio)))
    assert a.send("camera", "The camera stopped.", now=1000.0, wait=True)
    assert not a.send("camera", "Again.", now=1500.0), "not again so soon"
    assert a.send("align", "Other kind.", now=1500.0, wait=True)
    b = alerts.Alerts({"ntfy": "koi-test-123", "every_minutes": 60}, tmp_path, post=lambda *x: sent.append(x))
    assert not b.send("camera", "After a restart.", now=2000.0), "remembered across restarts"
    assert b.send("camera", "An hour later.", now=1000.0 + 3601, wait=True)
    assert sent[0][0] == "https://ntfy.example/koi-test-123" and sent[0][2].startswith("Koi pond")
    assert all(isinstance(s[1], str) for s in sent)


def test_no_topic_no_alerts(tmp_path):
    a = alerts.Alerts({"ntfy": ""}, tmp_path, post=lambda *x: pytest.fail("sent"))
    assert not a.on and not a.send("camera", "x")


def test_a_failed_delivery_is_only_logged(tmp_path, caplog):
    def broken(*a):
        raise OSError("could not post to https://ntfy.sh/koi-test-123")
    a = alerts.Alerts({"ntfy": "koi-test-123"}, tmp_path, post=broken)
    assert a.send("camera", "x", wait=True)
    assert "Couldn't send the alert" in caplog.text
    assert "koi-test-123" not in caplog.text


def test_a_crash_loop_is_counted(tmp_path):
    for i in range(4):
        alerts.count_start(tmp_path, now=1000.0 + i)
    assert alerts.count_start(tmp_path, now=1010.0) == 5
    assert alerts.count_start(tmp_path, now=5000.0) == 1, "old starts are forgotten"
