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
        self.metrics = {}
        self.pending = {}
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

    def poll(self, scene):
        now = time.time()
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
                age = now - float(data["time"])
                if not -.1 <= age < .4:
                    continue
                points = [(float(x)*scene.w, float(y)*scene.h) for x, y in data.get("points", [])[:4]
                          if 0 <= float(x) <= 1 and 0 <= float(y) <= 1]
                light = float(data.get("light", 0))
                if not math.isfinite(light):
                    continue
                # Heartbeats establish health but must never overwrite the timestamp
                # of the touch that actually triggered the projected effect.
                shake = kind == "shake" and now-self.accepted_shake > .5
                if shake or (points and kind in ("touch", "hand", "foot")):
                    self.pending[key] = float(data["time"])
                self.metrics[key] = dict(age_ms=round(age*1000), light=light, drift=bool(data.get("drift")),
                                         throttled=bool(data.get("throttled")))
                if kind == "hand":
                    self.hands[src] = (points, now)
                elif kind == "foot":
                    self.feet[src] = (points, now)
                elif kind == "touch":
                    for point in points:
                        scene.poke(*point)
                elif shake:
                    self.accepted_shake = now
                    scene.mash()
                self.last[key] = now
            except (ValueError, TypeError, KeyError, OverflowError, AttributeError, RecursionError):
                continue
        # Everyone's hands and feet, from every camera that has seen them just now
        scene.hands = [p for pts, t in self.hands.values() if now - t < FRESH for p in pts]
        scene.feet = [p for pts, t in self.feet.values() if now - t < FRESH for p in pts]


if __name__ == "__main__":
    # The relay: `floor_input.py --pipe | ssh <pond> 'cd /opt/koi-pond && python3 -m koipond.sensors'`
    import sys
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as relay:
        for line in sys.stdin.buffer:
            if len(line) <= 2048:
                relay.sendto(line, ("127.0.0.1", 8766))
