"""How far ahead to draw people (tracker.PeopleTracker.predict): the camera is a moment behind.

  camera   from the picture being taken to its people reaching the render loop: measured on
           every camera result (the camera's own timestamps)
  smoothing  the tracker's smoothing trails a moving person by a frame or so
  drawing  from using the positions to handing the frame to the projector: measured every frame
  projector  from then to the light on the floor: measured by the alignment check's dots
           (predict.display_ms overrides it; 50 ms until it's been measured)
"""
from __future__ import annotations

import json
import logging
import time

log = logging.getLogger("koipond.lag")

FILE = "lag.json"
DEFAULT_DISPLAY_S = 0.05


class Lag:
    def __init__(self, cfg, state=None):
        self.cfg = cfg
        self.path = None if state is None else state / FILE
        self.measured = None          # projector lag (s) from the alignment check
        self.drawing = 1 / 30.0       # positions used -> frame handed over (s), smoothed
        self.interval = 1 / 15.0      # between camera results (s), smoothed
        self._last_result = None
        self.load()

    def load(self):
        if self.path is None:
            return
        try:
            v = float(json.loads(self.path.read_text())["display_ms"]) / 1000.0
            if 0.0 <= v <= 0.5:
                self.measured = v
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def save_measured(self, ms):
        self.measured = ms / 1000.0
        if self.path is not None:
            try:
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"display_ms": ms, "measured": time.strftime("%Y-%m-%d %H:%M")}))
                tmp.replace(self.path)
            except OSError as e:
                log.warning("Couldn't save the projector's lag (%s)", e)

    def camera_result(self, now):
        if self._last_result is not None:
            gap = now - self._last_result
            if 0 < gap < 1.0:
                self.interval += 0.1 * (gap - self.interval)
        self._last_result = now

    def drew(self, seconds):
        if 0 <= seconds < 0.5:
            self.drawing += 0.05 * (seconds - self.drawing)

    @property
    def display(self):
        fixed = float(self.cfg.get("display_ms", 0.0))
        if fixed > 0:
            return fixed / 1000.0
        return self.measured if self.measured is not None else DEFAULT_DISPLAY_S

    def ahead(self, smoothing_lag):
        """Seconds to draw people ahead of their last (smoothed) position, on top of the camera's own
        lag per person."""
        return max(0.0, self.display + self.drawing + smoothing_lag + float(self.cfg.get("extra_ms", 0.0)) / 1000.0)

    def summary(self, smoothing_lag):
        return {"projector_ms": round(self.display * 1000, 1), "measured": self.measured is not None,
                "drawing_ms": round(self.drawing * 1000, 1), "camera_interval_ms": round(self.interval * 1000, 1),
                "ahead_ms": round(self.ahead(smoothing_lag) * 1000, 1)}
