"""Print modes declared by the printer for the loaded paper (getSupportedPrintmodes).

Read once per paper (SOAP 8085, read only), parsed, matched against the requested
selectors: the PCL3GUI preview shows what the printer declares and offers only those
modes. Fixtures: answers of our Z9 of 2026-12-01 (freeglaz note 194, E0), trimmed to
the colour contone modes. Nothing reaches a printer.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from lib.z9_client import parsers, pcl3gui
from lib.z9_client.soap import SOAPClient
from webapp.backend.services import printer_modes
from webapp.backend.services.mock_z9 import MockZ9Client
from webapp.backend.tests.test_pcl3gui_webapp import _preview

FIX = Path(__file__).parent / "fixtures"




def _notices(data):
    from webapp.backend.tests.test_pcl3gui_webapp import _notices as notices
    return notices(data)


def _warning_codes(data):
    return _codes(data, "warning")


def _codes(data, level):
    return [m["code"] for m in data["messages"] if m["level"] == level]

def modes(name="printmodes_photolustre_rc.xml") -> dict:
    return parsers.parse_supported_printmodes((FIX / name).read_text(encoding="utf-8"))


# ─── request and parsing ──────────────────────────────────────────────────

def test_request_is_the_read_only_e0_query(monkeypatch):
    seen = {}

    def post(self, port, path, action, envelope):
        seen.update(port=port, path=path, action=action, envelope=envelope)
        return (FIX / "printmodes_2020.xml").read_text(encoding="utf-8")

    monkeypatch.setattr(SOAPClient, "_post", post)
    xml = SOAPClient("192.0.2.1").get_supported_printmodes('20"70')
    assert seen["port"] == 8085 and seen["path"] == "/MManApi/Query"
    assert seen["action"] == "http://www.bpo.hp.com/PaperManagement/getSupportedPrintmodes"
    assert '<PM:GET-SUPPORTED-PRINTMODES-REQUEST MediaKey="20&quot;70"/>' in seen["envelope"]
    assert "GET-SUPPORTED-PRINTMODES-RESPONSE" in xml


def test_parse_photolustre():
    m = modes()
    assert m["outcome"] == "OK" and m["version"] == "MEDIUM_LIST_VERSION_287"
    assert m["media_id"] == "0000000000000000000000000000C057"
    assert len(m["contone"]) == 10 and len(m["halftone"]) == 1
    first = m["contone"][0]
    assert first["attributes"]["HorizResolution"] == 1200 and first["attributes"]["Passes"] == 16
    assert first["attributes"]["Direction"] == "unidir" and first["attributes"]["PrintQuality"] == "HIGH"
    assert first["selectors"] == {"Color": "COLOR", "MaximumDetail": "ON", "GlossEnhancer": "FULLPAGE",
                                  "Econofast": "OFF", "Quality": "BEST",
                                  "ResolutionEnhancement": "OFF", "Unidirectional": "OFF",
                                  "ExtraPasses": "OFF"}


def test_parse_refuses_another_answer():
    with pytest.raises(ValueError):
        parsers.parse_supported_printmodes("<a><b/></a>")


# ─── matching the requested selectors ─────────────────────────────────────

@pytest.mark.parametrize("fixture,q,md,ep,expected", [
    ("printmodes_photolustre_rc.xml", "HIGH", "OFF", "OFF", (600, 12, "bidir")),
    ("printmodes_photolustre_rc.xml", "HIGH", "ON", "OFF", (1200, 16, "unidir")),
    ("printmodes_photolustre_rc.xml", "HIGH", "OFF", "ON", (600, 12, "unidir")),
    ("printmodes_photolustre_rc.xml", "FAST", "OFF", "OFF", (600, 6, "bidir")),
    ("printmodes_photolustre_rc.xml", "FAST", "ON", "OFF", None),
    ("printmodes_photolustre_rc.xml", "HIGH", "ON", "ON", None),
    ("printmodes_photolustre_rc.xml", "NORMAL", "OFF", "OFF", None),
    ("printmodes_2020.xml", "HIGH", "ON", "OFF", (1200, 12, "bidir")),
    ("printmodes_2020.xml", "HIGH", "ON", "ON", (1200, 12, "unidir")),
])
def test_declared_mode(fixture, q, md, ep, expected):
    d = pcl3gui.declared_mode(modes(fixture), q, md, ep)
    if expected is None:
        assert d is None
    else:
        assert (d["horiz_ppi"], d["passes"], d["direction"]) == expected
        assert d["vert_ppi"] == d["horiz_ppi"]


def test_declared_mode_without_modes():
    assert pcl3gui.declared_mode(None, "HIGH", "OFF") is None
    assert pcl3gui.declared_choices(None) == []


def test_declared_choices_never_offer_autoselect():
    def combos(m):
        return [(c["quality"], c["max_detail"], c["extra_passes"])
                for c in pcl3gui.declared_choices(m)]
    assert combos(modes()) == [("HIGH", "OFF", "OFF"), ("HIGH", "OFF", "ON"),
                               ("HIGH", "ON", "OFF"), ("FAST", "OFF", "OFF")]
    assert combos(modes("printmodes_2020.xml")) == [
        ("HIGH", "OFF", "OFF"), ("HIGH", "OFF", "ON"), ("HIGH", "ON", "OFF"),
        ("HIGH", "ON", "ON"), ("FAST", "OFF", "OFF")]


def test_demo_printer_mirrors_the_real_answer():
    demo = MockZ9Client().paper.supported_printmodes("any")
    real = modes()
    key = lambda m: (m["selectors"]["GlossEnhancer"], m["selectors"]["Quality"],  # noqa: E731
                     m["selectors"]["MaximumDetail"], m["selectors"]["ExtraPasses"])
    assert sorted(demo["contone"], key=key) == sorted(real["contone"], key=key)


# ─── read once per paper ──────────────────────────────────────────────────

class _Paper:
    def __init__(self, answer):
        self.calls, self.answer = 0, answer

    def supported_printmodes(self, _pid):
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_modes_read_once_per_paper():
    from types import SimpleNamespace
    paper = _Paper(modes())
    z9, cache = SimpleNamespace(paper=paper), {}
    for _ in range(5):
        assert printer_modes.get_modes(z9, "P", cache)["media_id"].startswith("0000")
    assert paper.calls == 1
    printer_modes.get_modes(z9, "Q", cache)
    assert paper.calls == 2


def test_failed_read_is_retried_later_not_at_every_preview(monkeypatch):
    from types import SimpleNamespace
    from lib.z9_client.exceptions import Z9ConnectionError
    paper = _Paper(Z9ConnectionError("down"))
    z9, cache = SimpleNamespace(paper=paper), {}
    now = [1000.0]
    monkeypatch.setattr(printer_modes.time, "monotonic", lambda: now[0])
    assert printer_modes.get_modes(z9, "P", cache) is None
    assert printer_modes.get_modes(z9, "P", cache) is None
    assert paper.calls == 1
    now[0] += printer_modes.RETRY_S + 1
    paper.answer = modes()
    assert printer_modes.get_modes(z9, "P", cache) is not None
    assert paper.calls == 2


def test_no_client_method_means_no_modes():
    from types import SimpleNamespace
    assert printer_modes.get_modes(SimpleNamespace(paper=object()), "P", {}) is None
    assert printer_modes.get_modes(None, "P", {}) is None


# ─── in the preview ───────────────────────────────────────────────────────

def test_preview_shows_the_declared_mode(monkeypatch, tmp_path):
    data = _preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI", "max_detail": "ON"}, ppi=1200,
                    modes=modes())
    p = data["pcl3gui"]
    assert p["declared_mode"] == {"horiz_ppi": 1200, "vert_ppi": 1200, "passes": 16,
                                  "direction": "unidir", "speed": 40, "print_quality": "HIGH"}
    assert p["declared_rendering_ppi"] == 1200
    assert p["printer_modes"]["read"] is True
    assert {"quality": "FAST", "max_detail": "OFF", "extra_passes": "OFF"} in p["printer_modes"]["choices"]


def test_preview_without_modes_falls_back(monkeypatch, tmp_path):
    data = _preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI"})
    p = data["pcl3gui"]
    assert p["printer_modes"] == {"read": False, "choices": []}
    assert p["declared_mode"] is None and p["declared_rendering_ppi"] == 600
    assert data["can_print"] is True


def test_preview_says_when_the_printer_lists_no_such_mode(monkeypatch, tmp_path):
    no_md = {**modes(), "contone": [m for m in modes()["contone"]
                                    if m["selectors"]["MaximumDetail"] != "ON"]}
    data = _preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI", "max_detail": "ON"}, ppi=300,
                    modes=no_md)
    notice = _notices(data)
    assert len(notice) == 1 and "declares no such mode for this paper" in notice[0]
    assert "pcl3gui_mode_not_declared" in _codes(data, "technical")
    assert data["can_print"] is True and _warning_codes(data) == ["icc_none"]


@pytest.mark.parametrize("params,declared,no_such", [
    ({"quality": "FAST"}, (600, 6, "bidir"), False),
    ({"extra_passes": "ON"}, (600, 12, "unidir"), False),
    ({"max_detail": "ON", "extra_passes": "ON"}, None, True),
    ({"quality": "NORMAL"}, None, True),
])
def test_preview_qualities_and_extra_passes(monkeypatch, tmp_path, params, declared, no_such):
    data = _preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI", **params}, modes=modes())
    assert data["can_print"] is True, data["blocking_issues"]
    p = data["pcl3gui"]
    assert p["status"] == "not_qualified"
    d = p["declared_mode"]
    assert (None if d is None else (d["horiz_ppi"], d["passes"], d["direction"])) == declared
    notice = _notices(data)
    assert len(notice) == 1
    assert ("declares no such mode" in notice[0]) is no_such
    assert ("pcl3gui_mode_not_declared" in _codes(data, "technical")) is no_such


def test_worker_passes_quality_and_extra_passes(monkeypatch, tmp_path):
    import asyncio
    from webapp.backend.tests.test_pcl3gui_webapp import _run_worker
    seen = {}

    def send(job, on_progress=None, **_):
        seen.update(quality=job.quality, extra_passes=job.extra_passes)
        on_progress("done", {})

    _fid, _ev, coro = _run_worker(monkeypatch, tmp_path, send,
                                  params={"pdl": "PCL3GUI", "quality": "FAST", "extra_passes": "ON"})
    asyncio.run(coro)
    assert seen == {"quality": "FAST", "extra_passes": "ON"}


def test_undeclared_mode_notice_has_no_rendering_sentence(monkeypatch, tmp_path):
    """FAST with Max Detail at 1200 ppi: the printer lists no such mode, so there is no
    declared rendering to compare the raster with; one short notice."""
    data = _preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI", "quality": "FAST", "max_detail": "ON"},
                    ppi=1200, modes=modes())
    notice = _notices(data)
    assert len(notice) == 1 and notice[0].endswith("The printer declares no such mode for this paper")
    assert "finer than the rendering" not in notice[0]
    assert "pcl3gui_finer_than_rendering" not in _codes(data, "technical")
