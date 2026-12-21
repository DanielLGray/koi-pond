"""On-screen text, cached (font rendering is slow on a Pi 3)."""
from __future__ import annotations

from collections import OrderedDict

_fonts = {}
_cache = OrderedDict()
_CACHE_MAX = 256
_BOLD = False


def set_font_bold(enabled):
    global _BOLD
    _BOLD = bool(enabled)


def font(size, bold=False):
    import pygame

    key = (size, bool(bold))
    if key not in _fonts:
        pygame.font.init()
        _fonts[key] = pygame.font.SysFont("DejaVu Sans", size, bold=bool(bold))
    return _fonts[key]


def render(msg, size=22, color=(230, 240, 240), bold=None):
    bold = _BOLD if bold is None else bool(bold)
    key = (msg, size, color, bold)
    img = _cache.get(key)
    if img is None:
        img = font(size, bold).render(msg, True, color)
        _cache[key] = img
        if len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)
    else:
        _cache.move_to_end(key)
    return img


def text(surf, msg, centre, size=22, color=(230, 240, 240), anchor="center", bold=None):
    """Draw text; silently skipped if no font is available. Returns the rect drawn (or None)."""
    try:
        img = render(msg, size, color, bold=bold)
        r = img.get_rect(**{anchor: (int(centre[0]), int(centre[1]))})
        surf.blit(img, r)
        return r
    except Exception:  # noqa: BLE001 - text is optional
        return None
