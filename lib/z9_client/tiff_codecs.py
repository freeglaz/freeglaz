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

Every TIFF libvips opens here goes through ``vips_loadpath``. While libtiff reads a TIFF for
libvips, the memory libtiff itself holds at once is capped at 50 MiB, unless the file is opened
with the loader option ``unlimited`` (libvips ``foreign/tiff.c``:
``TIFFOpenOptionsSetMaxCumulatedMemAlloc``). libtiff reads a stored strip or tile whole into its
own buffer, so a segment stored in more than about 48 MiB cannot be read under that cap
(measured with libvips 8.18.4: 48 MiB read, 50 MiB refused). This is the single huge strip of
ArgyllCMS ``cctiff``'s LZW output, for example, or an uncompressed TIFF in several large strips.
Only a single uncompressed strip escapes it: libtiff splits it into rows itself. ``unlimited`` lifts that cap
and nothing else: the decoded pixels are libvips' own allocation either way, and libtiff's other
checks stay. It is used only for such a file, after checking that each of its stored segments
lies inside the file: libtiff then never holds more raw data than the file has.

The print reads (``read_all``, ``SequentialBands``) are strict: libvips opens with
``fail_on="error"``. By default libvips lets libtiff's decoding errors through and leaves the
rest of the image at zero: a compressed stream that ends early or holds a bad code was printed
with black rows, where tifffile (uncompressed, Deflate) refuses the same damage. The error is
raised as ``TiffDataError``. The previews, which shrink with ``pyvips.Image.thumbnail`` instead,
keep libvips' tolerance: they show what can be decoded. Not covered: libjpeg reports damaged
JPEG data as a warning, not an error, so a damaged JPEG-compressed TIFF is still read, grey
where the data is missing (``fail_on="warning"`` would also refuse sound files that only carry
a libtiff warning).
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterator

import numpy as np

# Stored size of a compressed strip or tile above which libvips opens the TIFF "unlimited"
# (libvips' cap on libtiff: 50 MiB at once; room left for libtiff's other allocations).
VIPS_SEGMENT_LIMIT_BYTES = 32 * 1024 * 1024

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


class TiffStructureError(ValueError):
    """A strip or tile of the TIFF lies outside the file: its data is damaged or truncated."""


class TiffDataError(ValueError):
    """libtiff stopped decoding the pixels before the end of the image: the compressed data
    is damaged or truncated."""


def _decode(fn):
    """Run a libvips call that decodes pixels; ``TiffDataError`` with libtiff's first reason
    (its row included) if it fails. libvips' error buffer is shared by the whole process and
    keeps what tolerant reads (the previews) reported without failing: it is cleared first, so
    that the reason given is this read's (another thread's error during the read could still
    mix in; the refusal itself does not depend on it)."""
    import pyvips
    pyvips.vips_lib.vips_error_clear()
    try:
        return fn()
    except pyvips.Error as e:
        reasons = [line.strip().split(":", 1)[1].strip() for line in str(e).splitlines()
                   if line.strip().startswith("tiff2vips:")]
        reason = reasons[0] if reasons else " ".join(str(e).split())
        raise TiffDataError(f"libtiff: {reason}; the file is damaged or truncated") from e


def vips_loadpath(path) -> str:
    """What libvips opens ``path`` with: the path itself, keeping libvips' cap on libtiff, or the
    path with ``[unlimited]`` for a TIFF one of whose strips or tiles is stored in more than
    VIPS_SEGMENT_LIMIT_BYTES (see the module docstring), once every stored segment of its first
    page has been found inside the file. Raises ``TiffStructureError`` otherwise. A single
    uncompressed strip keeps the cap: libtiff splits it into rows itself."""
    from tifffile import TiffFile
    p = Path(path)
    with TiffFile(p) as tif:
        page = tif.pages[0]
        counts, offsets = page.databytecounts, page.dataoffsets
        if max(counts, default=0) <= VIPS_SEGMENT_LIMIT_BYTES:
            return str(p)
        if int(page.compression) == 1 and not page.is_tiled and len(counts) == 1:
            return str(p)
        size = p.stat().st_size
        for i, (offset, count) in enumerate(zip(offsets, counts)):
            if count and (offset < 0 or offset + count > size):
                kind = "tile" if page.is_tiled else "strip"
                raise TiffStructureError(
                    f"{kind} {i} of the TIFF declares {count} bytes at offset {offset}, beyond "
                    f"the end of the {size}-byte file: the file is damaged or truncated")
    return str(p) + "[unlimited]"


def _open(path, access: str):
    """A print read: strict, see the module docstring."""
    import pyvips
    return pyvips.Image.new_from_file(vips_loadpath(path), access=access, fail_on="error")


def read_all(path) -> np.ndarray:
    """Whole first page through libvips: (H, W) for one band, else (H, W, bands).
    ``TiffDataError`` if the pixels cannot all be decoded."""
    im = _open(path, "random")
    dtype = _VIPS_DTYPES.get(im.format)
    if dtype is None:
        raise ValueError(f"unsupported sample format {im.format}")
    data = _decode(im.write_to_memory)
    arr = np.frombuffer(data, dtype=dtype).reshape(im.height, im.width, im.bands)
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
        """``TiffDataError`` at the first band whose pixels cannot all be decoded."""
        im = self.image
        for y0 in range(0, im.height, max_rows):
            h = min(max_rows, im.height - y0)
            buf = _decode(lambda: self._region.fetch(0, y0, im.width, h))
            yield y0, np.frombuffer(buf, dtype=self.dtype).reshape(h, im.width, im.bands)
