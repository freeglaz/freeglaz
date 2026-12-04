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

"""
Experimental PCL3GUI raster print path for the HP DesignJet Z9 (base model, sheet and roll).

The default path stays PDF/X-4 (``printing.py``). This one sends the image as an
8-bit RGB raster in PCL3GUI, compression method 12, the way HP Click does for photos,
under the same PJL page geometry as the PDF path (``printing.pjl_geometry``).

Everything streams. The TIFF is read strip by strip (or tile row by tile row), each row
is encoded against the previous one only, and the PRN is written to disk as it goes:
memory stays bounded by one band of the source, whatever the print size. A 90/180/270
rotation goes through a temporary 8-bit raster file next to the PRN, written band by
band. Before sending, the PRN is decoded back (streaming too) and the decoded rows must
hash to exactly the rows that were encoded, under the expected PJL header.

Provenance. Original code. The row compression follows the mode-10 grammar as
documented by the hpcups driver of HPLIP (``Mode10.cpp``, BSD-3-Clause, (c) HP), with
new pixels as three raw bytes (method 12) and the job sequence as observed in PRN files
produced by HP software. No HP code, binary or library is used or required. The PJL
header reproduces the form physically validated on a Z9 (freeglaz notes 181-182).

Pixels are never colour-converted: 8-bit samples go as they are, 16-bit samples are
reduced to 8 bits once, by the quantisation method chosen for the job (``quantize.py``:
rounding to nearest by default, ``R8 = (R16 + 128) // 257``, or blue noise, error
diffusion, triangular blue noise), grey is replicated to R = G = B. The raster is declared
DEVICECALIBRATED, like the PDF path's values interpreted in the loaded paper's resident
profile.
"""
from __future__ import annotations

import errno
import hashlib
import math
import os
import re
import shutil
import sys
import time
from array import array
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, Optional

import numpy as np
from tifffile import TiffFile

from . import printer_model, quantize, tiff_codecs
from .exceptions import Z9GeometryError, Z9PrintCancelled, Z9PrintError

# Resolution of the reference case (notes 181-183) and default of ``crd`` / ``raster_start``.
# A job's raster goes at its TIFF's own resolution (``raster_resolution``), never resampled.
RESOLUTION_PPI = 600
# Configure Raster Data carries each resolution on 16 bits.
CRD_MAX_PPI = 0xFFFF
WHITE = 0xFFFFFF
UEL = b"\x1b%-12345X"
FOOTER = b"\x1b*rC\x0c\x1bE" + UEL + b"@PJL EOJ\n"

# Paper sources of the Z9 base model this path prints on: the manual feed (printed, notes
# 181-184, 194) and the first roll (generated, not qualified: lot 186, note 196). The page
# is the PDF path's on both (``printing.pjl_geometry``); on the roll it is the length cut,
# as in HP Click's roll jobs. The Z9 Pro and its rolls stay refused elsewhere (family,
# page layout), as does any source freeglaz has not observed printing on.
SUPPORTED_MEDIA_SOURCES = ("MANUALFEED", "ROLL")
# Job quality -> PJL PRINTQUALITY written on this path: BEST is HIGH, FAST is DRAFT (the
# SDK's conversion table and the PrintQuality the Z9 itself gives its FAST mode, note
# 185d). NORMAL, which the Z9 declares for no paper, is written as the SDK writes it and
# announced as such; AUTOSELECT is not offered (note 195, Q2).
PJL_QUALITY = {"HIGH": "HIGH", "FAST": "DRAFT", "NORMAL": "NORMAL"}
SUPPORTED_EXTRA_PASSES = ("OFF", "ON")
# PJL RENDERMODE: COLOR, or GRAYSCALE when the user asks for it. A rendering mode of the
# printer, independent of the raster (lot 186, note 197 §C): HP's library writes the same
# RGB raster and CRD for every mode, the Z9 declares every contone mode in COLOR, GRAYSCALE
# and BLACKANDWHITE alike, and the PDF path already prints GRAYSCALE. The raster, the CRD,
# the quantisation and COLORSPACE stay those of COLOR: no desaturation on the host.
# BLACKANDWHITE (semantics not established) and TRUEBLACK (not declared) are not offered.
SUPPORTED_RENDERMODE = ("COLOR", "GRAYSCALE")
# Copies: one job, one PRN, one transmission; the printer makes the copies (COPIES = N for
# the job, PAGECOPIES = 1: HP's SDK documents job copies as multiplicative with the page
# copies). 1 to 99, as HP Click and the interface. Never several jobs from the host.
MAX_COPIES = 99

# Resolution tolerance (pixels per inch: the two axes must agree within it) and size
# consistency tolerance (mm: the raster at its whole resolution against the TIFF's size).
PPI_TOLERANCE = 0.5
SIZE_TOLERANCE_MM = 0.1
# Largest decoded TIFF segment (strip, or row of tiles) held in memory at once.
MAX_SEGMENT_BYTES = 128 * 1024 * 1024
# Rows quantised at once: bounds the 32-bit intermediate to about this many bytes.
QUANT_BAND_BYTES = 16 * 1024 * 1024
# Target size of one band of 8-bit rows when rotating through the temporary raster.
ROTATE_BAND_BYTES = 16 * 1024 * 1024
# Disk estimate: PCL3GUI method 12 stays close to 3 bytes per pixel on photographs and
# noise (measured 2.84-3.01 B/px, note 183); 3.1 B/px plus the row headers leaves room.
EST_BYTES_PER_PIXEL = 3.1
DISK_MARGIN_BYTES = 64 * 1024 * 1024
# Throughput of the chain, for the time estimates shown before printing. Measured with
# this code on the development machine (x86-64, 2026-12-01, 28.8 Mpx photo-like image,
# freeglaz note 195): encoding 15 Mpx/s (notes 183-184 measured 10-11 Mpx/s; the slower
# figure is kept), decoding check 6.4 Mpx/s, rotation through the temporary raster about
# 300 Mpx/s, and per 16 -> 8-bit method below (8-bit sources skip it). Estimates only.
EST_ENCODE_MPX_S = 10.0
EST_VERIFY_MPX_S = 6.4
EST_ROTATE_MPX_S = 300.0
EST_QUANT_MPX_S = {"round": 1000.0, "bluenoise": 390.0, "ostromoukhov": 58.0,
                   "bluenoise_tri": 98.0}
# Ingestion rate of the Z9 observed on a PDF job (``printing.send_raw``); the rate of a
# large PCL3GUI job has not been measured. Used only for an upper bound of the send time.
EST_SEND_BYTES_S = 6.9e6
# Informative thresholds (accepted on 2026-12-01, note 195 §6): a preparation
# longer than 2 minutes, a PRN that may exceed 1 GB (its sending cannot be cancelled once
# started). Above half of the free disk space, a warning; beyond it, a refusal.
INFO_PREPARE_S = 120.0
INFO_PRN_BYTES = 1_000_000_000
WARN_DISK_FRACTION = 0.5
PROGRESS_INTERVAL_S = 0.5

assert array("I").itemsize == 4
_LE = sys.byteorder == "little"

ProgressFn = Callable[[int, int], None]


def _check_cancel(cancel) -> None:
    """``cancel``: a ``printing.PrintControl`` (or anything with ``is_set()``)."""
    if cancel is not None and cancel.is_set():
        raise Z9PrintCancelled("Print cancelled before sending: nothing was sent to the printer")


class _Throttle:
    """Calls ``fn(done, total)`` at most every PROGRESS_INTERVAL_S, and always at the end."""

    def __init__(self, fn: Optional[ProgressFn], total: int):
        self.fn, self.total, self.last = fn, total, 0.0

    def __call__(self, done: int) -> None:
        if self.fn is None:
            return
        now = time.monotonic()
        if done >= self.total or now - self.last >= PROGRESS_INTERVAL_S:
            self.last = now
            self.fn(done, self.total)


# --------------------------------------------------------------------------- TIFF source

@dataclass
class RasterInfo:
    width: int
    height: int
    bits: int
    samples: int
    photometric: int
    compression: int
    xppi: Optional[float]
    yppi: Optional[float]
    unit: Optional[int]       # TIFF ResolutionUnit: 1 none, 2 inch, 3 centimetre


def _ppi(value, unit: Optional[int]) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, tuple):
        # A zero denominator gives no resolution at all: NaN, refused by raster_resolution.
        v = float(value[0]) / float(value[1]) if float(value[1]) else math.nan
    else:
        v = float(value)
    if unit == 3:
        return v * 2.54
    if unit in (None, 2):   # TIFF default unit is the inch
        return v
    return None             # unit 1: no absolute unit


class TiffRaster:
    """A baseline RGB or grey TIFF read in bands, without loading the image.

    Accepted: 8- or 16-bit unsigned samples, RGB (extra samples such as alpha are
    dropped, as on the PDF path) or single-channel grey, chunky layout, strips or tiles,
    any compression tifffile decodes without optional codecs (none, Deflate/ZIP, PackBits,
    LZMA), and LZW, JPEG or ZSTD through libvips (``tiff_codecs``). Uncompressed strips
    are read row by row, so even a single huge strip stays bounded in memory.
    """

    def __init__(self, path):
        self.path = Path(path)
        self._vips = None           # tiff_codecs.SequentialBands for LZW, JPEG, ZSTD...
        self._tif = TiffFile(self.path)
        try:
            self._open()
        except Exception:
            self._tif.close()
            raise

    def _open(self) -> None:
        page = self._tif.pages[0]
        self._page = page
        tags = page.tags
        unit = int(tags[296].value) if 296 in tags else None
        self.info = RasterInfo(
            width=int(page.imagewidth), height=int(page.imagelength),
            bits=int(page.bitspersample), samples=int(page.samplesperpixel),
            photometric=int(page.photometric), compression=int(page.compression),
            xppi=_ppi(tags[282].value if 282 in tags else None, unit),
            yppi=_ppi(tags[283].value if 283 in tags else None, unit),
            unit=unit,
        )
        problems = self.format_issues()
        if problems:
            raise Z9PrintError("TIFF not accepted by PCL3GUI: " + "; ".join(problems))
        self._dtype = np.dtype(page.dtype).newbyteorder(self._tif.byteorder)
        self._probe_codec()

    def format_issues(self) -> list:
        i, page = self.info, self._page
        out = []
        if i.bits not in (8, 16) or page.sampleformat != 1:
            out.append(f"{i.bits}-bit samples (8- or 16-bit unsigned integers expected)")
        if i.photometric == 2:
            if i.samples < 3:
                out.append(f"RGB with {i.samples} samples")
        elif i.photometric == 1:
            if i.samples != 1:
                out.append(f"grey with {i.samples} samples (grey + alpha not supported)")
        else:
            out.append(f"photometric interpretation {i.photometric} (RGB or grey expected, "
                       "no colour conversion is done)")
        if i.samples > 1 and int(page.planarconfig) != 1:
            out.append("separate colour planes (chunky RGB expected)")
        if getattr(page, "imagedepth", 1) not in (0, 1):
            out.append("volumetric TIFF")
        if i.width < 1 or i.height < 1:
            out.append("empty image")
        return out

    def _probe_codec(self) -> None:
        """Decode the first segment now so an unsupported codec fails before any work."""
        page = self._page
        if self.info.compression == 1:
            return
        i = self.info
        if page.is_tiled:
            seg_bytes = int(page.tilelength) * i.width * i.samples * self._dtype.itemsize
        else:
            seg_bytes = min(int(page.rowsperstrip or i.height), i.height) * i.width * i.samples \
                * self._dtype.itemsize
        if seg_bytes > MAX_SEGMENT_BYTES:
            raise Z9PrintError(
                f"TIFF compressed in segments of {seg_bytes / 1e6:.0f} MB: too large to read "
                "in bounded memory. Save it uncompressed, or compressed in strips or tiles.")
        try:
            if tiff_codecs.tifffile_decodes(i.compression):
                self._decode(0)
            else:
                # LZW, JPEG, ZSTD...: libvips decodes them, top to bottom, in bounded memory.
                vb = tiff_codecs.SequentialBands(self.path)
                im = vb.image
                if (im.width, im.height, im.bands) != (i.width, i.height, i.samples) \
                        or np.dtype(vb.dtype).itemsize * 8 != i.bits:
                    raise ValueError(f"libvips sees {im.width}x{im.height}x{im.bands} {im.format}")
                self._vips = vb
        except Z9PrintError:
            raise
        except Exception as e:  # noqa: BLE001 — missing codec, unreadable data
            raise Z9PrintError(
                f"TIFF compression {page.compression.name} cannot be read here ({e}). Save the "
                "file uncompressed, or with ZIP/Deflate, LZW or PackBits compression.") from e

    def close(self) -> None:
        self._tif.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- band reading --------------------------------------------------------

    def _decode(self, index: int) -> Optional[np.ndarray]:
        page = self._page
        count = page.databytecounts[index]
        if not count:
            return None
        fh = self._tif.filehandle
        fh.seek(page.dataoffsets[index])
        data = fh.read(count)
        seg, _indices, _shape = page.decode(data, index, jpegtables=page.jpegtables)
        return seg

    def bands(self, max_rows: int = 256) -> Iterator[tuple]:
        """Yield ``(y0, band)`` in top-to-bottom order, ``band`` of shape (rows, width, samples)."""
        page, i = self._page, self.info
        W, H, S = i.width, i.height, i.samples
        if self._vips is not None:
            try:
                yield from self._vips.bands(max_rows)
            except tiff_codecs.TiffDataError as e:
                raise Z9PrintError(
                    f"TIFF pixels cannot be decoded ({page.compression.name}): {e}") from e
            return
        if page.is_tiled:
            th, tw = int(page.tilelength), int(page.tilewidth)
            across = -(-W // tw)
            for ty in range(-(-H // th)):
                y0 = ty * th
                h = min(th, H - y0)
                band = np.zeros((h, W, S), self._dtype.newbyteorder("="))
                for tx in range(across):
                    seg = self._decode(ty * across + tx)
                    if seg is None:
                        continue
                    x0 = tx * tw
                    w = min(tw, W - x0)
                    band[:, x0:x0 + w] = seg.reshape(seg.shape[-3:])[:h, :w]
                yield y0, band
            return
        rps = min(int(page.rowsperstrip or H), H)
        if i.compression == 1:
            # Uncompressed strips: read rows straight from the file, band by band.
            row_bytes = W * S * self._dtype.itemsize
            fh = self._tif.filehandle
            step = max(1, min(max_rows, MAX_SEGMENT_BYTES // max(1, row_bytes)))
            for s, (off, cnt) in enumerate(zip(page.dataoffsets, page.databytecounts)):
                y_start = s * rps
                rows = min(rps, H - y_start)
                if rows <= 0:
                    break
                if cnt < rows * row_bytes:
                    raise Z9PrintError(f"TIFF strip {s} is truncated")
                for r0 in range(0, rows, step):
                    n = min(step, rows - r0)
                    fh.seek(off + r0 * row_bytes)
                    buf = fh.read(n * row_bytes)
                    if len(buf) != n * row_bytes:
                        raise Z9PrintError("TIFF file is truncated")
                    band = np.frombuffer(buf, self._dtype).reshape(n, W, S)
                    yield y_start + r0, band
            return
        for s in range(len(page.dataoffsets)):
            y0 = s * rps
            if y0 >= H:
                break
            h = min(rps, H - y0)
            seg = self._decode(s)
            if seg is None:
                band = np.zeros((h, W, S), self._dtype.newbyteorder("="))
            else:
                band = seg.reshape(seg.shape[-3:])[:h]
            yield y0, band


def quantize_rgb8(band: np.ndarray, bits: int) -> np.ndarray:
    """(rows, width, samples) 8/16-bit -> contiguous (rows, width, 3) uint8, no colour change.

    The default method (``quantize.ROUND``). 16-bit samples round to the nearest 8-bit
    value: ``(v + 128) // 257``, computed in 32 bits so that ``v + 128`` cannot overflow
    (65535 -> 255, 128 -> 0, 129 -> 1). It is the exact inverse of the PDF path's 8 -> 16-bit
    promotion (``v * 257``). 8-bit samples pass unchanged.
    """
    return quantize.round16(band) if bits == 16 else quantize.passthrough8(band)


def job_quantization(job) -> str:
    """The quantisation method requested by ``job`` (the default for jobs without one)."""
    return getattr(job, "quantization", None) or quantize.DEFAULT_METHOD


def quantization_issues(job, info: RasterInfo) -> list:
    """Reasons the requested quantisation cannot run (16-bit sources only; never substituted)."""
    method = job_quantization(job)
    if method not in quantize.METHODS:
        return [f"unknown quantisation method '{method}'"]
    if info.bits != 16:
        return []
    ok, reason = quantize.availability(method)
    return [] if ok else [reason]


class _Quantize:
    """The per-job 16 -> 8-bit step: the chosen quantiser, or none for an 8-bit source."""

    def __init__(self, job, info: RasterInfo):
        self.requested = job_quantization(job)
        self.bits = info.bits
        self.q = quantize.make(self.requested) if info.bits == 16 else None
        self.seconds = 0.0

    def bytes_per_px(self) -> int:
        return self.q.work_bytes_per_px if self.q is not None else 12

    def __call__(self, band: np.ndarray, y0: int) -> np.ndarray:
        t0 = time.perf_counter()
        out = self.q(band, y0) if self.q is not None else quantize.passthrough8(band)
        self.seconds += time.perf_counter() - t0
        return out

    def report(self, info: RasterInfo) -> dict:
        r = {"source_bits": info.bits, "source_samples": info.samples, "requested": self.requested}
        if self.q is None:
            r.update(applied="none", note="8-bit source: values sent unchanged, no quantisation")
        else:
            r.update(applied=self.q.method, **self.q.describe())
        r["seconds"] = round(self.seconds, 3)
        return r


# --------------------------------------------------------------------------- rows (rotation)

def oriented_size(width: int, height: int, orientation: int) -> tuple:
    return (height, width) if orientation in (90, 270) else (width, height)


def _bands8(raster: TiffRaster, cancel, quant: Optional[_Quantize] = None) -> Iterator[tuple]:
    """``(y0, rows)`` of quantised 8-bit RGB, in slices small enough to bound memory.

    Consecutive, top to bottom, with absolute row numbers: the quantiser sees the source
    in order, whatever its strip or tile layout.
    """
    if quant is None:
        quant = _Quantize(None, raster.info)
    rows_q = max(1, QUANT_BAND_BYTES // (quant.bytes_per_px() * raster.info.width))
    for y0, band in raster.bands(max_rows=rows_q):
        for r0 in range(0, band.shape[0], rows_q):
            _check_cancel(cancel)
            yield y0 + r0, quant(band[r0:r0 + rows_q], y0 + r0)


def _rows_direct(raster: TiffRaster, cancel, quant: Optional[_Quantize] = None) -> Iterator[bytes]:
    stride = 3 * raster.info.width
    for _y0, q in _bands8(raster, cancel, quant):
        b = q.tobytes()
        for k in range(0, len(b), stride):
            yield b[k:k + stride]


def _pwrite_all(fd: int, buf, offset: int) -> None:
    mv = memoryview(buf).cast("B")
    while mv:
        n = os.pwrite(fd, mv, offset)
        mv, offset = mv[n:], offset + n


def _rotate_to_spool(raster: TiffRaster, orientation: int, spool: Path, cancel,
                     tick: Callable[[int], None], quant: Optional[_Quantize] = None) -> tuple:
    """Write the rotated 8-bit raster to ``spool`` (row-major RGB). Returns (W_out, H_out).

    Same result as ``np.rot90(image, k=orientation // 90)`` on the whole image (the PDF
    path), band by band with positioned writes: memory stays one band.
    """
    W, H = raster.info.width, raster.info.height
    Wo, Ho = oriented_size(W, H, orientation)
    k = orientation // 90
    rows_per_band = max(1, ROTATE_BAND_BYTES // (3 * W))
    fd = os.open(spool, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.ftruncate(fd, Wo * Ho * 3)
        pending, y_pending = [], None
        for y0, q in _bands8(raster, cancel, quant):
            if y_pending is None:
                y_pending = y0
            pending.append(q)
            if sum(p.shape[0] for p in pending) < rows_per_band and y0 + q.shape[0] < H:
                continue
            blk = pending[0] if len(pending) == 1 else np.concatenate(pending, axis=0)
            y0, h = y_pending, blk.shape[0]
            pending, y_pending = [], None
            if k == 2:
                _pwrite_all(fd, np.ascontiguousarray(blk[::-1, ::-1]), (H - y0 - h) * 3 * W)
            else:
                rot = np.ascontiguousarray(np.rot90(blk, k))      # (W, h, 3)
                del blk
                col = y0 if k == 1 else H - y0 - h                # first output column
                mv = memoryview(rot).cast("B")
                rb = 3 * h
                for r in range(Ho):                               # one output row per source column
                    _pwrite_all(fd, mv[r * rb:(r + 1) * rb], (r * Wo + col) * 3)
            tick(y0 + h)
    finally:
        os.close(fd)
    return Wo, Ho


def _rows_from_spool(spool: Path, Wo: int, Ho: int, cancel) -> Iterator[bytes]:
    stride = 3 * Wo
    with open(spool, "rb", buffering=1 << 22) as f:
        for y in range(Ho):
            if y % 64 == 0:
                _check_cancel(cancel)
            rb = f.read(stride)
            if len(rb) != stride:
                raise Z9PrintError("temporary raster truncated")
            yield rb


# --------------------------------------------------------------------------- encoder

def _row_to_ints(rb: bytes, w: int) -> list:
    """3*w RGB bytes -> w integers R<<16|G<<8|B."""
    buf = bytearray(4 * w)
    buf[1::4] = rb[0::3]
    buf[2::4] = rb[1::3]
    buf[3::4] = rb[2::3]
    a = array("I")
    a.frombytes(buf)
    if _LE:
        a.byteswap()
    return a.tolist()


def _ints_to_row(vals: list) -> bytes:
    a = array("I", vals)
    if _LE:
        a.byteswap()
    b4 = a.tobytes()
    out = bytearray(3 * len(vals))
    out[0::3] = b4[1::4]
    out[1::3] = b4[2::4]
    out[2::3] = b4[3::4]
    return bytes(out)


def _vli(out: bytearray, v: int) -> None:
    while v >= 255:
        out.append(255)
        v -= 255
    out.append(v)


def encode_row(cur: list, seed: list, cache: int, rb: bytes) -> tuple:
    """Encode one row (method 12) against the seed row. Returns (bytes, new cache).

    ``cur``/``seed`` are 24-bit integers, ``rb`` the raw row bytes (new pixels are copied
    from it). Sources of a run's first pixel: new (raw), west, north-east, cache (last
    pixel written, kept across rows, reset at the start of the raster).
    """
    w = len(cur)
    out = bytearray()
    x = 0
    while x < w:
        s = 0
        while x + s < w - 1 and cur[x + s] == seed[x + s]:
            s += 1
        x0 = x + s
        p = cur[x0]
        n = 1
        while x0 + n < w and cur[x0 + n] == p:
            n += 1
        if p == cache:
            src = 3
        elif x0 + 1 < w and seed[x0 + 1] == p:
            src = 2
        elif x0 > 0 and cur[x0 - 1] == p:
            src = 1
        else:
            src = 0
        if n >= 2:
            out.append(0x80 | (src << 5) | (min(s, 3) << 3) | min(n - 2, 7))
            if s >= 3:
                _vli(out, s - 3)
            if src == 0:
                out += rb[3 * x0:3 * x0 + 3]
            if n - 2 >= 7:
                _vli(out, n - 9)
            cache = p
            x = x0 + n
        else:
            j = x0 + 1
            while j < w:
                if j < w - 1 and (cur[j] == cur[j + 1] or cur[j] == seed[j]):
                    break
                j += 1
            L = j - x0
            out.append((src << 5) | (min(s, 3) << 3) | min(L - 1, 7))
            if s >= 3:
                _vli(out, s - 3)
            # new pixels k = 1..L (k = 1 only when src == 0); a count byte follows
            # pixel k = 8, 263, 518...
            k0 = 1 if src == 0 else 2
            if L - 1 >= 7:
                b = 8
                while b <= L:
                    if b >= k0:
                        out += rb[3 * (x0 + k0 - 1):3 * (x0 + b)]
                    out.append(min(255, L - b))
                    k0 = max(k0, b + 1)
                    b += 255
            if k0 <= L:
                out += rb[3 * (x0 + k0 - 1):3 * (x0 + L)]
            cache = cur[x0 + L - 1]
            x = x0 + L
    return bytes(out), cache


def crd(res: int = RESOLUTION_PPI) -> bytes:
    """Configure Raster Data, format 6: one 32-bit component, compression 12."""
    r = res.to_bytes(2, "big")
    return bytes([0x06, 0x1F, 0x00, 0x01]) + r + r + bytes([0x0C, 0x01, 0x20, 0x01])


def raster_start(width: int, res: int = RESOLUTION_PPI) -> bytes:
    return b"\x1bE\x1b*g12W" + crd(res) + b"\x1b*r%dS" % width + b"\x1b&u%dD" % res + b"\x1b*r1A"


def build_pjl_header(job, geometry: dict, *, username: str, timestamp: str, job_uuid: str,
                     job_name: str) -> bytes:
    """PJL header in the form validated on the Z9 (HP Click layout, freeglaz geometry).

    ``geometry`` is ``printing.pjl_geometry(job)``: the same page values as the PDF path.
    """
    g = geometry
    lines = [
        "@PJL SET STRINGCODESET=UTF8",
        f'@PJL JOB NAME="{job_name}"',
        "@PJL SET GLVERSION = 1.0",
        f'@PJL SET JOBATTR = "JobAcct1={username}"',
        f'@PJL SET JOBATTR = "JobAcct4={timestamp}"',
        f'@PJL SET JOBATTR = "JobAcct5={job_uuid}"',
        '@PJL SET JOBATTR = "JobAcct6=freeglaz"',
        '@PJL SET JOBATTR = "JobAcct15=freeglaz"',
        f"@PJL SET COPIES = {job.copies}",
        f"@PJL SET CUTTER = {job.cutter}",
        "@PJL SET JOBSOURCE = APPLICATION",
        "@PJL SET MATCHEXACTMEDIA = OFF",
        "@PJL SET MISMATCHACTION = HOLD",
        "@PJL SET PRINTINGORDER = DIRECT",
        f'@PJL SET TIMESTAMP = "{timestamp}"',
        f'@PJL SET USERNAME = "{username}"',
        f"@PJL SET PAPERWIDTH = {g['paperwidth']}",
        f"@PJL SET PAPERLENGTH = {g['paperlength']}",
        f"@PJL SET TOPMARGIN  = {g['topmargin']}",
        f"@PJL SET LEFTMARGIN = {g['leftmargin']}",
        f"@PJL SET BOTTOMMARGIN = {g['bottommargin_pjl']}",
        f"@PJL SET RIGHTMARGIN = {g['rightmargin']}",
        "@PJL SET COLORSPACE = DEVICECALIBRATED",
        "@PJL SET CROPMARKS = OFF",
        f"@PJL SET DRYTIME = {job.drytime}",
        "@PJL SET ECONOMODE = OFF",
        f"@PJL SET EFFECTIVEBOTTOMMARGIN = {g['ebm']}",
        f"@PJL SET EFFECTIVELEFTMARGIN = {g['elm']}",
        f"@PJL SET EFFECTIVELENGTH = {g['el']}",
        f"@PJL SET EFFECTIVERIGHTMARGIN = {g['erm']}",
        f"@PJL SET EFFECTIVETOPMARGIN = {g['etm']}",
        f"@PJL SET EFFECTIVEWIDTH = {g['ew']}",
        "@PJL SET EMULATEDPRINTER = NONE",
        *(["@PJL SET EXTRAPASSES = ON"] if job_extra_passes(job) == "ON" else []),
        f"@PJL SET GLOSSENHANCER = {job.gloss}",
        "@PJL SET MARGINLAYOUT = STANDARD",
        "@PJL SET MARGINS = NORMAL",
        f"@PJL SET MAXDETAIL = {job.max_detail}",
        f'@PJL SET MEDIAID = "{job.paper_id}"',
        f"@PJL SET MEDIASOURCE = {job.media_source}",
        "@PJL SET NESTMODE = OFF",
        "@PJL SET PAGECOPIES = 1",                 # the copies are the job's (COPIES)
        "@PJL SET PRINTAREA = FULLSIZE",
        f"@PJL SET PRINTQUALITY = {PJL_QUALITY.get(job.quality, job.quality)}",
        "@PJL SET RENDERINTENT = PERCEPTUAL",
        f"@PJL SET RENDERMODE = {job.rendermode}",
        "@PJL SET RET = ON",
        "@PJL SET STARTPRINTING = IMMEDIATELY",
        "@PJL SET UNIDIRECTIONAL = OFF",
        "@PJL SET YCUTTER = OFF",
        "@PJL ENTER LANGUAGE=PCL3GUI",
    ]
    return UEL + "".join(line + "\n" for line in lines).encode("utf-8")


# --------------------------------------------------------------------------- job checks

def static_issues(job) -> list:
    """Reasons a job cannot take the PCL3GUI path, from its parameters alone."""
    out = []
    if not job.tiff_path:
        out.append("PCL3GUI prints TIFF files only")
    if job.media_source not in SUPPORTED_MEDIA_SOURCES:
        out.append(f"PCL3GUI prints on the manual feed or the roll, not on {job.media_source}")
    if job.page_layout != "paperwidth":
        out.append(f"PCL3GUI does not support page layout '{job.page_layout}'")
    if job.quality not in PJL_QUALITY:
        out.append(f"PCL3GUI has no PJL value for quality {job.quality}")
    if job_extra_passes(job) not in SUPPORTED_EXTRA_PASSES:
        out.append(f"invalid extra_passes '{job_extra_passes(job)}' (expected: "
                   f"{SUPPORTED_EXTRA_PASSES})")
    if job.rendermode not in SUPPORTED_RENDERMODE:
        out.append(f"PCL3GUI prints in colour or greyscale only (requested {job.rendermode})")
    if not isinstance(job.copies, int) or not 1 <= job.copies <= MAX_COPIES:
        out.append(f"PCL3GUI prints 1 to {MAX_COPIES} copies (requested {job.copies})")
    return out


def raster_resolution(info: RasterInfo) -> tuple:
    """``(ppi, issues)``: the resolution the raster is sent at, or why it cannot be sent.

    It is the TIFF's own resolution, never resampled nor duplicated (lot 187): both axes
    must agree within PPI_TOLERANCE, and the value goes as a whole number into the Configure
    Raster Data command and ``ESC&u`` (the dialect printed on the Z9: CRD = ``ESC&u``, no
    PJL ``RESOLUTION``). Whether rounding it changes the print size is checked against the
    job by ``raster_issues``. ``ppi`` is None when an issue is returned.
    """
    out = []
    if info.unit == 1:
        out.append("the TIFF has no physical resolution unit: its print size is undefined")
    values = []
    for axis, ppi in (("horizontal", info.xppi), ("vertical", info.yppi)):
        if ppi is None:
            if info.unit != 1:
                out.append(f"the TIFF has no {axis} resolution")
        elif not math.isfinite(ppi) or ppi <= 0:
            out.append(f"the TIFF {axis} resolution is invalid ({ppi:g}): its print size is "
                       "undefined")
        else:
            values.append(ppi)
    if out:
        return None, out
    x, y = values
    if abs(x - y) > PPI_TOLERANCE:
        return None, [f"horizontal and vertical resolutions differ ({x:.2f} x {y:.2f} ppi): "
                      "PCL3GUI sends one resolution for both axes and never resamples (the "
                      "PDF path prints such a file)"]
    ppi = round((x + y) / 2)
    if not 1 <= ppi <= CRD_MAX_PPI:
        return None, [f"resolution {(x + y) / 2:g} ppi cannot be declared in the raster "
                      f"configuration (whole values from 1 to {CRD_MAX_PPI})"]
    return ppi, []


def raster_issues(job, info: RasterInfo) -> list:
    """Reasons the TIFF itself does not fit the PCL3GUI raster (its own resolution, no
    resampling): undefined or inconsistent resolution, or a print size the raster at its
    whole resolution would not give."""
    ppi, out = raster_resolution(info)
    if out:
        return out
    Wo, Ho = oriented_size(info.width, info.height, job.orientation)
    w_mm, h_mm = Wo / ppi * 25.4, Ho / ppi * 25.4
    if (abs(job.image_w_mm - w_mm) > SIZE_TOLERANCE_MM
            or abs(job.image_h_mm - h_mm) > SIZE_TOLERANCE_MM):
        xs, ys = (info.yppi, info.xppi) if job.orientation in (90, 270) else (info.xppi, info.yppi)
        own_w, own_h = Wo / xs * 25.4, Ho / ys * 25.4
        if (abs(job.image_w_mm - own_w) <= SIZE_TOLERANCE_MM
                and abs(job.image_h_mm - own_h) <= SIZE_TOLERANCE_MM):
            # The job asks for the TIFF's own size: the resolution is not a whole number.
            out.append(f"resolution {info.xppi:.3f} x {info.yppi:.3f} ppi is not a whole number: "
                       f"at {ppi} ppi the print would measure {w_mm:.2f} x {h_mm:.2f} mm instead "
                       f"of {job.image_w_mm:.2f} x {job.image_h_mm:.2f} mm. PCL3GUI never "
                       "resamples; save the file at a whole resolution")
        else:
            out.append(f"requested image size {job.image_w_mm:.2f} x {job.image_h_mm:.2f} mm "
                       f"differs from the raster at {ppi} ppi ({w_mm:.2f} x {h_mm:.2f} mm)")
    return out


# --------------------------------------------------------------------------- qualification

@dataclass(frozen=True)
class QualifiedRun:
    """A combination printed on a real printer, and what the printer recorded for it.

    The key is (family, ppi, quality, max_detail, extra_passes, media_source, rendermode),
    in PJL values: a combination printed on the manual feed is not printed on the roll, whose
    page, cut and transport differ (lot 186, freeglaz note 196). The rest is the exact
    provenance. A combination qualified on one paper is reasonably reused on the
    others of the same printer model (lot 186, category 1); it is not a print on each of
    them, and the interface says on which paper it was printed. The paper is named, not
    identified by its key: a custom paper's key belongs to one printer (``same_paper``).
    """
    family: str            # printer_model family
    ppi: int               # raster resolution: CRD and ESC&u
    quality: str           # job quality (HIGH = PJL PRINTQUALITY HIGH)
    max_detail: str        # PJL MAXDETAIL
    extra_passes: str      # PJL EXTRAPASSES ("OFF": not sent)
    recorded_mode: str     # JobStatistics PrintResolutionSetting
    passes: int            # JobStatistics passes
    printer: str
    firmware: str
    media: str
    media_source: str      # PJL MEDIASOURCE: part of the key
    gloss: str
    image: str
    date: str
    reference: str         # freeglaz laboratory notes
    # The largest raster printed with this combination: width and rows (pixels, after
    # rotation) and its longest ESC*b#W row (bytes). A qualification covers these selectors
    # up to that size, not every size (lot 186): beyond it, the notice says so.
    max_width_px: int = 0
    max_rows: int = 0
    max_row_bytes: int = 0
    # PJL RENDERMODE, part of the key: a greyscale job is never announced as printed
    # because a colour one was.
    rendermode: str = "COLOR"

    def as_dict(self) -> dict:
        return dict(self.__dict__)


_PHOTOLUSTRE = ("HP DesignJet Z9 24in", "JGR9_09_26_06.1", "Canson Photolustre RC", "MANUALFEED")
_PHOTOLUSTRE_ROLL = _PHOTOLUSTRE[:3] + ("ROLL",)
QUALIFIED_RUNS = (
    # 28/11: 3539 x 2362 (rows up to 10 497 bytes), twice; 30/11: 4488 x 6141 (12 698 bytes).
    QualifiedRun(printer_model.FAMILY_Z9, 600, "HIGH", "OFF", "OFF", "fast600dpi", 12,
                 *_PHOTOLUSTRE, "FULLPAGE", "A4 sheets, photographs and gradients",
                 "2026-11-28, 2026-11-30", "notes 181-183, 193",
                 max_width_px=4488, max_rows=6141, max_row_bytes=12698),
    QualifiedRun(printer_model.FAMILY_Z9, 600, "HIGH", "ON", "OFF", "fast600dpi", 16,
                 *_PHOTOLUSTRE, "OFF", "190 x 80 mm test chart", "2026-12-01",
                 "note 194 §11 (E1b)", max_width_px=4488, max_rows=1890, max_row_bytes=10128),
    QualifiedRun(printer_model.FAMILY_Z9, 300, "HIGH", "OFF", "OFF", "fast600dpi", 12,
                 *_PHOTOLUSTRE, "OFF", "190 x 80 mm test chart", "2026-12-01",
                 "note 194 §11 (E1a)", max_width_px=2244, max_rows=945, max_row_bytes=5104),
    QualifiedRun(printer_model.FAMILY_Z9, 1200, "HIGH", "ON", "OFF", "fast1200dpi", 16,
                 *_PHOTOLUSTRE, "OFF", "190 x 80 mm test chart", "2026-12-01",
                 "note 194 §11 (E1c)", max_width_px=8976, max_rows=3780, max_row_bytes=20192),
    # 2/12, first prints on the roll (24-inch roll 1), each from the interface, each kept
    # apart: a raster as wide as the strip and as long as the photograph was never printed.
    # The firmware was not read on 2/12; the version is the last one known.
    QualifiedRun(printer_model.FAMILY_Z9, 600, "HIGH", "ON", "OFF", "fast600dpi", 16,
                 *_PHOTOLUSTRE_ROLL, "FULLPAGE", "24 x 16 cm photograph, 20 mm offset",
                 "2026-12-02", "note 196 §21 (photograph)",
                 max_width_px=5669, max_rows=3784, max_row_bytes=16938),
    QualifiedRun(printer_model.FAMILY_Z9, 600, "HIGH", "ON", "OFF", "fast600dpi", 16,
                 *_PHOTOLUSTRE_ROLL, "OFF", "585 x 17 mm placement strip",
                 "2026-12-02", "note 196 §21 (strip)",
                 max_width_px=13819, max_rows=402, max_row_bytes=82),
    # A custom paper with a profile made by the printer, named generically: it stands for
    # that one paper, not for HP coated papers in general.
    QualifiedRun(printer_model.FAMILY_Z9, 600, "HIGH", "OFF", "ON", "fast600dpi", 8,
                 "HP DesignJet Z9 24in", "JGR9_09_26_06.1",
                 "custom coated paper (profile made by the printer)", "ROLL", "OFF",
                 "A1 poster, rotated 90 degrees", "2026-12-02", "note 196 §21 (poster)",
                 max_width_px=14034, max_rows=19866, max_row_bytes=15723),
)
# The widest raster and the longest ESC*b#W row the Z9 has received from freeglaz on this
# path, all combinations together. Two separate facts: the widest raster (E1c, a test
# chart) is not the one with the longest rows in general, since a row's encoded length
# depends on its content as well as its width. Limits of our experience, not of the
# printer: HP's own PCL3GUI packer for large-format printers (SDK, T and XL models) writes
# rows of any length in one ESC*b#W, and the DeskJet bound of 32767 bytes does not apply to
# it (freeglaz note 196 §12). Used for information only, never to refuse a job.
WIDEST_RASTER_PRINTED_PX = max(r.max_width_px for r in QUALIFIED_RUNS)
LONGEST_ROW_RECEIVED_BYTES = max(r.max_row_bytes for r in QUALIFIED_RUNS)
# PAPERLENGTH range HP documented for earlier DesignJets (PJL Technical Reference Manual,
# edition 12, 2003, p. 6-20 and table A-5): 0 to 432000 decipoints, 15.24 m. Not a
# limit established on the Z9: beyond it the notice says so, the job is not refused.
PJL_PAPERLENGTH_DOCUMENTED_MAX = 432000


def same_paper(run: QualifiedRun, paper_name: Optional[str]) -> bool:
    """Whether the loaded paper is the one ``run`` was printed on, by its name (case and
    surrounding spaces ignored). Informative only: the interface then omits "printed on
    another paper"."""
    return bool(paper_name) and run.media.strip().casefold() == paper_name.strip().casefold()


def job_extra_passes(job) -> str:
    return getattr(job, "extra_passes", None) or "OFF"


def qualification(family: Optional[str], ppi: int, quality: str, max_detail: str,
                  extra_passes: str = "OFF", *, media_source: str,
                  rendermode: str = "COLOR") -> Optional[QualifiedRun]:
    """The run that qualifies this combination on this paper source (PJL MEDIASOURCE), or
    None (generable, not qualified). The source has no default: a roll job must never be
    announced as printed because a sheet was."""
    runs = qualifications(family, ppi, quality, max_detail, extra_passes,
                          media_source=media_source, rendermode=rendermode)
    return runs[0] if runs else None


def qualifications(family: Optional[str], ppi: int, quality: str, max_detail: str,
                   extra_passes: str = "OFF", *, media_source: str,
                   rendermode: str = "COLOR") -> tuple:
    """Every run printed with this combination on this paper source, in this rendering mode,
    in table order. Each covers the raster printed with it, not the union of their sizes
    (``raster_reserves``)."""
    key = (family, ppi, quality, max_detail, extra_passes, media_source, rendermode)
    return tuple(run for run in QUALIFIED_RUNS
                 if (run.family, run.ppi, run.quality, run.max_detail, run.extra_passes,
                     run.media_source, run.rendermode) == key)


def declared_rendering_ppi(quality: str, max_detail: str) -> int:
    """Rendering resolution the Z9 base model declares for these selectors (E0, note 194
    §9.2): 1200 x 1200 only in BEST (PJL HIGH) with Max Detail ON, 600 x 600 otherwise.
    Declared, not guaranteed: a 600 ppi raster in BEST + Max Detail ON was recorded at
    600 (E1b)."""
    return 1200 if (quality == "HIGH" and max_detail == "ON") else RESOLUTION_PPI


# Job quality (webapp and PJL vocabulary of the PDF path) -> HP selector ``Quality`` of
# getSupportedPrintmodes. AUTOSELECT is not offered yet: its PJL form is unknown (the SDK
# omits the variable, the Z9 names the mode AUTOSELECT; note 195, Q2).
QUALITY_SELECTOR = {"HIGH": "BEST", "FAST": "FAST", "NORMAL": "NORMAL"}
OFFERED_QUALITIES = ("HIGH", "FAST")


def _md_matches(max_detail: str, selector: Optional[str]) -> bool:
    # PJL MAXDETAIL = OFF gives the modes the printer lists as MaximumDetail AUTO (it never
    # lists OFF on the Z9): BEST/AUTO/OFF is what fast600dpi, 12 passes, came from.
    return selector == "ON" if max_detail == "ON" else selector in ("AUTO", "OFF", None)


def declared_mode(modes: Optional[dict], quality: str, max_detail: str,
                  extra_passes: str = "OFF", color: str = "COLOR",
                  gloss: Optional[str] = None) -> Optional[dict]:
    """The contone mode the printer declares for these selectors on the loaded paper, from
    ``parsers.parse_supported_printmodes``: rendering resolution, passes, direction, speed.
    None when the printer lists no such mode (or the modes were not read). Declared, not
    guaranteed (E1b)."""
    if not modes:
        return None
    want_q = QUALITY_SELECTOR.get(quality)
    found = []
    for m in modes.get("contone", []):
        s = m["selectors"]
        if (s.get("Quality") == want_q and s.get("Color", "COLOR") == color
                and _md_matches(max_detail, s.get("MaximumDetail"))
                and s.get("ExtraPasses", "OFF") == extra_passes):
            found.append(m)
    if not found:
        return None
    # Gloss Enhancer changes no attribute (E0); prefer the matching one when listed.
    m = next((m for m in found if gloss and m["selectors"].get("GlossEnhancer") == gloss), found[0])
    a = m["attributes"]
    return {"horiz_ppi": a.get("HorizResolution"), "vert_ppi": a.get("VertResolution"),
            "passes": a.get("Passes"), "direction": a.get("Direction"), "speed": a.get("Speed"),
            "print_quality": a.get("PrintQuality")}


def declared_choices(modes: Optional[dict], color: str = "COLOR") -> list:
    """The (quality, max_detail, extra_passes) combinations the printer declares for the
    loaded paper, in job values, among the qualities offered (OFFERED_QUALITIES)."""
    if not modes:
        return []
    out = []
    for quality in OFFERED_QUALITIES:
        for md in ("OFF", "ON"):
            for ep in ("OFF", "ON"):
                if declared_mode(modes, quality, md, ep, color) is not None:
                    out.append({"quality": quality, "max_detail": md, "extra_passes": ep})
    return out


def row_bytes_estimate(width: int) -> int:
    """Estimate, made before encoding, of the longest encoded row of a ``width``-pixel
    raster, in bytes: an upper estimate, not the length the PRN will have.

    ``encode_row`` writes each new pixel in 3 bytes. The most it wrote on any content
    tried is a row of new pixels only: 3 bytes per pixel, one command byte and a count
    byte every 255 pixels (3.004 bytes per pixel on uniform noise; freeglaz note 196 §16),
    under 3.1 bytes per pixel from 20 pixels on. Smooth content gives far less.
    The length actually written is measured when the PRN is built
    (``BuildInfo.max_row_bytes``)."""
    return math.ceil(width * EST_BYTES_PER_PIXEL)


def raster_reserves(job, run: Optional[QualifiedRun], width: int, height: int, *,
                    page_length: Optional[int] = None) -> list:
    """What this job has beyond what was printed, as ``{"code", "text", ...}`` items.

    A qualification covers its selectors on its paper source up to the size printed with
    them, not every size (lot 186). ``run`` is one QualifiedRun, several (``qualifications``)
    or None. These are reasons for caution, never for refusal:
    - ``size``: a qualified combination, with a raster (``width`` x ``height``, after
      rotation) that no single run printed with it covers: each run covers its own raster,
      never the union of their sizes (a raster as wide as one and as long as another was
      not printed);
    - ``rows``: rows that may be longer than any the Z9 has received from freeglaz
      (LONGEST_ROW_RECEIVED_BYTES) by the estimate made before encoding
      (``row_bytes_estimate``), or a raster wider than any printed
      (WIDEST_RASTER_PRINTED_PX, ``wider``). Width and length are kept apart: a raster no
      wider than the widest printed can still have longer rows (content), and a wider one
      may not. The length is only estimated here; the PRN's own is measured when it is
      built (``BuildInfo.max_row_bytes``, logged when sent);
    - ``copies``: more than one copy, made by the printer from one job: never printed with
      more than one copy, so not qualified by a one-copy print;
    - ``page_length``: a PJL page (``page_length``, decipoints) beyond the PAPERLENGTH
      range HP documented for earlier DesignJets.
    """
    out = []
    # The roll itself (placement of a page narrower than the roll, cut at the end of the
    # page, gloss window) was printed on 2/12 (note 196 §21): no roll reserve any more; a
    # combination never printed on the roll is said by the notice itself.
    runs = () if run is None else (run,) if isinstance(run, QualifiedRun) else tuple(run)
    if runs and not any(width <= r.max_width_px and height <= r.max_rows for r in runs):
        big = max(runs, key=lambda r: r.max_width_px * r.max_rows)
        printed = [[r.max_width_px, r.max_rows] for r in runs]
        sizes = " and ".join(f"{w} x {h} px" for w, h in printed)
        out.append({"code": "size", "printed_width_px": big.max_width_px,
                    "printed_rows": big.max_rows, "printed_rasters": printed,
                    "width_px": width, "rows": height,
                    "text": (f"This combination was printed with rasters up to {sizes}"
                             if len(runs) == 1 else
                             f"This combination was printed with rasters of {sizes}, each "
                             f"on its own")
                            + f"; this one is {width} x {height} px, so its acceptance by "
                              "the Z9 is not verified"})
    est = row_bytes_estimate(width)
    wider = width > WIDEST_RASTER_PRINTED_PX
    if wider or est > LONGEST_ROW_RECEIVED_BYTES:
        out.append({"code": "rows", "width_px": width, "row_bytes_estimate": est,
                    "wider": wider, "widest_printed_px": WIDEST_RASTER_PRINTED_PX,
                    "longest_row_received": LONGEST_ROW_RECEIVED_BYTES,
                    "text": f"Rows of {width} px"
                            + (f", wider than any raster freeglaz has printed "
                               f"({WIDEST_RASTER_PRINTED_PX} px)" if wider else "")
                            + f": up to about {est} bytes each by the estimate made before "
                              f"encoding, against {LONGEST_ROW_RECEIVED_BYTES} bytes for the "
                              "longest row the Z9 has received from freeglaz; the actual "
                              "length depends on the image and is measured when the PRN is "
                              "built"})
    copies = getattr(job, "copies", 1) or 1
    if isinstance(copies, int) and copies > 1:
        out.append({"code": "copies", "copies": copies,
                    "text": f"{copies} copies: one job, copied by the printer (COPIES = "
                            f"{copies}, the page once). Never printed on the Z9 with more than "
                            "one copy: the number printed, the cut between copies and the "
                            "paper reported are not verified"})
    if page_length is not None and page_length > PJL_PAPERLENGTH_DOCUMENTED_MAX:
        mm = page_length / 720 * 25.4
        out.append({"code": "page_length", "page_length_mm": round(mm, 1),
                    "documented_max_mm": round(PJL_PAPERLENGTH_DOCUMENTED_MAX / 720 * 25.4, 1),
                    "text": f"The page is {mm / 1000:.2f} m long, beyond the PAPERLENGTH range "
                            "HP documented for earlier DesignJets (0 to 432000 decipoints, "
                            "15.24 m): not verified on the Z9"})
    return out


def qualification_notice(job, family: Optional[str], ppi: int, *,
                         modes: Optional[dict] = None, reserves: tuple = ()) -> tuple:
    """``(run, message)``: the one PCL3GUI notice of the preview, for a raster at ``ppi``.

    ``modes`` (the printer's declared modes for the paper, when read) refine the declared
    rendering and say when the requested mode is not one the printer lists. ``reserves``
    (``raster_reserves``) are appended to the same message: one notice, not several.
    """
    ep = job_extra_passes(job)
    rendermode = getattr(job, "rendermode", "COLOR") or "COLOR"
    run = qualification(family, ppi, job.quality, job.max_detail, ep,
                        media_source=job.media_source, rendermode=rendermode)
    tail = "".join(f". {r['text']}" for r in reserves)
    if rendermode == "GRAYSCALE":
        # said before the reserves: the printer renders in grey, the host changes nothing
        tail = (". Greyscale is the printer's rendering (RENDERMODE GRAYSCALE): the RGB values "
                "are sent unchanged, and the printer may render a coloured image in grey") + tail
    head = f"PCL3GUI (experimental): raster sent at {ppi} ppi, not resampled"
    if run is not None:
        return run, (f"{head}; combination already printed ({run.printer}, {run.media}, "
                     f"{run.reference})" + tail)
    selectors = (f"quality {job.quality}, Max Detail {job.max_detail}"
                 + (", extra passes" if ep == "ON" else "")
                 + (", greyscale" if rendermode == "GRAYSCALE" else ""))
    on_sheet = (qualification(family, ppi, job.quality, job.max_detail, ep,
                              media_source="MANUALFEED", rendermode=rendermode)
                if job.media_source != "MANUALFEED" else None)
    if on_sheet is not None:
        msg = (f"{head}. Combination not qualified on this paper source ({selectors}): "
               f"printed on the manual feed ({on_sheet.reference}), never on "
               f"{'the roll' if job.media_source == 'ROLL' else job.media_source}, so "
               "acceptance, placement and print size are not verified there")
    else:
        msg = (f"{head}. Combination not qualified ({selectors}): never printed on a Z9, so "
               "acceptance, print size and print mode are not verified")
    declared = declared_mode(modes, job.quality, job.max_detail, ep, rendermode)
    if modes and declared is None:
        # A mode the printer does not list has no declared rendering to compare with.
        return None, msg + ". The printer declares no such mode for this paper" + tail
    rendering = declared["horiz_ppi"] if declared else declared_rendering_ppi(job.quality,
                                                                              job.max_detail)
    if ppi > rendering:
        msg += (". The raster is finer than the rendering the printer declares for this "
                "mode, and HP documents no reduction by the printer: the result is unknown")
    return None, msg + tail


def estimate_prn_bytes(width: int, height: int) -> int:
    return int(width * height * EST_BYTES_PER_PIXEL) + 16 * height + 65536


def disk_need(width: int, height: int, orientation: int) -> int:
    need = estimate_prn_bytes(width, height) + DISK_MARGIN_BYTES
    if orientation:
        need += width * height * 3
    return need


def job_cost(info: RasterInfo, orientation: int, quantization: str) -> dict:
    """What a job costs before it is built: sizes and estimated times (``EST_*``).

    ``raster_bytes`` is the 8-bit raster uncompressed; ``prn_max_bytes`` an upper bound of
    the PRN (method 12 stays near 3 bytes per pixel on photographs and noise, far less on
    smooth or repeated content), never a likely size: the real size is known once built
    (``BuildInfo.size``). ``send_max_s`` follows from that bound at the rate observed on a
    PDF job.
    """
    W, H = info.width, info.height
    px = W * H
    mpx = px / 1e6
    quant_s = 0.0
    if info.bits == 16:
        quant_s = mpx / EST_QUANT_MPX_S.get(quantization, min(EST_QUANT_MPX_S.values()))
    prepare_s = (quant_s + mpx / EST_ENCODE_MPX_S + mpx / EST_VERIFY_MPX_S
                 + (mpx / EST_ROTATE_MPX_S if orientation else 0.0))
    prn_max = estimate_prn_bytes(W, H)
    return {
        "pixels": px,
        "source_bytes": px * info.samples * info.bits // 8,
        "raster_bytes": px * 3,
        "prn_max_bytes": prn_max,
        "temp_disk_bytes": disk_need(W, H, orientation),
        "prepare_s": round(prepare_s, 1),
        "send_max_s": round(prn_max / EST_SEND_BYTES_S),
    }


def cost_notes(cost: dict) -> list:
    """Informative notes on a job's cost (never errors): ``long_preparation`` above
    INFO_PREPARE_S, ``long_transmission`` when the PRN may exceed INFO_PRN_BYTES."""
    notes = []
    if cost["prepare_s"] > INFO_PREPARE_S:
        notes.append("long_preparation")
    if cost["prn_max_bytes"] > INFO_PRN_BYTES:
        notes.append("long_transmission")
    return notes


# --------------------------------------------------------------------------- build

@dataclass
class BuildInfo:
    prn_path: Path
    width: int
    height: int
    size: int
    raster_sha256: str
    header: bytes
    seconds: float
    # Raster resolution declared in the CRD and ESC&u.
    ppi: int = RESOLUTION_PPI
    # Source depth, requested and applied method, algorithm and mask or kernel identity,
    # quantisation time (``_Quantize.report``), and the PRN size.
    quantization: dict = field(default_factory=dict)
    # Longest ESC*b#W row written, in bytes (compared with LONGEST_ROW_RECEIVED_BYTES).
    max_row_bytes: int = 0


def build_prn(job, prn_path, geometry: dict, *, username: str, timestamp: str, job_uuid: str,
              job_name: str, on_progress: Optional[ProgressFn] = None, cancel=None,
              check_disk: bool = True) -> BuildInfo:
    """Write the PCL3GUI PRN of ``job`` to ``prn_path``, streaming.

    The file is written as ``<prn>.part`` and renamed once complete; on any error or
    cancellation, the partial file and the temporary raster are removed.
    ``on_progress(done, total)`` counts work units (source rows, then encoded rows when
    a rotation is involved).
    """
    t0 = time.monotonic()
    prn_path = Path(prn_path)
    part = prn_path.with_name(prn_path.name + ".part")
    spool = prn_path.with_name(prn_path.name + ".raster")
    raster = TiffRaster(job.tiff_path)
    try:
        info = raster.info
        problems = raster_issues(job, info)
        if problems:
            raise Z9GeometryError("PCL3GUI: " + "; ".join(problems), details=problems)
        ppi, _ = raster_resolution(info)
        problems = quantization_issues(job, info)
        if problems:
            raise Z9PrintError("PCL3GUI: " + "; ".join(problems))
        quant = _Quantize(job, info)
        W, H = oriented_size(info.width, info.height, job.orientation)
        if check_disk:
            need = disk_need(info.width, info.height, job.orientation)
            free = shutil.disk_usage(prn_path.parent).free
            if free < need:
                raise Z9PrintError(
                    f"Not enough free space in {prn_path.parent}: {free / 1e9:.2f} GB free, "
                    f"about {need / 1e9:.2f} GB needed for this PCL3GUI job")
        header = build_pjl_header(job, geometry, username=username, timestamp=timestamp,
                                  job_uuid=job_uuid, job_name=job_name)
        total_work = H + (info.height if job.orientation else 0)
        tick = _Throttle(on_progress, total_work)
        for stale in (part, spool):
            stale.unlink(missing_ok=True)
        try:
            if job.orientation:
                _rotate_to_spool(raster, job.orientation, spool, cancel, tick, quant)
                raster.close()
                rows = _rows_from_spool(spool, W, H, cancel)
                done0 = info.height
            else:
                rows = _rows_direct(raster, cancel, quant)
                done0 = 0
            sha = hashlib.sha256()
            with open(part, "xb", buffering=1 << 22) as f:
                f.write(header)
                f.write(raster_start(W, ppi))
                seed = [WHITE] * W
                cache = WHITE
                y = 0
                longest = 0
                for rb in rows:
                    cur = _row_to_ints(rb, W)
                    e, cache = encode_row(cur, seed, cache, rb)
                    if len(e) > longest:
                        longest = len(e)
                    f.write(b"\x1b*b%dW" % len(e))
                    f.write(e)
                    sha.update(rb)
                    seed = cur
                    y += 1
                    if y % 64 == 0:
                        _check_cancel(cancel)
                        tick(done0 + y)
                if y != H:
                    raise Z9PrintError(f"PCL3GUI: {y} rows encoded, {H} expected")
                f.write(FOOTER)
                f.flush()
                os.fsync(f.fileno())
            tick(total_work)
            os.replace(part, prn_path)
        except OSError as e:
            part.unlink(missing_ok=True)
            if e.errno == errno.ENOSPC:
                raise Z9PrintError(
                    f"Disk full in {prn_path.parent} while writing the PCL3GUI job: nothing was "
                    "sent, the partial files were removed") from e
            raise
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        finally:
            spool.unlink(missing_ok=True)
    finally:
        raster.close()
    size = prn_path.stat().st_size
    return BuildInfo(prn_path=prn_path, width=W, height=H, size=size,
                     raster_sha256=sha.hexdigest(), header=header,
                     seconds=time.monotonic() - t0, ppi=ppi,
                     quantization={**quant.report(info), "prn_bytes": size},
                     max_row_bytes=longest)


# --------------------------------------------------------------------------- decoder (checks)

class DecodeError(Z9PrintError):
    pass


class _ByteStream:
    def __init__(self, f, chunk: int = 1 << 22):
        self.f, self.buf, self.pos, self.chunk, self.offset = f, b"", 0, chunk, 0

    def need(self, n: int) -> bool:
        if len(self.buf) - self.pos >= n:
            return True
        rest = self.buf[self.pos:]
        self.offset += self.pos
        self.buf = rest + self.f.read(max(self.chunk, n - len(rest)))
        self.pos = 0
        return len(self.buf) >= n

    def peek(self):
        return self.buf[self.pos] if self.need(1) else None

    def read(self, n: int) -> bytes:
        if not self.need(n):
            raise DecodeError("PCL3GUI check: unexpected end of file")
        b = self.buf[self.pos:self.pos + n]
        self.pos += n
        return b


def parse_pjl(text: str) -> tuple:
    """(``{KEY: [values]}``, language) of a PJL header."""
    pjl = {}
    for ln in text.splitlines():
        m = re.match(r"@PJL\s+SET\s+([A-Z0-9_]+)\s*=\s*(.*?)\s*$", ln.strip())
        if m:
            pjl.setdefault(m.group(1), []).append(m.group(2).strip('"'))
    m = re.search(r"ENTER LANGUAGE\s*=\s*(\S+)", text)
    return pjl, (m.group(1) if m else None)


_VALCH = frozenset(b"+-0123456789.")


def _pcl_events(bs: _ByteStream):
    """(name, value, data) of the PCL commands up to the closing UEL."""
    while True:
        b = bs.peek()
        if b is None:
            return
        if b == 0x0C:
            bs.read(1)
            yield "FF", None, None
            continue
        if b != 27:
            raise DecodeError(f"PCL3GUI check: stray byte at {bs.offset + bs.pos}")
        bs.read(1)
        c = bs.read(1)
        if c == b"E":
            yield "RESET", None, None
            continue
        if c == b"%":
            while not bs.read(1).isalpha():
                pass
            yield "UEL", None, None
            return
        p, g = c, bs.read(1)
        while True:
            v = bytearray()
            while True:
                ch = bs.read(1)[0]
                if ch in _VALCH:
                    v.append(ch)
                    continue
                break
            if not (0x40 <= ch <= 0x5E or 0x60 <= ch <= 0x7E):
                raise DecodeError(f"PCL3GUI check: unreadable command at {bs.offset + bs.pos}")
            term = chr(ch)
            val = v.decode()
            data = bs.read(int(val or 0)) if term in "Ww" else None
            yield "ESC" + p.decode() + g.decode() + term.upper(), val, data
            if term.isupper():
                break


def decode_row(data: bytes, seed: list, width: int, cache: int) -> tuple:
    """Decode one method-12 row against the seed row. Returns (row ints, new cache)."""
    out = seed[:]
    i, n_data, x = 0, len(data), 0
    while i < n_data:
        cmd = data[i]
        i += 1
        src, off, cnt = (cmd >> 5) & 3, (cmd >> 3) & 3, cmd & 7
        if off == 3:
            while True:
                b = data[i]
                i += 1
                off += b
                if b != 255:
                    break
        x += off
        if x > width:
            raise DecodeError("PCL3GUI check: copy past the row end")
        if src == 0:
            first = (data[i] << 16) | (data[i + 1] << 8) | data[i + 2]
            i += 3
        elif src == 1:
            if x == 0:
                raise DecodeError("PCL3GUI check: west source at the first pixel")
            first = out[x - 1]
        elif src == 2:
            if x + 1 >= width:
                raise DecodeError("PCL3GUI check: north-east source past the row end")
            first = seed[x + 1]
        else:
            first = cache
        if cmd & 0x80:
            if cnt == 7:
                while True:
                    b = data[i]
                    i += 1
                    cnt += b
                    if b != 255:
                        break
            n = cnt + 2
            if x + n > width:
                raise DecodeError("PCL3GUI check: run past the row end")
            out[x:x + n] = [first] * n
            x += n
            cache = first
        else:
            total, ext, k, spill, p = cnt + 1, cnt == 7, 0, None, first
            while True:
                if k > 0:
                    p = (data[i] << 16) | (data[i + 1] << 8) | data[i + 2]
                    i += 3
                if x >= width:
                    raise DecodeError("PCL3GUI check: literal past the row end")
                out[x] = p
                x += 1
                k += 1
                if ext and k >= 8 and (k - 8) % 255 == 0:
                    v = data[i]
                    i += 1
                    total = k + v if spill is None else total + v
                    spill = v
                    if v != 255:
                        ext = False
                if k >= total and not ext:
                    break
            cache = p
    return out, cache


def decode_prn(prn_path, on_row: Callable[[bytes], None], *, on_progress: Optional[ProgressFn] = None,
               expected_rows: int = 0, cancel=None) -> dict:
    """Decode a PCL3GUI PRN in a stream; ``on_row(rgb bytes)`` for every row."""
    with open(prn_path, "rb") as f:
        bs = _ByteStream(f)
        head = bytearray()
        while True:
            if not bs.need(1):
                raise DecodeError("PCL3GUI check: no ENTER LANGUAGE line")
            j = bs.buf.find(b"\n", bs.pos)
            line = bs.buf[bs.pos:(j + 1 if j >= 0 else len(bs.buf))]
            bs.pos += len(line)
            head += line
            if b"ENTER LANGUAGE" in line and line.endswith(b"\n"):
                break
        pjl, lang = parse_pjl(head.decode("latin-1"))
        info = {"header": bytes(head), "pjl": pjl, "language": lang, "width": None, "rows": 0,
                "crd": None, "unit": None, "commands": {}}
        tick = _Throttle(on_progress, expected_rows or 1)
        seed, cache, started, width = None, WHITE, False, None
        for name, val, data in _pcl_events(bs):
            info["commands"][name] = info["commands"].get(name, 0) + 1
            if name == "ESC*rS":
                width = info["width"] = int(val)
            elif name == "ESC&uD":
                info["unit"] = int(val)
            elif name == "ESC*gW":
                info["crd"] = data
            elif name == "ESC*rA":
                if width is None or info["crd"] != crd(info["unit"] or RESOLUTION_PPI):
                    raise DecodeError("PCL3GUI check: raster started without its configuration")
                started, seed, cache = True, [WHITE] * width, WHITE
            elif name == "ESC*bW":
                if not started:
                    raise DecodeError("PCL3GUI check: row outside the raster")
                row, cache = decode_row(data, seed, width, cache)
                on_row(_ints_to_row(row))
                seed = row
                info["rows"] += 1
                if info["rows"] % 64 == 0:
                    _check_cancel(cancel)
                    tick(info["rows"])
            elif name == "ESC*rC":
                started = False
            elif name in ("RESET", "UEL", "FF"):
                pass
            else:
                raise DecodeError(f"PCL3GUI check: unexpected command {name}")
        info["tail_offset"] = bs.offset + bs.pos
    return info


def verify_prn(build: BuildInfo, *, on_progress: Optional[ProgressFn] = None, cancel=None) -> dict:
    """Decode the PRN back and check it is exactly the job that was built.

    Checks the PJL header (byte for byte), the raster configuration, the row count and
    width, the SHA-256 of the decoded rows against the encoded ones, and the footer.
    Raises ``Z9PrintError`` on any difference.
    """
    sha = hashlib.sha256()
    info = decode_prn(build.prn_path, sha.update, on_progress=on_progress,
                      expected_rows=build.height, cancel=cancel)
    problems = []
    if info["header"] != build.header:
        problems.append("PJL header differs from the one built")
    if info["language"] != "PCL3GUI":
        problems.append(f"language {info['language']}")
    if info["width"] != build.width or info["rows"] != build.height:
        problems.append(f"raster {info['width']} x {info['rows']} instead of {build.width} x {build.height}")
    if info["unit"] != build.ppi:
        problems.append(f"unit {info['unit']} instead of {build.ppi}")
    if sha.hexdigest() != build.raster_sha256:
        problems.append("decoded pixels differ from the encoded ones")
    size = os.path.getsize(build.prn_path)
    if size != build.size:
        problems.append(f"file size {size} instead of {build.size}")
    with open(build.prn_path, "rb") as f:
        f.seek(max(0, size - len(FOOTER)))
        if f.read() != FOOTER:
            problems.append("footer missing")
    if problems:
        raise Z9PrintError("PCL3GUI check failed, nothing was sent: " + "; ".join(problems))
    return {"rows": info["rows"], "width": info["width"], "sha256": build.raster_sha256}


# --------------------------------------------------------------------------- self-test

# The three combinations a Z9 printed on 2026-12-01 beside 600 ppi without Max Detail
# (freeglaz note 194 §11: E1a, E1b, E1c), as (raster ppi, Max Detail).
SELFTEST_COMBINATIONS = ((300, "OFF"), (600, "ON"), (1200, "ON"))
SELFTEST_IDENT = dict(username="freeglaz-selftest", timestamp="20261201000000",
                      job_uuid="00000000-0000-4187-8000-000000000187",
                      job_name="selftest PCL3GUI (1 page) - freeglaz")


def selftest_image() -> np.ndarray:
    """48 x 64 16-bit RGB, integer arithmetic only: chromatic texture, flat runs, a ramp."""
    y, x = np.mgrid[0:48, 0:64].astype(np.int64)
    img = np.stack([(x * 1237 + y * 311) % 65536, (x * 733 + y * 1601) % 65536,
                    (x * 97 + y * 2017 + 12345) % 65536], -1)
    img[16:24] = 51400                     # a flat band: repeated rows and seed copies
    img[30:34, 8:40] = (x[30:34, 8:40] * 1000)[..., None]
    return img.astype(np.uint16)


# SHA-256 of each self-test PRN (selftest_image, SELFTEST_IDENT, rounding, offsets 10 mm).
# Encoding and rounding are integer operations: the bytes are the same on every platform.
SELFTEST_PRN_SHA256 = {
    300: "8365c8b4f06e061b43c7eacd89cbe7da6148043fa0095a60882981429f894b38",
    600: "57bf5a482c9ba83335a1a92829b23fd78898695b642485db6a89f3aeb723b435",
    1200: "55c06dc59f8a6fc5c50e7a22dca7bb99a11dd22691465029761e8b3f38c83e0f",
}


# The roll of the Z9 base model (lot 186, freeglaz note 196): generated, not qualified.
# One deterministic case checks the roll job the code builds, as a package sees it: 600 ppi
# HIGH with Max Detail, the image placed 20 mm from the left and 7.5 mm from the top of a
# 24-inch roll, an economical page (image + 5 mm at the bottom). It qualifies nothing
# physically: where the page lands on the roll, the cut, the gloss window and the Z9's
# acceptance are not verified by it.
SELFTEST_ROLL_KEY = "roll-600"
SELFTEST_ROLL = dict(ppi=600, quality="HIGH", max_detail="ON", roll_w_mm=609.6,
                     offset_x_mm=20.0, offset_y_mm=7.5)
# Its PJL page, worked out by hand from the job, in PJL units (720 per inch): image
# 300 x 250 px at 600 ppi = 360 x 300; left 20 mm = 567, top 7.5 mm = 213; right and bottom
# 142 on the roll (5 mm); EFFECTIVE* one unit inside, as on the sheet (EFFECTIVEBOTTOMMARGIN
# = BOTTOMMARGIN, HP Click writes 141).
SELFTEST_ROLL_PJL = {
    "MEDIASOURCE": "ROLL",
    "TOPMARGIN": "213", "LEFTMARGIN": "567", "BOTTOMMARGIN": "142", "RIGHTMARGIN": "142",
    "EFFECTIVETOPMARGIN": "212", "EFFECTIVELEFTMARGIN": "566",
    "EFFECTIVEBOTTOMMARGIN": "142", "EFFECTIVERIGHTMARGIN": "141",
    "PAPERWIDTH": "1069", "EFFECTIVEWIDTH": "360", "EFFECTIVELENGTH": "300",
    "PAPERLENGTH": "655",      # top + image + bottom = 213 + 300 + 142: the cut length
}
SELFTEST_ROLL_IDENT = dict(username="freeglaz-selftest", timestamp="20261202000000",
                           job_uuid="00000000-0000-4186-8000-000000000186",
                           job_name="selftest PCL3GUI roll (1 page) - freeglaz")


def selftest_roll_image() -> np.ndarray:
    """300 x 250 16-bit RGB (10 mm or more at 600 ppi), integer arithmetic only: chromatic
    texture, a flat band, a ramp and a white patch."""
    y, x = np.mgrid[0:250, 0:300].astype(np.int64)
    img = np.stack([(x * 1237 + y * 311) % 65536, (x * 733 + y * 1601) % 65536,
                    (x * 97 + y * 2017 + 12345) % 65536], -1)
    img[100:140] = 51400
    img[180:190, 20:200] = (x[180:190, 20:200] * 300)[..., None]
    img[200:230, 220:300] = 65535
    return img.astype(np.uint16)


# SHA-256 of the roll self-test PRN (selftest_roll_image, SELFTEST_ROLL_IDENT, rounding);
# the laboratory's own decoder gives the rounded source back from it (note 196 §17).
SELFTEST_ROLL_PRN_SHA256 = "53b0b6196fd56c19bb2f77bc53f0b76c4a2379648a86de6f7270710f41f2146a"


def _selftest_roll(d: Path) -> dict:
    """The roll case of ``selftest``, in folder ``d``."""
    import tifffile

    from . import printer_model
    from .printing import MECHANICAL_MARGINS_MM, PrintJob, pjl_geometry

    c = SELFTEST_ROLL
    ppi, md = c["ppi"], c["max_detail"]
    img = selftest_roll_image()
    h, w = img.shape[:2]
    want_rows = hashlib.sha256(quantize.round16(img).tobytes()).hexdigest()
    entry = {"ppi": ppi, "quality": c["quality"], "max_detail": md, "media_source": "ROLL",
             "model": "HP DesignJet Z9 (base model)", "offset_mm": [c["offset_x_mm"],
                                                                  c["offset_y_mm"]],
             "ok": False, "checks": {}, "error": "",
             "scope": "generated: the self-test says nothing about the physical print"}
    try:
        tif = d / "selftest_roll.tif"
        tifffile.imwrite(tif, img, photometric="rgb", resolution=(ppi, ppi),
                         resolutionunit="INCH", metadata=None)
        image_h_mm = h / ppi * 25.4
        job = PrintJob(tiff_path=tif, paper_id="0" * 32, media_source="ROLL",
                       sheet_w_mm=c["roll_w_mm"],
                       sheet_h_mm=(c["offset_y_mm"] + image_h_mm
                                   + MECHANICAL_MARGINS_MM["ROLL"]["bottom"]),
                       image_w_mm=w / ppi * 25.4, image_h_mm=image_h_mm,
                       offset_x_mm=c["offset_x_mm"], offset_y_mm=c["offset_y_mm"],
                       gloss="OFF", quality=c["quality"], rendermode="COLOR", max_detail=md,
                       drytime="NORMAL", cutter="ON", copies=1, pdl="PCL3GUI")
        job.validate()
        accepted = static_issues(job) == []
        z9 = printer_model.FAMILY_Z9
        # Since 2/12 this combination was printed on the roll: it must be announced by a
        # roll print, never by the sheet's (the paper source is part of the key).
        roll_run = qualification(z9, ppi, c["quality"], md, media_source="ROLL")
        announced_by_roll_print = roll_run is not None and roll_run.media_source == "ROLL"
        b = build_prn(job, d / "selftest_roll.prn", pjl_geometry(job), check_disk=False,
                      **SELFTEST_ROLL_IDENT)
        verify_prn(b)
        rows = []
        info = decode_prn(b.prn_path, rows.append)
        data = b.prn_path.read_bytes()
        head = b.header.decode("utf-8")
        got = {k: v[0] for k, v in parse_pjl(head)[0].items() if k != "JOBATTR"}
        want = SELFTEST_ROLL_PJL

        def same(*keys):
            return all(got.get(k) == want[k] for k in keys)

        sha = hashlib.sha256(data).hexdigest()
        entry.update(prn_sha256=sha, prn_bytes=b.size, max_row_bytes=b.max_row_bytes,
                     pjl={k: got.get(k) for k in want})
        entry["checks"] = {
            "accepted_on_the_roll": accepted,
            "announced_by_a_roll_print": announced_by_roll_print,
            "header": (got.get("PRINTQUALITY") == "HIGH" and got.get("MAXDETAIL") == md
                       and "RESOLUTION" not in got and "EXTRAPASSES" not in got
                       and head.endswith("@PJL ENTER LANGUAGE=PCL3GUI\n")),
            "paper_source": same("MEDIASOURCE"),
            "margins": same("TOPMARGIN", "LEFTMARGIN", "BOTTOMMARGIN", "RIGHTMARGIN",
                            "EFFECTIVETOPMARGIN", "EFFECTIVELEFTMARGIN",
                            "EFFECTIVEBOTTOMMARGIN", "EFFECTIVERIGHTMARGIN"),
            "page_geometry": same("PAPERWIDTH", "EFFECTIVEWIDTH", "EFFECTIVELENGTH"),
            "page_length": (same("PAPERLENGTH") and int(got["PAPERLENGTH"])
                            == int(got["TOPMARGIN"]) + int(got["EFFECTIVELENGTH"])
                            + int(got["BOTTOMMARGIN"])),
            "raster_configuration": (info["crd"] == crd(ppi) and info["unit"] == ppi
                                     and data.count(b"\x1b&u") == 1
                                     and data.count(b"\x1b*r%dS" % w) == 1),
            "decoded_raster": ((info["width"], info["rows"]) == (w, h)
                               and hashlib.sha256(b"".join(rows)).hexdigest() == want_rows),
            "prn_bytes": sha == SELFTEST_ROLL_PRN_SHA256,
        }
        entry["ok"] = all(entry["checks"].values())
    except Exception as e:  # noqa: BLE001 — reported, the check fails
        entry["error"] = f"{type(e).__name__}: {e}"
    return entry


def selftest(work_dir=None) -> dict:
    """Build, decode and check one small PRN per combination of SELFTEST_COMBINATIONS.

    Offline, a few milliseconds, files in a temporary folder (``work_dir`` if given). For
    each: the PJL header (PRINTQUALITY HIGH, the MAXDETAIL asked, neither RESOLUTION nor
    EXTRAPASSES), the raster configuration (CRD = ESC&u = the resolution, one ESC&u), the
    decoded raster against the rounded source (computed apart from the encoder), and the
    PRN bytes against SELFTEST_PRN_SHA256. Then the roll case (SELFTEST_ROLL_KEY,
    ``_selftest_roll``): the same four checks, plus the paper source, the margins, the
    page and its length against SELFTEST_ROLL_PJL, the job accepted on the roll and
    announced by a roll print (2/12), never by the sheet's. Used by the packaging checks.
    """
    import tempfile

    import tifffile

    from .printing import PrintJob, pjl_geometry

    img = selftest_image()
    h, w = img.shape[:2]
    want_rows = hashlib.sha256(quantize.round16(img).tobytes()).hexdigest()
    combos = {}
    with tempfile.TemporaryDirectory(prefix="fg-raster-selftest-", dir=work_dir) as d:
        for ppi, md in SELFTEST_COMBINATIONS:
            tif = Path(d) / f"selftest_{ppi}.tif"
            tifffile.imwrite(tif, img, photometric="rgb", resolution=(ppi, ppi),
                             resolutionunit="INCH", metadata=None)
            job = PrintJob(tiff_path=tif, paper_id="0" * 32, media_source="MANUALFEED",
                           sheet_w_mm=210.0, sheet_h_mm=297.0, image_w_mm=w / ppi * 25.4,
                           image_h_mm=h / ppi * 25.4, offset_x_mm=10.0, offset_y_mm=10.0,
                           gloss="OFF", quality="HIGH", rendermode="COLOR", max_detail=md,
                           drytime="NORMAL", cutter="ON", copies=1, pdl="PCL3GUI")
            entry = {"ppi": ppi, "quality": "HIGH", "max_detail": md, "ok": False, "checks": {},
                     "error": ""}
            try:
                b = build_prn(job, Path(d) / f"selftest_{ppi}.prn", pjl_geometry(job),
                              check_disk=False, **SELFTEST_IDENT)
                verify_prn(b)
                rows = []
                info = decode_prn(b.prn_path, rows.append)
                data = b.prn_path.read_bytes()
                head = b.header.decode("utf-8")
                sha = hashlib.sha256(data).hexdigest()
                entry.update(prn_sha256=sha, prn_bytes=b.size)
                entry["checks"] = {
                    "header": ("@PJL SET PRINTQUALITY = HIGH\n" in head
                               and f"@PJL SET MAXDETAIL = {md}\n" in head
                               and "RESOLUTION" not in head and "EXTRAPASSES" not in head
                               and head.endswith("@PJL ENTER LANGUAGE=PCL3GUI\n")),
                    "raster_configuration": (info["crd"] == crd(ppi) and info["unit"] == ppi
                                             and data.count(b"\x1b&u") == 1),
                    "decoded_raster": ((info["width"], info["rows"]) == (w, h)
                                       and hashlib.sha256(b"".join(rows)).hexdigest() == want_rows),
                    "prn_bytes": sha == SELFTEST_PRN_SHA256.get(ppi),
                }
                entry["ok"] = all(entry["checks"].values())
            except Exception as e:  # noqa: BLE001 — reported, the check fails
                entry["error"] = f"{type(e).__name__}: {e}"
            combos[str(ppi)] = entry
        combos[SELFTEST_ROLL_KEY] = _selftest_roll(Path(d))
    return {"ok": all(c["ok"] for c in combos.values()), "combinations": combos,
            "image": f"{w} x {h}, 16-bit, rounding", "reference": "freeglaz note 194 §11 (E1)"}
