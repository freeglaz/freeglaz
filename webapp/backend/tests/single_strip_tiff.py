# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Test helper: RGB TIFFs stored as ONE strip, LZW-compressed or not, written by hand.

tifffile cannot write LZW without the optional ``imagecodecs``, and libvips writes small
strips, so the single huge LZW strip of ArgyllCMS ``cctiff`` is built here. The LZW stream
holds literal codes only (CLEAR, at most 253 literals, CLEAR…, EOI): the table never reaches
511 entries, every code stays 9 bits wide, and any TIFF LZW decoder reads it. It is not a
compression (9 bits per byte), which is what is needed: a strip stored larger than libvips'
cap, written in a fraction of a second with numpy.
"""
from __future__ import annotations

import struct
from pathlib import Path

import numpy as np

_CLEAR, _EOI, _BLOCK = 256, 257, 253


def lzw_literal(data: bytes) -> bytes:
    """``data`` as a valid TIFF LZW stream of 9-bit literal codes (MSB first)."""
    a = np.frombuffer(data, dtype=np.uint8).astype(np.uint16)
    nb = -(-len(a) // _BLOCK)
    pad = nb * _BLOCK - len(a)
    blocks = np.concatenate([a, np.zeros(pad, np.uint16)]).reshape(nb, _BLOCK)
    codes = np.concatenate([np.full((nb, 1), _CLEAR, np.uint16), blocks], axis=1).ravel()
    if pad:
        codes = codes[:len(codes) - pad]
    codes = np.concatenate([codes, np.array([_EOI], np.uint16)])
    codes = np.concatenate([codes, np.zeros(-len(codes) % 8, np.uint16)])
    shifts = np.arange(8, -1, -1, dtype=np.uint16)
    out = bytearray()
    step = 8 << 18                                   # multiple of 8 codes: whole bytes per chunk
    for i in range(0, len(codes), step):
        bits = ((codes[i:i + step, None] >> shifts) & 1).astype(np.uint8).ravel()
        out += np.packbits(bits).tobytes()
    return bytes(out)


def write_single_strip(path, arr: np.ndarray, *, compression: int = 5, icc: bytes | None = None,
                       ppi: int = 300, bytecount: int | None = None,
                       truncate_to: int | None = None, encoded_rows: int | None = None) -> int:
    """Write ``arr`` (H, W, 3 or 4; uint8 or uint16) as a little-endian baseline TIFF, one strip.

    ``compression`` 5 (LZW, literal codes) or 1 (none). ``bytecount`` overrides the declared
    StripByteCounts, ``truncate_to`` cuts the file: a damaged or truncated file.
    ``encoded_rows`` stores only the first rows (a stream that ends early, its length declared
    exactly): damaged data inside a sound file structure. Returns the stored size of the strip,
    which ends the file."""
    H, W, S = arr.shape
    bits = 16 if arr.dtype == np.uint16 else 8
    raw = np.ascontiguousarray(arr.astype("<u2" if bits == 16 else np.uint8)).tobytes()
    if encoded_rows is not None:
        raw = raw[:encoded_rows * W * S * bits // 8]
    strip = lzw_literal(raw) if compression == 5 else raw
    extra = bytearray()

    def put(b: bytes) -> int:
        if len(extra) % 2:
            extra.append(0)
        off = len(extra)
        extra.extend(b)
        return off

    n_tags = 13 + (1 if S == 4 else 0) + (1 if icc else 0)
    base = 8 + 2 + 12 * n_tags + 4
    bps = put(struct.pack(f"<{S}H", *([bits] * S)))
    xres, yres = put(struct.pack("<2I", ppi, 1)), put(struct.pack("<2I", ppi, 1))
    icc_off = put(icc) if icc else None
    if len(extra) % 2:
        extra.append(0)
    strip_off = base + len(extra)
    tags = [(256, 4, 1, W), (257, 4, 1, H), (258, 3, S, base + bps), (259, 3, 1, compression),
            (262, 3, 1, 2), (273, 4, 1, strip_off), (277, 3, 1, S), (278, 4, 1, H),
            (279, 4, 1, len(strip) if bytecount is None else bytecount),
            (282, 5, 1, base + xres), (283, 5, 1, base + yres), (284, 3, 1, 1), (296, 3, 1, 2)]
    if S == 4:
        tags.append((338, 3, 1, 2))                  # ExtraSamples: unassociated alpha
    if icc:
        tags.append((34675, 7, len(icc), base + icc_off))
    ifd = struct.pack("<H", len(tags))
    for tag, typ, count, value in sorted(tags):
        if typ == 3 and count == 1:
            ifd += struct.pack("<HHIHH", tag, typ, count, value, 0)
        else:
            ifd += struct.pack("<HHII", tag, typ, count, value)
    ifd += struct.pack("<I", 0)
    data = b"II*\0" + struct.pack("<I", 8) + ifd + bytes(extra) + strip
    Path(path).write_bytes(data if truncate_to is None else data[:truncate_to])
    return len(strip)
