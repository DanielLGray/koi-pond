"""A read-only check of the saved floor mapping. Probe images only live in RAM."""
import math

import numpy as np

from .aligncheck import AlignCheck

TARGETS = ((.12, .15), (.88, .15), (.5, .5), (.12, .85), (.88, .85))


def regional_gain(grey, dark, mapper):
    """Estimate the projector contribution in a 4 by 3 grid, excluding unprojected pixels."""
    diff = grey[::4, ::4].astype(float) - dark[::4, ::4]
    y, x = np.indices(diff.shape) * 4
    h = mapper.H
    z = h[2][0]*x + h[2][1]*y + h[2][2]
    u, v = [(row[0]*x + row[1]*y + row[2])/z/size for row, size in zip(h[:2], mapper.pond_size)]
    cells = []
    for j in range(3):
        for i in range(4):
            samples = diff[(i <= 4*u) & (4*u < i+1) & (j <= 3*v) & (3*v < j+1)]
            cells.append(float(np.median(samples)) if samples.size >= 50 else 0.)
    valid = [x for x in cells if x >= 15]
    if len(valid) < 8:
        return None
    target = np.percentile(valid, 30)
    return [round(255 * max(.85, min(1., (target/x)**.5))) if x >= 15 else 255 for x in cells]


class _Verification(AlignCheck):
    """Share exposure lock, frame transport and rendering with the twelve-dot routine."""
    def _evaluate(self, seen):
        errors = [round(math.dist(target, self.mapper.to_pond(*p)), 1) if p else None
                  for p, target, _ in seen]
        state = "incomplete" if None in errors else "drift" if max(errors) > 12 else "aligned"
        return {"state": state, "errors_px": errors, "ok": state == "aligned"}


class Check:
    def __init__(self, mapper, interval_minutes, now):
        self.mapper = mapper
        self.interval = interval_minutes * 60
        self.next = now + self.interval
        self.requested = False
        self.probe = None
        self.result = {"state": "unchecked"}

    @property
    def active(self):
        return self.probe is not None

    def tick(self, now, canvas, worker, clear, resting):
        if not self.active:
            if not (self.requested or (self.interval and now >= self.next and resting and clear)):
                return
            self.requested = False
            self.next = now + self.interval
            if not self.mapper.calibrated or not clear or worker is None:
                self.result = {"state": "unavailable"}
                return self.result
            w, h = canvas.get_size()
            self.probe = _Verification(worker.check, worker.shared, self.mapper, (w, h), {}, now=now)
            self.probe.targets = [(u*w, v*h) for u, v in TARGETS]
            self.probe.start(now)
            self.result = {"state": "checking"}
        res = self.probe.step(now, not clear)
        if res is None:
            self.probe.draw(canvas)
            return
        self.probe = None
        self.next = now + self.interval
        self.result = {"state": res.get("state", "interrupted"), "errors_px": res.get("errors_px", [])}
        valid = [e for e in self.result["errors_px"] if e is not None]
        if valid:
            self.result["max_px"] = max(valid)
        return self.result
