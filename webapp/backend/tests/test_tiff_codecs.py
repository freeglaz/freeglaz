"""TIFF compressions tifffile cannot decode alone (LZW, JPEG): libvips decodes them.

Lossless LZW must give exactly the bytes of the same image stored uncompressed, on
both print paths; JPEG-compressed TIFFs become printable.
"""
from __future__ import annotations

import hashlib

import numpy as np
import pikepdf
import pytest
from PIL import Image

from lib.z9_client import Z9Client, pcl3gui, tiff_codecs
from lib.z9_client.printing import PrintJob, TiffInfo, pjl_geometry
from webapp.backend.tests.test_pcl3gui import IDENT, decoded, golden_image, make_job, write_tiff

# One sRGB profile for every PDF compared here: LittleCMS stamps a profile with its creation
# time (header, to the second), so a profile made per PDF made two builds differ whenever
# they fell on either side of a second.
_SRGB_ICC = None


def _srgb_icc() -> bytes:
    global _SRGB_ICC
    if _SRGB_ICC is None:
        from PIL import ImageCms
        _SRGB_ICC = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    return _SRGB_ICC


def _lzw_copy(src_arr, path, **kw):
    import pyvips
    interp = "rgb16" if src_arr.dtype == np.uint16 else "srgb"
    img = pyvips.Image.new_from_array(np.ascontiguousarray(src_arr)).copy(interpretation=interp)
    img.tiffsave(str(path), compression="lzw", xres=600 / 25.4, yres=600 / 25.4,
                 resunit="inch", **kw)
    return path


def test_native_and_fallback_sets():
    assert tiff_codecs.tifffile_decodes(1) and tiff_codecs.tifffile_decodes(8)
    try:
        import imagecodecs  # noqa: F401
        pytest.skip("imagecodecs installed")
    except ImportError:
        assert not tiff_codecs.tifffile_decodes(5)      # LZW
        assert not tiff_codecs.tifffile_decodes(7)      # JPEG


@pytest.mark.parametrize("bits", [8, 16])
def test_pcl3gui_lzw_gives_the_uncompressed_bytes(tmp_path, bits):
    arr = golden_image() if bits == 8 else (golden_image().astype(np.uint16) * 257 + 77)
    plain = write_tiff(tmp_path / "plain.tif", arr)
    lzw = _lzw_copy(arr, tmp_path / "lzw.tif", predictor="horizontal")
    outs = []
    for src in (plain, lzw):
        job = make_job(src, 300, 250)
        b = pcl3gui.build_prn(job, tmp_path / f"{src.stem}.prn", pjl_geometry(job), **IDENT)
        pcl3gui.verify_prn(b)
        outs.append(hashlib.sha256(b.prn_path.read_bytes()).hexdigest())
    assert outs[0] == outs[1]


def test_pcl3gui_lzw_rotation_through_libvips(tmp_path):
    arr = golden_image()
    lzw = _lzw_copy(arr, tmp_path / "lzw.tif")
    b = pcl3gui.build_prn(make_job(lzw, 300, 250, orientation=90), tmp_path / "o.prn",
                          pjl_geometry(make_job(lzw, 300, 250, orientation=90)), **IDENT)
    np.testing.assert_array_equal(decoded(b.prn_path), np.rot90(arr, 1))


def test_pcl3gui_jpeg_tiff_is_printable(tmp_path):
    arr = golden_image()
    jpg = tmp_path / "jpeg.tif"
    Image.fromarray(arr).save(jpg, compression="jpeg", dpi=(600, 600))
    b = pcl3gui.build_prn(make_job(jpg, 300, 250), tmp_path / "j.prn",
                          pjl_geometry(make_job(jpg, 300, 250)), **IDENT)
    got = decoded(b.prn_path)
    ref = np.asarray(Image.open(jpg).convert("RGB"))
    assert got.shape == ref.shape
    assert np.abs(got.astype(int) - ref.astype(int)).max() <= 2     # same libjpeg family


def _pdf_bytes(tif, out, monkeypatch):
    save = pikepdf.Pdf.save
    monkeypatch.setattr(pikepdf.Pdf, "save", lambda self, *a, **k: save(self, *a, **{**k, "static_id": True}))
    ti = TiffInfo.from_path(tif)
    job = PrintJob(tiff_path=tif, paper_id="0123456789ABCDEF0123456789ABCDEF", media_source="MANUALFEED",
                   sheet_w_mm=210.0, sheet_h_mm=297.0, image_w_mm=ti.width_mm, image_h_mm=ti.height_mm,
                   offset_x_mm=10, offset_y_mm=10)
    job.icc_override = _srgb_icc()
    return Z9Client("127.0.0.1").print.build_pdfx4(job, out).read_bytes()


@pytest.mark.parametrize("bits", [8, 16])
def test_pdf_path_lzw_gives_the_uncompressed_pdf(tmp_path, monkeypatch, bits):
    arr = golden_image() if bits == 8 else (golden_image().astype(np.uint16) * 257 + 77)
    plain = write_tiff(tmp_path / "plain.tif", arr)
    lzw = _lzw_copy(arr, tmp_path / "lzw.tif", predictor="horizontal")
    a = _pdf_bytes(plain, tmp_path / "a.pdf", monkeypatch)
    b = _pdf_bytes(lzw, tmp_path / "b.pdf", monkeypatch)
    assert a == b
