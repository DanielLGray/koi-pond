"""On-screen text, cached (font rendering is slow on a Pi 3)."""
from __future__ import annotations

from collections import OrderedDict

_fonts = {}
_cache = OrderedDict()
_CACHE_MAX = 256


def font(size):
    import pygame

    if size not in _fonts:
        pygame.font.init()
        _fonts[size] = pygame.font.Font(None, size)
    return _fonts[size]


def render(msg, size=22, color=(230, 240, 240)):
    key = (msg, size, color)
    img = _cache.get(key)
    if img is None:
        img = font(size).render(msg, True, color)
        _cache[key] = img
        if len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)
    else:
        _cache.move_to_end(key)
    return img


def text(surf, msg, centre, size=22, color=(230, 240, 240), anchor="center"):
    """Draw text; silently skipped if no font is available. Returns the rect drawn (or None)."""
    try:
        img = render(msg, size, color)
        r = img.get_rect(**{anchor: (int(centre[0]), int(centre[1]))})
        surf.blit(img, r)
        return r
    except Exception:  # noqa: BLE001 - text is optional
        return None
