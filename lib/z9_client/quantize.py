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

"""16 -> 8-bit quantisation methods of the PCL3GUI path (freeglaz note 193).

The PCL3GUI path sends 8-bit RGB. A 16-bit source is reduced to 8 bits once, at the end,
by one of these methods, chosen by the user. Nothing else changes: no colour conversion,
no resampling, no sharpening, no tone change. 8-bit sources are never quantised again.

Methods (identical, byte for byte, to the laboratory prototypes printed on 2026-11-30):

``round``
    Conventional rounding to the nearest 8-bit value, ``(v + 128) // 257``. The historical
    behaviour and the default. Slow gradients can show tone steps (visible at 50 cm on the
    test sheets, note 193).
``bluenoise``
    Threshold mask of blue noise, 256 x 256, common to the three channels, integer
    arithmetic: ``(v + D[y mod 256, x mod 256]) // 257`` with ``D = floor(257 (r + 0.5) / 65536)``,
    which equals ``floor(v / 257 + t)`` exactly. Unbiased; exact 8-bit values (``v = 257 k``)
    stay exact; R = G = B stays R = G = B pixel by pixel; at most two adjacent codes.
``ostromoukhov``
    Ostromoukhov's variable-coefficient error diffusion (SIGGRAPH 2001), serpentine, each
    channel diffused independently with the same coefficients (native kernel, see
    ``native/``). The error state carries from one band to the next. freeglaz adds a
    neutral lock: a pixel whose input is exactly neutral is quantised with one error for
    the three channels, so it comes out neutral. Without it (the laboratory prototype), the
    different errors carried out of colour areas kept the channels out of step inside
    neighbouring grey areas. The lock changes nothing when the three errors are equal:
    output identical to the prototype for fully neutral and for fully chromatic images.
    Version 2 also keeps exact extremes: an input sample of 0 or 65535 comes out as 0 or 255
    (the prototype could turn a pure white or black sample next to another value into 254
    or 1). Only the output byte is forced; the diffusion state is unchanged, so every other
    sample is identical to version 1 and the one-level correction is given up there.
``bluenoise_tri``
    The same blue-noise mask turned into a triangular distribution,
    ``tau = sgn(x) (1 - sqrt(1 - |x|))`` with ``x = 2 t - 1``, then ``floor(v/257 + 0.5 + tau)``
    (C. Peters' recipe), for 0.5 < v/257 < 254.5 (129 <= v <= 65406). The error variance no
    longer depends on the level (no noise modulation along a gradient). In the outer half
    levels (v <= 128 and v >= 65407) the triangular noise would need codes -1 or 256 and
    was clamped (version 1: 0 became 1 and 255 became 254 on one pixel in eight, bias 0.125
    level); version 2 quantises them with the uniform blue noise of the same mask
    (``bluenoise``): 0 -> 0 and 65535 -> 255 exactly, no clamping, unbiased. Exhaustively
    checked (all 65536 values x all 65536 thresholds, note 193): the mean response stays
    the identity (bias <= 1.4e-5 level), the error variance is 0.25 on both sides of each
    junction, the two rules give the same pattern pixel by pixel at v/257 = 0.5 and 254.5,
    and every pixel's output is non-decreasing in v (no tone inversion). The cost the user
    must know: up to three codes per area, and about a quarter of the 8-bit values that a
    16-bit file represents exactly (an 8-bit image converted to 16 bits) change by one
    level; native 8-bit files are never quantised. R = G = B stays R = G = B.

Masks and diffusion are indexed by ABSOLUTE raster coordinates (x, and y counted from the
top of the source): the result does not depend on how the image is cut into bands, and
is the same for every orientation (the quantised source is rotated afterwards).
All methods are deterministic.
"""
from __future__ import annotations

import ctypes
import hashlib
from pathlib import Path
from typing import Optional

import numpy as np

from .exceptions import Z9PrintError

ROUND = "round"
BLUENOISE = "bluenoise"
OSTROMOUKHOV = "ostromoukhov"
BLUENOISE_TRI = "bluenoise_tri"
METHODS = (ROUND, BLUENOISE, OSTROMOUKHOV, BLUENOISE_TRI)
DEFAULT_METHOD = ROUND

LABELS = {
    ROUND: "conventional rounding",
    BLUENOISE: "blue noise",
    OSTROMOUKHOV: "error diffusion (Ostromoukhov)",
    BLUENOISE_TRI: "triangular blue noise",
}

MASK_FILE = Path(__file__).resolve().parent / "data" / "quantization" / "bluenoise_vac256_s1.5_seed1.npy"
MASK_N = 256
# SHA-256 of the uint16 little-endian ranks (data/quantization/PROVENANCE.md).
MASK_SHA256 = "95491dd4099f0a2ab1699a10c749373b73fcbfb9a57ee2e8da96c3c1a4f0d1eb"


class QuantizationUnavailable(Z9PrintError):
    pass


def _rgb(band: np.ndarray) -> np.ndarray:
    """(rows, width, samples) -> (rows, width, 3): grey replicated, extra samples dropped."""
    return np.repeat(band[..., :1], 3, axis=2) if band.shape[2] == 1 else band[..., :3]


def passthrough8(band: np.ndarray) -> np.ndarray:
    """8-bit source: the samples as they are (grey replicated), no quantisation."""
    return np.ascontiguousarray(_rgb(band), dtype=np.uint8)


def round16(band: np.ndarray) -> np.ndarray:
    """Round to nearest, ``(v + 128) // 257`` in 32 bits (65535 -> 255, 128 -> 0, 129 -> 1)."""
    wide = _rgb(band).astype(np.uint32)       # one 32-bit temporary, updated in place
    wide += 128
    wide //= 257
    return wide.astype(np.uint8)


# --------------------------------------------------------------------------- mask

_ranks: Optional[np.ndarray] = None


def mask_ranks() -> np.ndarray:
    """The shipped 256 x 256 rank matrix, checked against its SHA-256 (read once)."""
    global _ranks
    if _ranks is None:
        try:
            r = np.load(MASK_FILE, allow_pickle=False)
        except (OSError, ValueError) as e:
            raise QuantizationUnavailable(f"blue-noise mask unreadable ({MASK_FILE.name}): {e}") from e
        le = np.ascontiguousarray(r, dtype="<u2")
        if r.shape != (MASK_N, MASK_N) or hashlib.sha256(le.tobytes()).hexdigest() != MASK_SHA256:
            raise QuantizationUnavailable(
                f"blue-noise mask {MASK_FILE.name} does not match its recorded SHA-256: the "
                "installation is damaged")
        _ranks = le.astype(np.int64)
        _ranks.setflags(write=False)
    return _ranks


def _mask_info() -> dict:
    return {"mask": MASK_FILE.name, "mask_sha256": MASK_SHA256, "mask_size": MASK_N}


# --------------------------------------------------------------------------- quantisers

class Quantizer:
    """One job's quantiser: call it on consecutive 16-bit bands, top to bottom."""
    method = ""
    algorithm = ""               # identifier and version of the algorithm, for the logs
    stateful = False
    work_bytes_per_px = 12       # memory per pixel of a band while quantising (band sizing)

    def reset(self) -> None:
        pass

    def __call__(self, band: np.ndarray, y0: int) -> np.ndarray:
        """16-bit ``(rows, width, samples)`` at absolute row ``y0`` -> ``(rows, width, 3)`` uint8."""
        raise NotImplementedError

    def describe(self) -> dict:
        return {"method": self.method, "algorithm": self.algorithm}


class RoundQuantizer(Quantizer):
    method = ROUND
    algorithm = "round-nearest/1"

    def __call__(self, band, y0):
        return round16(band)


class BlueNoiseQuantizer(Quantizer):
    method = BLUENOISE
    algorithm = "bluenoise-vac256-common-int/1"
    work_bytes_per_px = 16

    def __init__(self):
        r = mask_ranks()
        # D = floor(257 (r + 0.5) / 65536) = floor(257 (2r + 1) / 131072), in 0..256: exact.
        self._d = ((257 * (2 * r + 1)) // (2 * MASK_N * MASK_N)).astype(np.uint32)

    def __call__(self, band, y0):
        rgb = _rgb(band)
        h, w = rgb.shape[:2]
        rows = self._d[(np.arange(y0, y0 + h) % MASK_N)]
        d = rows[:, np.arange(w) % MASK_N]
        wide = rgb.astype(np.uint32)          # v + D <= 65535 + 256: no overflow in 32 bits
        wide += d[..., None]
        wide //= 257                          # <= 255 by construction
        return wide.astype(np.uint8)

    def describe(self):
        return {**super().describe(), **_mask_info()}


# Outer half levels of the triangular method (v/257 < 0.5 or > 254.5): uniform blue noise there.
TRI_UNIFORM_LOW_MAX = 128          # v <= 128   <=>  v/257 < 0.5
TRI_UNIFORM_HIGH_MIN = 65407       # v >= 65407 <=>  v/257 > 254.5


class TriangularBlueNoiseQuantizer(Quantizer):
    method = BLUENOISE_TRI
    algorithm = "bluenoise-vac256-common-triangular/2"
    work_bytes_per_px = 32

    def __init__(self, extremes_fix: bool = True):
        # extremes_fix=False is version 1 (the laboratory prototype printed on 2026-11-30),
        # kept for the identity tests only.
        self.extremes_fix = bool(extremes_fix)
        if not self.extremes_fix:
            self.algorithm = "bluenoise-vac256-common-triangular/1 (laboratory, clamped extremes)"
        r = mask_ranks()
        t = ((r.astype(np.float64) + 0.5) / (MASK_N * MASK_N)).astype(np.float32).astype(np.float64)
        x = 2 * t - 1
        self._tau = np.sign(x) * (1 - np.sqrt(1 - np.abs(x)))     # in ]-1, 1[
        self._d = ((257 * (2 * r + 1)) // (2 * MASK_N * MASK_N)).astype(np.uint32)

    def __call__(self, band, y0):
        rgb = _rgb(band)
        h, w = rgb.shape[:2]
        ys, xs = np.arange(y0, y0 + h) % MASK_N, np.arange(w) % MASK_N
        tau = self._tau[ys][:, xs]
        d = self._d[ys][:, xs] if self.extremes_fix else None
        out = np.empty((h, w, 3), np.uint8)
        for c in range(3):                    # channel by channel: bounded temporaries
            v = rgb[..., c]
            f = v / 257.0                     # version 1, unchanged: floor(v/257 + 0.5 + tau)
            f += 0.5
            f += tau
            np.floor(f, out=f)
            np.clip(f, 0, 255, out=f)         # only ever acts in the outer half levels
            out[..., c] = f
            if d is not None:
                ext = (v <= TRI_UNIFORM_LOW_MAX) | (v >= TRI_UNIFORM_HIGH_MIN)
                if ext.any():                 # uniform blue noise there, same mask: (v + D) // 257
                    out[..., c][ext] = ((v[ext].astype(np.uint32) + d[ext]) // 257).astype(np.uint8)
        return out

    def describe(self):
        r = {**super().describe(), **_mask_info(),
             "exact_values": "about 25 % of the exactly representable 8-bit values of a 16-bit file "
                             "change by one level (native 8-bit files are never quantised)"}
        r["extremes"] = ("0 -> 0 and 65535 -> 255: uniform blue noise below 0.5 and above 254.5"
                         if self.extremes_fix else
                         "version 1: clamped, 1 pixel in 8 turns 0 into 1 and 255 into 254")
        return r


class OstromoukhovQuantizer(Quantizer):
    method = OSTROMOUKHOV
    algorithm = "ostromoukhov2001-serpentine-per-channel-neutral-lock-exact-extremes/2"
    stateful = True
    work_bytes_per_px = 9

    def __init__(self, neutral_lock: bool = True, exact_extremes: Optional[bool] = None):
        # neutral_lock=False is the laboratory prototype (no lock, no exact extremes), and
        # exact_extremes=False version 1 (lock only): both kept for the identity tests only.
        self.neutral_lock = bool(neutral_lock)
        self.exact_extremes = self.neutral_lock if exact_extremes is None else bool(exact_extremes)
        if not self.neutral_lock and not self.exact_extremes:
            self.algorithm = "ostromoukhov2001-serpentine-per-channel/1 (prototype, no neutral lock)"
        elif not self.exact_extremes:
            self.algorithm = "ostromoukhov2001-serpentine-per-channel-neutral-lock/1"
        elif not self.neutral_lock:
            self.algorithm = "ostromoukhov2001-serpentine-per-channel-exact-extremes (tests only)"
        from . import native
        try:
            self._lib = native.load()
        except native.NativeUnavailable as e:
            raise QuantizationUnavailable(f"error diffusion (Ostromoukhov) is unavailable: {e}") from e
        self._native = native.info()
        self._err: Optional[np.ndarray] = None
        self._w: Optional[int] = None
        self._next_y: Optional[int] = None

    def reset(self):
        self._err, self._w, self._next_y = None, None, None

    def __call__(self, band, y0):
        rgb = np.ascontiguousarray(_rgb(band), dtype=np.uint16)   # native byte order
        h, w = rgb.shape[:2]
        if self._err is None:
            self._err = np.zeros(self._lib.fgq_ostromoukhov_state_len(w), np.float64)
            self._w = w
        elif w != self._w or y0 != self._next_y:
            raise Z9PrintError(f"error diffusion: band at row {y0} (width {w}) does not follow the "
                               f"previous one (row {self._next_y}, width {self._w})")
        out = np.empty((h, w, 3), np.uint8)
        rc = self._lib.fgq_ostromoukhov_band(rgb.ctypes.data_as(ctypes.c_void_p),
                                             out.ctypes.data_as(ctypes.c_void_p), h, w, y0,
                                             self._err.ctypes.data_as(ctypes.c_void_p),
                                             int(self.neutral_lock), int(self.exact_extremes))
        if rc != 0:
            raise Z9PrintError(f"error diffusion kernel failed (code {rc})")
        self._next_y = y0 + h
        return out

    def describe(self):
        return {**super().describe(), "native_library": self._native.get("library"),
                "native_sha256": self._native.get("sha256")}


_CLASSES = {
    ROUND: RoundQuantizer,
    BLUENOISE: BlueNoiseQuantizer,
    OSTROMOUKHOV: OstromoukhovQuantizer,
    BLUENOISE_TRI: TriangularBlueNoiseQuantizer,
}


def make(method: str) -> Quantizer:
    """A fresh quantiser for one job. Raises ``QuantizationUnavailable`` (never substitutes)."""
    cls = _CLASSES.get(method)
    if cls is None:
        raise Z9PrintError(f"unknown quantisation method '{method}' (expected: {', '.join(METHODS)})")
    return cls()


def availability(method: str) -> tuple:
    """``(True, "")`` if ``method`` can run in this installation, else ``(False, reason)``."""
    if method not in _CLASSES:
        return False, f"unknown quantisation method '{method}'"
    try:
        make(method)
    except QuantizationUnavailable as e:
        return False, str(e)
    return True, ""


# --------------------------------------------------------------------------- self-test

def selftest_image() -> np.ndarray:
    """48 x 96 16-bit image, integer arithmetic only: chromatic texture and a neutral ramp."""
    y, x = np.mgrid[0:48, 0:96].astype(np.int64)
    img = np.stack([(x * 1237 + y * 311) % 65536, (x * 733 + y * 1601) % 65536,
                    (x * 97 + y * 2017 + 12345) % 65536], -1)
    img[:16] = (30000 + x[:16] * 13 + y[:16] * 7)[..., None]
    return img.astype(np.uint16)


# SHA-256 of each method's output on selftest_image() (two bands of 20 and 28 rows), equal to
# the laboratory prototypes' (note 193). The arithmetic is IEEE double without fused
# multiply-add, so the bytes are the same on every platform: a different result means a
# build or platform problem.
SELFTEST_SHA256 = {
    ROUND: "56eb75ad4dbadcee92851679f875f2647071c5ea9380da02e4e2fcc3707070f0",
    BLUENOISE: "e05a09a0d588c6ad3c7431deb494fa0889ea24c90d10085ba154f2b433021078",
    OSTROMOUKHOV: "8116cef1bf1136c44b005af3e38c14b05afe1da6f438e04384821655b9694e8d",
    BLUENOISE_TRI: "5995cab1adc82b779ac620f449e8307a31221a4c58d2ad31661a10fd2e71a235",
}


def selftest(full: bool = False) -> dict:
    """For each method: available (with the reason if not) and whether its output on the
    self-test image matches the recorded bytes. Read-only, about a millisecond.

    ``full=True`` also runs the six reference images of ``quantize_reference`` in two band
    layouts (one band, then bands of 1, 7, 64, 3, 250, 2, 31 rows) against their recorded
    fingerprints: ``reference`` = {image: ok}. About a second.
    """
    img = selftest_image()
    out = {}
    for m in METHODS:
        try:
            q = make(m)
        except QuantizationUnavailable as e:
            out[m] = {"available": False, "reason": str(e), "ok": False}
            continue
        res = np.concatenate([q(img[:20], 0), q(img[20:], 20)], 0)
        digest = hashlib.sha256(res.tobytes()).hexdigest()
        out[m] = {"available": True, "reason": "", "ok": digest == SELFTEST_SHA256[m],
                  "algorithm": q.algorithm, "sha256": digest}
        if full:
            from . import quantize_reference as R
            ref = {}
            for name, fn in R.IMAGES.items():
                im = fn()
                one = make(m)(im, 0)
                banded, y, i, layout = [], 0, 0, (1, 7, 64, 3, 250, 2, 31)
                qb = make(m)
                while y < im.shape[0]:
                    n = min(layout[i % len(layout)], im.shape[0] - y)
                    banded.append(qb(im[y:y + n], y))
                    y, i = y + n, i + 1
                want = R.SHIPPED_SHA256[name][m]
                ref[name] = (hashlib.sha256(one.tobytes()).hexdigest() == want
                             and hashlib.sha256(np.concatenate(banded, 0).tobytes()).hexdigest() == want)
            out[m]["reference"] = ref
            out[m]["ok"] = out[m]["ok"] and all(ref.values())
    return out


def installation() -> dict:
    """Where the quantisation data and kernel are, for the packaging checks."""
    from . import native
    prov = MASK_FILE.parent / "PROVENANCE.md"
    ok, reason = native.status()
    info = native.info()
    return {"mask": str(MASK_FILE), "mask_sha256_expected": MASK_SHA256,
            "provenance": str(prov), "provenance_exists": prov.is_file(),
            "native_library": str(native.library_path()), "native_loaded": ok, "native_reason": reason,
            "native_sha256": info.get("sha256"), "native_abi": info.get("abi")}
