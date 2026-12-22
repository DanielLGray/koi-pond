"""Optional local sensor events in normalized projector coordinates.

Any number of helpers can send at once (tools/floor_input.py: the Brio on this Pi, the NoIR on
another Pi through the SSH relay below, a phone...). Each says who it is ("src"), so two cameras'
hands don't overwrite each other and one camera going quiet can't hide behind another.
"""
from collections import defaultdict, deque
import json
import statistics
import math
import socket
import time

KINDS = ("hand", "foot", "touch", "shake", "noir")
FRESH = 0.25      # hands and feet older than this are gone


class Sensors:
    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.sock.bind(("127.0.0.1", 8766))
        except OSError:
            self.sock.close()
            raise
        self.sock.setblocking(False)
        self.hands, self.feet = {}, {}      # source -> (points, when)
        self.last = {}
        self.latest_stamp = {}
        self.metrics = {}
        self.pending = {}
        self.actions = []
        self.latencies = defaultdict(lambda: deque(maxlen=512))
        self.accepted_shake = -math.inf

    def presented(self):
        now = time.time()
        for key, sent in self.pending.items():
            if now >= sent:
                self.latencies[key].append(round(1000*(now-sent)))
        self.pending.clear()

    def health(self):
        """Per kind of event, and per source when a helper names itself ("touch@noir")."""
        now = time.time()
        result = {key: dict(info, silent_s=round(now-self.last[key], 2))
                  for key, info in self.metrics.items()}
        for key, samples in self.latencies.items():
            if samples and key in result:
                result[key]["present_ms"] = statistics.median(samples)
                result[key]["timed"] = True
        self.latencies.clear()
        return result

    def poll(self, scene, *, defer=False):
        """Read one frame of input. The app decides whether to wake before playing any effects."""
        now = time.time()
        self.actions.clear()
        self.pending.clear()
        for _ in range(64):
            try:
                raw = self.sock.recv(2048)
            except BlockingIOError:
                break
            try:
                data = json.loads(raw)
                kind = data["kind"]
                if kind not in KINDS:
                    continue
                src = data.get("src") or ""
                if not isinstance(src, str) or len(src) > 24:
                    continue
                key = f"{kind}@{src}" if src else kind
                stamp = float(data["time"])
                age = now - stamp
                if not -.1 <= age < .4:
                    continue
                if stamp <= self.latest_stamp.get(key, -math.inf) <= now + .1:
                    continue  # duplicate or older frame from this camera
                # The helper tracks three poses with two hands and two feet each.
                points = [(float(x)*scene.w, float(y)*scene.h) for x, y in data.get("points", [])[:6]
                          if 0 <= float(x) <= 1 and 0 <= float(y) <= 1]
                light = float(data.get("light", 0))
                if not math.isfinite(light):
                    continue
                self.latest_stamp[key] = stamp
                self.metrics[key] = dict(age_ms=round(age*1000), light=light, drift=bool(data.get("drift")),
                                         throttled=bool(data.get("throttled")))
                if kind in ("hand", "foot"):
                    poses = self.hands if kind == "hand" else self.feet
                    if points and age < FRESH:
                        poses[src] = (points, min(stamp, now))
                        self.pending[key] = stamp
                    else:
                        poses.pop(src, None)
                        self.pending.pop(key, None)
                elif kind == "touch" and points:
                    # An empty heartbeat must not erase a touch that will be shown this frame.
                    self.actions.extend(points)
                    self.pending[key] = stamp
                elif kind == "shake" and now-self.accepted_shake > .5:
                    self.accepted_shake = now
                    self.actions.append(None)
                    self.pending[key] = stamp
                self.last[key] = now
            except (ValueError, TypeError, KeyError, OverflowError, AttributeError, RecursionError):
                continue
        # Everyone's hands and feet, from every camera that has seen them just now
        scene.hands = [p for pts, t in self.hands.values() if now - t < FRESH for p in pts]
        scene.feet = [p for pts, t in self.feet.values() if now - t < FRESH for p in pts]
        active = bool(self.actions or scene.hands or scene.feet)
        if not defer:
            self.dispatch(scene)
        return active

    def dispatch(self, scene):
        for point in self.actions:
            if point is None:
                scene.mash()
            else:
                scene.poke(*point)
        self.actions.clear()


if __name__ == "__main__":
    # The relay: `floor_input.py --pipe | ssh <pond> 'cd /opt/koi-pond && python3 -m koipond.sensors'`
    import sys
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as relay:
        for line in sys.stdin.buffer:
            if len(line) <= 2048:
                relay.sendto(line, ("127.0.0.1", 8766))
