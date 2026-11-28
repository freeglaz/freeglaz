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
"""Which library decodes a TIFF's pixels.

tifffile decodes uncompressed, Deflate/ZIP, PackBits and LZMA data by itself; LZW,
JPEG, ZSTD or WebP need the optional ``imagecodecs`` package, which freeglaz does not
ship. libvips (``pyvips``, already a dependency for previews) decodes all of them, so
it is the fallback for those compressions. Lossless codecs give the very same samples
whichever library decodes them; no colour conversion is involved either way.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterator

import numpy as np

# TIFF Compression values tifffile decodes without imagecodecs.
TIFFFILE_NATIVE = frozenset({1, 8, 32946, 32773, 34925})   # none, Deflate x2, PackBits, LZMA

_VIPS_DTYPES = {"uchar": np.uint8, "ushort": np.uint16}


def _imagecodecs_available() -> bool:
    try:
        import imagecodecs  # noqa: F401
    except ImportError:
        return False
    return True


def tifffile_decodes(compression: int) -> bool:
    return int(compression) in TIFFFILE_NATIVE or _imagecodecs_available()


def _open(path, access: str):
    import pyvips
    return pyvips.Image.new_from_file(str(path), access=access)


def read_all(path) -> np.ndarray:
    """Whole first page through libvips: (H, W) for one band, else (H, W, bands)."""
    im = _open(path, "random")
    dtype = _VIPS_DTYPES.get(im.format)
    if dtype is None:
        raise ValueError(f"unsupported sample format {im.format}")
    arr = np.frombuffer(im.write_to_memory(), dtype=dtype).reshape(im.height, im.width, im.bands)
    return arr[..., 0] if im.bands == 1 else arr


class SequentialBands:
    """Top-to-bottom bands of the first page through libvips, in bounded memory."""

    def __init__(self, path: Path):
        import pyvips
        self.image = _open(path, "sequential")
        self.dtype = _VIPS_DTYPES.get(self.image.format)
        if self.dtype is None:
            raise ValueError(f"unsupported sample format {self.image.format}")
        self._region = pyvips.Region.new(self.image)

    def bands(self, max_rows: int) -> Iterator[tuple]:
        im = self.image
        for y0 in range(0, im.height, max_rows):
            h = min(max_rows, im.height - y0)
            buf = self._region.fetch(0, y0, im.width, h)
            yield y0, np.frombuffer(buf, dtype=self.dtype).reshape(h, im.width, im.bands)
