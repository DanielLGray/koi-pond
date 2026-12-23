"""Full-screen output straight to KMS/DRM (no desktop needed on Raspberry Pi OS Lite)."""
from __future__ import annotations

import glob
import logging
import os

log = logging.getLogger("koipond.display")


class DisplayError(RuntimeError):
    pass


def will_use_kms(windowed, headless):
    """Will Display draw straight to the screen (no desktop)? Only then do connectors matter."""
    return (not headless and not windowed and not os.environ.get("DISPLAY")
            and not os.environ.get("WAYLAND_DISPLAY")
            and os.environ.get("SDL_VIDEODRIVER", "kmsdrm").lower() == "kmsdrm"
            and os.path.isdir("/sys/class/drm"))


def connected_outputs(sys_drm="/sys/class/drm"):
    """[(card index, connector name)] for every connected display, HDMI first.

    A Pi 4 has two DRM cards: one only renders (v3d) and one drives the HDMI ports (vc4).
    Their numbering can change between kernels, so look for the one with a live HDMI port."""
    found = []
    for status in sorted(glob.glob(os.path.join(sys_drm, "card*-*", "status"))):
        name = os.path.basename(os.path.dirname(status))  # e.g. card1-HDMI-A-1
        try:
            with open(status) as f:
                if f.read().strip() != "connected":
                    continue
        except OSError:
            continue
        card = name.split("-", 1)[0]
        if card[4:].isdigit():
            found.append((int(card[4:]), name.split("-", 1)[1]))
    found.sort(key=lambda c: (not c[1].startswith("HDMI"), c[1]))
    return found


class Display:
    def __init__(self, size, windowed=False, flip_x=False, flip_y=False, headless=False):
        os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
        self.output = None   # (card, connector) when drawing straight to an HDMI port
        if headless:
            os.environ["SDL_VIDEODRIVER"] = "dummy"
        elif not windowed and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            os.environ.setdefault("SDL_VIDEODRIVER", "kmsdrm")
            outs = connected_outputs()
            if outs:
                card, conn = outs[0]
                self.output = (card, conn)
                os.environ.setdefault("SDL_KMSDRM_DEVICE_INDEX", str(card))
                log.info("Display output: %s on /dev/dri/card%d", conn, card)
            else:
                log.warning("No connected display found in /sys/class/drm (projector off or unplugged?)")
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

    def to_canvas(self, pos):
        """A mouse position (screen pixels) -> canvas pixels. In CPU-scaled mode the screen is
        bigger than the canvas, and with flip_x/flip_y the picture is mirrored on its way out: the
        pointer has to be mirrored back, or the mouse moves the wrong way (and no rotation fixes
        a mirror)."""
        sw, sh = self.screen.get_size()
        x = pos[0] * self.size[0] / max(1, sw)
        y = pos[1] * self.size[1] / max(1, sh)
        if self.flip[0]:
            x = self.size[0] - x
        if self.flip[1]:
            y = self.size[1] - y
        return x, y

    def present(self):
        pg = self.pg
        if (self.canvas is not self.screen and self.flip == (True, True)
                and self.canvas.get_size() == self.screen.get_size()
                and self.canvas.get_bitsize() == self.screen.get_bitsize() == 32
                and self.canvas.get_masks() == self.screen.get_masks()):
            # Reverse both axes directly into the output, without a temporary full frame.
            pg.surfarray.pixels2d(self.screen)[:, :] = pg.surfarray.pixels2d(self.canvas)[::-1, ::-1]
        elif self.canvas is not self.screen:
            src = pg.transform.flip(self.canvas, *self.flip) if any(self.flip) else self.canvas
            if src.get_size() == self.screen.get_size():
                self.screen.blit(src, (0, 0))
            else:
                pg.transform.scale(src, self.screen.get_size(), self.screen)
        try:
            pg.display.flip()
        except pg.error as e:   # the screen went away under us (projector unplugged, driver reset)
            raise DisplayError(f"Lost the display ({e})") from e

    def close(self):
        self.pg.display.quit()
