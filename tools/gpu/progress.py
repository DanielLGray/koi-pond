"""Training progress and peak PyTorch memory. Never send filenames, images or error text."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from koipond.live import gpu_fields, write, read


def publish(data, stage, **fields):
    path = data / "gpu-progress.json"
    last = read(path, 86400)
    # Preserve the most recent measured peak and comparison while waiting for more data.
    for key in ("epoch", "epochs", "eta_s", "batch"):
        last.pop(key, None)
    values = gpu_fields({**last, "stage": stage, **fields})
    write(path, values)
    host = os.getenv("KOI_STATUS_HOST")
    if host:
        try:
            subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", "--", host,
                            "koi-pond gpu-status"], input=json.dumps(values).encode(),
                           timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            pass  # the Pi may be off or running an older release


def update_peak(peak):
    """Include this process's peak, preserving any higher reading from the training process."""
    try:
        from torch import cuda
        if cuda.is_available():
            for key, fn in (("peak_allocated_mib", cuda.max_memory_allocated),
                            ("peak_reserved_mib", cuda.max_memory_reserved)):
                peak[key] = max(peak.get(key, 0), round(fn()/2**20))
    except (ImportError, RuntimeError, AttributeError):
        pass
    return peak


class Training:
    def __init__(self, data, epochs, batch):
        self.data, self.epochs, self.batch = data, epochs, batch
        self.start = time.monotonic()
        self.peak = {}
        try:
            from torch import cuda
            if cuda.is_available():
                cuda.reset_peak_memory_stats()
        except (ImportError, RuntimeError, AttributeError):
            pass
        publish(data, "training", epoch=0, epochs=epochs, batch=batch,
                peak_allocated_mib=None, peak_reserved_mib=None)

    def memory(self):
        return update_peak(self.peak)

    def epoch(self, trainer):
        done = trainer.epoch + 1
        eta = (time.monotonic()-self.start) * (self.epochs-done) / max(1, done)
        publish(self.data, "training", epoch=done, epochs=self.epochs, batch=self.batch,
                eta_s=max(0, round(eta)), **self.memory())
