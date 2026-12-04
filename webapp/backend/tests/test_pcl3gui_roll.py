"""PCL3GUI on the roll of the Z9 base model (lot 186, freeglaz note 196).

The roll is generated, not qualified: nothing was printed on a roll on this path. The page
is the PDF path's (``pjl_geometry``), cut at its end as in HP Click's roll jobs; only three
PJL values differ from a sheet (MEDIASOURCE, BOTTOMMARGIN, PAPERLENGTH), the raster is the
same. The Z9 Pro, its second roll and the ``z9pro_roll`` layout stay refused. Nothing
reaches a printer.
"""
from __future__ import annotations

import random
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from lib.z9_client import pcl3gui, printer_model
from lib.z9_client.printing import (
    MECHANICAL_MARGINS_MM, PJL_PER_MM, PrintJob, mm_to_pjl, pjl_geometry,
)
from lib.z9_client.exceptions import Z9GeometryError
from webapp.backend.tests.test_pcl3gui import (
    IDENT, PAPER, build, decoded, expected_rows, golden_image, make_job, write_tiff,
)

Z9 = printer_model.FAMILY_Z9
ROLL_24 = 609.6


def roll_job(tif: Path, w_px: int, h_px: int, *, offset=(5.0, 5.0), ppi=600, roll=ROLL_24,
             orientation=0, **kw) -> PrintJob:
    """An economical roll job as the webapp builds it: page = top + image + 5 mm."""
    wo, ho = (h_px, w_px) if orientation in (90, 270) else (w_px, h_px)
    w_mm, h_mm = wo / ppi * 25.4, ho / ppi * 25.4
    return make_job(tif, w_px, h_px, media_source="ROLL", sheet_w_mm=roll,
                    sheet_h_mm=offset[1] + h_mm + MECHANICAL_MARGINS_MM["ROLL"]["bottom"],
                    image_w_mm=w_mm, image_h_mm=h_mm, offset=offset,
                    orientation=orientation, **kw)


def settings(text: str) -> dict:
    """``@PJL SET`` values of a header, one per key (JOBATTR left out)."""
    return {k: v[0] for k, v in pcl3gui.parse_pjl(text)[0].items() if k != "JOBATTR"}


def pjl(prn: bytes) -> dict:
    return settings(prn[:prn.index(b"ENTER LANGUAGE")].decode("latin-1")
                    + "@PJL ENTER LANGUAGE=PCL3GUI\n")


# ─── accepted on the Z9 base model, still refused elsewhere ───────────────

def test_a_roll_job_passes_the_checks(tmp_path):
    tif = write_tiff(tmp_path / "g.tif", golden_image())
    job = roll_job(tif, 300, 250)
    job.validate()
    assert pcl3gui.static_issues(job) == []


def test_a_source_not_printed_on_is_refused():
    job = SimpleNamespace(tiff_path="x.tif", media_source="ROLL2", page_layout="paperwidth",
                          quality="HIGH", extra_passes="OFF", rendermode="COLOR", copies=1)
    assert any("not on ROLL2" in m for m in pcl3gui.static_issues(job))


def test_the_z9pro_roll_layout_stays_refused(tmp_path):
    tif = write_tiff(tmp_path / "g.tif", golden_image())
    job = roll_job(tif, 300, 250, page_layout="z9pro_roll")
    assert any("page layout 'z9pro_roll'" in m for m in pcl3gui.static_issues(job))
    with pytest.raises(Z9GeometryError):
        job.validate()


# ─── PJL: the PDF path's page, HP Click's roll conventions ────────────────

# HP Click 4.7.28 on our Z9, roll, GE ON (May 2026, capture PJL_ROLL_GEON, freeglaz note 196
# §2.2): its job settings, identity and media key left out. Its raster was the 2717 x 2717 px
# image padded with white to 4488 px; freeglaz sends the image alone (strategy H).
HP_CLICK_ROLL = {
    "COPIES": "1", "CUTTER": "ON", "JOBSOURCE": "APPLICATION", "MATCHEXACTMEDIA": "OFF",
    "MISMATCHACTION": "HOLD", "PRINTINGORDER": "DIRECT", "PAPERWIDTH": "5669",
    "PAPERLENGTH": "3544", "TOPMARGIN": "142", "LEFTMARGIN": "142", "BOTTOMMARGIN": "142",
    "RIGHTMARGIN": "142", "COLORSPACE": "DEVICECALIBRATED", "CROPMARKS": "OFF",
    "DRYTIME": "NORMAL", "ECONOMODE": "OFF", "EFFECTIVEBOTTOMMARGIN": "141",
    "EFFECTIVELEFTMARGIN": "141", "EFFECTIVELENGTH": "3261", "EFFECTIVERIGHTMARGIN": "141",
    "EFFECTIVETOPMARGIN": "141", "EFFECTIVEWIDTH": "3261", "EMULATEDPRINTER": "NONE",
    "GLOSSENHANCER": "FULLPAGE", "MARGINLAYOUT": "STANDARD", "MARGINS": "NORMAL",
    "MAXDETAIL": "OFF", "MEDIASOURCE": "ROLL", "NESTMODE": "OFF", "PAGECOPIES": "1",
    "PRINTAREA": "FULLSIZE", "PRINTQUALITY": "HIGH", "RENDERINTENT": "PERCEPTUAL",
    "RENDERMODE": "COLOR", "RET": "ON", "STARTPRINTING": "IMMEDIATELY",
    "UNIDIRECTIONAL": "OFF", "YCUTTER": "OFF", "GLVERSION": "1.0",
}
# The only differences, all known (note 196 §2.2): no white padding (page = image + margins),
# EFFECTIVE* rounded to nearest (3260.4) where HP Click rounds up, and the effective bottom
# margin equal to the bottom margin, as the PDF path has always sent it on the roll.
KNOWN_DIFFERENCES = {"PAPERWIDTH": "3544", "EFFECTIVEWIDTH": "3260", "EFFECTIVELENGTH": "3260",
                     "EFFECTIVEBOTTOMMARGIN": "142"}


def test_roll_header_follows_hp_click_roll_jobs():
    mm = 2717 / 600 * 25.4
    job = PrintJob(tiff_path=Path("x.tif"), paper_id=PAPER, media_source="ROLL",
                   sheet_w_mm=ROLL_24, sheet_h_mm=5 + mm + 5, image_w_mm=mm, image_h_mm=mm,
                   offset_x_mm=5, offset_y_mm=5, gloss="FULLPAGE", pdl="PCL3GUI")
    ours = settings(pcl3gui.build_pjl_header(job, pjl_geometry(job), **IDENT).decode())
    ours = {k: v for k, v in ours.items() if k not in ("USERNAME", "TIMESTAMP", "MEDIAID",
                                                       "STRINGCODESET")}
    assert set(ours) <= set(HP_CLICK_ROLL)
    differing = {k: ours[k] for k in ours if ours[k] != HP_CLICK_ROLL[k]}
    assert differing == KNOWN_DIFFERENCES
    assert ours["PAPERLENGTH"] == HP_CLICK_ROLL["PAPERLENGTH"]          # the length cut


@pytest.mark.parametrize("offset", [(5, 5), (25, 25), (37.3, 61.9), (5, 500.0)])
def test_the_roll_page_is_the_length_cut(offset):
    """Same values as the PDF path; the page ends 5 mm under the image (BOTTOMMARGIN 142)."""
    mm_w, mm_h = 3539 / 600 * 25.4, 2362 / 600 * 25.4
    job = PrintJob(tiff_path=Path("x.tif"), paper_id=PAPER, media_source="ROLL",
                   sheet_w_mm=ROLL_24, sheet_h_mm=offset[1] + mm_h + 5, image_w_mm=mm_w,
                   image_h_mm=mm_h, offset_x_mm=offset[0], offset_y_mm=offset[1], pdl="PCL3GUI")
    g = pjl_geometry(job)
    assert g["bottommargin_pjl"] == g["ebm"] == 142
    assert g["topmargin"] == mm_to_pjl(offset[1]) and g["leftmargin"] == mm_to_pjl(offset[0])
    assert g["paperlength"] == g["topmargin"] + g["el"] + 142
    assert g["paperwidth"] == g["leftmargin"] + g["ew"] + 142


@pytest.mark.parametrize("ppi", [300, 600, 1200])
def test_the_window_is_the_raster_on_the_roll(ppi):
    """No cropping by the window: it equals the raster to the PJL unit (strategy H)."""
    for w, h in ((2717, 2717), (7087, 501), (14173, 1200)):
        job = PrintJob(tiff_path=Path("x.tif"), paper_id=PAPER, media_source="ROLL",
                       sheet_w_mm=2000.0, sheet_h_mm=10000.0, image_w_mm=w / ppi * 25.4,
                       image_h_mm=h / ppi * 25.4, offset_x_mm=5, offset_y_mm=5, pdl="PCL3GUI")
        g = pjl_geometry(job)
        assert abs(g["ew"] - w * 720 / ppi) <= 0.5 and abs(g["el"] - h * 720 / ppi) <= 0.5


def test_a_page_narrower_than_the_roll_stays_on_the_paper_whatever_the_alignment(tmp_path):
    """Where the Z9 puts a page narrower than the roll is not verified in PCL3GUI (left as on
    sheets and on the PDF path, or centred as on the Z9 Pro). Every roll job validate()
    accepts has a page no wider than the roll: left, centred or right, the page, and the
    raster at the origin of its window, stay on the paper. No cropping, only a shift."""
    tif = tmp_path / "x.tif"
    tif.write_bytes(b"")                                   # validate() checks it exists
    rnd = random.Random(186)
    accepted = 0
    for _ in range(3000):
        roll = rnd.uniform(279.4, 1117.6)                  # 11 to 44 inches
        w, h = rnd.uniform(10.0, 1200.0), rnd.uniform(10.0, 2000.0)
        ox, oy = rnd.uniform(0.0, 700.0), rnd.uniform(0.0, 300.0)
        job = PrintJob(tiff_path=tif, paper_id=PAPER, media_source="ROLL", sheet_w_mm=roll,
                       sheet_h_mm=oy + h + 5, image_w_mm=w, image_h_mm=h, offset_x_mm=ox,
                       offset_y_mm=oy, pdl="PCL3GUI")
        try:
            job.validate()
        except Z9GeometryError:
            continue
        accepted += 1
        g = pjl_geometry(job)
        page = g["paperwidth"] / PJL_PER_MM
        assert page <= roll + 0.05
        for x0 in (0.0, (roll - page) / 2, roll - page):          # left, centred, right
            window_left = x0 + g["leftmargin"] / PJL_PER_MM
            assert x0 >= -0.05 and x0 + page <= roll + 0.05
            assert window_left >= x0 and window_left + g["ew"] / PJL_PER_MM <= roll + 0.05
    assert accepted > 300


# ─── the raster: the same bytes as on a sheet ─────────────────────────────

@pytest.mark.parametrize("orientation,offset,gloss", [
    (0, (5, 5), "FULLPAGE"), (90, (25, 25), "OFF"), (180, (5, 40), "FULLPAGE"),
    (270, (60, 5), "OFF"),
])
def test_roll_prn_decodes_to_the_image(tmp_path, orientation, offset, gloss):
    img = golden_image()
    tif = write_tiff(tmp_path / "g.tif", img)
    job = roll_job(tif, 300, 250, offset=offset, orientation=orientation, gloss=gloss)
    job.validate()
    b = build(job, tmp_path / "roll.prn")
    assert np.array_equal(decoded(b.prn_path), expected_rows(img, orientation))
    head = pjl(b.prn_path.read_bytes())
    g = pjl_geometry(job)
    assert (head["MEDIASOURCE"], head["CUTTER"], head["YCUTTER"], head["GLOSSENHANCER"]) == \
        ("ROLL", "ON", "OFF", gloss)
    assert int(head["PAPERLENGTH"]) == g["paperlength"] and head["BOTTOMMARGIN"] == "142"
    assert (int(head["TOPMARGIN"]), int(head["LEFTMARGIN"])) == (g["topmargin"], g["leftmargin"])


def test_roll_and_sheet_differ_only_by_three_pjl_values(tmp_path):
    tif = write_tiff(tmp_path / "g.tif", golden_image())
    sheet = build(make_job(tif, 300, 250, offset=(5, 5)), tmp_path / "s.prn")
    roll = build(roll_job(tif, 300, 250), tmp_path / "r.prn")
    s, r = sheet.prn_path.read_bytes(), roll.prn_path.read_bytes()
    assert s[s.index(b"ENTER LANGUAGE"):] == r[r.index(b"ENTER LANGUAGE"):]
    assert sheet.raster_sha256 == roll.raster_sha256
    ps, pr = pjl(s), pjl(r)
    assert {k for k in ps if ps[k] != pr[k]} == {"MEDIASOURCE", "BOTTOMMARGIN", "PAPERLENGTH",
                                                  "EFFECTIVEBOTTOMMARGIN"}
    assert (ps["BOTTOMMARGIN"], pr["BOTTOMMARGIN"]) == ("493", "142")


def test_a_long_roll_job_keeps_memory_bounded(tmp_path):
    """Height only lengthens the stream: one band of the source at a time (note 184)."""
    import tracemalloc
    tall = np.ascontiguousarray(np.tile(golden_image(), (24, 1, 1)))      # 6000 rows
    tif = write_tiff(tmp_path / "tall.tif", tall, rowsperstrip=16)
    job = roll_job(tif, 300, tall.shape[0])
    job.validate()
    tracemalloc.start()
    b = build(job, tmp_path / "tall.prn")
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert b.height == 6000 and peak < 16 * 1024 * 1024
    assert np.array_equal(decoded(b.prn_path), expected_rows(tall))


# ─── qualification and notice ─────────────────────────────────────────────

def _job(source="ROLL", md="OFF"):
    return SimpleNamespace(quality="HIGH", max_detail=md, extra_passes="OFF",
                           media_source=source)


def test_a_combination_printed_on_sheets_only_is_not_qualified_on_the_roll():
    run, msg = pcl3gui.qualification_notice(_job(), Z9, 600,
                                            reserves=pcl3gui.raster_reserves(_job(), None, 300, 250))
    assert run is None
    assert "not qualified on this paper source" in msg
    assert "printed on the manual feed (notes 181-183, 193), never on the roll" in msg
    # the roll itself (placement, cut, gloss window) was printed on 2/12: no roll reserve
    assert "freeglaz has never printed" not in msg
    assert msg.count("PCL3GUI (experimental") == 1


def test_selectors_never_printed_anywhere_say_so_on_the_roll():
    run, msg = pcl3gui.qualification_notice(_job(md="ON"), Z9, 300)
    assert run is None and "never printed on a Z9" in msg


def test_no_roll_reserve_since_the_roll_prints_of_2_december():
    assert [r["code"] for r in pcl3gui.raster_reserves(_job(), None, 9000, 10)] == ["rows"]
    assert pcl3gui.raster_reserves(_job(), None, 300, 250) == []
    assert pcl3gui.raster_reserves(_job("MANUALFEED"), None, 300, 250) == []


# ─── the webapp, on a simulated Z9 with a roll ────────────────────────────

def _roll_z9(model="HP DesignJet Z9+ 24in", send=None, source="ROLL", width=ROLL_24):
    from webapp.backend.tests.test_pcl3gui_webapp import _fake_z9
    z9 = _fake_z9(model, send)
    dashboard = z9.device.status()                  # the fake's own dict: patched in place
    dashboard.update(loaded_paper_source=source, loaded_paper_width_mm=width,
                     loaded_paper_length_mm=None)
    return z9


def _roll_preview(monkeypatch, tmp_path, params, **kw):
    from fastapi.testclient import TestClient
    from webapp.backend.main import app
    from webapp.backend.routes.status import get_z9
    from webapp.backend.tests.test_pcl3gui_webapp import _upload_600ppi
    monkeypatch.setattr("webapp.backend.services.file_storage.ROOT", tmp_path / "storage")
    fid = _upload_600ppi(tmp_path)
    app.state.capabilities_cache = {}
    app.state.printmodes_cache = {}
    app.state.paper_icc_cache = {}
    app.dependency_overrides[get_z9] = lambda: _roll_z9(**kw)
    try:
        r = TestClient(app).post("/api/print/preview", json={"file_id": fid, "params": params})
    finally:
        app.dependency_overrides.clear()
    assert r.status_code == 200, r.text
    return r.json()


def test_preview_roll_is_printable_and_not_qualified(monkeypatch, tmp_path):
    data = _roll_preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI"})
    assert data["can_print"] is True, data["blocking_issues"]
    p = data["pcl3gui"]
    assert p["status"] == "not_qualified" and p["qualification"] is None
    assert p["reserves"] == []
    # 600 ppi, HIGH, Max Detail OFF (the API's default): printed on the manual feed, not on the roll
    assert p["qualified_on_sheet"]["reference"] == "notes 181-183, 193"
    assert p["page_length_mm"] == pytest.approx(5 + 250 / 600 * 25.4 + 5, abs=0.05)
    from webapp.backend.tests.test_pcl3gui_webapp import _notices, _warning_codes
    notices = _notices(data)
    assert len(notices) == 1
    assert "never on the roll" in notices[0] and "freeglaz has never printed" not in notices[0]
    assert _warning_codes(data) == ["icc_none"], data["warnings"]   # the test file has no profile
    assert not any("sheets only" in w for w in data["warnings"] + data["blocking_issues"])
    g = data["geometry"]
    assert g["media_source"] == "ROLL" and g["image_x_mm"] == pytest.approx(5.0)


def test_preview_roll_keeps_free_placement(monkeypatch, tmp_path):
    data = _roll_preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI", "offset_x_mm": 120.0,
                                                 "offset_y_mm": 30.0})
    assert data["can_print"] is True, data["blocking_issues"]
    g = data["geometry"]
    assert (g["image_x_mm"], g["image_y_mm"]) == (pytest.approx(125.0), pytest.approx(35.0))
    assert data["pcl3gui"]["page_length_mm"] == pytest.approx(35 + 250 / 600 * 25.4 + 5, abs=0.05)


@pytest.mark.parametrize("model,source,needle", [
    ("HP DesignJet T1700 44in", "ROLL", "the Z9 (base model) and the Z9 Pro only"),
    ("HP DesignJet Z9+ Pro 64in", "ROLL2", "ROLL2"),
    ("HP DesignJet Z9+ 24in", "ROLL2", "ROLL2"),
])
def test_preview_roll_protections_kept(monkeypatch, tmp_path, model, source, needle):
    data = _roll_preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI"}, model=model, source=source)
    assert data["can_print"] is False
    assert any(needle in m for m in data["blocking_issues"]), data["blocking_issues"]


def test_worker_sends_a_roll_job_on_the_z9(monkeypatch, tmp_path):
    import asyncio
    from webapp.backend.models import PrintParams
    from webapp.backend.services.print_worker import run_real_job
    from webapp.backend.tests.test_pcl3gui_webapp import _upload_600ppi
    monkeypatch.setattr("webapp.backend.services.file_storage.ROOT", tmp_path / "storage")
    monkeypatch.setenv("FREEGLAZ_WORK_DIR", str(tmp_path / "work"))
    seen = {}

    def send(job, on_progress=None, **_):
        seen.update(source=job.media_source, cutter=job.cutter, layout=job.page_layout,
                    issues=pcl3gui.static_issues(job), sheet_w=job.sheet_w_mm)
        on_progress("done", {})

    fid = _upload_600ppi(tmp_path)
    events = []
    asyncio.run(run_real_job(fid, PrintParams(pdl="PCL3GUI"), sink=events.append,
                             z9=_roll_z9(send=send), capabilities_cache={}))
    assert seen == {"source": "ROLL", "cutter": "ON", "layout": "paperwidth", "issues": [],
                    "sheet_w": ROLL_24}
    assert events[-1].stage.value == "done"


def test_worker_still_refuses_a_z9pro_roll(monkeypatch, tmp_path):
    import asyncio
    from webapp.backend.models import PrintParams
    from webapp.backend.services.print_worker import run_real_job
    from webapp.backend.tests.test_pcl3gui_webapp import _upload_600ppi
    monkeypatch.setattr("webapp.backend.services.file_storage.ROOT", tmp_path / "storage")
    monkeypatch.setenv("FREEGLAZ_WORK_DIR", str(tmp_path / "work"))

    def send(*a, **k):
        raise AssertionError("nothing may be sent")

    fid = _upload_600ppi(tmp_path)
    events = []
    asyncio.run(run_real_job(fid, PrintParams(pdl="PCL3GUI"), sink=events.append,
                             z9=_roll_z9("HP DesignJet Z9+ Pro 64in", send), capabilities_cache={}))
    assert events[-1].stage.value == "error"


def test_preview_roll_selectors_never_printed_name_no_sheet_run(monkeypatch, tmp_path):
    data = _roll_preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI", "quality": "FAST"})
    assert data["pcl3gui"]["status"] == "not_qualified"
    assert data["pcl3gui"]["qualified_on_sheet"] is None


def test_preview_sheet_has_no_sheet_run_to_name(monkeypatch, tmp_path):
    from webapp.backend.tests.test_pcl3gui_webapp import _preview
    data = _preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI"}, ppi=150)
    assert data["pcl3gui"]["status"] == "not_qualified" and data["pcl3gui"]["qualified_on_sheet"] is None
