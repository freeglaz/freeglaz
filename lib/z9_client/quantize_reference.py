# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""Reference images and fingerprints of the PCL3GUI quantisation (freeglaz note 193).

Six synthetic 16-bit images built with integer arithmetic only (no RNG, no libm), so the
same pixels on every platform, and the SHA-256 of each shipped method's output on them.
The fingerprints are those of the laboratory prototypes, except where the shipped methods
deliberately differ from them (triangular version 2, Ostromoukhov neutral lock and exact
extremes; see the tests). ``quantize.selftest(full=True)`` runs them, in two band layouts,
so a packaged application proves on its own platform that it gives the reference bytes.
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


# SHA-256 of the shipped methods' output on each image (one band; any band layout gives the same).
SHIPPED_SHA256 = {
    "ramps": {
        "image": "ec6314b4a59b076ff7fe004214787567d014e7ed852c5e11f3300a597189e127",
        "round": "7f4e1b04cee44674ee3806826657468f0f990c0603088d3e74e886a96045f166",
        "bluenoise": "134fd05d9baa5c9b99c1eb23c60b065abab21599289198d7c282fd993b0039be",
        "ostromoukhov": "b50e889bcc4d6d1cd4b3949c3cc91bafd8266d74ae1476d8c82f9083ed7f7fe3",
        "bluenoise_tri": "f4fee8f62d830097d8243d117149ad8a60d2ffca4273067e269617c945eaf102",
    },
    "photo": {
        "image": "c9f2ce05a6c4ede2a8062905271259e2633844b0393588bf5ff143719e8c35b3",
        "round": "d5e2ed7f2cd5e5fbc5414373e0a05e991f09bc8469d69a15b49d8af314dc10df",
        "bluenoise": "4d21126158ccb85ab12d7c6c342132f5ea31e9eaca55aa37448d418b9812a914",
        "ostromoukhov": "32f98978d451a82d675a63745a955aaffe8a20a8760428c8cad7aaa5a5a281fd",
        "bluenoise_tri": "14db667aae3fea771989186462d13c942db35d2695e7cf29811f04636a0798b9",
    },
    "extremes": {
        "image": "cc6f41a24cd40828aa942c167c21987799456961644e40719e0d8f0e1e66eee8",
        "round": "ebc737fca7695e8a13ff3b6b1d3c85e392910d02098a7f77b0d5356ace5b0306",
        "bluenoise": "9811d8937b7f39f03e66bcc6aec211f3cb28bf17175f01f251508ac1106a5a37",
        "ostromoukhov": "ee28922f0c1982d5fcf0923f6659c27bb54fe4bee622f0b2b9962343335405e1",
        "bluenoise_tri": "3726fbfcdde0ec7260e1ed5bc4c820997c8da46dc3c10369152dc4bc50f639db",
    },
    "promoted8": {
        "image": "de6b7e9ca3e6544f96f2463145a8387ca6deee7a370632871edfcba41d142fbb",
        "round": "15e93fe044411cfbff111aeb8c11a46d36ce32be209b971041a444d4bb4fe29d",
        "bluenoise": "15e93fe044411cfbff111aeb8c11a46d36ce32be209b971041a444d4bb4fe29d",
        "ostromoukhov": "15e93fe044411cfbff111aeb8c11a46d36ce32be209b971041a444d4bb4fe29d",
        "bluenoise_tri": "2f14761df3244329501063bba773f803935186de093afd7914a4a77de01fe566",
    },
    "grey": {
        "image": "4ff0d2eec4489187fed7742958ae141f71f8170204dddff0d3cee8aa4125c175",
        "round": "caee638e66d3efb7bef51435fd6aaae8d32fe5de9158a154530d5ead520c4225",
        "bluenoise": "fbd60482749014c3299c767fd7e139504f9b85e56fa138abfa315a2455c3bfd3",
        "ostromoukhov": "b04640304b4e77fe8ee4d4af3676ff07847721b0c1d53a1ba5ee0784ef3ad366",
        "bluenoise_tri": "c4ffbd15e1d5a6ca52c5163a4d329f91ce4c80743efb4a405ca0693994733db6",
    },
    "mixed": {
        "image": "088977f8eec45cfb271a19df7c480b4ae4b252a5818de538805eb09ff086cb9b",
        "round": "e208c7ad31c39dad71ec16dbd15790b44145007ae9192866fcf5ff32fedda39c",
        "bluenoise": "08041b610009e4a9edfbb980f779a8c8f3928626c56ff0113c1a2a1902f75580",
        "ostromoukhov": "14c3a0df45fb63b83150fb91509d3b3a1c80f97f52e90e769fd0c22c1e5a2b93",
        "bluenoise_tri": "9887c017c60252ca72a046f377b450df198f26ac9cd34100bc1438d346a570e1",
    },
}
