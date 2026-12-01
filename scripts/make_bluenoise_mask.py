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

"""Regenerate the blue-noise threshold mask of the PCL3GUI quantisation (provenance).

The mask shipped in ``lib/z9_client/data/quantization/`` was produced by this generator
(the laboratory one of freeglaz note 193, original code), with N = 256, sigma = 1.5,
seed = 1, initial fill 10 %. The application never runs it: it reads the stored ranks,
whose SHA-256 is checked at load time.

Void-and-cluster (R. Ulichney, "The void-and-cluster method for dither array generation",
SPIE 1913, 1993):
  0. random initial binary pattern (fixed seed), about 10 % minority pixels;
  1. relaxation: the pixel of the tightest cluster moves to the largest void, until both
     are the same pixel;
  2. phase 1: from the relaxed pattern, clusters are removed one by one (decreasing ranks);
  3. phases 2 and 3: from the relaxed pattern, voids are filled one by one (increasing
     ranks; with a linear toroidal filter both phases are the same loop).
Energy: toroidal convolution with a Gaussian (sigma 1.5), truncated at 6 sigma, updated
incrementally.

Usage::

    python3 scripts/make_bluenoise_mask.py --check   # regenerate and compare with the shipped mask
    python3 scripts/make_bluenoise_mask.py --out mask.npy

The comparison is exact on the machine that produced the mask (Fedora, x86-64, numpy 2.x);
the energies are floating-point sums, so a different FFT or BLAS could break a tie
differently. The shipped file, not this script, is the reference.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ROOT / "lib" / "z9_client" / "data" / "quantization" / "bluenoise_vac256_s1.5_seed1.npy"


def _kernel(sigma: float):
    r = int(np.ceil(6 * sigma))
    d = np.arange(-r, r + 1)
    k = np.exp(-(d[:, None] ** 2 + d[None, :] ** 2) / (2 * sigma * sigma))
    return r, k


class _Energy:
    """Toroidal energy field of a binary pattern, updated pixel by pixel."""

    def __init__(self, pat: np.ndarray, sigma: float):
        self.n = pat.shape[0]
        self.r, self.k = _kernel(sigma)
        n = self.n
        kk = np.zeros((n, n))
        d = np.arange(-self.r, self.r + 1) % n
        np.add.at(kk, (d[:, None].repeat(len(d), 1), d[None, :].repeat(len(d), 0)), self.k)
        self.kfft = np.fft.rfft2(kk)
        self.e = np.fft.irfft2(np.fft.rfft2(pat.astype(float)) * self.kfft, s=(n, n))
        self.idx = np.arange(-self.r, self.r + 1)

    def add(self, flat: int, sign: float) -> None:
        n = self.n
        y, x = divmod(flat, n)
        ys = (y + self.idx) % n
        xs = (x + self.idx) % n
        self.e[np.ix_(ys, xs)] += sign * self.k


def void_and_cluster(n: int, sigma: float = 1.5, seed: int = 1, fill: float = 0.1) -> np.ndarray:
    """Rank matrix (n x n, values 0..n*n-1, all distinct)."""
    rng = np.random.default_rng(seed)
    N = n * n
    pat = np.zeros(N, bool)
    pat[rng.choice(N, max(1, int(N * fill)), replace=False)] = True
    en = _Energy(pat.reshape(n, n), sigma)
    e = en.e.ravel()
    for _ in range(10 * N):
        c = int(np.argmax(np.where(pat, e, -np.inf)))
        pat[c] = False
        en.add(c, -1.0)
        v = int(np.argmin(np.where(pat, np.inf, e)))
        if v == c:
            pat[c] = True
            en.add(c, +1.0)
            break
        pat[v] = True
        en.add(v, +1.0)
    else:
        raise RuntimeError("relaxation did not converge")
    relaxed = pat.copy()
    ones = int(relaxed.sum())
    rank = np.full(N, -1, np.int64)
    p = relaxed.copy()
    en1 = _Energy(p.reshape(n, n), sigma)
    e1 = en1.e.ravel()
    for k in range(ones - 1, -1, -1):
        c = int(np.argmax(np.where(p, e1, -np.inf)))
        p[c] = False
        en1.add(c, -1.0)
        rank[c] = k
    p = relaxed.copy()
    en2 = _Energy(p.reshape(n, n), sigma)
    e2 = en2.e.ravel()
    for k in range(ones, N):
        v = int(np.argmin(np.where(p, np.inf, e2)))
        p[v] = True
        en2.add(v, +1.0)
        rank[v] = k
    assert (rank >= 0).all() and len(np.unique(rank)) == N
    return rank.reshape(n, n)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--n", type=int, default=256)
    ap.add_argument("--sigma", type=float, default=1.5)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--check", action="store_true", help="compare with the shipped mask")
    args = ap.parse_args(argv)
    rank = void_and_cluster(args.n, args.sigma, args.seed).astype("<u2")
    print("sha256 (uint16 little-endian ranks):", hashlib.sha256(rank.tobytes()).hexdigest())
    if args.out:
        np.save(args.out, rank)
    if args.check:
        shipped = np.load(SHIPPED)
        same = shipped.shape == rank.shape and np.array_equal(shipped, rank)
        print("identical to the shipped mask" if same else "DIFFERS from the shipped mask")
        return 0 if same else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
