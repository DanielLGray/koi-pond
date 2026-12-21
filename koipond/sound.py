"""Generated sound and optional level-only microphone input."""
import logging
import time

import numpy as np
import pygame


def waveform(samples):
    data = (np.clip(samples, -1, 1)*32767).astype(np.int16)
    return pygame.mixer.Sound(buffer=np.repeat(data, 2).tobytes())


class Sound:
    def __init__(self, config):
        self.mic = self.track = self.scene = None
        self.level = self.last = self.clips = 0
        self.music = {}
        self.effects = {}
        if config["enabled"]:
            try:
                pygame.mixer.init(22050, -16, 2, 512, allowedchanges=0)
                t = np.arange(22050*8)/22050
                noise = np.random.default_rng().normal(0, .13, len(t))
                water = np.convolve(noise, np.ones(9)/9, mode="same")
                self.music["koi"] = waveform(water*(.8+.2*np.sin(np.pi*t)))
                chord = sum(np.sin(2*np.pi*f*t) for f in (110, 165, 220, 262, 330))
                self.music["space"] = waveform(.027*chord*np.sin(np.pi*t/8)**2)
                short = np.arange(22050 // 8) / 22050
                for name, freq in (("click", 520), ("splash", 180), ("scene", 330), ("bubble", 740), ("horn", 110)):
                    self.effects[name] = waveform(.16 * np.sin(2*np.pi*freq*short) * np.exp(-8*short))
            except pygame.error as exc:
                logging.warning("Audio unavailable: %s", exc)
        if config["microphone"]:
            try:
                import sounddevice
                self.mic = sounddevice.InputStream(channels=1, blocksize=1024, callback=self.measure)
                self.mic.start()
            except Exception as exc:
                logging.warning("Microphone unavailable: %s", exc)

    def measure(self, data, frames, timestamp, status):
        self.clips += int(np.abs(data).max() >= .99)
        self.level = min(1., float(np.sqrt(np.mean(data**2)))*12)
        self.last = time.monotonic()

    def update(self, name):
        if name != self.scene:
            self.scene = name
            if self.track:
                self.track.fadeout(350)
            self.track = self.music.get(name)
            if self.track:
                self.track.play(-1, fade_ms=450)
        return self.level if time.monotonic()-self.last < .5 else 0

    def effect(self, name):
        sound = self.effects.get(name)
        if sound:
            sound.play()

    def close(self):
        if self.mic is not None:
            self.mic.close()
        if self.music:
            pygame.mixer.quit()
