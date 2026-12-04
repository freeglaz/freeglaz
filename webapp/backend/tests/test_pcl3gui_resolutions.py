"""PCL3GUI raster resolutions (lot 187, note 195).

The raster goes at the TIFF's own resolution, a whole number shared by both axes, in the
CRD and ``ESC&u``: never resampled, never duplicated. 300, 600 and 1200 ppi were printed
on a Z9 in the combinations of note 194 §11 (qualified); any other whole resolution is
generated and announced as not qualified; what cannot be generated without changing the
print size is refused with its reason.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from lib.z9_client import pcl3gui, printer_model
from lib.z9_client.exceptions import Z9GeometryError, Z9PrintError
from lib.z9_client.pcl3gui import RasterInfo
from webapp.backend.tests.test_pcl3gui import (
    build, decoded, expected_rows, golden_image, make_job, write_tiff,
)


def info(x, y, unit=2, w=300, h=250) -> RasterInfo:
    return RasterInfo(width=w, height=h, bits=8, samples=3, photometric=2, compression=1,
                      xppi=x, yppi=y, unit=unit)


def job_at(tif: Path, ppi: float, w_px: int = 300, h_px: int = 250, **kw):
    """A job asking for the TIFF's own print size at ``ppi``."""
    return make_job(tif, w_px, h_px, image_w_mm=w_px / ppi * 25.4,
                    image_h_mm=h_px / ppi * 25.4, **kw)


# ─── the resolution that is sent ──────────────────────────────────────────

@pytest.mark.parametrize("x,y,expected", [
    (300, 300, 300), (600, 600, 600), (1200, 1200, 1200),
    (150, 150, 150), (200, 200, 200), (72, 72, 72), (2400, 2400, 2400),
    (299.9994, 299.9994, 300),        # 118.11 px/cm
    (300.0, 300.4, 300),              # axes agree within the tolerance
    (1, 1, 1), (65535, 65535, 65535),
])
def test_raster_resolution_accepted(x, y, expected):
    assert pcl3gui.raster_resolution(info(x, y)) == (expected, [])


@pytest.mark.parametrize("x,y,unit,needle", [
    (300, 600, 2, "differ (300.00 x 600.00 ppi)"),
    (300, 300.6, 2, "differ"),
    (0.0, 0.0, 2, "invalid"),
    (-300.0, -300.0, 2, "invalid (-300)"),
    (math.nan, math.nan, 2, "invalid (nan)"),
    (math.inf, math.inf, 2, "invalid (inf)"),
    (None, 300, 2, "no horizontal resolution"),
    (300, 300, 1, "no physical resolution unit"),
    (0.3, 0.3, 2, "cannot be declared"),
    (70000, 70000, 2, "cannot be declared"),
])
def test_raster_resolution_refused(x, y, unit, needle):
    ppi, issues = pcl3gui.raster_resolution(info(x, y, unit))
    assert ppi is None
    assert any(needle in i for i in issues), issues


def test_centimetre_units(tmp_path):
    img = golden_image()
    for px_cm, expected in ((118.11, 300), (600 / 2.54, 600), (1200 / 2.54, 1200)):
        tif = write_tiff(tmp_path / f"cm{expected}.tif", img, ppi=px_cm, unit="CENTIMETER")
        with pcl3gui.TiffRaster(tif) as r:
            assert pcl3gui.raster_resolution(r.info) == (expected, [])
            assert pcl3gui.raster_issues(job_at(tif, px_cm * 2.54), r.info) == []


def test_zero_denominator_is_refused_not_a_crash(tmp_path):
    from webapp.backend.tests.test_file_inspector_resolution import _crafted
    tif = _crafted(tmp_path / "z.tif", 300, 0)
    with pcl3gui.TiffRaster(tif) as r:
        ppi, issues = pcl3gui.raster_resolution(r.info)
    assert ppi is None and any("invalid" in i for i in issues)


def test_non_whole_resolution_that_changes_the_size_is_refused(tmp_path):
    # 3000 px at 300.4 ppi: 253.66 mm; at 300 ppi the raster would measure 254.00 mm.
    arr = np.zeros((40, 3000, 3), np.uint8)
    tif = write_tiff(tmp_path / "n.tif", arr, ppi=300.4)
    with pcl3gui.TiffRaster(tif) as r:
        issues = pcl3gui.raster_issues(job_at(tif, 300.4, 3000, 40), r.info)
    assert any("not a whole number" in i and "254.00" in i for i in issues), issues


def test_non_whole_resolution_within_the_size_tolerance_is_sent(tmp_path):
    # 300 px at 300.4 ppi: 25.366 mm against 25.400 mm at 300 ppi, within 0.1 mm.
    tif = write_tiff(tmp_path / "n.tif", golden_image(), ppi=300.4)
    with pcl3gui.TiffRaster(tif) as r:
        assert pcl3gui.raster_issues(job_at(tif, 300.4), r.info) == []


def test_requested_size_checked_at_the_files_resolution(tmp_path):
    tif = write_tiff(tmp_path / "a.tif", golden_image(), ppi=300)
    job = job_at(tif, 300)
    job.image_w_mm += 1.0
    with pcl3gui.TiffRaster(tif) as r:
        issues = pcl3gui.raster_issues(job, r.info)
    assert any("differs from the raster at 300 ppi" in i for i in issues), issues
    with pytest.raises(Z9GeometryError):
        build(job, tmp_path / "out.prn")
    assert not list(tmp_path.glob("out.prn*"))


def test_rotated_job_uses_the_rotated_size(tmp_path):
    tif = write_tiff(tmp_path / "a.tif", golden_image(), ppi=1200)
    job = make_job(tif, 300, 250, orientation=90, image_w_mm=250 / 1200 * 25.4,
                   image_h_mm=300 / 1200 * 25.4)
    with pcl3gui.TiffRaster(tif) as r:
        assert pcl3gui.raster_issues(job, r.info) == []


# ─── the stream at other resolutions ──────────────────────────────────────

@pytest.mark.parametrize("ppi", [150, 300, 1200, 2400])
@pytest.mark.parametrize("orientation", [0, 90])
def test_build_and_verify_at_the_files_resolution(tmp_path, ppi, orientation):
    # Tiled up so the print stays above PrintJob's 10 mm minimum at high resolutions.
    k = math.ceil(12 / 25.4 * ppi / 250)
    img = np.ascontiguousarray(np.tile(golden_image(), (k, k, 1)))
    h, w = img.shape[:2]
    tif = write_tiff(tmp_path / "g.tif", img, ppi=ppi, rowsperstrip=37)
    wo, ho = (h, w) if orientation else (w, h)
    job = make_job(tif, w, h, orientation=orientation,
                   image_w_mm=wo / ppi * 25.4, image_h_mm=ho / ppi * 25.4)
    job.validate()
    b = build(job, tmp_path / "g.prn")
    assert b.ppi == ppi
    data = b.prn_path.read_bytes()
    r = ppi.to_bytes(2, "big")
    assert bytes([0x06, 0x1F, 0x00, 0x01]) + r + r + bytes([0x0C, 0x01, 0x20, 0x01]) in data
    assert b"\x1b&u%dD" % ppi in data
    assert data.count(b"\x1b&u") == 1 and b"RESOLUTION" not in data
    pcl3gui.verify_prn(b)
    np.testing.assert_array_equal(decoded(b.prn_path), expected_rows(img, orientation))


def test_crd_bytes_at_1200_match_hp():
    # Note 185b: HP's PCL3_TAOS packer writes 061f0001 04b004b0 0c012001 at 1200 ppi.
    assert pcl3gui.crd(1200).hex() == "061f000104b004b00c012001"
    assert pcl3gui.crd(300).hex() == "061f0001012c012c0c012001"


def test_verify_refuses_a_unit_other_than_the_built_resolution(tmp_path):
    tif = write_tiff(tmp_path / "g.tif", golden_image(), ppi=300)
    b = build(job_at(tif, 300), tmp_path / "g.prn")
    b.ppi = 600
    with pytest.raises(Z9PrintError, match="unit 300 instead of 600"):
        pcl3gui.verify_prn(b)


def test_600_header_and_pcl_part_unchanged(tmp_path):
    """The reference case keeps exactly the stream it had (fingerprints in test_pcl3gui)."""
    tif = write_tiff(tmp_path / "g.tif", golden_image())
    b = build(make_job(tif, 300, 250), tmp_path / "g.prn")
    assert b.ppi == 600
    assert pcl3gui.raster_start(300) == pcl3gui.raster_start(300, 600)


# ─── qualification ────────────────────────────────────────────────────────

Z9 = printer_model.FAMILY_Z9


@pytest.mark.parametrize("ppi,md,ref", [
    (600, "OFF", "notes 181-183, 193"),
    (600, "ON", "note 194 §11 (E1b)"),
    (300, "OFF", "note 194 §11 (E1a)"),
    (1200, "ON", "note 194 §11 (E1c)"),
])
def test_the_four_qualified_combinations(ppi, md, ref):
    run = pcl3gui.qualification(Z9, ppi, "HIGH", md, media_source="MANUALFEED")
    assert run is not None and run.reference == ref
    assert run.printer == "HP DesignJet Z9 24in" and run.firmware == "JGR9_09_26_06.1"
    assert run.media == "Canson Photolustre RC" and run.media_source == "MANUALFEED"
    assert run.recorded_mode == ("fast1200dpi" if ppi == 1200 else "fast600dpi")
    assert run.passes == (16 if md == "ON" else 12)


@pytest.mark.parametrize("family,ppi,quality,md,ep", [
    (Z9, 300, "HIGH", "ON", "OFF"),
    (Z9, 1200, "HIGH", "OFF", "OFF"),
    (Z9, 150, "HIGH", "OFF", "OFF"),
    (Z9, 600, "DRAFT", "OFF", "OFF"),
    (Z9, 600, "HIGH", "OFF", "ON"),
    (printer_model.FAMILY_Z9_PRO, 600, "HIGH", "OFF", "OFF"),
    (None, 600, "HIGH", "OFF", "OFF"),
])
def test_neighbours_are_not_qualified(family, ppi, quality, md, ep):
    assert pcl3gui.qualification(family, ppi, quality, md, ep, media_source="MANUALFEED") is None


@pytest.mark.parametrize("ppi,md", [(600, "OFF"), (300, "OFF"), (1200, "ON")])
def test_a_roll_job_is_never_announced_as_printed_by_a_sheet(ppi, md):
    """Printed on the manual feed only: on the roll, whose page, cut and transport differ, the
    same selectors are not qualified (lot 186, note 196)."""
    assert pcl3gui.qualification(Z9, ppi, "HIGH", md, media_source="MANUALFEED") is not None
    assert pcl3gui.qualification(Z9, ppi, "HIGH", md, media_source="ROLL") is None
    run, msg = pcl3gui.qualification_notice(_job(md=md, source="ROLL"), Z9, ppi)
    assert run is None and "already printed" not in msg and "not qualified" in msg


def test_the_roll_prints_of_2_december_qualify_their_own_combinations():
    """600 HIGH Max Detail on the roll: the photograph and the strip (Photolustre RC); 600
    HIGH with extra passes: the poster (a custom coated paper, named generically). Each
    by a roll print, never by the sheet's."""
    runs = pcl3gui.qualifications(Z9, 600, "HIGH", "ON", media_source="ROLL")
    assert [(r.max_width_px, r.max_rows, r.max_row_bytes) for r in runs] \
        == [(5669, 3784, 16938), (13819, 402, 82)]
    assert {(r.media, r.media_source, r.recorded_mode, r.passes, r.date) for r in runs} \
        == {("Canson Photolustre RC", "ROLL", "fast600dpi", 16, "2026-12-02")}
    assert [r.gloss for r in runs] == ["FULLPAGE", "OFF"]
    poster = pcl3gui.qualifications(Z9, 600, "HIGH", "OFF", "ON", media_source="ROLL")
    assert [(r.max_width_px, r.max_rows, r.max_row_bytes, r.recorded_mode, r.passes)
            for r in poster] == [(14034, 19866, 15723, "fast600dpi", 8)]
    assert poster[0].media == "custom coated paper (profile made by the printer)"
    run, msg = pcl3gui.qualification_notice(_job(md="ON", source="ROLL"), Z9, 600)
    assert run is runs[0] and "already printed" in msg
    # extra passes without Max Detail: printed on the roll only, not on a sheet
    assert pcl3gui.qualification(Z9, 600, "HIGH", "OFF", "ON", media_source="MANUALFEED") is None


def test_observations_are_never_merged_into_a_size_never_printed():
    """The strip is wide and short, the photograph narrow and long: a raster as wide as one and
    as long as the other was never printed, so it is not covered."""
    runs = pcl3gui.qualifications(Z9, 600, "HIGH", "ON", media_source="ROLL")
    job = _job(md="ON", source="ROLL")
    assert pcl3gui.raster_reserves(job, runs, 5669, 3784) == []
    # the strip's own size: covered as a size; its rows (82 bytes) were nearly blank, so the
    # estimate for a photograph that wide still says so
    r = pcl3gui.raster_reserves(job, runs, 13819, 402)
    assert [x["code"] for x in r] == ["rows"] and r[0]["wider"] is False
    r = pcl3gui.raster_reserves(job, runs, 13819, 3784)
    assert [x["code"] for x in r] == ["size", "rows"]
    assert r[0]["printed_rasters"] == [[5669, 3784], [13819, 402]]
    assert "5669 x 3784 px and 13819 x 402 px, each on its own" in r[0]["text"]
    # one run given alone keeps its own wording
    one = pcl3gui.raster_reserves(job, runs[0], 6000, 100)
    assert one[0]["printed_rasters"] == [[5669, 3784]] and "up to 5669 x 3784 px" in one[0]["text"]


def test_the_paper_source_has_no_default():
    with pytest.raises(TypeError):
        pcl3gui.qualification(Z9, 600, "HIGH", "OFF")


def _job(quality="HIGH", md="OFF", ep="OFF", source="MANUALFEED"):
    from types import SimpleNamespace
    return SimpleNamespace(quality=quality, max_detail=md, extra_passes=ep, media_source=source)


def test_notice_qualified_names_the_run():
    run, msg = pcl3gui.qualification_notice(_job(md="ON"), Z9, 1200)
    assert run is not None
    assert "raster sent at 1200 ppi, not resampled" in msg and "Canson Photolustre RC" in msg
    assert "not qualified" not in msg


def test_notice_not_qualified_is_one_message():
    run, msg = pcl3gui.qualification_notice(_job(), Z9, 150)
    assert run is None
    assert "Combination not qualified" in msg and "never printed on a Z9" in msg
    assert "finer than the rendering" not in msg


@pytest.mark.parametrize("ppi,md", [(1200, "OFF"), (2400, "ON")])
def test_notice_raster_finer_than_the_declared_rendering(ppi, md):
    run, msg = pcl3gui.qualification_notice(_job(md=md), Z9, ppi)
    assert run is None and "finer than the rendering the printer declares" in msg


# ─── Max Detail, independent of the resolution (C3) ───────────────────────

@pytest.mark.parametrize("ppi", [300, 600, 1200])
def test_max_detail_on_is_built_at_any_resolution(tmp_path, ppi):
    k = math.ceil(12 / 25.4 * ppi / 250)
    img = np.ascontiguousarray(np.tile(golden_image(), (k, k, 1)))
    h, w = img.shape[:2]
    tif = write_tiff(tmp_path / "g.tif", img, ppi=ppi)
    job = job_at(tif, ppi, w, h, max_detail="ON")
    job.validate()
    assert pcl3gui.static_issues(job) == []
    b = build(job, tmp_path / "g.prn")
    assert b"@PJL SET MAXDETAIL = ON\n" in b.header
    assert b"EXTRAPASSES" not in b.header
    pcl3gui.verify_prn(b)


# ─── cost of a job (C4) ───────────────────────────────────────────────────

def _info(w, h, bits=8, samples=3) -> RasterInfo:
    return RasterInfo(width=w, height=h, bits=bits, samples=samples, photometric=2,
                      compression=1, xppi=600, yppi=600, unit=2)


def test_job_cost_sizes_are_bounds_and_volumes():
    c = pcl3gui.job_cost(_info(6000, 4000, bits=16), 0, "round")
    assert c["pixels"] == 24_000_000
    assert c["source_bytes"] == 24_000_000 * 6
    assert c["raster_bytes"] == 24_000_000 * 3
    assert c["prn_max_bytes"] == pcl3gui.estimate_prn_bytes(6000, 4000) > c["raster_bytes"]
    assert c["temp_disk_bytes"] == pcl3gui.disk_need(6000, 4000, 0)
    assert c["send_max_s"] == round(c["prn_max_bytes"] / pcl3gui.EST_SEND_BYTES_S)


def test_job_cost_time_follows_the_quantiser_and_the_depth():
    i16 = _info(60000, 40000, bits=16)      # 2400 Mpx: the methods' differences show
    t = {m: pcl3gui.job_cost(i16, 0, m)["prepare_s"]
         for m in ("round", "bluenoise", "bluenoise_tri", "ostromoukhov")}
    assert t["round"] < t["bluenoise"] < t["bluenoise_tri"] < t["ostromoukhov"]
    # an 8-bit source is not quantised: the method does not matter
    i8 = _info(60000, 40000, bits=8)
    assert pcl3gui.job_cost(i8, 0, "ostromoukhov")["prepare_s"] == \
        pcl3gui.job_cost(i8, 0, "round")["prepare_s"] < t["round"]
    # a rotation adds the pass through the temporary raster
    assert pcl3gui.job_cost(i8, 90, "round")["prepare_s"] > pcl3gui.job_cost(i8, 0, "round")["prepare_s"]
    assert pcl3gui.job_cost(i8, 90, "round")["temp_disk_bytes"] > pcl3gui.job_cost(i8, 0, "round")["temp_disk_bytes"]


@pytest.mark.parametrize("w_mm,h_mm,ppi,notes", [
    (200, 300, 1200, []),                                         # 20 x 30 cm at 1200: 134 Mpx
    (610, 600, 600, []),                                          # 204 Mpx, PRN <= 0.63 GB
    (610, 1000, 600, ["long_transmission"]),                      # 340 Mpx, PRN <= 1.05 GB
    (420, 594, 1200, ["long_preparation", "long_transmission"]),  # A2 at 1200: 557 Mpx
    (1000, 1500, 600, ["long_preparation", "long_transmission"]), # 100 x 150 cm at 600
])
def test_cost_notes_depend_on_the_job_not_the_resolution(w_mm, h_mm, ppi, notes):
    w, h = round(w_mm / 25.4 * ppi), round(h_mm / 25.4 * ppi)
    assert pcl3gui.cost_notes(pcl3gui.job_cost(_info(w, h), 0, "round")) == notes


# ─── qualities and extra passes (C7) ──────────────────────────────────────

@pytest.mark.parametrize("quality,pjl", [("HIGH", "HIGH"), ("FAST", "DRAFT"), ("NORMAL", "NORMAL")])
def test_pjl_quality(tmp_path, quality, pjl):
    tif = write_tiff(tmp_path / "g.tif", golden_image())
    job = make_job(tif, 300, 250, quality=quality)
    job.validate()
    head = pcl3gui.build_pjl_header(job, {**_GEOM, }, username="u", timestamp="t",
                                    job_uuid="x", job_name="n").decode()
    assert f"@PJL SET PRINTQUALITY = {pjl}\n" in head
    assert head.count("PRINTQUALITY") == 1 and "EXTRAPASSES" not in head


_GEOM = dict(paperwidth=1, paperlength=1, topmargin=1, leftmargin=1, bottommargin_pjl=1,
             rightmargin=1, etm=0, elm=0, erm=0, ebm=1, ew=1, el=1)


def test_extra_passes_written_only_when_on_in_its_place(tmp_path):
    tif = write_tiff(tmp_path / "g.tif", golden_image())
    off = make_job(tif, 300, 250)
    on = make_job(tif, 300, 250, extra_passes="ON")
    on.validate()
    h_off = pcl3gui.build_pjl_header(off, _GEOM, username="u", timestamp="t", job_uuid="x",
                                     job_name="n").decode().splitlines()
    h_on = pcl3gui.build_pjl_header(on, _GEOM, username="u", timestamp="t", job_uuid="x",
                                    job_name="n").decode().splitlines()
    i = h_on.index("@PJL SET EXTRAPASSES = ON")
    assert h_on[i - 1] == "@PJL SET EMULATEDPRINTER = NONE"
    assert h_on[i + 1].startswith("@PJL SET GLOSSENHANCER")
    assert h_on[:i] + h_on[i + 1:] == h_off


def test_extra_passes_value_checked(tmp_path):
    tif = write_tiff(tmp_path / "g.tif", golden_image())
    job = make_job(tif, 300, 250, extra_passes="MAYBE")
    assert any("invalid extra_passes" in i for i in pcl3gui.static_issues(job))
    with pytest.raises(Z9GeometryError):
        job.validate()


def test_fast_and_extra_passes_build_and_verify(tmp_path):
    tif = write_tiff(tmp_path / "g.tif", golden_image())
    job = make_job(tif, 300, 250, quality="FAST", extra_passes="ON")
    job.validate()
    b = build(job, tmp_path / "g.prn")
    assert b"@PJL SET PRINTQUALITY = DRAFT\n" in b.header and b"@PJL SET EXTRAPASSES = ON\n" in b.header
    pcl3gui.verify_prn(b)


@pytest.mark.parametrize("quality,ep,needle", [
    ("FAST", "OFF", "quality FAST, Max Detail OFF)"),
    ("HIGH", "ON", "Max Detail OFF, extra passes)"),
])
def test_notice_for_fast_and_extra_passes(quality, ep, needle):
    run, msg = pcl3gui.qualification_notice(_job(quality=quality, ep=ep), Z9, 600)
    assert run is None and needle in msg


# ─── no physical unit (ResolutionUnit 1), whatever the value ──────────────

@pytest.mark.parametrize("ppi", [72, 300, 600, 1200])
def test_unitless_resolution_never_becomes_a_physical_one(tmp_path, ppi):
    """PCL3GUI never infers a unit from the number: without ResolutionUnit inch or cm,
    the print size is undefined and the raster is refused, even at a familiar value."""
    tif = write_tiff(tmp_path / "u.tif", golden_image(), ppi=ppi, unit="NONE")
    with pcl3gui.TiffRaster(tif) as r:
        assert r.info.unit == 1 and r.info.xppi is None and r.info.yppi is None
        resolved, issues = pcl3gui.raster_resolution(r.info)
        assert resolved is None
        assert issues == ["the TIFF has no physical resolution unit: its print size is undefined"]
        assert pcl3gui.raster_issues(job_at(tif, ppi), r.info) == issues
    with pytest.raises(Z9GeometryError, match="no physical resolution unit"):
        build(job_at(tif, ppi), tmp_path / "u.prn")


def test_unitless_300_ppi_on_both_paths(monkeypatch, tmp_path):
    """The PDF path keeps its historical reading of a unit-less value as inches (not
    changed by lot 187); the PCL3GUI path refuses the same file, with the reason."""
    from webapp.backend.tests.test_pcl3gui_webapp import _fake_z9
    from fastapi.testclient import TestClient
    from webapp.backend.main import app
    from webapp.backend.routes.status import get_z9
    from webapp.backend.services import file_storage
    monkeypatch.setattr("webapp.backend.services.file_storage.ROOT", tmp_path / "storage")
    fid, d = file_storage.new_storage()
    write_tiff(d / "source.tif", golden_image(), ppi=300, unit="NONE")
    app.state.capabilities_cache, app.state.printmodes_cache, app.state.paper_icc_cache = {}, {}, {}
    app.dependency_overrides[get_z9] = lambda: _fake_z9()
    try:
        c = TestClient(app)
        pdf = c.post("/api/print/preview", json={"file_id": fid, "params": {}}).json()
        raster = c.post("/api/print/preview", json={"file_id": fid, "params": {"pdl": "PCL3GUI"}}).json()
    finally:
        app.dependency_overrides.clear()
    assert pdf["can_print"] is True
    assert raster["can_print"] is False and raster["pcl3gui"]["status"] == "incompatible"
    assert any("no physical resolution unit" in m for m in raster["blocking_issues"])


# ─── self-test of the raster path, run by the packaging checks ────────────

def test_selftest_gives_the_recorded_bytes():
    r = pcl3gui.selftest()
    assert r["ok"] is True and set(r["combinations"]) == {"300", "600", "1200", "roll-600"}
    for ppi, md in pcl3gui.SELFTEST_COMBINATIONS:
        c = r["combinations"][str(ppi)]
        assert (c["ppi"], c["max_detail"], c["error"]) == (ppi, md, "")
        assert all(c["checks"].values()), c["checks"]
        assert c["prn_sha256"] == pcl3gui.SELFTEST_PRN_SHA256[ppi]


def test_the_sheet_cases_of_the_selftest_are_unchanged():
    """Lot 186 adds a roll case; the three sheet cases and their bytes stay those of lot 187
    (qualified in the packages, note 195 §19)."""
    assert pcl3gui.SELFTEST_COMBINATIONS == ((300, "OFF"), (600, "ON"), (1200, "ON"))
    assert {k: v[:8] for k, v in pcl3gui.SELFTEST_PRN_SHA256.items()} == \
        {300: "8365c8b4", 600: "57bf5a48", 1200: "55c06dc5"}


def test_selftest_roll_case():
    """Z9 base model, roll, 600 HIGH Max Detail, image 20 mm from the left and 7.5 mm from
    the top: the page worked out by hand, the roll accepted and announced by a roll print
    (2/12), never by the sheet's, the raster decoded back. Same bytes as before."""
    c = pcl3gui.selftest()["combinations"]["roll-600"]
    assert c["ok"] is True and c["error"] == "", c
    assert set(c["checks"]) == {
        "accepted_on_the_roll", "announced_by_a_roll_print", "header", "paper_source",
        "margins", "page_geometry", "page_length", "raster_configuration", "decoded_raster",
        "prn_bytes"}
    assert (c["ppi"], c["quality"], c["max_detail"], c["media_source"]) == (600, "HIGH", "ON", "ROLL")
    assert c["offset_mm"] == [20.0, 7.5] and c["prn_sha256"] == pcl3gui.SELFTEST_ROLL_PRN_SHA256
    assert c["pjl"] == pcl3gui.SELFTEST_ROLL_PJL
    assert c["pjl"]["PAPERLENGTH"] == "655" and c["pjl"]["MEDIASOURCE"] == "ROLL"
    assert "nothing about the physical print" in c["scope"]


def test_selftest_roll_case_detects_a_changed_page(monkeypatch):
    monkeypatch.setitem(pcl3gui.SELFTEST_ROLL_PJL, "PAPERLENGTH", "1000")
    monkeypatch.setitem(pcl3gui.SELFTEST_ROLL_PJL, "LEFTMARGIN", "0")
    r = pcl3gui.selftest()
    c = r["combinations"]["roll-600"]
    assert r["ok"] is False and c["ok"] is False
    assert c["checks"]["page_length"] is False and c["checks"]["margins"] is False
    assert c["checks"]["decoded_raster"] and c["checks"]["prn_bytes"]
    assert all(r["combinations"][k]["ok"] for k in ("300", "600", "1200"))


def test_selftest_roll_case_fails_without_a_roll_print(monkeypatch):
    """Should the roll prints leave the table, the roll would only have the sheet's print:
    the check fails rather than announce the sheet's."""
    monkeypatch.setattr(pcl3gui, "QUALIFIED_RUNS",
                        tuple(r for r in pcl3gui.QUALIFIED_RUNS if r.media_source != "ROLL"))
    c = pcl3gui.selftest()["combinations"]["roll-600"]
    assert c["ok"] is False and c["checks"]["announced_by_a_roll_print"] is False
    assert c["prn_sha256"] == pcl3gui.SELFTEST_ROLL_PRN_SHA256


def test_selftest_detects_a_changed_stream(monkeypatch):
    monkeypatch.setitem(pcl3gui.SELFTEST_PRN_SHA256, 600, "0" * 64)
    r = pcl3gui.selftest()
    assert r["ok"] is False
    assert r["combinations"]["600"]["checks"]["prn_bytes"] is False
    assert r["combinations"]["300"]["ok"] and r["combinations"]["1200"]["ok"]
    assert r["combinations"]["roll-600"]["ok"]


def test_selftest_reports_an_error_instead_of_raising(monkeypatch):
    def broken(*_a, **_k):
        raise RuntimeError("encoder broken")
    monkeypatch.setattr(pcl3gui, "encode_row", broken)
    r = pcl3gui.selftest()
    assert r["ok"] is False and all("encoder broken" in c["error"] for c in r["combinations"].values())


def test_selftest_route(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from webapp.backend.main import app
    monkeypatch.setenv("FREEGLAZ_WORK_DIR", str(tmp_path / "work"))
    r = TestClient(app).get("/api/print/raster-selftest")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert {k: v["prn_sha256"] for k, v in r.json()["combinations"].items()} == \
        {**{str(k): v for k, v in pcl3gui.SELFTEST_PRN_SHA256.items()},
         "roll-600": pcl3gui.SELFTEST_ROLL_PRN_SHA256}



def test_same_paper_by_name_not_by_key():
    run = pcl3gui.qualification(Z9, 300, "HIGH", "OFF", media_source="MANUALFEED")
    assert not hasattr(run, "media_id")
    assert pcl3gui.same_paper(run, "Canson Photolustre RC")
    assert pcl3gui.same_paper(run, "  canson photolustre rc ")
    assert not pcl3gui.same_paper(run, "Canson Baryta Prestige")
    assert not pcl3gui.same_paper(run, None) and not pcl3gui.same_paper(run, "")


# ─── reach of a qualification: raster size and row length (lot 186, note 196) ──

def _run(ppi, md):
    return pcl3gui.qualification(Z9, ppi, "HIGH", md, media_source="MANUALFEED")


@pytest.mark.parametrize("ppi,md,w,h,rows_bytes", [
    (600, "OFF", 4488, 6141, 12698),       # 30/11 (the 28/11 photographs were smaller)
    (600, "ON", 4488, 1890, 10128),        # E1b
    (300, "OFF", 2244, 945, 5104),         # E1a
    (1200, "ON", 8976, 3780, 20192),       # E1c
])
def test_each_qualification_states_the_largest_raster_printed(ppi, md, w, h, rows_bytes):
    run = _run(ppi, md)
    assert (run.max_width_px, run.max_rows, run.max_row_bytes) == (w, h, rows_bytes)
    assert run.as_dict()["max_width_px"] == w


def test_experience_limits_are_the_largest_printed():
    assert pcl3gui.WIDEST_RASTER_PRINTED_PX == 14034      # the A1 poster of 2/12
    assert pcl3gui.LONGEST_ROW_RECEIVED_BYTES == 20192
    assert pcl3gui.PJL_PAPERLENGTH_DOCUMENTED_MAX == 432000


def test_within_the_printed_size_there_is_no_size_reserve():
    assert pcl3gui.raster_reserves(_job(), _run(600, "OFF"), 4488, 6141) == []
    # E1c's own size: covered as a size, but its 20192-byte rows came from a test chart; a
    # photograph as wide may encode longer rows, so the row reserve stays (estimate only).
    r = pcl3gui.raster_reserves(_job(), _run(1200, "ON"), 8976, 3780, page_length=432000)
    assert [x["code"] for x in r] == ["rows"] and r[0]["wider"] is False
    assert r[0]["row_bytes_estimate"] == pcl3gui.row_bytes_estimate(8976) > 20192


def test_a_larger_raster_is_not_covered_by_the_qualification():
    """Qualified selectors are not a qualification of every size: the notice says so."""
    r = pcl3gui.raster_reserves(_job(), _run(600, "OFF"), 4489, 100)
    assert [x["code"] for x in r] == ["size"]
    assert (r[0]["printed_width_px"], r[0]["printed_rows"], r[0]["width_px"]) == (4488, 6141, 4489)
    assert [x["code"] for x in pcl3gui.raster_reserves(_job(), _run(600, "OFF"), 100, 6142)] \
        == ["size"]


def test_rows_wider_than_any_printed_are_said_not_refused():
    r = pcl3gui.raster_reserves(_job(), None, 14173, 100)
    assert [x["code"] for x in r] == ["rows"] and r[0]["wider"] is True
    assert r[0]["row_bytes_estimate"] == pcl3gui.row_bytes_estimate(14173) > 32767
    assert r[0]["longest_row_received"] == 20192 and "20192 bytes" in r[0]["text"]
    assert "wider than any raster freeglaz has printed (14034 px)" in r[0]["text"]
    assert "estimate made before encoding" in r[0]["text"]
    assert "measured when the PRN is built" in r[0]["text"]
    assert [x["code"] for x in pcl3gui.raster_reserves(_job(), _run(1200, "ON"), 9000, 100)] \
        == ["size", "rows"]
    r = pcl3gui.raster_reserves(_job(), None, 14035, 100)
    assert r[0]["wider"] is True and pcl3gui.raster_reserves(_job(), None, 14034, 100)[0]["wider"] is False


def test_width_and_row_length_are_kept_apart():
    """A raster no wider than the widest printed (14034 px) can still have rows longer than
    the longest received (20192 bytes): the encoded length depends on the content. The
    preview only has the estimate; the length is measured when the PRN is built."""
    r = pcl3gui.raster_reserves(_job(), None, 7000, 100)
    assert [x["code"] for x in r] == ["rows"] and r[0]["wider"] is False
    assert r[0]["row_bytes_estimate"] == 21700 and "wider" not in r[0]["text"]
    assert "Rows of 7000 px: up to about 21700 bytes each" in r[0]["text"]
    # The estimate is an upper one: under 20192 bytes there is nothing to say.
    assert pcl3gui.row_bytes_estimate(6513) <= 20192 < pcl3gui.row_bytes_estimate(6514)
    assert pcl3gui.raster_reserves(_job(), None, 6513, 100) == []
    assert [x["code"] for x in pcl3gui.raster_reserves(_job(), None, 6514, 100)] == ["rows"]


def _encoded_length(cur, seed, cache):
    rb = b"".join(v.to_bytes(3, "big") for v in cur)
    return len(pcl3gui.encode_row(cur, seed, cache, rb)[0])


def test_the_estimate_is_above_every_row_encoded():
    """row_bytes_estimate bounds the encoder from 20 px on, on the content that makes it write
    the most (new pixels only: 3 bytes each, a command byte, a count byte every 255 pixels)
    and on mixes of seed copies, runs and new pixels (freeglaz note 196 §16)."""
    import random
    rng = random.Random(186)
    new = lambda: rng.getrandbits(24) | 1   # never white: no free cache hit
    for w in (20, 21, 63, 255, 263, 1000, 6513, 6514, 8976):
        seed = [new() for _ in range(w)]
        noise = [new() for _ in range(w)]
        assert _encoded_length(noise, seed, pcl3gui.WHITE) == 3 * w + 2 + (w - 8) // 255
        for _ in range(40 if w < 2000 else 5):
            ps, pr = rng.random() * 0.3, rng.random() * 0.3
            cur = []
            while len(cur) < w:
                x = rng.random()
                cur.append(seed[len(cur)] if x < ps else cur[-1] if (x < ps + pr and cur)
                           else new())
            assert _encoded_length(cur, seed, rng.choice([pcl3gui.WHITE, cur[0]])) \
                <= pcl3gui.row_bytes_estimate(w)


def test_a_page_beyond_the_documented_pjl_range_gets_a_notice_not_a_refusal():
    """D2: the 0-432000 range is HP's documentation of earlier DesignJets (2003), not a
    limit established on the Z9."""
    r = pcl3gui.raster_reserves(_job(), None, 100, 100, page_length=432001)
    assert [x["code"] for x in r] == ["page_length"] and "15.24 m" in r[0]["text"]
    assert pcl3gui.raster_reserves(_job(), None, 100, 100, page_length=None) == []


def test_reserves_join_the_one_notice():
    reserves = pcl3gui.raster_reserves(_job(md="ON"), _run(1200, "ON"), 9000, 100,
                                       page_length=500000)
    run, msg = pcl3gui.qualification_notice(_job(md="ON"), Z9, 1200, reserves=reserves)
    assert run is not None and "already printed" in msg
    assert all(x["text"] in msg for x in reserves) and msg.count("PCL3GUI (experimental") == 1
    run, msg = pcl3gui.qualification_notice(_job(), Z9, 150, reserves=reserves[1:])
    assert run is None and "not qualified" in msg and reserves[1]["text"] in msg


def test_the_longest_row_is_measured_when_built(tmp_path):
    import re
    tif = write_tiff(tmp_path / "g.tif", golden_image())
    job = make_job(tif, 300, 250)
    b = build(job, tmp_path / "g.prn")
    lengths = [int(n) for n in re.findall(rb"\x1b\*b(\d+)W", b.prn_path.read_bytes())]
    assert len(lengths) == 250 and b.max_row_bytes == max(lengths) > 0
