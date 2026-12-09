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

"""RasterStream writer for the measurement charts of the built-in spectrophotometer.

A coupled measurement prints a chart and measures it in one SOL session
(``sol_native.print_and_measure``): the page travels as a RasterStream in the body of
``POST /Colorimetry/Print``. This module writes that stream, for flat-colour charts only.

Container: the signature, then records ``<2-letter code><uint32 BE length><body>``:
``BJ`` (begin job), ``ST`` (job ticket, XML), ``BI`` (begin image), ``RD`` (raster data:
the ICF image, split into records), ``RS`` (page statistics), ``EI`` (end image), ``EJ``
(end job).

Image: the 300 ppi RGB page is doubled to 600 ppi (each pixel becomes 2×2) and coded as
an ICF "4 colours" image: cells of 4×4 pixels with at most four distinct colours each,
coded EXACTLY, never approximated. Doubling guarantees that bound for any 300 ppi page
(a cell is one 2×2 block of the page), so the coding is lossless by construction; a
cell with more colours raises :class:`CellColoursError` all the same. Cells are grouped
in scans of 4 rows of pixels, 64 scans per superblock of 256×256 pixels. The ICF data is
a provisional header, then for each row of superblocks its table entries followed by its
data, then the final header (height, table offset, bounding box of the non-white cells,
CRC-8), the table and the footer.

Memory stays bounded whatever the chart's length: the page arrives as horizontal bands
of any height and is encoded one row of superblocks (128 rows of the page) at a time,
straight into the output file; only what the end of the stream needs is kept (page
statistics, bounding box, table entries).

For a given page, the image records are identical to the bytes of streams the Z9 and the
Z9 Pro printed and measured correctly (tests: ``test_rasterstream.py``). The identity
fields of the ticket are free: the printer does not take them up.
"""
from __future__ import annotations

import base64
import struct
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import BinaryIO, Iterable, Mapping, Optional

import numpy as np

SIGNATURE = b"RSTRSTRM01.04"

INPUT_PPI = 300
ICF_PPI = 600
SB = 256                          # superblock side, in pixels at 600 ppi
SCANS_PER_SB = SB // 4            # scans of 4 rows of pixels per superblock
PAGE_ROWS_PER_SB = SB // 2        # rows of the 300 ppi page per row of superblocks

WHITE, BLACK, GRAY, RGB = 1, 2, 3, 4      # colour types of a cell (0, transparent, unused)
_WHITE_PX = 0xFFFFFF


class CellColoursError(ValueError):
    """A 4×4 cell holds more than four colours: outside the exact coding."""


# ── job ticket (ST) ──────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Ticket:
    """What the ``ST`` record says about the job. The identity fields are freeglaz's own,
    new for every job; the printer does not reuse them."""
    media_id: str
    selectors: Mapping[str, str]
    job_name: str
    job_uuid: str
    timestamp: str                         # YYYYMMDDHHMMSS
    application_version: str = ""
    media_source: Optional[str] = None     # "ROLL1" on the Z9 Pro (explicit first roll)
    print_area: str = "FULL_SIZE"          # required for a coupled measurement
    cutter: str = "DISABLED"
    application_name: str = "freeglaz"
    user_name: str = "freeglaz"
    account_id: str = "0"
    surface_uuid: str = "{00000000-0000-0000-0000-000000000000}"
    page_id: int = 0


def new_ticket(media_id: str, selectors: Mapping[str, str], *, job_name: str,
               media_source: Optional[str] = None, application_version: str = "",
               now: Optional[datetime] = None) -> Ticket:
    """A ticket with a fresh identity: new job UUID, current timestamp."""
    now = now or datetime.now()
    return Ticket(media_id=media_id, selectors=dict(selectors), job_name=job_name,
                  job_uuid=str(uuid.uuid4()), timestamp=now.strftime("%Y%m%d%H%M%S"),
                  application_version=application_version, media_source=media_source)


def _distance(px300: int) -> str:
    """A length or width: two big-endian doubles (value in 1/9600 inch, then 9600), base64."""
    return base64.b64encode(struct.pack(">dd", float(px300 * 32), 9600.0)).decode()


def ticket_xml(width300: int, height300: int, t: Ticket) -> bytes:
    """The ticket XML: 4-space indentation, settings and selectors in alphabetical order,
    final empty line."""
    job = [("AccountId", t.account_id), ("ApplicationName", t.application_name),
           ("ApplicationVersion", t.application_version), ("JobCopies", "1"),
           ("JobName", t.job_name), ("JobUuid", t.job_uuid), ("TimeStamp", t.timestamp),
           ("UserName", t.user_name)]
    surf = [("ColorSpace", "COLORSPACE_DEVICECALIBRATED"), ("MediaId", t.media_id)]
    if t.media_source:
        surf.append(("MediaSource", t.media_source))
    if t.print_area:
        surf.append(("PrintArea", t.print_area))
    lines = [f'<Job uuid="{t.job_uuid}" version="01-01">', "    <JobSettings>"]
    lines += [f'        <{k} value="{v}" />' for k, v in job]
    lines += ["    </JobSettings>", "    <Documents/>", "    <Processes>",
              "        <RipSettings>", "        </RipSettings>", "        <PrintSettings>",
              f'            <Cutter value="{t.cutter}" />', "        </PrintSettings>",
              "    </Processes>", "    <Surfaces>", f'        <Surface uuid="{t.surface_uuid}">',
              "            <SurfaceSettings>",
              f'                <Length value="{_distance(height300)}" />',
              f'                <Width value="{_distance(width300)}" />',
              "            </SurfaceSettings>", "            <SurfaceRipSettings>",
              '                <RenderingResolution value="RES_300" />',
              "            </SurfaceRipSettings>", "            <SurfacePrintSettings>"]
    lines += [f'                <{k} value="{v}" />' for k, v in surf]
    lines += ["            </SurfacePrintSettings>", "            <Selectors>"]
    lines += [f'                <{k} value="{v}" />' for k, v in sorted(t.selectors.items())]
    lines += ["            </Selectors>", "        </Surface>", "    </Surfaces>", "</Job>", ""]
    return "\n".join(lines).encode()


# ── records ──────────────────────────────────────────────────────────────────────────────
def _record(code: bytes, body: bytes = b"") -> bytes:
    return code + struct.pack(">I", len(body)) + body


def _begin_image(width: int, height: int, page: int) -> bytes:
    return (struct.pack(">IIIHH", page, width, height, INPUT_PPI, INPUT_PPI)
            + b"dRGB".ljust(32, b"\0") + bytes([32]) + struct.pack(">H", 1) + bytes(34)
            + b"ISF4".ljust(32, b"\0"))


def _raster_data(isf: int, offset: int, payload: bytes, page: int) -> bytes:
    return _record(b"RD", struct.pack(">IBBIBQI", page, 0x80, 1, 13, isf, offset, len(payload))
                   + payload)


def _pack_rgb(img: np.ndarray) -> np.ndarray:
    return ((img[..., 0].astype(np.uint32) << 16) | (img[..., 1].astype(np.uint32) << 8)
            | img[..., 2].astype(np.uint32))


def page_classes(px: np.ndarray) -> tuple:
    """Pixel classes of the page statistics, on packed 0xRRGGBB values: white (smallest
    component ≥ 248), black (exactly 0), grey (each component within 7/3 of the mean,
    i.e. |3c − (r+g+b)| ≤ 7), colour (the rest). Boolean masks."""
    r = (px >> 16).astype(np.int32)
    g = ((px >> 8) & 255).astype(np.int32)
    b = (px & 255).astype(np.int32)
    white = np.minimum(np.minimum(r, g), b) >= 248
    black = px == 0
    s3 = r + g + b
    near = np.maximum(np.maximum(np.abs(3 * r - s3), np.abs(3 * g - s3)), np.abs(3 * b - s3)) <= 7
    gray = near & ~white & ~black
    return white, black, gray, ~white & ~black & ~gray


# ── ICF cells ────────────────────────────────────────────────────────────────────────────
def _code_table() -> dict:
    """(t0, t1, t2, t3) → 5-bit code: the valid sorted type combinations numbered in
    increasing order (each type ≤ 4; after a type < 3 the next is strictly greater, after a
    type ≥ 3 greater or equal). 28 combinations, from 0123 (0x00) to 4444 (0x1b)."""
    table, n = {}, 0
    for i in range(0x1000):
        t = [(i >> s) & 7 for s in (9, 6, 3, 0)]
        if any(x > 4 for x in t):
            continue
        if any((t[k - 1] < 3 and t[k] <= t[k - 1]) or (t[k - 1] >= 3 and t[k] < t[k - 1])
               for k in range(1, 4)):
            continue
        table[tuple(t)] = n
        n += 1
    assert n == 28 and table[(0, 1, 2, 3)] == 0 and table[(4, 4, 4, 4)] == 0x1B
    return table


_CODE = _code_table()


def _cell_type(c: int) -> int:
    if c == _WHITE_PX:
        return WHITE
    if c == 0:
        return BLACK
    r, g, b = c >> 16, (c >> 8) & 255, c & 255
    return GRAY if r == g == b else RGB


def encode_cell(px: tuple) -> bytes:
    """One 4×4 cell (16 packed colours, row by row), coded exactly.

    Lead byte: bits 6-5 = 4 − n (n distinct colours), bits 4-0 = code of the sorted types,
    padded with RGB. Colours sorted by type, in order of first appearance within a type.
    Mask: 1 bit per pixel on 2 bytes (n = 2), 2 bits per pixel on 4 bytes (n = 3 or 4),
    one byte per row. Then the colours: nothing (white, black), 1 byte (grey), 3 (RGB).
    """
    seen = []
    for c in px:
        if c not in seen:
            seen.append(c)
    n = len(seen)
    if n > 4:
        raise CellColoursError(f"a 4×4 cell holds {n} colours (at most 4 are coded exactly)")
    cols = sorted(seen, key=_cell_type)                       # stable: first appearance kept
    types = [_cell_type(c) for c in cols] + [RGB] * (4 - n)
    out = bytearray([((4 - n) << 5) | _CODE[tuple(types)]])
    idx = [cols.index(c) for c in px]
    if n == 2:
        out += bytes(sum(idx[8 * k + j] << j for j in range(8)) for k in range(2))
    elif n > 2:
        out += bytes(sum(idx[4 * r + c] << (2 * c) for c in range(4)) for r in range(4))
    for c in cols:
        t = _cell_type(c)
        if t == GRAY:
            out.append(c & 255)
        elif t == RGB:
            out += bytes((c >> 16, (c >> 8) & 255, c & 255))
    return bytes(out)


def _encode_run(cells: np.ndarray, cache: dict) -> bytes:
    """A sequence of cells: each distinct cell, then ``0xFC n`` for n repetitions of the
    previous one (n from 1 to 255, 0 meaning 256)."""
    n = len(cells)
    if n == 0:
        return b""
    changes = np.nonzero(np.any(cells[1:] != cells[:-1], axis=1))[0] + 1
    starts = np.concatenate(([0], changes))
    ends = np.append(changes, n)
    body = bytearray()
    for i, j in zip(starts.tolist(), ends.tolist()):
        key = cells[i].tobytes()
        enc = cache.get(key)
        if enc is None:
            enc = cache[key] = encode_cell(tuple(int(v) for v in cells[i]))
        body += enc
        rep = j - i - 1
        while rep > 0:
            k = min(rep, 256)
            body += bytes((0xFC, k & 255))
            rep -= k
    return bytes(body)


_white_runs: dict = {}


def _white_run(count: int) -> bytes:
    enc = _white_runs.get(count)
    if enc is None:
        enc = _white_runs[count] = _encode_run(np.full((count, 16), _WHITE_PX, np.uint32), {})
    return enc


def _encode_scan(image_cells: np.ndarray, cache: dict) -> bytes:
    """One scan of SCANS_PER_SB cells: the cells of the image, then, if the scan goes beyond
    the image, a separate white run for the rest (never merged with the image's). Lead
    ``0xFD`` + 24-bit length (lead included), padded with ``0xFE`` to a multiple of 8."""
    body = _encode_run(image_cells, cache) if len(image_cells) else b""
    rest = SCANS_PER_SB - len(image_cells)
    if rest:
        body += _white_run(rest)
    total = 4 + len(body)
    pad = (-total) % 8
    return b"\xFD" + (total + pad).to_bytes(3, "big") + body + b"\xFE" * pad


def _crc8(data: bytes) -> int:
    """CRC-8, polynomial 0x07, initial value 0, no reflection, no final mask."""
    c = 0
    for b in data:
        c ^= b
        for _ in range(8):
            c = ((c << 1) ^ 0x07) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


def _icf_header(width: int, height: int, toc: int, bbox: tuple) -> bytes:
    h = (b"ICF+" + struct.pack("<HIIBBII", 4, width, height, 1, 0, SB, SB) + b"RGBA"
         + struct.pack("<HHQ4iH", ICF_PPI, ICF_PPI, toc, *bbox, 0))
    return h + bytes(64 - len(h))


def _superblock_counts(px: np.ndarray) -> tuple:
    """The six counters of a table entry, on the superblock's image pixels (600 ppi):
    black, grey twice, colour twice, 0 (page classes)."""
    _, black, gray, color = page_classes(px)
    k, g, c = int(black.sum()), int(gray.sum()), int(color.sum())
    return (k, g, g, c, c, 0)


# ── writer ───────────────────────────────────────────────────────────────────────────────
def _superblock_rows(bands: Iterable[np.ndarray], width: int, height: int):
    """Regroup bands of any height into blocks of PAGE_ROWS_PER_SB rows (the last one
    shorter), checking shape and type; the page must have exactly ``height`` rows."""
    buf, have, seen = [], 0, 0
    for band in bands:
        band = np.asarray(band)
        if band.dtype != np.uint8 or band.ndim != 3 or band.shape[1:] != (width, 3):
            raise ValueError(f"band of shape {band.shape} {band.dtype}: expected (rows, {width}, 3) uint8")
        seen += band.shape[0]
        if seen > height:
            raise ValueError(f"the bands hold more than the page's {height} rows")
        while band.shape[0]:
            take = min(PAGE_ROWS_PER_SB - have, band.shape[0])
            buf.append(band[:take])
            have += take
            band = band[take:]
            if have == PAGE_ROWS_PER_SB:
                yield np.concatenate(buf) if len(buf) > 1 else buf[0]
                buf, have = [], 0
    if seen != height:
        raise ValueError(f"the bands hold {seen} rows, the page {height}")
    if have:
        yield np.concatenate(buf) if len(buf) > 1 else buf[0]


def write_rasterstream(out: BinaryIO, width: int, height: int,
                       bands: Iterable[np.ndarray], ticket: Ticket) -> int:
    """Write the RasterStream of a ``width`` × ``height`` page (RGB, 8 bits, 300 ppi) to
    the binary file ``out``, from ``bands``: horizontal bands of the page, top to bottom,
    each an array (rows, width, 3) of uint8, of any heights summing to ``height``.

    :return: the number of bytes written
    :raises ValueError: a band of the wrong shape or type, or not exactly ``height`` rows
                        (the output is then incomplete: the caller discards it)
    """
    if width <= 0 or height <= 0:
        raise ValueError(f"empty page ({width} × {height})")
    page = ticket.page_id
    written = 0

    def emit(data: bytes) -> None:
        nonlocal written
        out.write(data)
        written += len(data)

    W, H0 = 2 * width, 2 * height                 # at 600 ppi
    H = -(-H0 // 4) * 4                           # ICF height: multiple of 4
    n_sb_cols = -(-W // SB)
    Wc = -(-W // 4)                               # cells per row of cells

    emit(SIGNATURE + _record(b"BJ") + _record(b"ST", ticket_xml(width, height, ticket))
         + _record(b"BI", _begin_image(width, height, page)))
    emit(_raster_data(1, 0, _icf_header(W, 0, 0, (0, 0, 0, 0)), page))

    n_white = n_gray = n_color = 0
    toc_entries: list[bytes] = []
    data_pos, seq = 0, 1
    bbox = None                                    # (min row, min col, max row, max col) of cells
    for r, rows300 in enumerate(_superblock_rows(bands, width, height)):
        white, black, gray, color = page_classes(_pack_rgb(rows300))
        n_white += int(white.sum())
        n_gray += int(gray.sum() + black.sum())
        n_color += int(color.sum())

        top = r * SB
        img600 = _pack_rgb(np.repeat(np.repeat(rows300, 2, axis=0), 2, axis=1))
        rows600 = img600.shape[0]
        block = np.full((SB, Wc * 4), _WHITE_PX, np.uint32)   # outside the image: white
        block[:rows600, :W] = img600
        cells = block.reshape(SCANS_PER_SB, 4, Wc, 4).transpose(0, 2, 1, 3).reshape(SCANS_PER_SB, Wc, 16)
        scans_in_image = max(0, min(SB, H - top)) // 4

        nonwhite = np.nonzero((cells[:scans_in_image] != _WHITE_PX).any(axis=2))
        if len(nonwhite[0]):
            rmin = r * SCANS_PER_SB + int(nonwhite[0].min())
            rmax = r * SCANS_PER_SB + int(nonwhite[0].max())
            cmin, cmax = int(nonwhite[1].min()), int(nonwhite[1].max())
            bbox = ((rmin, cmin, rmax, cmax) if bbox is None else
                    (min(bbox[0], rmin), min(bbox[1], cmin), max(bbox[2], rmax), max(bbox[3], cmax)))

        cache: dict = {}                           # per row of superblocks: bounded memory
        row_data, row_entries = bytearray(), []
        for c in range(n_sb_cols):
            c0 = c * SB // 4
            c1 = min(c0 + SB // 4, Wc)
            left = c * SB
            scans, offsets = bytearray(), []
            for s in range(SCANS_PER_SB):
                offsets.append(len(scans))
                image_cells = cells[s, c0:c1] if s < scans_in_image else cells[0, 0:0]
                scans += _encode_scan(image_cells, cache)
            counts = _superblock_counts(img600[:min(SB, H0 - top), left:min(left + SB, W)])
            entry = (struct.pack("<QHIIIII", data_pos + len(row_data), 4 * SCANS_PER_SB, len(scans),
                                 top, left, min(top + SB, H) - 1, left + 4 * (c1 - c0) - 1)
                     + struct.pack("<6I", *counts))
            row_entries.append(entry)
            row_data += struct.pack(f"<{SCANS_PER_SB}I", *offsets) + scans
        for e in row_entries:
            emit(_raster_data(5, seq, e, page))
            seq += 1
        emit(_raster_data(4, 64 + data_pos, bytes(row_data), page))
        toc_entries += row_entries
        data_pos += len(row_data)

    toc_off = 64 + data_pos
    if bbox is None:                               # all-white page
        icf_bbox = (H - 4, W, 3, -1)
    else:
        icf_bbox = (4 * bbox[0], 4 * bbox[1], 4 * bbox[2] + 3, 4 * bbox[3] + 3)
    final = _icf_header(W, H, toc_off, icf_bbox)
    table = b"".join(toc_entries)
    foot = struct.pack("<QBBHHH", toc_off, 0, _crc8(final), 0, 1, 0)
    emit(_raster_data(1, 0, final, page))
    emit(_raster_data(3, toc_off, table, page))
    emit(_raster_data(2, toc_off + len(table), foot, page))

    total = width * height
    pct = [n * 100 // total for n in (n_white, n_gray, n_color)]
    stats = struct.pack(">II3I3QI", page, 0, *pct, n_white, n_gray, n_color, height) + bytes(36)
    emit(_record(b"RS", stats) + _record(b"EI", struct.pack(">I", page)) + _record(b"EJ"))
    return written
