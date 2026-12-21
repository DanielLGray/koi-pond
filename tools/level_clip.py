"""Opt-in audio example for testing level response without retaining voices."""
import argparse
import wave
from pathlib import Path

import numpy as np


def render(levels):
    """Replace the waveform entirely. Only one RMS value per 100 ms survives."""
    envelope = np.repeat(np.asarray(levels), 1600)
    noise = np.random.default_rng().normal(size=len(envelope))
    return (np.clip(envelope*noise, -1, 1)*32767).astype("<i2").tobytes()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    import sounddevice
    levels = []
    with sounddevice.InputStream(channels=1, samplerate=16000, dtype="float32") as mic:
        for _ in range(50):
            samples, overflow = mic.read(1600)
            levels.append(float(np.sqrt(np.mean(samples**2))))
    with args.output.open("xb") as out, wave.open(out, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(render(levels))
