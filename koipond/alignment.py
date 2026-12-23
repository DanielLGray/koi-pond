"""A read-only check of the saved floor mapping. Probe images only live in RAM."""
import math

import numpy as np

from .calibrate import find_dot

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


class Check:
    """Request one background and five dots without stopping the render or camera loop."""
    def __init__(self, mapper, interval_minutes, now):
        self.mapper = mapper
        self.interval = interval_minutes * 60
        self.next = now + self.interval
        self.active = self.requested = False
        self.serial = 0
        self.result = {"state": "unchecked"}

    def finish(self, state, now):
        self.active = False
        self.base = None
        self.next = now + self.interval
        self.result = {"state": state, "errors_px": self.errors}
        valid = [e for e in self.errors if e is not None]
        if valid:
            self.result["max_px"] = max(valid)

    def tick(self, now, canvas, worker, clear, resting):
        import pygame
        if not self.active:
            # Drop any probe still in transit when a previous check was interrupted.
            if worker is not None and getattr(worker, "probe_result", None) is not None:
                worker.probe_result = None
            if not (self.requested or (self.interval and now >= self.next and resting and clear)):
                return
            self.requested = False
            self.errors = []
            if not self.mapper.calibrated or not clear or worker is None:
                self.finish("unavailable", now)
                return self.result
            self.index = -1
            self.active = True
            self.result = {"state": "checking"}
            self.since = now
            self.sent = False
        if not clear or now - self.since > 4:
            self.finish("interrupted", now)
            return self.result

        if self.sent:
            frame = worker.probe_result
            if frame is not None and frame[0] == self.serial:
                worker.probe_result = None
                grey = frame[1].astype(np.float32)
                if self.index == -1:
                    self.base = grey
                else:
                    pos, _ = find_dot(np.maximum(grey - self.base, 0), min_peak=12)
                    error = math.dist(self.target, self.mapper.to_pond(*pos)) if pos else None
                    self.errors.append(round(error, 1) if error is not None else None)
                self.index += 1
                if self.index == len(TARGETS):
                    state = ("incomplete" if None in self.errors else
                             "drift" if max(self.errors) > 12 else "aligned")
                    self.finish(state, now)
                    return self.result
                self.since = now
                self.sent = False

        w, h = canvas.get_size()
        canvas.fill((35, 35, 35))
        if self.index >= 0:
            u, v = TARGETS[self.index]
            self.target = (u*w, v*h)
            pygame.draw.circle(canvas, (230, 230, 230), self.target, max(8, int(min(w, h)*.035)))
        if not self.sent and now - self.since >= .65:
            self.serial = self.serial % 120 + 1
            worker.probe_request.set(self.serial)
            self.sent = True
