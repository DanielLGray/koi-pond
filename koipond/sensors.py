"""Optional local sensor events in normalized projector coordinates."""
import json
import math
import socket
import time


class Sensors:
    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 8766))
        self.sock.setblocking(False)
        self.hands = self.feet = []
        self.last = {}
        self.metrics = {}
        self.pending = {}

    def presented(self):
        now = time.time()
        for kind, sent in self.pending.items():
            self.metrics[kind]["present_ms"] = round(1000*(now-sent))
        self.pending.clear()

    def health(self):
        return {kind: dict(info, silent_s=round(time.time()-self.last[kind], 2))
                for kind, info in self.metrics.items()}

    def poll(self, scene):
        now = time.time()
        for _ in range(32):
            try:
                raw = self.sock.recv(2048)
            except BlockingIOError:
                break
            try:
                data = json.loads(raw)
                kind = data["kind"]
                if kind not in ("hand", "foot", "touch", "shake", "noir"):
                    continue
                age = now - float(data["time"])
                if not -.1 <= age < .4:
                    continue
                points = [(float(x)*scene.w, float(y)*scene.h) for x, y in data.get("points", [])[:4]
                          if 0 <= float(x) <= 1 and 0 <= float(y) <= 1]
                light = float(data.get("light", 0))
                if not math.isfinite(light):
                    continue
                self.pending[kind] = float(data["time"])
                self.metrics[kind] = dict(age_ms=round(age*1000), light=light, drift=bool(data.get("drift")),
                                          throttled=bool(data.get("throttled")))
                if kind == "hand":
                    self.hands = points
                elif kind == "foot":
                    self.feet = points
                elif kind == "touch":
                    for point in points:
                        scene.poke(*point)
                elif kind == "shake" and now-self.last.get(kind, 0) > .5:
                    scene.mash()
                self.last[kind] = now
            except (ValueError, TypeError, KeyError, OverflowError, AttributeError):
                continue
        scene.hands = self.hands if now-self.last.get("hand", 0) < .25 else []
        scene.feet = self.feet if now-self.last.get("foot", 0) < .25 else []


if __name__ == "__main__":
    import sys
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as relay:
        for line in sys.stdin.buffer:
            if len(line) <= 2048:
                relay.sendto(line, ("127.0.0.1", 8766))
