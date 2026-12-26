"""A voice for the pond: short phrases ("Find the red one!") spoken by espeak-ng.

espeak-ng is small, works offline and is in Raspberry Pi OS (the installer adds it). Each phrase is
made once into a WAV file in the state folder and played from there afterwards; making one takes a
fraction of a second on a Pi 4, in a background thread, so the picture never waits for it. Without
espeak-ng (or sound) the pond simply doesn't talk.
"""
from __future__ import annotations

import hashlib
import logging
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path

log = logging.getLogger("koipond.voice")

_active = None          # the app's Voice, for scenes (say() below)


def say(text, interrupt=True):
    """Speak, if there's a voice: nothing otherwise."""
    if _active is not None:
        _active.say(text, interrupt)


def prepare(texts):
    if _active is not None:
        _active.prepare(texts)


def speaking():
    return _active is not None and _active.busy()


class Voice:
    MAX_WAIT = 2.5         # a phrase not ready by then is dropped (it would come too late to make sense)
    KEEP = 600             # phrases kept in the cache folder

    def __init__(self, folder, name="en-us", enabled=True, volume=1.0, run=None, which=None):
        self.folder = Path(folder)
        self.name = name
        self.volume = float(volume)
        self.exe = (which or shutil.which)("espeak-ng") or (which or shutil.which)("espeak")
        self.run = run or subprocess.run
        self.enabled = bool(enabled and self.exe)
        self.jobs = queue.Queue()
        self.wanted = None              # (text, asked at) waiting to be spoken once it's made
        self.sounds = {}
        self.samples = {}               # phrases as samples, for a Bluetooth speaker
        self.speaker = None             # speaker.Speaker: the voice goes there when it's up
        self.outputs = None             # () -> {"wired", "speaker"}: where the voice plays now (sound.Sound)
        self.later = None               # (text, when): the wired copy, waiting for the Bluetooth one
        self.on_play = None             # (seconds, outputs): it's speaking (hearing.py doesn't listen then)
        self.channel = None
        self.made = self.failed = 0
        if enabled and not self.exe:
            log.info("No espeak-ng: the pond won't talk (sudo apt install espeak-ng)")
        if self.enabled:
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                log.warning("Voice off: can't make %s (%s)", self.folder, e)
                self.enabled = False
        if self.enabled:
            threading.Thread(target=self._maker, name="voice", daemon=True).start()

    def start(self):
        global _active
        _active = self
        return self

    def close(self):
        global _active
        if _active is self:
            _active = None
        self.jobs.put(None)

    # ------------------------------------------------------------------ making phrases
    def path(self, text):
        h = hashlib.sha1(f"{self.name}|{text}".encode()).hexdigest()[:16]
        return self.folder / f"{h}.wav"

    def _make(self, text):
        out = self.path(text)
        if out.exists():
            return out
        tmp = out.with_suffix(".tmp")
        try:
            # slower and a little higher than the default: clearer for small children
            self.run([self.exe, "-v", self.name, "-s", "135", "-p", "60", "-w", str(tmp), text],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     timeout=10, check=True)
            tmp.replace(out)
            self.made += 1
            return out
        except (OSError, subprocess.SubprocessError) as e:
            self.failed += 1
            if self.failed <= 3:
                log.warning("Couldn't make the phrase %r (%s)", text, e)
            try:
                tmp.unlink()
            except OSError:
                pass
            return None

    def _maker(self):
        self.tidy()          # (once a start: "That's B. Find the letter Q!" alone has hundreds of versions)
        while True:
            text = self.jobs.get()
            if text is None:
                return
            made = self.made
            self._make(text)
            if self.made != made and self.made % 100 == 0:
                self.tidy()   # (a pond left on for weeks makes thousands, otherwise)

    def prepare(self, texts):
        """Make these phrases now, in the background, so they're ready when wanted."""
        if not self.enabled:
            return
        for t in texts:
            if not self.path(t).exists():
                self.jobs.put(t)

    def tidy(self):
        """Keep the cache folder to KEEP phrases (oldest go)."""
        try:
            files = sorted(self.folder.glob("*.wav"), key=lambda p: p.stat().st_mtime)
            for p in files[:-self.KEEP]:
                p.unlink()
        except OSError:
            pass

    # ------------------------------------------------------------------ speaking
    def say(self, text, interrupt=True):
        if not self.enabled:
            return False
        if self.path(text).exists():
            return self._play(text, interrupt)
        self.jobs.put(text)
        self.wanted = (text, time.monotonic(), interrupt)
        return False

    def tick(self):
        """Call every frame: speaks a phrase that has just been made."""
        if self.later is not None and time.monotonic() >= self.later[1]:
            text, self.later = self.later[0], None
            self._wired(text, True)
        if self.wanted is None:
            return
        text, asked, interrupt = self.wanted
        if time.monotonic() - asked > self.MAX_WAIT:
            self.wanted = None
        elif self.path(text).exists():
            self.wanted = None
            self._play(text, interrupt)

    def busy(self):
        if self.later is not None or (self.speaker is not None and self.speaker.speaking()):
            return True
        return self.channel is not None and self.channel.get_busy()

    def _play(self, text, interrupt):
        sp = self.speaker
        outs = self.outputs() if self.outputs is not None else {"speaker"}     # (the voice's usual place)
        if sp is None or not sp.up:
            outs = {"wired"}
        if "speaker" in outs:
            # (on the Bluetooth speaker: a phrase can come a moment late, unlike a splash)
            try:
                samples = self.samples.get(text)
                if samples is None:
                    from .speaker import read_wav
                    samples = read_wav(self.path(text))
                    if len(self.samples) > 80:
                        self.samples.clear()
                    self.samples[text] = samples
                if not sp.say(samples, interrupt):         # (at the speaker's volume: the pond's, there)
                    return False
                if self.on_play is not None:
                    self.on_play(len(samples) / 22050.0, outs)
                if "wired" in outs:
                    # Both: the wired copy waits for the Bluetooth one, so they speak together
                    self.later = (text, time.monotonic() + max(0.0, float(sp.latency)))
                return True
            except (OSError, ValueError, EOFError) as e:
                log.debug("voice on the speaker failed (%s): the wired one", e)
        return self._wired(text, interrupt)

    def _wired(self, text, interrupt):
        try:
            import pygame
            if not pygame.mixer.get_init():
                return False
            snd = self.sounds.get(text)
            if snd is None:
                snd = pygame.mixer.Sound(str(self.path(text)))
                if len(self.sounds) > 80:
                    self.sounds.clear()
                self.sounds[text] = snd
            if self.channel is None:
                pygame.mixer.set_reserved(1)      # channel 0 is the voice's: effects never take it
                self.channel = pygame.mixer.Channel(0)
            if self.channel.get_busy() and not interrupt:
                return False
            if self.on_play is not None and self.later is None:
                self.on_play(snd.get_length(), {"wired"})
            self.channel.play(snd)
            self.channel.set_volume(max(0.0, min(1.0, self.volume)))
            return True
        except Exception as e:  # noqa: BLE001 - a voice is a nice-to-have
            log.debug("voice playback failed: %s", e)
            return False
