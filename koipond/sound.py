"""Generated sound and optional level-only microphone input."""
import logging
import time

import numpy as np
import pygame


RATE = 22050
_active = None   # the running Sound, so scenes can play their own effects (play() below)


def waveform(samples):
    data = (np.clip(samples, -1, 1)*32767).astype(np.int16)
    return pygame.mixer.Sound(buffer=np.repeat(data, 2).tobytes())


def play(name, volume=1.0):
    """A scene's sound effect (pop, snap, squeak...): nothing if sound is off or unavailable."""
    if _active is not None:
        _active.effect(name, volume)


def _toy_effects(rng):
    """Short, soft, toddler-friendly effects, made here rather than shipped as files."""
    def t_(seconds):
        return np.arange(int(RATE * seconds)) / RATE

    def sweep(f0, f1, seconds):
        t = t_(seconds)
        f = f0 + (f1 - f0) * t / seconds
        return t, np.sin(2 * np.pi * np.cumsum(f) / RATE)

    out = {}
    t = t_(0.09)
    _, s = sweep(900, 260, 0.09)
    out["pop"] = 0.3 * (0.6 * s + 0.4 * rng.normal(0, 1, len(t))) * np.exp(-45 * t)
    t = t_(0.035)
    n = rng.normal(0, 1, len(t))
    out["snap"] = 0.35 * np.diff(n, prepend=0) * np.exp(-110 * t)            # bubble wrap: a sharp crack
    t, s = sweep(650, 1500, 0.16)
    out["squeak"] = 0.18 * s * (1 + 0.3 * np.sin(2 * np.pi * 30 * t)) * np.exp(-6 * t)
    t, s = sweep(320, 620, 0.12)
    out["peek"] = 0.12 * s * np.exp(-14 * t)                                  # a mole pops up
    t = t_(0.7)
    out["chime"] = 0.12 * (np.sin(2 * np.pi * 880 * t) + 0.6 * np.sin(2 * np.pi * 1320 * t)) * np.exp(-5 * t)
    t = t_(0.45)
    hiss = np.convolve(rng.normal(0, 1, len(t)), [1, -1], mode="same")
    out["sizzle"] = 0.06 * hiss * np.exp(-6 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 37 * t))
    t = t_(0.3)
    out["twinkle"] = 0.05 * (np.sin(2 * np.pi * 1760 * t) + np.sin(2 * np.pi * 2637 * t)) * np.exp(-12 * t)
    t = t_(0.12)
    out["splat"] = 0.25 * np.convolve(rng.normal(0, 1, len(t)), np.ones(14) / 14, mode="same") * 3 * np.exp(-25 * t)
    notes = []
    for f in (523, 659, 784, 1047):                                           # C E G C
        t = t_(0.11)
        notes.append(0.14 * (np.sin(2 * np.pi * f * t) + 0.3 * np.sin(4 * np.pi * f * t)) * np.exp(-9 * t))
    out["cheer"] = np.concatenate(notes)
    t = t_(0.25)
    out["boing"] = 0.14 * np.sin(2 * np.pi * (180 + 140 * np.sin(2 * np.pi * 9 * t)) * t) * np.exp(-9 * t)
    # (random parts vary: scale each to a fixed peak, so none clips and none is too loud)
    peaks = {"pop": 0.3, "snap": 0.3, "splat": 0.3, "sizzle": 0.12}
    for name, peak in peaks.items():
        out[name] = out[name] * (peak / max(1e-9, float(np.abs(out[name]).max())))
    return out


def _night(t, rng):
    """Crickets: three quick chirps every 0.8 s (so the 8 s loop has no seam)."""
    chirp = np.zeros_like(t)
    phase = (t % 0.8)
    for k in range(3):
        on = (phase >= k * 0.06) & (phase < k * 0.06 + 0.035)
        chirp += on * np.sin(np.pi * (phase - k * 0.06) / 0.035)
    return 0.025 * chirp * np.sin(2 * np.pi * 4300 * t)


class Sound:
    def __init__(self, config):
        self.mic = self.track = self.scene = None
        self.level = self.last = self.clips = 0
        self.damp = 1.0         # on top of the volume setting: calm mode turns it down, quiet to 0
        self.music = {}
        self.raw = {}           # each background sound's samples, for a Bluetooth speaker (speaker.py)
        self.effects = {}
        self.speaker = None     # speaker.Speaker: background sounds (and the voice) go there when it's up
        self.on_speaker = False
        self.configure(config)
        if config["microphone"]:
            try:
                import sounddevice
                self.mic = sounddevice.InputStream(channels=1, blocksize=1024, callback=self.measure)
                self.mic.start()
            except Exception as exc:
                logging.warning("Microphone unavailable: %s", exc)

    def configure(self, config):
        self.volume = config.get("volume", 100)/100 if config["enabled"] else 0
        self.sensitivity = config.get("sensitivity", 100)/100
        if config["enabled"] and not self.music:
            try:
                self.scene = None
                pygame.mixer.init(22050, -16, 2, 512, allowedchanges=0)
                t = np.arange(22050*8)/22050
                noise = np.random.default_rng().normal(0, .13, len(t))
                water = np.convolve(noise, np.ones(9)/9, mode="same")
                chord = sum(np.sin(2*np.pi*f*t) for f in (110, 165, 220, 262, 330))
                rng = np.random.default_rng()
                rumble = np.convolve(rng.normal(0, 1, len(t)), np.ones(200) / 200, mode="same")
                self.raw = {"koi": water*(.8+.2*np.sin(np.pi*t)), "space": .027*chord*np.sin(np.pi*t/8)**2,
                            "fireflies": _night(t, rng), "lava": 0.5 * rumble * (0.8 + 0.2 * np.sin(np.pi * t / 2))}
                for name, samples in self.raw.items():
                    self.music[name] = waveform(samples)
                short = np.arange(22050 // 8) / 22050
                for name, freq in (("click", 520), ("splash", 180), ("scene", 330), ("bubble", 740), ("horn", 110)):
                    self.effects[name] = waveform(.16 * np.sin(2*np.pi*freq*short) * np.exp(-8*short))
                for name, samples in _toy_effects(rng).items():
                    self.effects[name] = waveform(samples)
                pygame.mixer.set_num_channels(16)    # (a stomp on bubble wrap pops several at once)
                global _active
                _active = self
            except pygame.error as exc:
                logging.warning("Audio unavailable: %s", exc)
        for sample in (*self.music.values(), *self.effects.values()):
            sample.set_volume(self.volume * self.damp)

    def measure(self, data, frames, timestamp, status):
        self.clips += int(np.abs(data).max() >= .99)
        self.level = min(1., float(np.sqrt(np.mean(data**2)))*12*self.sensitivity)
        self.last = time.monotonic()

    def update(self, name):
        """Every frame: the scene showing (None while resting: the background sound fades out).
        With a Bluetooth speaker up, the background sound plays there instead (speaker.py)."""
        sp = self.speaker
        if sp is not None:
            sp.set_awake(name is not None)
        on = sp is not None and sp.up
        if name != self.scene or on != self.on_speaker:
            self.scene, self.on_speaker = name, on
            if self.track:
                self.track.fadeout(350)
            self.track = None
            if sp is not None:
                sp.set_music(self.raw.get(name) if on and name in self.raw else None)
            if not on and self.music.get(name):
                self.track = self.music[name]
                self.track.play(-1, fade_ms=450)
        return self.level if time.monotonic()-self.last < .5 else 0

    def set_damp(self, v):
        """Calm mode and quiet: a share of the volume setting (1 = as set)."""
        v = max(0.0, min(1.0, float(v)))
        if v != self.damp:
            self.damp = v
            for sample in (*self.music.values(), *self.effects.values()):
                sample.set_volume(self.volume * v)

    @property
    def playing_volume(self):
        return self.volume * self.damp

    def effect(self, name, volume=1.0):
        sound = self.effects.get(name)
        if sound:
            channel = sound.play()
            if channel is not None and volume < 1.0:
                channel.set_volume(max(0.0, float(volume)))

    def close(self):
        global _active
        if _active is self:
            _active = None
        if self.mic is not None:
            self.mic.close()
        if self.music:
            pygame.mixer.quit()
