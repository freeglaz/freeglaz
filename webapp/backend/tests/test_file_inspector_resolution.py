"""TIFF resolution in the shared file inspection (both print paths).

A low resolution is a qualitative warning, never a refusal (lot 187): nothing technical
depends on a minimum. What stays blocking is a resolution that leaves the print size
undefined: absent, zero, negative, or a rational with a zero denominator.
"""
from __future__ import annotations

import struct
from pathlib import Path

import numpy as np
import pytest
import tifffile

from webapp.backend.services.file_inspector import LOW_PPI_WARNING, to_file_info
from webapp.backend.tests.test_pcl3gui import write_tiff
from webapp.backend.tests.test_pcl3gui_webapp import _preview


def _small() -> np.ndarray:
    y, x = np.mgrid[0:48, 0:64]
    return np.stack([x * 4 % 256, y * 5 % 256, (x ^ y) % 256], -1).astype(np.uint8)


def _crafted(path: Path, num: int, den: int, *, signed: bool = False) -> Path:
    """A TIFF whose X/YResolution hold ``num/den`` (tifffile refuses to write such values)."""
    tifffile.imwrite(path, _small(), photometric="rgb", metadata=None,
                     resolution=((12345, 1), (12345, 1)), resolutionunit="INCH")
    b = bytearray(path.read_bytes())
    marker = struct.pack("<II", 12345, 1)
    i = b.find(marker)
    assert i >= 0
    while i >= 0:
        b[i:i + 8] = struct.pack("<iI" if signed else "<II", num, den)
        i = b.find(marker, i + 8)
    if signed:   # RATIONAL (5) -> SRATIONAL (10) in the two IFD entries
        for tag in (282, 283):
            j = b.find(struct.pack("<HH", tag, 5))
            assert j >= 0
            b[j + 2:j + 4] = struct.pack("<H", 10)
    path.write_bytes(bytes(b))
    return path


def test_low_resolution_is_a_warning_not_a_refusal(tmp_path):
    info = to_file_info("f", "low.tif", write_tiff(tmp_path / "low.tif", _small(), ppi=50))
    assert info.is_printable is True
    assert info.blocking_issues == []
    assert any(w.startswith("Low resolution (50 ppi)") for w in info.warnings), info.warnings
    assert info.dpi == 50


def test_threshold_itself_does_not_warn(tmp_path):
    info = to_file_info("f", "t.tif", write_tiff(tmp_path / "t.tif", _small(), ppi=LOW_PPI_WARNING))
    assert not any("Low resolution" in w for w in info.warnings)


def test_very_low_resolution_still_inspected(tmp_path):
    # 0.5 ppi: a huge print size, refused later by the geometry if it does not fit.
    info = to_file_info("f", "t.tif", write_tiff(tmp_path / "t.tif", _small(), ppi=0.5))
    assert info.is_printable is True
    assert info.width_mm == pytest.approx(64 / 0.5 * 25.4)
    assert any("Low resolution (0.5 ppi)" in w for w in info.warnings)


@pytest.mark.parametrize("num,den,signed,needle", [
    (300, 0, False, "zero denominator"),
    (0, 0, False, "zero denominator"),
    (-300, 1, True, "Invalid TIFF resolution (-300 x -300 ppi)"),
    (0, 1, False, "DPI absents"),
])
def test_invalid_resolution_stays_blocking(tmp_path, num, den, signed, needle):
    info = to_file_info("f", "bad.tif", _crafted(tmp_path / "bad.tif", num, den, signed=signed))
    assert info.is_printable is False
    assert any(needle in m for m in info.blocking_issues), info.blocking_issues


def test_unitless_default_resolution_stays_blocking(tmp_path):
    # Without a resolution, tifffile (like many writers) stores 1/1 with no unit.
    p = tmp_path / "nores.tif"
    tifffile.imwrite(p, _small(), photometric="rgb", metadata=None)
    with tifffile.TiffFile(p) as t:
        assert int(t.pages[0].tags[296].value) == 1
    info = to_file_info("f", "nores.tif", p)
    assert info.is_printable is False
    assert any("no physical unit" in m for m in info.blocking_issues), info.blocking_issues


def test_unitless_plausible_resolution_unchanged(tmp_path):
    # Unit 1 with a plausible value: read as inches, as the PDF path always did.
    info = to_file_info("f", "u.tif", write_tiff(tmp_path / "u.tif", _small(), ppi=300, unit="NONE"))
    assert info.is_printable is True
    assert info.dpi == 300


def test_low_resolution_does_not_block_the_pdf_preview(monkeypatch, tmp_path):
    data = _preview(monkeypatch, tmp_path, {}, ppi=50, arr=_small())
    assert data["can_print"] is True, data["blocking_issues"]
    assert any("Low resolution (50 ppi)" in w for w in data["warnings"])


# ─── the CLI's TiffInfo (printing.py), shared by both print paths ─────────

@pytest.mark.parametrize("num,den", [(300, 0), (0, 0)])
def test_tiffinfo_zero_denominator_is_an_explicit_error(tmp_path, num, den):
    from lib.z9_client.exceptions import Z9PrintError
    from lib.z9_client.printing import TiffInfo
    tif = _crafted(tmp_path / "z.tif", num, den)
    with pytest.raises(Z9PrintError, match=r"Invalid TIFF resolution \(zero denominator\).*z\.tif"):
        TiffInfo.from_path(tif)


def test_tiffinfo_and_web_inspection_agree_on_a_zero_denominator(tmp_path):
    info = to_file_info("f", "z.tif", _crafted(tmp_path / "z.tif", 300, 0))
    assert info.is_printable is False
    assert info.blocking_issues == [
        "Invalid TIFF resolution (zero denominator): the print size is undefined (z.tif)"]


def test_tiffinfo_valid_resolutions_unchanged(tmp_path):
    from lib.z9_client.printing import TiffInfo
    a = TiffInfo.from_path(write_tiff(tmp_path / "a.tif", _small(), ppi=300))
    b = TiffInfo.from_path(write_tiff(tmp_path / "b.tif", _small(), ppi=118.11, unit="CENTIMETER"))
    c = TiffInfo.from_path(write_tiff(tmp_path / "c.tif", _small(), ppi=300, unit="NONE"))
    assert a.xdpi == a.ydpi == 300 and a.width_mm == pytest.approx(64 / 300 * 25.4)
    assert b.xdpi == pytest.approx(299.9994, abs=1e-3)
    assert c.xdpi == 300          # no unit: read as inches, the historical convention
