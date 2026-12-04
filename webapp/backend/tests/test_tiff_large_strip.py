# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""A compressed TIFF stored as ONE huge strip is read by every path (freeglaz note 199 §6.2).

libvips caps what libtiff holds at once at 50 MiB; libtiff reads a compressed strip whole into
its own buffer, so a strip stored larger cannot be read under the cap. The PDF path then failed
("TIFF pixels cannot be decoded (LZW)") while the preview, which retried "[unlimited]", showed
the image. Every libvips opening now goes through ``tiff_codecs.vips_loadpath``: "[unlimited]"
only for such a strip, once it is found inside the file.

Damaged data inside a sound structure (a stream that ends early, a bad code) is refused by both
print paths, whatever the size of the strip, as tifffile refuses it: libvips' default had them
print the missing rows black (note 199 §13). The previews still show what can be decoded.
"""
from __future__ import annotations

import hashlib
import zlib
from pathlib import Path

import numpy as np
import pikepdf
import pytest

from lib.z9_client import pcl3gui, tiff_codecs
from lib.z9_client.exceptions import Z9PrintError
from lib.z9_client.preflight import preflight_pdfx4
from lib.z9_client.printing import PrintJob, PrintOps
from webapp.backend.tests.single_strip_tiff import write_single_strip

ICC = (Path(__file__).resolve().parents[3] / "lib" / "z9_client" / "assets"
       / "sRGB_IEC61966-2.1.icc").read_bytes()
CAP = 50 * 1024 * 1024                               # libvips' cap on libtiff (tiffload)


@pytest.fixture(scope="module")
def huge_strip(tmp_path_factory):
    """2400 × 3600 px, 16-bit RGB, deterministic noise: 51.8 MB decoded, one LZW strip of
    about 58 MB, beyond libvips' cap: the condition of the defect."""
    arr = np.random.default_rng(199).integers(0, 65536, (3600, 2400, 3), dtype=np.uint16)
    path = tmp_path_factory.mktemp("strip") / "single_strip_lzw.tif"
    stored = write_single_strip(path, arr, icc=ICC, ppi=300)
    assert stored > CAP
    return path, arr


def _job(tiff: Path) -> PrintJob:
    w_mm, h_mm = 2400 / 300 * 25.4, 3600 / 300 * 25.4
    job = PrintJob(tiff_path=tiff, paper_id="0123456789ABCDEF0123456789ABCDEF",
                   media_source="MANUALFEED", sheet_w_mm=w_mm + 20, sheet_h_mm=h_mm + 40,
                   image_w_mm=w_mm, image_h_mm=h_mm, offset_x_mm=10, offset_y_mm=10, gloss="OFF")
    job.validate()
    return job


# ── the defect, and the pixels ────────────────────────────────────────────────
def test_the_pdf_path_reads_the_huge_strip_exactly(huge_strip):
    path, arr = huge_strip
    raw, w, h, icc = PrintOps(None)._load_tiff_for_pdf(path)
    assert (w, h) == (2400, 3600)
    assert raw == arr.astype(">u2").tobytes()       # every 16-bit value, big-endian
    assert icc == ICC


def test_the_pdf_carries_the_pixels_and_the_profile(huge_strip, tmp_path):
    path, arr = huge_strip
    pdf_path = PrintOps(None).build_pdfx4(_job(path), tmp_path / "o.pdf")
    assert preflight_pdfx4(pdf_path).ok
    with pikepdf.open(pdf_path) as pdf:
        img = next(iter(pdf.pages[0].obj.Resources.XObject.values()))
        assert (int(img.Width), int(img.Height), int(img.BitsPerComponent)) == (2400, 3600, 16)
        got = zlib.decompress(img.read_raw_bytes())
        assert hashlib.sha256(got).digest() == hashlib.sha256(arr.astype(">u2").tobytes()).digest()
        assert bytes(img.ColorSpace[1].read_bytes()) == ICC           # the TIFF's own profile
        assert bytes(pdf.Root.OutputIntents[0].DestOutputProfile.read_bytes()) == ICC


def test_pcl3gui_reads_it_band_by_band(huge_strip):
    path, arr = huge_strip
    with pcl3gui.TiffRaster(path) as raster:
        rows = [band for _y0, band in raster.bands(256)]
    np.testing.assert_array_equal(np.concatenate(rows), arr)


def test_the_previews_open_it(huge_strip):
    from webapp.backend.routes import files as files_route
    from webapp.backend.services import job_preview
    path, _arr = huge_strip
    assert files_route._render_tiff_preview(path).startswith(b"\x89PNG")
    img = job_preview._load_first_page(path)
    assert img is not None and max(img.size) <= 2048


# ── when the cap is lifted, and when it is not ────────────────────────────────
def test_the_cap_is_kept_unless_a_segment_needs_it(huge_strip, tmp_path):
    from webapp.backend.routes import files as files_route
    path, arr = huge_strip
    assert tiff_codecs.vips_loadpath(path) == f"{path}[unlimited]"
    small = tmp_path / "small_lzw.tif"
    write_single_strip(small, arr[:300], icc=ICC)                    # 4.3 MB stored
    assert tiff_codecs.vips_loadpath(small) == str(small)
    plain = tmp_path / "plain.tif"                                   # uncompressed, one 52 MB
    write_single_strip(plain, arr, compression=1, icc=ICC)           # strip: libtiff splits it
    assert tiff_codecs.vips_loadpath(plain) == str(plain)
    assert files_route._render_tiff_preview(plain).startswith(b"\x89PNG")    # under the cap


def test_an_uncompressed_tiff_in_several_large_strips_opens(tmp_path):
    """Two uncompressed strips of 60 MB: libtiff reads each whole, beyond libvips' cap; the
    preview failed (422) once the blind "[unlimited]" retry was gone."""
    import tifffile
    from webapp.backend.routes import files as files_route
    from webapp.backend.services import job_preview
    arr = np.random.default_rng(4).integers(0, 65536, (5000, 4000, 3), dtype=np.uint16)
    path = tmp_path / "two_strips.tif"
    tifffile.imwrite(path, arr, photometric="rgb", rowsperstrip=2500, iccprofile=ICC)
    assert tiff_codecs.vips_loadpath(path) == f"{path}[unlimited]"
    assert files_route._render_tiff_preview(path).startswith(b"\x89PNG")
    assert job_preview._load_first_page(path) is not None


def test_a_damaged_strip_is_refused_before_the_cap_is_lifted(huge_strip, tmp_path):
    path, arr = huge_strip
    cut = tmp_path / "truncated.tif"
    cut.write_bytes(path.read_bytes()[:40 * 1024 * 1024])           # strip declared past the end
    with pytest.raises(tiff_codecs.TiffStructureError, match="beyond the end"):
        tiff_codecs.vips_loadpath(cut)
    out = tmp_path / "o.pdf"
    with pytest.raises(Z9PrintError, match="beyond the end"):
        PrintOps(None).build_pdfx4(_job(cut), out)
    assert not out.exists()                                         # nothing written
    lying = tmp_path / "lying.tif"                                   # a small file, a huge claim
    write_single_strip(lying, arr[:8], icc=ICC, bytecount=3 * CAP)
    with pytest.raises(tiff_codecs.TiffStructureError):
        tiff_codecs.vips_loadpath(lying)


def test_pcl3gui_keeps_its_own_bound_on_a_strip(huge_strip, monkeypatch):
    path, _arr = huge_strip
    monkeypatch.setattr(pcl3gui, "MAX_SEGMENT_BYTES", 32 * 1024 * 1024)
    with pytest.raises(Z9PrintError, match="too large to read in bounded memory"):
        pcl3gui.TiffRaster(path)


# ── damaged data in a sound structure ─────────────────────────────────────────
def _damaged(tmp_path, arr, kind) -> Path:
    path = tmp_path / f"{kind}.tif"
    if kind == "ends early":
        write_single_strip(path, arr, icc=ICC, encoded_rows=len(arr) * 6 // 10)
    else:                                         # 4 KiB of invalid codes mid-strip
        stored = write_single_strip(path, arr, icc=ICC)
        data = bytearray(path.read_bytes())
        mid = len(data) - stored // 2
        data[mid:mid + 4096] = b"\xff" * 4096
        path.write_bytes(bytes(data))
    return path


@pytest.mark.parametrize("kind", ["ends early", "bad codes"])
@pytest.mark.parametrize("rows", [3600, 600], ids=["huge strip", "strip under the cap"])
def test_damaged_pixels_are_refused_never_printed_black(huge_strip, tmp_path, kind, rows):
    _path, arr = huge_strip
    path = _damaged(tmp_path, arr[:rows], kind)
    expected_open = f"{path}[unlimited]" if rows == 3600 else str(path)
    assert tiff_codecs.vips_loadpath(path) == expected_open          # the structure is sound
    with pytest.raises(Z9PrintError, match=r"cannot be decoded \(LZW\): libtiff: .*damaged or "
                                           r"truncated"):
        PrintOps(None)._load_tiff_for_pdf(path)
    with pytest.raises(Z9PrintError, match=r"cannot be decoded \(LZW\): libtiff: .*damaged or "
                                           r"truncated"):
        with pcl3gui.TiffRaster(path) as raster:
            for _band in raster.bands(256):
                pass
    from webapp.backend.routes import files as files_route           # the preview shows what
    assert files_route._render_tiff_preview(path).startswith(b"\x89PNG")    # can be decoded


def test_libtiff_says_where_the_data_ends(huge_strip, tmp_path):
    _path, arr = huge_strip
    path = _damaged(tmp_path, arr, "ends early")
    with pytest.raises(tiff_codecs.TiffDataError, match="Not enough data at scanline 2160"):
        tiff_codecs.read_all(path)


@pytest.mark.parametrize("pdl", ["PDF", "PCL3GUI"])
def test_a_damaged_tiff_sends_nothing(huge_strip, tmp_path, pdl):
    from webapp.backend.tests.test_pcl3gui import _ops_to, _Sink
    _path, arr = huge_strip
    path = _damaged(tmp_path, arr, "ends early")
    job = _job(path)
    job.pdl = pdl
    job.icc_override = ICC
    sink = _Sink()
    with pytest.raises(Z9PrintError, match="damaged or truncated"):
        _ops_to(sink).send(job, work_dir=tmp_path / "spool")
    sink.srv.close()
    assert sink.connections == 0 and not bytes(sink.data)
    assert not [p for p in (tmp_path / "spool").rglob("*") if p.suffix in (".prn", ".pdf")]
