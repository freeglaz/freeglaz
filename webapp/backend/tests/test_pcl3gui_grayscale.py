"""PCL3GUI in greyscale (lot 186, freeglaz note 197 §C): PJL RENDERMODE GRAYSCALE, chosen by
the user, with the raster, CRD, quantisation and COLORSPACE of COLOR. A rendering mode of the
printer: nothing is desaturated or converted on the host. Offline, nothing reaches a printer."""
from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from lib.z9_client import pcl3gui, printer_model
from webapp.backend.tests.test_pcl3gui import (IDENT, build, golden_image, golden_image16,
                                               make_job, write_tiff)
from webapp.backend.tests.test_printer_modes import modes

Z9 = printer_model.FAMILY_Z9


def _prn(tmp_path, rendermode, arr, name, **kw):
    tif = write_tiff(tmp_path / f"{name}.tif", arr)
    job = make_job(tif, arr.shape[1], arr.shape[0], rendermode=rendermode, **kw)
    job.validate()
    return build(job, tmp_path / f"{name}.prn").prn_path.read_bytes()


@pytest.mark.parametrize("bits,quant", [(8, "round"), (16, "round"), (16, "bluenoise_tri")])
def test_greyscale_changes_the_rendermode_line_only(tmp_path, bits, quant):
    """Same identity, same image: the two streams differ by the RENDERMODE line alone; CRD,
    raster rows (quantised the same way) and COLORSPACE are those of COLOR."""
    arr = golden_image() if bits == 8 else golden_image16()
    colour = _prn(tmp_path, "COLOR", arr, f"c{bits}{quant}", quantization=quant)
    grey = _prn(tmp_path, "GRAYSCALE", arr, f"g{bits}{quant}", quantization=quant)
    assert b"@PJL SET RENDERMODE = COLOR\n" in colour
    assert grey == colour.replace(b"@PJL SET RENDERMODE = COLOR\n",
                                  b"@PJL SET RENDERMODE = GRAYSCALE\n", 1)
    assert b"@PJL SET COLORSPACE = DEVICECALIBRATED\n" in grey


def test_greyscale_is_accepted_other_modes_are_not():
    base = dict(tiff_path="x.tif", media_source="MANUALFEED", page_layout="paperwidth",
                quality="HIGH", extra_passes="OFF", copies=1)
    assert pcl3gui.static_issues(SimpleNamespace(rendermode="GRAYSCALE", **base)) == []
    for mode in ("BLACKANDWHITE", "TRUEBLACK", "TRUEGRAYSCALE"):
        issues = pcl3gui.static_issues(SimpleNamespace(rendermode=mode, **base))
        assert any("colour or greyscale only" in i for i in issues), (mode, issues)


def test_a_greyscale_job_is_never_qualified_by_a_colour_print():
    for run in pcl3gui.QUALIFIED_RUNS:
        assert run.rendermode == "COLOR"
        args = (run.family, run.ppi, run.quality, run.max_detail, run.extra_passes)
        assert pcl3gui.qualification(*args, media_source=run.media_source) is not None
        assert pcl3gui.qualification(*args, media_source=run.media_source,
                                     rendermode="GRAYSCALE") is None
        assert pcl3gui.qualifications(*args, media_source=run.media_source,
                                      rendermode="GRAYSCALE") == ()


def _job(source="MANUALFEED", md="OFF", rendermode="GRAYSCALE"):
    return SimpleNamespace(quality="HIGH", max_detail=md, extra_passes="OFF",
                           media_source=source, rendermode=rendermode)


def test_greyscale_notice_says_not_qualified_and_who_renders():
    run, msg = pcl3gui.qualification_notice(_job(), Z9, 600)
    assert run is None and "greyscale" in msg and "never printed on a Z9" in msg
    assert "Greyscale is the printer's rendering" in msg and "sent unchanged" in msg
    # on the roll, the colour roll prints do not count either
    run, msg = pcl3gui.qualification_notice(_job("ROLL", "ON"), Z9, 600)
    assert run is None and "already printed" not in msg
    # colour stays as it was
    run, msg = pcl3gui.qualification_notice(_job(rendermode="COLOR"), Z9, 600)
    assert run is not None and "Greyscale" not in msg


def _grey_modes():
    """The Z9 declares every contone mode in COLOR, GRAYSCALE and BLACKANDWHITE alike (five
    papers read, note 197 §C.1): the greyscale modes of the fixture, from its colour ones."""
    m = modes()
    grey = copy.deepcopy([x for x in m["contone"] if x["selectors"].get("Color", "COLOR") == "COLOR"])
    for x in grey:
        x["selectors"]["Color"] = "GRAYSCALE"
    return {**m, "contone": m["contone"] + grey}


def test_declared_modes_follow_the_rendermode():
    colour_only, both = modes(), _grey_modes()
    assert pcl3gui.declared_choices(colour_only, "GRAYSCALE") == []
    assert pcl3gui.declared_choices(both, "GRAYSCALE") == pcl3gui.declared_choices(both, "COLOR") != []
    assert pcl3gui.declared_mode(both, "HIGH", "ON", "OFF", "GRAYSCALE") \
        == pcl3gui.declared_mode(both, "HIGH", "ON", "OFF", "COLOR")
    run, msg = pcl3gui.qualification_notice(_job(), Z9, 600, modes=colour_only)
    assert "declares no such mode" in msg


def test_preview_greyscale_pcl3gui_is_printable_not_qualified(monkeypatch, tmp_path):
    from webapp.backend.tests.test_pcl3gui_webapp import _preview
    data = _preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI", "rendermode": "GRAYSCALE"})
    assert data["can_print"] is True, data["blocking_issues"]
    p = data["pcl3gui"]
    assert p["status"] == "not_qualified" and p["qualification"] is None
    assert p["qualified_on_sheet"] is None
    from webapp.backend.tests.test_pcl3gui_webapp import _notices, _warning_codes
    notice = _notices(data)
    assert len(notice) == 1 and "greyscale" in notice[0]
    # the greyscale rendering is a fact of the option, not a warning (note 198)
    assert _warning_codes(data) == ["icc_none"], data["warnings"]   # the test file has no profile
    assert any(m["code"] == "pcl3gui_grayscale_rendering" and m["level"] == "technical"
               for m in data["messages"])


def test_colour_stays_the_default():
    from webapp.backend.models import PrintParams
    assert PrintParams().rendermode == "COLOR"
    assert PrintParams(pdl="PCL3GUI").rendermode == "COLOR"
