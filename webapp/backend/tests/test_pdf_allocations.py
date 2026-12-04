# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""The PDF path holds the pixels no longer than it needs them (freeglaz note 199 §12.5, §14).

1. The image stream is the very same: the bytes zlib receives are the big-endian pixels in row
   order that ``tobytes()`` gave (16 bits, 8 bits promoted ×257, alpha dropped, every
   rotation), compressed with the same parameters: the stream is compared byte for byte with
   one computed independently.
2. zlib reads the array itself, through the buffer protocol: no ``tobytes()`` copy.
3. Nothing keeps the pixels once compressed: they are gone before the first PDF object is
   made, the caller included.
"""
from __future__ import annotations

import weakref
import zlib
from pathlib import Path

import numpy as np
import pikepdf
import pytest
import tifffile

from lib.z9_client import printing
from lib.z9_client.printing import PrintJob, PrintOps

ICC = (Path(__file__).resolve().parents[3] / "lib" / "z9_client" / "assets"
       / "sRGB_IEC61966-2.1.icc").read_bytes()
H, W = 90, 70


def _tiff(tmp_path, dtype, channels) -> tuple[Path, np.ndarray]:
    rng = np.random.default_rng(1405)
    top = 65536 if dtype == np.uint16 else 256
    arr = rng.integers(0, top, (H, W, channels), dtype=dtype)
    path = tmp_path / f"src_{np.dtype(dtype).name}_{channels}.tif"
    tifffile.imwrite(path, arr, photometric="rgb", resolution=(300, 300), resolutionunit="INCH",
                     iccprofile=ICC, extrasamples=("unassalpha",) if channels == 4 else None)
    return path, arr


def _job(path, orientation) -> PrintJob:
    w, h = (H, W) if orientation in (90, 270) else (W, H)
    job = PrintJob(tiff_path=path, paper_id="0123456789ABCDEF0123456789ABCDEF",
                   media_source="MANUALFEED", sheet_w_mm=210.0, sheet_h_mm=297.0,
                   image_w_mm=w / 300 * 25.4, image_h_mm=h / 300 * 25.4, offset_x_mm=12.5,
                   offset_y_mm=20.0, gloss="OFF", pdl="PDF", orientation=orientation)
    job.icc_override = ICC
    return job


def _expected_stream(arr: np.ndarray, orientation: int) -> bytes:
    """What the PDF path produced before note 199 §14, recomputed apart."""
    rgb = arr[..., :3]
    if rgb.dtype == np.uint8:
        rgb = rgb.astype(np.uint16) * 257
    rgb = np.rot90(rgb, k=orientation // 90)
    return zlib.compress(rgb.astype(">u2").tobytes(), level=6)


SOURCES = [(np.uint16, 3), (np.uint8, 3), (np.uint16, 4)]


@pytest.mark.parametrize("orientation", [0, 90, 180, 270])
@pytest.mark.parametrize("dtype,channels", SOURCES, ids=["16-bit", "8-bit", "16-bit RGBA"])
def test_the_image_stream_is_unchanged_byte_for_byte(tmp_path, dtype, channels, orientation):
    path, arr = _tiff(tmp_path, dtype, channels)
    out = PrintOps(None).build_pdfx4(_job(path, orientation), tmp_path / "o.pdf")
    with pikepdf.open(out) as pdf:
        img = next(iter(pdf.pages[0].obj.Resources.XObject.values()))
        w, h = (H, W) if orientation in (90, 270) else (W, H)
        assert (int(img.Width), int(img.Height), int(img.BitsPerComponent)) == (w, h, 16)
        assert img.Filter == pikepdf.Name.FlateDecode and "/DecodeParms" not in img
        assert img.read_raw_bytes() == _expected_stream(arr, orientation)


def test_zlib_reads_the_big_endian_array_itself(tmp_path):
    path, arr = _tiff(tmp_path, np.uint16, 3)
    raw, w, h, icc = PrintOps(None)._load_tiff_for_pdf(path, 90)
    assert isinstance(raw, memoryview) and raw.format == "B" and raw.c_contiguous
    owner = raw.obj.base                                  # the one array, no bytes copy
    assert isinstance(owner, np.ndarray) and owner.dtype == np.dtype(">u2")
    assert owner.shape == (h, w, 3) and (w, h) == (H, W)      # turned by 90°
    assert raw == np.rot90(arr, 1).astype(">u2").tobytes() and icc == ICC


def test_the_pixels_are_freed_once_compressed(tmp_path, monkeypatch):
    path, _arr = _tiff(tmp_path, np.uint16, 3)
    seen = {}

    class Zlib:                                            # printing.zlib, compress observed
        def __getattr__(self, name):
            return getattr(zlib, name)

        def compress(self, data, level=-1):
            seen["view"], seen["owner"] = weakref.ref(data.obj), weakref.ref(data.obj.base)
            return zlib.compress(data, level)

    real_stream = printing.Stream

    def stream(pdf, data, *args, **kwargs):               # the first PDF object made
        if "at_first_object" not in seen and "owner" in seen:
            seen["at_first_object"] = (seen["view"](), seen["owner"]())
        return real_stream(pdf, data, *args, **kwargs)

    monkeypatch.setattr(printing, "zlib", Zlib())
    monkeypatch.setattr(printing, "Stream", stream)
    PrintOps(None).build_pdfx4(_job(path, 0), tmp_path / "o.pdf")
    assert seen["at_first_object"] == (None, None)        # nothing holds them any more
