"""A Bluetooth speaker (a Google Home, say) for the sounds that can come a moment late.

Bluetooth audio arrives a fifth to a third of a second after it's sent: fine for each scene's
background sound (water, crickets, the space chord, the lava's rumble) and for the voice ("Find the
red one!"), too late for a splash under a foot or a piano note. So those two go to the speaker set
in [audio] speaker (koi-pond speaker pair), and everything that answers a touch stays on the wired
one. While the Bluetooth speaker isn't connected, everything plays on the wired speaker as before.

The sound goes through BlueALSA (bluez-alsa-utils: Bluetooth audio for ALSA, without a desktop
sound server): `aplay -D bluealsa:DEV=<address>,PROFILE=a2dp`, fed with the pond's own mix by a
thread here. The pipe to it is kept small, so nothing waits in it. It plays while the pond is
awake or has something to say, and lets the speaker go while it rests (someone may want to use it).
A lost connection is retried every 30 seconds (bluetoothctl connect), every 5 minutes after ten tries.
"""
from __future__ import annotations

import fcntl
import logging
import re
import shutil
import subprocess
import tempfile
import threading
import time
import wave

import numpy as np

log = logging.getLogger("koipond.speaker")

RATE = 22050
CHUNK = 512                 # frames per write: 23 ms
FADE = 0.45                 # s to fade a background sound in or out
IDLE_S = 20.0               # nothing to play for this long (and not awake): let the speaker go
RETRY_S = 30.0
SLOW_RETRY_S = 300.0        # ...and after ten tries in a row, every 5 minutes (it's switched off)
MAC = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")


def stereo(samples):
    """int16 or float samples (mono, or (n, 2)) -> float32 (n, 2) in -1..1."""
    a = np.asarray(samples)
    if a.dtype == np.int16:
        a = a.astype(np.float32) / 32767.0
    else:
        a = a.astype(np.float32)
    if a.ndim == 1:
        a = np.repeat(a[:, None], 2, axis=1)
    return a


def read_wav(path):
    """A WAV file (espeak-ng's: 16-bit mono at 22050 Hz) as samples for the speaker."""
    with wave.open(str(path), "rb") as w:
        n, ch, width, rate = w.getnframes(), w.getnchannels(), w.getsampwidth(), w.getframerate()
        if width != 2 or ch not in (1, 2):
            raise ValueError("not 16-bit mono or stereo")
        data = np.frombuffer(w.readframes(n), dtype="<i2").astype(np.float32) / 32767.0
    data = data.reshape(-1, ch) if ch == 2 else data
    if rate != RATE and len(data):
        t = np.arange(int(len(data) * RATE / rate)) * (rate / RATE)
        data = (np.stack([np.interp(t, np.arange(len(data)), data[:, k]) for k in range(2)], axis=1)
                if data.ndim == 2 else np.interp(t, np.arange(len(data)), data))
    return stereo(data)


class Speaker:
    def __init__(self, address, level=lambda: 1.0, popen=subprocess.Popen, run=subprocess.run,
                 which=shutil.which, retry_s=RETRY_S):
        self.address = address.upper()
        self.level = level              # the volume now (the pond's volume, calm mode, quiet)
        self.popen, self.run, self.retry_s = popen, run, retry_s
        self.aplay = which("aplay")
        self.btctl = which("bluetoothctl")
        self.lock = threading.Lock()
        self.halt = threading.Event()
        self.music = None               # [samples, position, gain, target]
        self.fading = []                # earlier background sounds fading out
        self.voice = None               # [samples, position]
        self.shots = []                 # one-off sounds (a splash, a note): [samples, position, volume]
        self.latency = 0.25             # s later than the wired speaker (measured: hearing.py), for "both"
        self.awake = False
        self.proc = None
        self.up = False                 # playing to it now: the pond's wired speaker leaves these sounds to it
        self.state = "off" if not MAC.match(self.address) else "connecting"
        self.next_try = 0.0
        self.last_sound = -1e9
        self.connects = self.drops = self.fails = 0
        self.thread = None
        self.errors = None
        if not self.aplay:
            self.state = "unavailable"
            log.warning("No aplay: the Bluetooth speaker can't be used (sudo apt install alsa-utils)")

    # -- from the pond -----------------------------------------------------------------------
    def start(self):
        if self.state in ("connecting",):
            self.thread = threading.Thread(target=self._run, name="speaker", daemon=True)
            self.thread.start()
        return self

    def set_awake(self, awake):
        self.awake = bool(awake)

    def set_music(self, samples):
        """A scene's background sound, looped (None: fade out)."""
        with self.lock:
            if self.music is not None:
                self.music[3] = 0.0
                self.fading.append(self.music)
                self.fading = self.fading[-2:]
            self.music = None if samples is None else [stereo(samples), 0, 0.0, 1.0]

    def say(self, samples, interrupt=True):
        """A phrase (from voice.py). False if one is still being said and it mustn't interrupt."""
        with self.lock:
            if self.voice is not None and not interrupt:
                return False
            self.voice = [stereo(samples), 0]
            self.last_sound = time.monotonic()
        return True

    def play(self, samples, volume=1.0):
        """A one-off sound (with touch sounds sent here: [audio] touch)."""
        with self.lock:
            self.shots = (self.shots + [[stereo(samples), 0, float(volume)]])[-12:]
            self.last_sound = time.monotonic()

    def speaking(self):
        return self.voice is not None

    def status(self):
        return {"state": self.state, "connects": self.connects, "drops": self.drops}

    def close(self):
        self.halt.set()
        self._stop_stream()

    # -- the mix -----------------------------------------------------------------------------
    def mix(self, n=CHUNK):
        """The next n frames (float32 stereo), with the music's fades and the voice."""
        out = np.zeros((n, 2), dtype=np.float32)
        step = n / RATE / FADE
        with self.lock:
            for m in [self.music] + self.fading:
                if m is None:
                    continue
                samples = m[0]
                if not len(samples):
                    continue
                idx = (m[1] + np.arange(n)) % len(samples)
                g0 = m[2]
                m[2] = min(m[3], g0 + step) if m[3] > g0 else max(m[3], g0 - step)
                out += samples[idx] * np.linspace(g0, m[2], n, dtype=np.float32)[:, None]
                m[1] = (m[1] + n) % len(samples)
            self.fading = [m for m in self.fading if m[2] > 0.0]
            for shot in self.shots:
                part = shot[0][shot[1]:shot[1] + n]
                out[:len(part)] += part * shot[2]
                shot[1] += n
            self.shots = [s for s in self.shots if s[1] < len(s[0])]
            if self.voice is not None:
                samples, pos = self.voice
                part = samples[pos:pos + n]
                out[:len(part)] += part
                self.voice[1] = pos + n
                if self.voice[1] >= len(samples):
                    self.voice = None
            if self.music is not None or self.voice is not None:
                self.last_sound = time.monotonic()
        return np.clip(out * float(self.level()), -1.0, 1.0)

    def wanted(self, now):
        """Play to it now: awake, or something to say, or finishing a fade."""
        return self.awake or self.voice is not None or bool(self.shots) or now - self.last_sound < IDLE_S

    # -- the stream --------------------------------------------------------------------------
    def _connect(self):
        """Ask BlueZ to connect the speaker (it's paired and trusted): True if it says so."""
        if not self.btctl:
            return True             # (nothing to ask with: aplay will tell)
        try:
            r = self.run([self.btctl, "--timeout=10", "connect", self.address], capture_output=True,
                         text=True, timeout=20)
            return "Connection successful" in (r.stdout or "") or r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _open(self):
        cmd = [self.aplay, "-q", "-D", f"bluealsa:DEV={self.address},PROFILE=a2dp", "-t", "raw", "-f", "S16_LE",
               "-r", str(RATE), "-c", "2", "--buffer-time=200000", "--period-time=50000"]
        # (its complaints to a file, not a pipe nobody reads: a full pipe would stop it)
        self.errors = tempfile.TemporaryFile()
        proc = self.popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self.errors)
        try:            # (a small pipe: whatever waits in it plays that much later)
            fcntl.fcntl(proc.stdin.fileno(), getattr(fcntl, "F_SETPIPE_SZ", 1031), 4096)
        except (OSError, ValueError, AttributeError):
            pass
        return proc

    def _stop_stream(self):
        proc, self.proc = self.proc, None
        self.up = False
        if proc is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=2)
            except (subprocess.SubprocessError, OSError):
                proc.kill()

    def _set(self, state):
        if state != self.state:
            log.info("Bluetooth speaker: %s", state)
            self.state = state

    def _run(self):
        while not self.halt.is_set():
            now = time.monotonic()
            if not self.wanted(now):
                if self.proc is not None:
                    self._stop_stream()
                    self._set("idle")
                self.halt.wait(0.1)
                continue
            if self.proc is None:
                if now < self.next_try:
                    self.halt.wait(0.2)
                    continue
                # (if this goes wrong: try again then)
                self.next_try = now + (self.retry_s if self.fails < 10 else max(self.retry_s, SLOW_RETRY_S))
                self.fails += 1
                self._set("connecting")
                self._connect()
                try:
                    self.proc = self._open()
                except OSError as e:
                    log.warning("Bluetooth speaker: couldn't start aplay (%s)", e)
                    self._set("unavailable")
                    continue
                if self.halt.wait(0.3):
                    break
                if self.proc.poll() is not None:            # (no such speaker connected: aplay gave up)
                    try:
                        self.errors.seek(0)
                        err = self.errors.read(4096).decode(errors="replace").strip()[-160:]
                    except (OSError, ValueError):
                        err = ""
                    self.proc = None
                    self._set("not connected")
                    log.info("Bluetooth speaker not there (%s); trying again in %.0f s", err or "no answer",
                             self.retry_s)
                    continue
                self.connects += 1
                self.up = True
                self.next_try, self.fails = 0.0, 0          # (it was there: once it's let go, straight back)
                self._set("playing")
            proc = self.proc            # (close() may take it away at any moment)
            if proc is None:
                continue
            try:
                proc.stdin.write((self.mix() * 32767).astype("<i2").tobytes())
            except (BrokenPipeError, OSError, ValueError):
                self.drops += 1
                self.next_try = time.monotonic() + self.retry_s
                self._stop_stream()
                self._set("not connected")
                log.warning("Bluetooth speaker went away: playing everything on the wired speaker until it's back")
