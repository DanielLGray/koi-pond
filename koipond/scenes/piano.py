import numpy as np
import pygame

from .common import Scene
from ..camera import BODY
from ..sound import play_note, waveform
from ..ui import text


class Piano(Scene):
    name, title = "piano", "Piano"

    def __init__(self, size, cfg, seed=None):
        super().__init__(size, cfg, seed)
        self.active = set()
        self.seen = {}          # key -> when something was last on it
        self.lit = [-1.] * 8
        self.notes = []
        self.raw = []           # (each note's samples, for a Bluetooth speaker: [audio] touch)
        self.set_volume(cfg["audio"].get("volume", 100)/100 if cfg["audio"]["enabled"] else 0)

    def set_volume(self, volume):
        if not self.notes and pygame.mixer.get_init() == (22050, -16, 2):
            t = np.arange(22050)/22050
            for step in (0, 2, 4, 5, 7, 9, 11, 12):
                phase = 2*np.pi*261.63*2**(step/12)*t
                self.raw.append(.18*(np.sin(phase)+.3*np.sin(2*phase))*np.exp(-5*t))
                self.notes.append(waveform(self.raw[-1]))

        for note in self.notes:
            note.set_volume(volume)

    def poke(self, x, y):
        i = min(7, max(0, int(8*x/self.w)))
        self.lit[i] = self.now + .25
        if self.notes:
            play_note(self.notes[i], self.raw[i])
        self.count("notes")

    def hear(self, kind, value):
        """Sing a note and its key lights up (no sound: the piano listens, it doesn't answer)."""
        if kind != "voice":
            return super().hear(kind, value)
        import math
        if not (isinstance(value[0], (int, float)) and math.isfinite(value[0]) and value[0] > 0):
            return
        semis = 12 * math.log2(value[0] / 261.63)
        pc = round(semis) % 12
        steps = (0, 2, 4, 5, 7, 9, 11)
        i = min(range(7), key=lambda j: min(abs(steps[j] - pc), 12 - abs(steps[j] - pc)))
        if pc == 0 and semis > 6:
            i = 7                    # (a high C: the last key)
        self.lit[i] = self.now + 0.35
        self.count("sung")

    def update(self, dt, people, now):
        self.now = now
        # Hands (sensors or a reviewed model), feet, and anyone the camera sees standing on a key:
        # with the stock camera there are no hands, and a floor piano is for stepping on. Only
        # people play (not a rolling ball, a toy or the cat; the mouse plays by clicking), and only
        # on the keys: the camera sees past the edges of the projection.
        spots = list(getattr(self, "hands", [])) + list(getattr(self, "feet", []))
        # An overhead torso and its side-camera feet can straddle a key boundary.
        spots += [(p.x, p.y) for p in people if p.cls in BODY and
                  all((p.x-x)**2 + (p.y-y)**2 > max(p.r, self.w/10)**2 for x, y in spots)]
        keys = {int(8*x/self.w) for x, y in spots if 0 <= x < self.w and 0 <= y < self.h}
        for i in sorted(keys):
            # A key plays when something arrives on it - not again while someone stays, and not
            # every time a detection jitters back and forth across the line between two keys
            if now - self.seen.get(i, -1e9) > 0.4:
                self.poke((i+.5)*self.w/8, 0)
            self.seen[i] = now
        self.active = keys

    def _key(self, i, lit):
        """Each key drawn once (lit and unlit), then copied: eight rounded, nearly full-height
        rectangles and their letters, drawn afresh every frame, cost more than the rest of the frame."""
        cache = self.__dict__.setdefault("_keys", {})
        img = cache.get((i, lit))
        if img is None:
            w = self.w/8
            img = pygame.Surface((int(w) + 2, self.h))
            img.fill((8, 18, 38))
            pygame.draw.rect(img, (85, 237, 196) if lit else (220, 229, 247),
                             (i*w+3 - int(i*w), 5, w-6, self.h-10), border_radius=12)
            text(img, "CDEFGABC"[i], ((i+.5)*w - int(i*w), self.h*.83), 34, (19, 46, 75))
            try:
                img = img.convert()
            except pygame.error:     # (no display: tests)
                pass
            cache[(i, lit)] = img
        return img

    def draw(self, surf):
        surf.fill((8, 18, 38))
        w = self.w/8
        for i in range(8):
            lit = i in self.active or self.lit[i] > self.now
            surf.blit(self._key(i, lit), (int(i*w), 0))
