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
"""What the PDF path needs to build a job from a TIFF, estimated from its header alone.

Measured with this code (freeglaz note 199; Linux x86-64, CPython 3.13, numpy 2.4,
pikepdf 10.9.1 / QPDF 12.3.2), memory above what the process already holds:

- ``N`` = width × height × 6: the pixels as the PDF carries them (RGB, 16 bits, big-endian),
  whatever the source depth; an alpha channel is dropped.
- Reading, ``L``: the 16-bit array, the big-endian copy and the bytes handed to zlib: 3 N, or
  2 N + width × height × channels × 2 for a 16-bit source with alpha (its RGB view keeps it).
  tifffile decoding a compressed TIFF holds about three times the decoded size for a moment.
  Through libvips (LZW, JPEG…), its cache keeps part of the image while the pixels are
  prepared: up to 4.3 N measured on an 8-bit single-strip LZW file; an allowance covers it.
- Compression and PDF, ``N + 3 C``: the bytes still held while pikepdf copies the Flate stream
  ``C`` twice. ``C`` is known only once compressed: 0.91-0.94 N on 16-bit photographs, about
  0.41 N on 8-bit photographs promoted to 16 bits, 0.10 N on a 600 ppi render.

Peak ≈ max(L, N + 3 C). The PDF and the PRN, about C each, stay in the job folder until the
job ends. These are estimates from measurements, for one machine and these libraries: never a
guarantee that the memory or the disk will be there.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

PDF_SAMPLE_BYTES = 6                       # RGB, 16 bits per sample
# Flate stream / N for the estimate, by source depth: the highest measured on real images.
TYPICAL_STREAM_RATIO = {16: 0.95, 8: 0.45}
STREAM_MAX_RATIO = 1.001                   # deflate never grows incompressible data by more
PDF_OVERHEAD_BYTES = 64 * 1024             # objects, xref, XMP, besides the stream and the ICC
PRN_HEADER_BYTES = 64 * 1024
# libvips: what its cache may keep while the pixels are prepared (see the module docstring).
VIPS_ALLOWANCE_BYTES = 128 * 1024 * 1024
VIPS_DECODED_SHARE = 0.25
PROCESS_MARGIN_BYTES = 64 * 1024 * 1024
# zlib level 6, one thread: 52-55 MB/s of pixels on 16-bit photographs (note 199). Reading
# from the page cache is far faster; a cold disk adds its own rate.
EST_COMPRESS_BYTES_S = 50e6
EST_READ_BYTES_S = 1e9
# Ingestion rate of the Z9 observed on a PDF job (``printing.send_raw``), as PCL3GUI uses.
EST_SEND_BYTES_S = 6.9e6
# Informative thresholds, the PCL3GUI path's (pcl3gui.INFO_*, WARN_DISK_FRACTION).
INFO_PREPARE_S = 120.0
INFO_PDF_BYTES = 1_000_000_000
WARN_DISK_FRACTION = 0.5


@dataclass(frozen=True)
class PdfCost:
    width: int
    height: int
    channels: int
    bits: int
    compression: str
    reader: str                    # "tifffile" or "libvips"
    source_bytes: int              # the TIFF file
    decoded_bytes: int             # its pixels decoded, every channel, at the source depth
    pdf_pixel_bytes: int           # N
    stream_estimate_bytes: int     # C at the typical ratio for the depth
    stream_max_bytes: int          # C for incompressible pixels
    pdf_estimate_bytes: int
    memory_min_bytes: int          # the prepared pixels alone: certain whatever the compression
    memory_reading_bytes: int      # the reading, decoding included (the model's L)
    memory_estimate_bytes: int     # peak at the typical stream, with the margin
    memory_max_bytes: int          # peak for incompressible pixels, with the margin
    temp_disk_estimate_bytes: int  # PDF + PRN in the job folder
    prepare_s: float
    send_s: float

    @property
    def extra_channels(self) -> int:
        return max(0, self.channels - 3)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["extra_channels"] = self.extra_channels
        return d


def estimate(tiff_path, icc_bytes: int = 0) -> PdfCost:
    """The cost of building the PDF of ``tiff_path``, from its header (no pixel is read).
    ``icc_bytes``: the profile the PDF will embed (the resident), if known."""
    from tifffile import TiffFile
    from . import tiff_codecs
    p = Path(tiff_path)
    with TiffFile(p) as tif:
        page = tif.pages[0]
        comp = int(page.compression)
        return estimate_from(
            width=int(page.imagewidth), height=int(page.imagelength),
            channels=int(page.samplesperpixel), bits=int(page.bitspersample),
            compression=page.compression.name, compressed=comp != 1,
            libvips=not tiff_codecs.tifffile_decodes(comp),
            stored_max_segment=int(max(page.databytecounts, default=0)),
            source_bytes=p.stat().st_size, icc_bytes=icc_bytes)


def estimate_from(*, width: int, height: int, channels: int, bits: int, compression: str,
                  compressed: bool, libvips: bool, stored_max_segment: int, source_bytes: int,
                  icc_bytes: int = 0) -> PdfCost:
    """``estimate`` from the header's figures (the model of the module docstring)."""
    W, H, S = width, height, channels
    px = W * H
    decoded = px * S * max(1, bits // 8)
    N = px * PDF_SAMPLE_BYTES
    # 16-bit: the decoded array (its alpha too: the RGB view keeps it), the big-endian copy and
    # the bytes. 8-bit: the alpha is dropped before the 16-bit promotion: 3 N.
    prepare = 2 * N + (px * max(3, S) * 2 if bits >= 16 else N)
    if libvips:
        decode = decoded + stored_max_segment + decoded // 2
        reading = max(decode, prepare + VIPS_ALLOWANCE_BYTES + stored_max_segment
                      + int(decoded * VIPS_DECODED_SHARE))
    elif compressed:
        reading = max(prepare, 3 * decoded)        # tifffile holds about 3 × decoded, briefly
    else:
        reading = prepare
    ratio = TYPICAL_STREAM_RATIO[16 if bits >= 16 else 8]
    c_est = int(N * ratio)
    c_max = int(N * STREAM_MAX_RATIO) + 1024
    pdf_est = c_est + icc_bytes + PDF_OVERHEAD_BYTES
    return PdfCost(
        width=W, height=H, channels=S, bits=bits, compression=compression,
        reader="libvips" if libvips else "tifffile",
        source_bytes=source_bytes, decoded_bytes=decoded, pdf_pixel_bytes=N,
        stream_estimate_bytes=c_est, stream_max_bytes=c_max, pdf_estimate_bytes=pdf_est,
        memory_min_bytes=prepare,
        memory_reading_bytes=reading,
        memory_estimate_bytes=max(reading, N + 3 * c_est) + PROCESS_MARGIN_BYTES,
        memory_max_bytes=max(reading, N + 3 * c_max) + PROCESS_MARGIN_BYTES,
        temp_disk_estimate_bytes=2 * pdf_est + PRN_HEADER_BYTES,
        prepare_s=round(N / EST_COMPRESS_BYTES_S + decoded / EST_READ_BYTES_S, 1),
        send_s=round(pdf_est / EST_SEND_BYTES_S),
    )


@dataclass(frozen=True)
class Finding:
    """One fact of the assessment: ``kind`` "refusal", "risk" or "info", a message code (the
    preview's), its English sentence and its parameters."""
    kind: str
    code: str
    text: str
    params: dict


def _gb(n: int) -> str:
    return f"{n / 1e9:.2f} GB"


def assess(cost: PdfCost, folder, *, memory=None, free: Optional[int] = None,
           in_memory: Optional[bool] = None) -> list:
    """What the system can give against ``cost``, for a job built in ``folder``.

    - Refusal, only when the insufficiency is established: the reading alone
      (``memory_min_bytes``, needed whatever the compression) exceeds the hard memory ceiling
      of the process (``host_resources.Memory.ceiling``: Linux only).
    - Risk: the estimated peak exceeds the memory available now; the PDF and the PRN may not
      fit in the folder's free space, or take more than half of it. The disk is not refused
      here: the real size is known once compressed, and checked then, before anything is
      written (``printing._require_space``).
    - Info: a folder held in memory (tmpfs), whose files take memory; a long preparation or a
      long transmission, at the thresholds of the PCL3GUI path.

    ``memory``, ``free`` and ``in_memory`` default to the system's (``host_resources``).
    """
    from . import host_resources
    mem = memory if memory is not None else host_resources.memory()
    free = free if free is not None else host_resources.free_space(folder)
    in_memory = in_memory if in_memory is not None else host_resources.ram_backed(folder)
    out = []
    files = cost.temp_disk_estimate_bytes if in_memory else 0
    if mem.ceiling is not None and cost.memory_min_bytes > mem.ceiling:
        out.append(Finding("refusal", "memory_insufficient",
                           f"Preparing this print needs at least {_gb(cost.memory_min_bytes)} of "
                           f"memory, more than this computer can provide ({_gb(mem.ceiling)}, "
                           "memory and swap): printing is refused before anything is prepared.",
                           {"need_bytes": cost.memory_min_bytes, "ceiling_bytes": mem.ceiling}))
    elif mem.available is not None and cost.memory_estimate_bytes + files > mem.available:
        out.append(Finding("risk", "memory_risk",
                           f"Preparing this print needs about {_gb(cost.memory_estimate_bytes + files)} "
                           f"of memory (estimate), {_gb(mem.available)} available now: the computer "
                           "may slow down or the preparation may fail. Close other applications "
                           "first.",
                           {"need_bytes": cost.memory_estimate_bytes + files,
                            "available_bytes": mem.available}))
    if in_memory:
        out.append(Finding("info", "workdir_in_memory",
                           f"The working folder {folder} is held in memory (tmpfs): the print "
                           f"files, about {_gb(cost.temp_disk_estimate_bytes)}, take memory too.",
                           {"folder": str(folder), "need_bytes": cost.temp_disk_estimate_bytes}))
    if free is not None:
        need = cost.temp_disk_estimate_bytes
        if need > free:
            out.append(Finding("risk", "disk_short",
                               f"This print may need about {_gb(need)} of temporary disk space "
                               f"(estimate), more than the {_gb(free)} free in {folder}. Its real "
                               "size is known once compressed: if the space is missing then, it "
                               "stops before writing anything.",
                               {"need_bytes": need, "free_bytes": free, "folder": str(folder)}))
        elif need > WARN_DISK_FRACTION * free:
            out.append(Finding("risk", "disk_over_half",
                               f"This job will take about {_gb(need)} of temporary disk space, "
                               f"more than half of the {_gb(free)} free.",
                               {"need_bytes": need, "free_bytes": free}))
    if cost.prepare_s > INFO_PREPARE_S:
        out.append(Finding("info", "long_preparation",
                           f"Long preparation: about {cost.prepare_s:.0f} s before sending",
                           {"seconds": cost.prepare_s}))
    if cost.pdf_estimate_bytes > INFO_PDF_BYTES:
        out.append(Finding("info", "long_transmission",
                           f"Long transmission: about {cost.send_s:.0f} s",
                           {"seconds": cost.send_s}))
    return out


def resources_facts(cost: PdfCost, folder, *, memory=None, free=None, in_memory=None) -> dict:
    """The cost and the system's figures, for the interface's technical details."""
    from . import host_resources
    mem = memory if memory is not None else host_resources.memory()
    return {**cost.as_dict(),
            "memory_available_bytes": mem.available, "memory_ceiling_bytes": mem.ceiling,
            "disk_free_bytes": free if free is not None else host_resources.free_space(folder),
            "workdir_in_memory": in_memory if in_memory is not None
            else host_resources.ram_backed(folder),
            "folder": str(folder)}
