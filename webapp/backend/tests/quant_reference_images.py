# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic 16-bit reference images of the PCL3GUI quantisation tests.

Integer arithmetic only (no RNG, no libm): the same pixels on every platform and numpy
version, so that output fingerprints computed once with the laboratory prototypes (note
193) can be pinned in ``test_pcl3gui_quantize.py``. Imported by the laboratory script
that computed those fingerprints; keep it free of test-framework imports.
"""
from __future__ import annotations

import numpy as np


def hash32(x: np.ndarray) -> np.ndarray:
    """lowbias32 (C. Wellons, public domain), on uint32."""
    x = x.astype(np.uint32)
    with np.errstate(over="ignore"):
        x ^= x >> np.uint32(16)
        x *= np.uint32(0x7FEB352D)
        x ^= x >> np.uint32(15)
        x *= np.uint32(0x846CA68B)
        x ^= x >> np.uint32(16)
    return x


def noise(h: int, w: int, salt: int) -> np.ndarray:
    y, x = np.mgrid[0:h, 0:w].astype(np.uint32)
    with np.errstate(over="ignore"):
        return hash32(x * np.uint32(0x9E3779B1) ^ hash32(y + np.uint32(salt * 0x85EBCA77 & 0xFFFFFFFF)))


def _ramp(w: int, a10: int, b10: int) -> np.ndarray:
    """Linear ramp from a10/10 to b10/10 eight-bit levels, in 16 bits, rounded (integers)."""
    x = np.arange(w, dtype=np.int64)
    num = a10 * 257 * (w - 1) + (b10 - a10) * 257 * x
    den = 10 * (w - 1)
    return ((2 * num + den) // (2 * den)).astype(np.int64)


def ramps(h_strip: int = 24, w: int = 640) -> np.ndarray:
    """The groups of the 2026-11-30 test sheets: slow grey, shadows, highlights, sky, skin,
    quasi-neutral +-0.3 (R = G + 0.3, B = G - 0.3)."""
    groups = [
        ((1160,) * 3, (1240,) * 3),
        ((20,) * 3, (100,) * 3),
        ((2440,) * 3, (2520,) * 3),
        ((1000, 1450, 2120), (1200, 1600, 2220)),
        ((2000, 1600, 1400), (2060, 1640, 1420)),
        ((1003, 1000, 997), (1083, 1080, 1077)),
    ]
    rows = []
    for a, b in groups:
        strip = np.stack([_ramp(w, a[c], b[c]) for c in range(3)], -1)
        rows.append(np.repeat(strip[None], h_strip, 0))
    return np.concatenate(rows, 0).astype(np.uint16)


def photo(h: int = 160, w: int = 480) -> np.ndarray:
    """Smooth chromatic field (quadratic forms) with a little texture; no pixel is neutral."""
    y, x = np.mgrid[0:h, 0:w].astype(np.int64)
    base = [
        20000 + (x * 61) + ((y - 80) ** 2) * 2 - (x * y) // 7,
        26000 + (y * 97) - ((x - 240) ** 2) // 9 + (x * y) // 11,
        30000 - (x * 23) + (y * 41) + ((x - y) ** 2) // 13,
    ]
    tex = (noise(h, w, 7) % 97).astype(np.int64) - 48
    img = np.stack([b + tex * (c + 1) for c, b in enumerate(base)], -1)
    img = np.clip(img, 0, 65535)
    img[..., 1] = np.where(img[..., 1] == img[..., 0], img[..., 1] + 1, img[..., 1])   # never R = G
    return np.clip(img, 0, 65535).astype(np.uint16)


def extremes(h: int = 64, w: int = 512) -> np.ndarray:
    """Full range: hashed values, exact multiples of 257, 0, 65535 and their neighbours."""
    n = np.stack([noise(h, w, 11 + c) & np.uint32(0xFFFF) for c in range(3)], -1).astype(np.int64)
    img = n.copy()
    img[0:8] = (n[0:8] % 256) * 257                      # exactly representable values
    img[8:12] = 0
    img[12:16] = 65535
    img[16:20] = n[16:20] % 300                          # deep shadows
    img[20:24] = 65535 - n[20:24] % 300                  # bright highlights
    return img.astype(np.uint16)


def promoted8(h: int = 64, w: int = 256) -> np.ndarray:
    """An 8-bit image promoted to 16 bits (v * 257), as the PDF path does."""
    n = np.stack([noise(h, w, 21 + c) % 256 for c in range(3)], -1).astype(np.uint16)
    n[:, :64] = n[:, :64, :1]                            # a neutral part
    return n * np.uint16(257)


def grey(h: int = 96, w: int = 512) -> np.ndarray:
    """Strictly neutral (R = G = B): slow ramp, deep shadows, textured area."""
    g = np.zeros((h, w), np.int64)
    g[:32] = _ramp(w, 1160, 1240)[None]
    g[32:64] = _ramp(w, 0, 120)[None]
    g[64:] = 40000 + (noise(h - 64, w, 31) % 4001).astype(np.int64) - 2000
    return np.repeat(g[..., None], 3, -1).astype(np.uint16)


def mixed(h: int = 120, w: int = 600) -> np.ndarray:
    """Colour areas next to and inside a neutral slow ramp (the neutral-lock case)."""
    y, x = np.mgrid[0:h, 0:w].astype(np.int64)
    img = np.repeat((116 * 257 + (x * 8 * 257) // w)[..., None], 3, -1)
    col = np.stack([30000 + 37 * x % 5000, 20000 + 53 * y % 7000, 40000 + 11 * (x + y) % 3000], -1)
    img[:, :150] = col[:, :150]
    img[45:75, 300:350] = col[45:75, 300:350]
    return img.astype(np.uint16)


IMAGES = {
    "ramps": ramps,
    "photo": photo,
    "extremes": extremes,
    "promoted8": promoted8,
    "grey": grey,
    "mixed": mixed,
}
