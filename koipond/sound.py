"""Generated sound: each scene's background sound, the effects, where each plays. (The microphone
is hearing.py's: it sets the level here, for the scenes.)"""
import logging
import time

import numpy as np
import pygame


RATE = 22050
_active = None   # the running Sound, so scenes can play their own effects (play() below)
# Where each kind of sound plays, with a Bluetooth speaker set up ([audio] background / voice /
# touch, or the phone page): "wired", "speaker" or "both". Without one, or while it isn't
# connected, everything is wired.
KINDS = ("background", "voice", "touch")
WHERE = ("wired", "speaker", "both")


def waveform(samples):
    data = (np.clip(samples, -1, 1)*32767).astype(np.int16)
    return pygame.mixer.Sound(buffer=np.repeat(data, 2).tobytes())


def play(name, volume=1.0):
    """A scene's sound effect (pop, snap, squeak...): nothing if sound is off or unavailable."""
    if _active is not None:
        _active.effect(name, volume)


ROUTES_FILE = "audio-routes.json"     # in the state folder: the phone page's (and the CLI's) choices


def read_routes(state):
    """{kind: where} chosen on the phone page or with koi-pond speaker mode (over the config's)."""
    import json
    try:
        data = json.loads((state / ROUTES_FILE).read_text())
        return {k: v for k, v in data.items() if k in KINDS and v in WHERE}
    except (OSError, ValueError, AttributeError):
        return {}


def write_routes(state, routes):
    import json
    import os
    try:
        tmp = state / (ROUTES_FILE + ".tmp")
        tmp.write_text(json.dumps({k: v for k, v in routes.items() if k in KINDS and v in WHERE}))
        os.replace(tmp, state / ROUTES_FILE)
    except OSError as e:
        logging.warning("Couldn't keep where the sounds play (%s)", e)


def play_note(snd, samples):
    """A scene's own sound (a piano note: the pygame Sound and its samples), where touch sounds go."""
    if _active is not None:
        _active.touch(snd, samples)
    elif snd is not None:
        snd.play()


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
        self.routes = {"background": "speaker", "voice": "speaker", "touch": "wired"}
        self.playing = (None, False, False)     # (scene, on the wired speaker, on the Bluetooth one)
        self.raw_effects = {}
        for kind in KINDS:
            if config.get(kind) in WHERE:
                self.routes[kind] = config[kind]
        self.configure(config)
        self.on_play = None     # (seconds, outputs): the pond made a sound (hearing.py doesn't listen then)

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
                    self.raw_effects[name] = .16 * np.sin(2*np.pi*freq*short) * np.exp(-8*short)
                self.raw_effects.update(_toy_effects(rng))
                for name, samples in self.raw_effects.items():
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

    def outputs(self, kind):
        """Where a kind of sound plays now: {"wired"}, {"speaker"} or both."""
        sp = self.speaker
        where = self.routes.get(kind, "wired")
        if sp is None or not sp.up or where == "wired":
            return {"wired"}
        return {"speaker"} if where == "speaker" else {"wired", "speaker"}

    def set_route(self, kind, where):
        if kind in KINDS and where in WHERE:
            self.routes[kind] = where

    def update(self, name):
        """Every frame: the scene showing (None while resting: the background sound fades out),
        on the wired speaker, the Bluetooth one or both ([audio] background; speaker.py)."""
        sp = self.speaker
        if sp is not None:
            sp.set_awake(name is not None)
        outs = self.outputs("background")
        now = (name, "wired" in outs, "speaker" in outs)
        if now != self.playing:
            was, self.playing = self.playing, now
            if was[0] != name or was[1] != now[1]:
                if self.track:
                    self.track.fadeout(350)
                self.track = None
                if now[1] and self.music.get(name):
                    self.track = self.music[name]
                    self.track.play(-1, fade_ms=450)
            if sp is not None and (was[0] != name or was[2] != now[2]):
                sp.set_music(self.raw.get(name) if now[2] and name in self.raw else None)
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

    def heard(self, level):
        """The room's loudness now, 0..1 (hearing.Ears)."""
        self.level = float(level)
        self.last = time.monotonic()

    def _played(self, samples, outs):
        if self.on_play is not None and samples is not None:
            self.on_play(len(samples) / RATE, outs)

    def effect(self, name, volume=1.0):
        outs = self.outputs("touch")
        self._played(self.raw_effects.get(name), outs)
        if "speaker" in outs and name in self.raw_effects:
            self.speaker.play(self.raw_effects[name], volume)
        sound = self.effects.get(name)
        if sound and "wired" in outs:
            channel = sound.play()
            if channel is not None and volume < 1.0:
                channel.set_volume(max(0.0, float(volume)))

    def touch(self, snd, samples):
        """A scene's own touch sound (a piano note), where touch sounds go."""
        outs = self.outputs("touch")
        self._played(samples, outs)
        if "speaker" in outs and samples is not None:
            self.speaker.play(samples)
        if "wired" in outs and snd is not None:
            snd.play()

    def close(self):
        global _active
        if _active is self:
            _active = None
        if self.mic is not None:
            self.mic.close()
        if self.music:
            pygame.mixer.quit()
