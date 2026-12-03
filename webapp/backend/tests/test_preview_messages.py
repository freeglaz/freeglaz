"""Messages of the print preview (note 198): one classification for both print paths.

- every message has a code, a category and the level derived from it;
- every sentence the PCL3GUI checks can produce has its own code (none falls back);
- an ordinary print warns about nothing, on the PDF path as on the PCL3GUI path;
- a file whose profile differs from the paper's gets one warning, the same on both paths;
- what is not a risk (8 -> 16-bit promotion, qualification, reserves, 16 -> 8-bit
  reduction) is technical and never a warning.
Nothing reaches a printer.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from lib.z9_client import pcl3gui
from lib.z9_client.pcl3gui import RasterInfo
from webapp.backend.services import preview_messages as pm
from webapp.backend.tests.test_pcl3gui import golden_image, golden_image16, write_tiff
from webapp.backend.tests.test_pcl3gui_webapp import _fake_z9, _srgb_icc

ASSETS = Path(__file__).resolve().parents[3] / "lib" / "z9_client" / "assets"


# --------------------------------------------------------------------------- the table

def test_every_code_has_a_category_and_a_level():
    assert set(pm.CATEGORY_LEVEL) == {"incompatible", "risk", "info", "not_qualified",
                                      "experience_limit", "developer"}
    assert set(pm.CATEGORY_LEVEL.values()) == set(pm.LEVEL_ORDER)
    for code, category in pm.CODES.items():
        m = pm.msg(code, "text")
        assert m.category == category and m.level == pm.CATEGORY_LEVEL[category], code
    # only an incompatibility blocks; a risk is a warning; the rest never alarms
    assert {c for c, k in pm.CODES.items() if pm.CATEGORY_LEVEL[k] == "error"} \
        == {c for c, k in pm.CODES.items() if k == "incompatible"}


def test_none_parameters_are_dropped():
    m = pm.msg("icc_mismatch", "t", file_profile=None, paper_profile="P")
    assert m.params == {"paper_profile": "P"}


def test_icc_reasons_all_have_a_code():
    from webapp.backend.services.print_geometry import icc_match_status
    cases = [("a", "h", "b", "h"), ("a", "h", "b", "i"), ("n", None, "N", None),
             ("n", None, "m", None), (None, None, "p", "h"), ("f", "h", None, None),
             ("f", None, None, "h")]
    for args in cases:
        _status, reason = icc_match_status(*args)
        assert pm.icc_reason_code(reason) is not None, reason


# --------------------------------------------------------------------------- PCL3GUI checks

def _job(**kw):
    base = dict(tiff_path=Path("x.tif"), media_source="MANUALFEED", page_layout="paperwidth",
                quality="HIGH", extra_passes="OFF", rendermode="COLOR", copies=1,
                orientation=0, quantization="round", image_w_mm=300 / 600 * 25.4,
                image_h_mm=250 / 600 * 25.4, max_detail="OFF")
    base.update(kw)
    return SimpleNamespace(**base)


def _ri(xppi=600.0, yppi=600.0, unit=2, bits=8, w=300, h=250):
    return RasterInfo(width=w, height=h, bits=bits, samples=3, photometric=2, compression=1,
                      xppi=xppi, yppi=yppi, unit=unit)


@pytest.mark.parametrize("job,code,params", [
    (_job(tiff_path=None), "pcl3gui_tiff_only", {}),
    (_job(media_source="SHEET"), "pcl3gui_media_source", {"source": "SHEET"}),
    (_job(page_layout="z9pro_roll"), "pcl3gui_page_layout", {"layout": "z9pro_roll"}),
    (_job(quality="BEST"), "pcl3gui_quality_unavailable", {"quality": "BEST"}),
    (_job(extra_passes="MAYBE"), "pcl3gui_extra_passes_invalid", {"value": "MAYBE"}),
    (_job(rendermode="SEPIA"), "pcl3gui_rendermode", {"mode": "SEPIA"}),
    (_job(copies=150), "pcl3gui_copies", {"max": 99, "n": 150}),
])
def test_static_sentences_have_their_code(job, code, params):
    issues = pcl3gui.static_issues(job)
    assert len(issues) == 1, issues
    m = pm.pcl3gui_issue(issues[0])
    assert (m.code, m.level) == (code, "error"), issues[0]
    assert {k: m.params[k] for k in params} == params
    assert m.text == issues[0]


@pytest.mark.parametrize("ri,job,code", [
    (_ri(unit=1), _job(), "pcl3gui_no_unit"),
    (_ri(xppi=None), _job(), "pcl3gui_no_resolution"),
    (_ri(yppi=float("nan")), _job(), "pcl3gui_resolution_invalid"),
    (_ri(xppi=600.0, yppi=300.0), _job(), "pcl3gui_anisotropic"),
    (_ri(xppi=70000.0, yppi=70000.0), _job(), "pcl3gui_resolution_range"),
    (_ri(xppi=600.4, yppi=600.4), _job(image_w_mm=300 / 600.4 * 25.4,
                                       image_h_mm=250 / 600.4 * 25.4), None),
    (_ri(xppi=599.6, yppi=599.6, w=30000, h=250),
     _job(image_w_mm=30000 / 599.6 * 25.4, image_h_mm=250 / 599.6 * 25.4),
     "pcl3gui_resolution_not_whole"),
    (_ri(), _job(image_w_mm=100.0), "pcl3gui_size_mismatch"),
])
def test_raster_sentences_have_their_code(ri, job, code):
    issues = pcl3gui.raster_issues(job, ri)
    if code is None:          # within the size tolerance: nothing to say
        assert issues == []
        return
    assert issues, (ri, job)
    for text in issues:
        m = pm.pcl3gui_issue(text)
        assert m.code == code and m.level == "error", text
        assert m.code != "pcl3gui_refused"


def test_quantizer_sentences():
    m = pm.quantizer_issue(pcl3gui.quantization_issues(_job(quantization="floyd"), _ri())[0], "floyd")
    assert (m.code, m.params) == ("quantizer_unknown", {"method": "floyd"})
    m = pm.quantizer_issue("Ostromoukhov error diffusion is unavailable: no kernel", "ostromoukhov")
    assert m.code == "quantizer_unavailable" and m.params["method"] == "ostromoukhov"


def test_unknown_sentence_is_said_not_dropped():
    m = pm.pcl3gui_issue("something new the lib says")
    assert m.code == "pcl3gui_refused" and m.level == "error"
    assert m.params == {"detail": "something new the lib says"}


# --------------------------------------------------------------------------- previews

def _preview(monkeypatch, tmp_path, params, *, arr=None, icc=None, ppi=600):
    from fastapi.testclient import TestClient
    from webapp.backend.main import app
    from webapp.backend.routes.status import get_z9
    from webapp.backend.services import file_storage
    monkeypatch.setattr("webapp.backend.services.file_storage.ROOT", tmp_path / "storage")
    fid, d = file_storage.new_storage()
    kw = {"iccprofile": icc} if icc is not None else {}
    write_tiff(d / "source.tif", golden_image() if arr is None else arr, ppi=ppi, **kw)
    app.state.capabilities_cache = {}
    app.state.printmodes_cache = {}
    app.state.paper_icc_cache = {}
    app.dependency_overrides[get_z9] = lambda: _fake_z9()
    try:
        r = TestClient(app).post("/api/print/preview", json={"file_id": fid, "params": params})
    finally:
        app.dependency_overrides.clear()
    assert r.status_code == 200, r.text
    return r.json()


def _by_level(data, level):
    return [m["code"] for m in data["messages"] if m["level"] == level]


@pytest.mark.parametrize("pdl", ["PDF", "PCL3GUI"])
@pytest.mark.parametrize("arr", [golden_image(), golden_image16()], ids=["8bit", "16bit"])
def test_ordinary_print_warns_about_nothing(monkeypatch, tmp_path, pdl, arr):
    """A file already in the paper's profile, ordinary settings: no warning, no error, on
    either path. The facts are technical (8 -> 16-bit promotion, qualification)."""
    data = _preview(monkeypatch, tmp_path, {"pdl": pdl}, arr=arr, icc=_srgb_icc())
    assert data["icc_match"] == "match"
    assert data["can_print"] is True, data["blocking_issues"]
    assert data["warnings"] == [] and _by_level(data, "warning") == []
    assert _by_level(data, "error") == [] and data["blocking_issues"] == []
    assert data["source"]["bits"] == arr.dtype.itemsize * 8
    technical = _by_level(data, "technical")
    if pdl == "PDF":
        assert technical == (["pdf_promoted_16bit"] if arr.dtype == np.uint8 else [])
        assert data["pcl3gui"] is None
    else:
        assert "pdf_promoted_16bit" not in technical
        assert any(c in technical for c in ("pcl3gui_qualified", "pcl3gui_not_qualified"))


@pytest.mark.parametrize("pdl", ["PDF", "PCL3GUI"])
def test_icc_mismatch_is_one_warning_the_same_on_both_paths(monkeypatch, tmp_path, pdl):
    other = (ASSETS / "sRGB_IEC61966-2.1.icc").read_bytes()
    data = _preview(monkeypatch, tmp_path, {"pdl": pdl}, icc=other)
    assert data["icc_match"] == "mismatch" and data["can_print"] is True
    warnings = [m for m in data["messages"] if m["level"] == "warning"]
    assert [m["code"] for m in warnings] == ["icc_mismatch"]
    assert warnings[0]["category"] == "risk"
    assert set(warnings[0]["params"]) <= {"file_profile", "paper_profile"}
    assert len(data["warnings"]) == 1 and data["warnings"][0].startswith("File ICC profile")
    assert data["icc_match_reason_code"] == "different_tables"


def test_icc_message_and_state_do_not_depend_on_the_path(monkeypatch, tmp_path):
    other = (ASSETS / "sRGB_IEC61966-2.1.icc").read_bytes()
    keys = ("icc_match", "icc_match_reason", "icc_match_reason_code", "file_icc_name",
            "paper_icc_name", "warnings")
    a = _preview(monkeypatch, tmp_path / "a", {"pdl": "PDF"}, icc=other)
    b = _preview(monkeypatch, tmp_path / "b", {"pdl": "PCL3GUI"}, icc=other)
    assert {k: a[k] for k in keys} == {k: b[k] for k in keys}
    pick = lambda d: [m for m in d["messages"] if m["code"].startswith("icc_")]  # noqa: E731
    assert pick(a) == pick(b)


def test_file_without_profile_is_one_warning_never_a_refusal(monkeypatch, tmp_path):
    for pdl in ("PDF", "PCL3GUI"):
        data = _preview(monkeypatch, tmp_path / pdl, {"pdl": pdl})
        assert data["icc_match"] == "none" and data["can_print"] is True
        assert _by_level(data, "warning") == ["icc_none"]


def test_geometry_error_has_its_code_and_numbers(monkeypatch, tmp_path):
    wide = np.ascontiguousarray(np.tile(golden_image(), (1, 20, 1)))     # 6000 px at 150 ppi
    data = _preview(monkeypatch, tmp_path, {}, arr=wide, ppi=150, icc=_srgb_icc())
    assert data["can_print"] is False
    errs = [m for m in data["messages"] if m["level"] == "error"]
    assert [m["code"] for m in errs] == ["image_too_wide"]
    assert errs[0]["params"]["image_mm"] > errs[0]["params"]["printable_mm"]
    assert data["blocking_issues"] == [errs[0]["text"]]
    assert data["blocking_issues"][0].startswith("Image too wide for the printable area")


def test_disk_messages_are_coded(monkeypatch, tmp_path):
    from webapp.backend.services import print_worker
    for free, code in ((100_000_000, "disk_over_half"), (1_000_000, "disk_insufficient")):
        monkeypatch.setattr(print_worker, "_free_bytes", lambda _p, f=free: f)
        data = _preview(monkeypatch, tmp_path / code, {"pdl": "PCL3GUI"}, icc=_srgb_icc())
        m = [m for m in data["messages"] if m["code"] == code]
        assert len(m) == 1 and m[0]["params"]["free_bytes"] == free
        assert m[0]["params"]["need_bytes"] > 0
