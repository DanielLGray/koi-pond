"""Hearing: a USB microphone, for the sounds children make - never what they say.

It listens, 16 ms at a time, for:

  * how loud the room is, against its own usual background (the noise floor: it follows a quieter
    room at once and a louder one only slowly, so a fan, the rain or the pond's own background
    sound fade into it). The scenes' sound-level effects use it, as before.
  * a clap, a stomp or a bang: a sudden, sharp jump, with plenty of high frequencies in it, over
    again within a tenth of a second (a fan or a vacuum cleaner starting isn't)
  * a shout: a loud voice, for a while (a vacuum cleaner is loud, but it isn't a voice)
  * singing or humming: a pitch (the note). A pitch that never wavers is a machine - a fridge's
    hum, mains hum, the space scene's chord - and is ignored; voices waver.

Nothing is kept: no recording, no words. Only those events and the loudness leave the microphone's
thread, and only in memory (the logs count them). While the pond itself is making a sound (a splash,
the voice), events are ignored, so it never hears itself - on the Bluetooth speaker too, which is
later.

The microphone is read with arecord (alsa-utils), from a USB microphone it finds by itself
([audio] microphone_device: part of its name). Unplugged, it's looked for again every 30 seconds.

It also times the Bluetooth speaker: a beep on each speaker, heard here, says how much later the
Bluetooth one plays, so "both" can line the voice up (koi-pond speaker test).
"""
from __future__ import annotations

from collections import deque
import logging
import math
import re
import shutil
import subprocess
import threading
import time

import numpy as np

log = logging.getLogger("koipond.hearing")

RATE = 16000
HOP_S = 0.016
FLOOR_RISE = 1.0            # dB a second the noise floor creeps up into a louder room
CLAP_JUMP, CLAP_OVER, CLAP_HF, CLAP_GAP = 12.0, 18.0, 0.25, 0.2
CLAP_FALL, CLAP_WITHIN = 8.0, 0.1   # ...and over as quickly: down this much within this long (not a fan starting)
SHOUT_OVER, SHOUT_S, SHOUT_GAP = 28.0, 0.35, 1.5
VOICE_OVER, VOICE_CLEAR, VOICE_S, VOICE_EVERY = 10.0, 0.6, 0.25, 0.1
STEADY_S, STEADY_SPREAD = 1.5, 0.015
LOW_HZ, HIGH_HZ = 90.0, 1000.0


class Analyzer:
    """The sound, hop by hop (a pure function of what it's fed, for testing). feed() returns the
    events heard: ("clap", strength), ("shout", strength), ("voice", (pitch Hz, loudness)); strength
    and loudness 0..1."""

    def __init__(self, rate=RATE, sensitivity=1.0):
        self.rate = rate
        self.boost = 20.0 * math.log10(max(0.1, float(sensitivity)))   # ([audio] sensitivity: 2 = 6 dB keener)
        self.hop = max(16, int(round(rate * HOP_S)))
        self.win = 4 * self.hop
        self.buf = np.zeros(0, dtype=np.float32)
        self.tail = np.zeros(self.win, dtype=np.float32)
        self.floor = None
        self.recent = deque(maxlen=4)       # the last hops' loudness (dB)
        self.level = 0.0                    # 0..1, for the scenes
        self.clips = 0
        self.quiet_until = -math.inf        # the pond's own sound: hear nothing till then
        self.last_clap = self.last_shout = self.last_voice = -math.inf
        self.pending = None                 # (t, peak dB, strength): a clap, if it's over quickly
        self.loud_since = None
        self.voiced_since = None
        self.pitches = deque()              # (t, Hz) while voiced
        self.machine = None                 # (Hz) a pitch that never wavers: ignored
        self.unvoiced_since = None
        self.tones = None                   # {Hz: [(t, energy)]} while timing a speaker
        self.n = 0

    # -- the pond's own sounds ---------------------------------------------------------------
    def pond_sound(self, until):
        self.quiet_until = max(self.quiet_until, until)

    def listen_for(self, freqs):
        self.tones = {float(f): [] for f in freqs}

    def heard_tones(self):
        out, self.tones = self.tones, None
        return out or {}

    # -- the sound ---------------------------------------------------------------------------
    def feed(self, samples, t):
        """samples: float32 mono (-1..1), the latest; t: when the last of them arrived (monotonic)."""
        self.buf = np.concatenate([self.buf, np.asarray(samples, dtype=np.float32)])
        events = []
        hops = len(self.buf) // self.hop
        for k in range(hops):
            x = self.buf[k * self.hop:(k + 1) * self.hop]
            at = t - (hops - 1 - k) * self.hop / self.rate
            events += self._hop(x, at)
        self.buf = self.buf[hops * self.hop:]
        return events

    def _hop(self, x, t):
        self.n += 1
        self.tail = np.concatenate([self.tail[len(x):], x])
        self.clips += int(np.abs(x).max() >= 0.99)
        rms = float(np.sqrt(np.mean(x * x)))
        db = 20.0 * math.log10(rms + 1e-7)
        if self.floor is None:
            self.floor = db
        over = db - self.floor + self.boost
        events = []
        tones = self.tones          # (once: the pond's thread may set it at any moment)
        if tones is not None:
            for f, hist in tones.items():
                hist.append((t, self._goertzel(x, f)))
        busy = t < self.quiet_until
        jump = db - (sum(self.recent) / len(self.recent)) if self.recent else 0.0
        hf = float(np.mean(np.diff(x) ** 2) / (np.mean(x * x) + 1e-12)) if rms > 1e-6 else 0.0
        # A clap: sudden, sharp, high frequencies - and over again at once
        if self.pending is not None:
            at, peak, strength = self.pending
            if db <= peak - CLAP_FALL:
                self.pending = None
                self.last_clap = at
                events.append(("clap", strength))
            elif t - at > CLAP_WITHIN:
                self.pending = None
            else:
                self.pending = (at, max(peak, db), strength)
        elif (not busy and jump >= CLAP_JUMP and over >= CLAP_OVER and hf >= CLAP_HF
                and t - self.last_clap >= CLAP_GAP):
            self.pending = (t, db, round(min(1.0, (over - CLAP_OVER) / 24.0 + 0.3), 2))
        # A shout: a loud voice, for a while
        if over >= SHOUT_OVER and self.voiced_since is not None:
            self.loud_since = t if self.loud_since is None else self.loud_since
            if not busy and t - self.loud_since >= SHOUT_S and t - self.last_shout >= SHOUT_GAP:
                self.last_shout = t
                events.append(("shout", round(min(1.0, (over - SHOUT_OVER) / 18.0 + 0.4), 2)))
        else:
            self.loud_since = None
        # Singing or humming: a pitch, every other hop
        if self.n % 2 == 0:
            events += self._voice(t, over, busy)
        # The noise floor: down at once, up slowly (not while something's happening)
        if db < self.floor:
            self.floor = db
        elif not events and self.voiced_since is None:
            self.floor += FLOOR_RISE * self.hop / self.rate
        self.recent.append(db)
        want = max(0.0, min(1.0, (over - 6.0) / 30.0))
        self.level += (want - self.level) * (0.6 if want > self.level else 0.08)
        return events

    def _pitch(self):
        """(Hz, clarity) of the last window, by autocorrelation; clarity 0..1."""
        x = self.tail - self.tail.mean()
        n = len(x)
        spec = np.fft.rfft(x * np.hanning(n), 2 * n)
        r = np.fft.irfft(spec * np.conj(spec))[:n]
        if r[0] <= 1e-9:
            return None, 0.0
        r = r / r[0]
        lo, hi = int(self.rate / HIGH_HZ), min(n - 2, int(self.rate / LOW_HZ) + 1)
        # A pitch repeats: the correlation dips below zero within the period and peaks again at it.
        # A rumble (low noise: a truck, footsteps, the lava scene's own sound) only fades slowly
        # and never comes back, so a peak must be a real one, after the first dip - never just
        # the edge of the range.
        below = np.nonzero(r[1:hi] < 0.0)[0]
        if not len(below):
            return None, 0.0
        start = max(lo, int(below[0]) + 1)
        seg = r[start:hi]
        peaks = np.nonzero((seg[1:-1] > seg[:-2]) & (seg[1:-1] >= seg[2:]))[0] + 1 if len(seg) >= 3 else []
        if not len(peaks):
            return None, 0.0
        top = float(seg[peaks].max())
        if top < VOICE_CLEAR:
            return None, top
        # (the first peak nearly as high as the best: the period, not a multiple of it)
        k = start + int(next(p for p in peaks if seg[p] >= 0.9 * top))
        a, b, c = r[k - 1], r[k], r[k + 1]
        shift = max(-0.5, min(0.5, 0.5 * (a - c) / (a - 2 * b + c))) if a - 2 * b + c < 0 else 0.0
        hz = self.rate / (k + shift)
        if not (LOW_HZ <= hz <= HIGH_HZ):
            return None, top
        return hz, top

    def _voice(self, t, over, busy):
        hz, clarity = self._pitch() if over >= VOICE_OVER else (None, 0.0)
        if hz is None:
            if self.voiced_since is not None:
                self.unvoiced_since = t
            self.voiced_since = None
            self.pitches.clear()
            if self.machine is not None and self.unvoiced_since is not None and t - self.unvoiced_since > 1.0:
                self.machine = None
            return []
        if self.voiced_since is None:
            self.voiced_since = t
        self.pitches.append((t, hz))
        while self.pitches and t - self.pitches[0][0] > STEADY_S:
            self.pitches.popleft()
        if self.machine is not None:
            if abs(hz / self.machine - 1.0) < 0.03:
                return []
            self.machine = None
        if t - self.voiced_since >= STEADY_S:
            ps = [p for _, p in self.pitches]
            if max(ps) / min(ps) < 1.0 + STEADY_SPREAD:
                self.machine = float(np.median(ps))
                log.debug("A steady hum at %.0f Hz: a machine, not a voice", self.machine)
                return []
        if busy or t - self.voiced_since < VOICE_S or t - self.last_voice < VOICE_EVERY:
            return []
        self.last_voice = t
        recent = [p for when, p in self.pitches if t - when <= 0.2]
        return [("voice", (round(float(np.median(recent)), 1), round(min(1.0, (over - VOICE_OVER) / 25.0 + 0.2), 2)))]

    def _goertzel(self, x, f):
        """The energy at one frequency in this hop."""
        w = 2 * math.pi * f / self.rate
        return float(abs(np.dot(x, np.exp(-1j * w * np.arange(len(x))))) ** 2 / len(x))


def arrival(hist, after, factor=30.0):
    """When a beep first arrived: the first moment after `after` its frequency's energy was `factor`
    times (15 dB) what it was just before, else None."""
    before = [e for t, e in hist if after - 0.3 <= t < after]
    base = float(np.median(before)) if before else min((e for _, e in hist), default=0.0)
    for t, e in hist:
        if t >= after and e > max(base * factor, 1e-7):
            return t
    return None


# --------------------------------------------------------------------------------- the microphone
CARD = re.compile(r"^card (\d+): (\S+) \[(.*?)\], device (\d+):")


def find_microphone(want="", run=subprocess.run, arecord="arecord"):
    """The ALSA device of a USB microphone ("plughw:CARD=...,DEV=0"): the one whose name has `want`
    in it, else the first USB one, else None."""
    try:
        out = run([arecord, "-l"], capture_output=True, text=True, timeout=10).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return None
    cards = []
    for line in out.splitlines():
        m = CARD.match(line.strip())
        if m:
            cards.append((m.group(2), m.group(3), m.group(4), line))
    for card, name, dev, line in cards:
        if want and want.lower() in line.lower():
            return f"plughw:CARD={card},DEV={dev}"
    if want:
        return None
    for card, name, dev, line in cards:
        if "usb" in line.lower():
            return f"plughw:CARD={card},DEV={dev}"
    return None


class Ears:
    RETRY_S = 30.0

    def __init__(self, want="", popen=subprocess.Popen, run=subprocess.run, which=shutil.which, rate=RATE,
                 sensitivity=1.0):
        self.want = want
        self.popen, self.run = popen, run
        self.arecord = which("arecord")
        self.rate = rate
        self.analyzer = Analyzer(rate, sensitivity)
        self.lock = threading.Lock()
        self.events = deque(maxlen=64)
        self.counts = {"clap": 0, "shout": 0, "voice": 0}     # (since the last metrics window)
        self.total = {"clap": 0, "shout": 0, "voice": 0}      # (since it started: koi-pond microphone test)
        self.last_event = None
        self.halt = threading.Event()
        self.proc = None
        self.device = None
        self.state = "starting" if self.arecord else "unavailable"
        self.errors = 0
        self.thread = None
        if not self.arecord:
            log.warning("No arecord: the microphone can't be used (sudo apt install alsa-utils)")

    def start(self):
        if self.arecord:
            self.thread = threading.Thread(target=self._run, name="hearing", daemon=True)
            self.thread.start()
        return self

    @property
    def level(self):
        return self.analyzer.level

    def take(self):
        with self.lock:
            out = list(self.events)
            self.events.clear()
        return out

    def pond_sound(self, seconds):
        """The pond is making a sound for this long: ignore what it hears till then."""
        self.analyzer.pond_sound(time.monotonic() + seconds)

    def health(self):
        with self.lock:
            counts, self.counts = self.counts, {"clap": 0, "shout": 0, "voice": 0}
        return {"state": self.state, "level": round(self.level, 2), "clips": self.analyzer.clips,
                "errors": self.errors, **counts}

    def close(self):
        self.halt.set()
        proc, self.proc = self.proc, None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except (OSError, subprocess.SubprocessError):
                proc.kill()

    def _set(self, state):
        if state != self.state:
            log.info("Microphone: %s", state)
            self.state = state

    def _run(self):
        hop_bytes = 2 * self.analyzer.hop
        while not self.halt.is_set():
            self.device = find_microphone(self.want, self.run, self.arecord)
            if self.device is None:
                self._set("not found")
                self.halt.wait(self.RETRY_S)
                continue
            try:
                self.proc = self.popen([self.arecord, "-q", "-D", self.device, "-f", "S16_LE", "-r", str(self.rate),
                                        "-c", "1", "-t", "raw", "--buffer-time=40000"],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except OSError as e:
                log.warning("Microphone: couldn't start arecord (%s)", e)
                self._set("unavailable")
                return
            self._set("listening")
            while not self.halt.is_set():
                try:
                    raw = self.proc.stdout.read(hop_bytes)
                except (OSError, ValueError, AttributeError):
                    raw = b""
                if not raw or len(raw) < 2:
                    break
                x = np.frombuffer(raw[:len(raw) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
                try:
                    heard = self.analyzer.feed(x, time.monotonic())
                except Exception as e:  # noqa: BLE001 - one odd moment mustn't stop it listening
                    self.errors += 1
                    if self.errors <= 3:
                        log.warning("Microphone: couldn't make sense of a moment's sound (%s)", e)
                    self.analyzer.buf = np.zeros(0, dtype=np.float32)
                    heard = []
                for ev in heard:
                    with self.lock:
                        self.events.append(ev)
                        self.counts[ev[0]] = self.counts.get(ev[0], 0) + 1
                        self.total[ev[0]] = self.total.get(ev[0], 0) + 1
                        self.last_event = ev[0] if ev[0] != "voice" else f"voice {ev[1][0]:.0f} Hz"
            if self.halt.is_set():
                break
            self.errors += 1
            self._set("stopped")
            log.warning("The microphone stopped (unplugged?): looking for it again in %.0f s", self.RETRY_S)
            try:
                self.proc.kill()
            except (OSError, AttributeError):
                pass
            self.proc = None
            self.halt.wait(self.RETRY_S)


# ------------------------------------------------------------------------ timing the Bluetooth speaker
def beep(hz, seconds=0.06, amp=0.3, rate=22050):
    t = np.arange(int(seconds * rate)) / rate
    return amp * np.sin(2 * np.pi * hz * t) * np.sin(np.pi * t / seconds)


class SpeakerTimer:
    """How much later the Bluetooth speaker plays than the wired one: a beep on each (different
    notes, 0.8 s apart), three times, and when the microphone heard each. Their difference is the
    Bluetooth speaker's extra delay ("both" holds the wired voice back by it)."""
    WIRED_HZ, SPEAKER_HZ = 2000.0, 3000.0
    GAP, LISTEN, ROUNDS = 0.8, 2.2, 3

    def __init__(self, analyzer, play_wired, play_speaker):
        self.a = analyzer
        self.play_wired, self.play_speaker = play_wired, play_speaker
        self.round = 0
        self.t0 = self.t1 = None
        self.results = []
        self.heard = {"wired": 0, "speaker": 0}

    def step(self, now):
        """Call every frame. Returns the result once done: {"latency_ms" (or None), "wired_heard",
        "speaker_heard", "rounds"}."""
        if self.t0 is None:
            self.a.listen_for([self.WIRED_HZ, self.SPEAKER_HZ])
            self.a.pond_sound(now + self.LISTEN + 0.5)
            self.t0 = now
            self.play_wired(beep(self.WIRED_HZ))
            return None
        if self.t1 is None and now >= self.t0 + self.GAP:
            self.t1 = now
            self.play_speaker(beep(self.SPEAKER_HZ))
            return None
        if self.t1 is None or now < self.t0 + self.LISTEN:
            return None
        tones = self.a.heard_tones()
        aw = arrival(tones.get(self.WIRED_HZ, []), self.t0)
        asp = arrival(tones.get(self.SPEAKER_HZ, []), self.t1)
        self.heard["wired"] += aw is not None
        self.heard["speaker"] += asp is not None
        if aw is not None and asp is not None:
            self.results.append((asp - self.t1) - (aw - self.t0))
        self.round += 1
        self.t0 = self.t1 = None
        if self.round < self.ROUNDS:
            return None
        lat = float(np.median(self.results)) if len(self.results) >= 2 else None
        return {"latency_ms": None if lat is None else round(1000 * max(0.0, lat)),
                "wired_heard": self.heard["wired"] > 0, "speaker_heard": self.heard["speaker"] > 0,
                "rounds": len(self.results)}
