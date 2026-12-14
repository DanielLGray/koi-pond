"""Full-screen output straight to KMS/DRM (no desktop needed on Raspberry Pi OS Lite)."""
from __future__ import annotations

import logging
import os

log = logging.getLogger("koipond.display")


class DisplayError(RuntimeError):
    pass


class Display:
    def __init__(self, size, windowed=False, flip_x=False, flip_y=False, headless=False):
        os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
        if headless:
            os.environ["SDL_VIDEODRIVER"] = "dummy"
        elif not windowed and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            os.environ.setdefault("SDL_VIDEODRIVER", "kmsdrm")
        os.environ.setdefault("SDL_RENDER_SCALE_QUALITY", "linear")
        import pygame

        self.pg = pygame
        self.size = tuple(size)
        self.flip = (bool(flip_x), bool(flip_y))
        try:
            pygame.display.init()
        except pygame.error as e:
            raise DisplayError(
                f"No display ({e}). Is the projector on and the HDMI cable plugged in?"
            ) from e

        self.screen = None
        if not headless:
            flags = pygame.SCALED | (0 if windowed else pygame.FULLSCREEN)
            for vsync in (1, 0):
                try:
                    self.screen = pygame.display.set_mode(self.size, flags, vsync=vsync)
                    self.mode = "gpu-scaled" + (" vsync" if vsync else "")
                    break
                except pygame.error as e:
                    log.debug("set_mode SCALED vsync=%s failed: %s", vsync, e)
        if self.screen is None:
            try:
                if headless or windowed:
                    self.screen = pygame.display.set_mode(self.size)
                else:
                    self.screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
            except pygame.error as e:
                raise DisplayError(f"Could not open the display: {e}") from e
            self.mode = "direct" if self.screen.get_size() == self.size else "cpu-scaled"

        # Draw on the screen directly when possible; otherwise on an off-screen canvas.
        if self.mode != "cpu-scaled" and not any(self.flip):
            self.canvas = self.screen
        else:
            self.canvas = pygame.Surface(self.size).convert()
        if not windowed:
            pygame.mouse.set_visible(False)
        pygame.display.set_caption("Koi Pond")
        log.info("Display: driver=%s out=%s canvas=%s mode=%s",
                 pygame.display.get_driver(), self.screen.get_size(), self.size, self.mode)

    def present(self):
        pg = self.pg
        if self.canvas is not self.screen:
            src = pg.transform.flip(self.canvas, *self.flip) if any(self.flip) else self.canvas
            if src.get_size() == self.screen.get_size():
                self.screen.blit(src, (0, 0))
            else:
                pg.transform.scale(src, self.screen.get_size(), self.screen)
        pg.display.flip()

    def close(self):
        self.pg.display.quit()
