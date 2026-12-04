# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""The print engine chosen in Settings, on the charts' print route (freeglaz note 185 §13).

The interface sends the engine explicitly (PrintChartBody.pdl). PDF stays the default and
behaves as before. PCL3GUI prints an external-instrument chart's TIFF as it is (the engine's
reduction to 8 bits, nothing else), after the Print tab's own refusals (printer model, first
roll on a Z9 Pro); a chart read by the built-in spectrophotometer is refused, never switched to
PDF. On a Z9 Pro the chart keeps its Gloss Enhancer, under the policy of every path. The engine
and the reduction are recorded with the print; a later strategy pass must use the first one's
engine. Nothing reaches a printer.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import tifffile

from lib.z9_client import pcl3gui
from lib.z9_client.printing import pjl_geometry
from webapp.backend.main import app
from webapp.backend.routes import charts as charts_routes
from webapp.backend.tests.test_charts_routes import _fake_z9
from webapp.backend.tests.test_pcl3gui_roll import pjl
from webapp.backend.tests.test_printtarg_routes import CID, _install_chart, client  # noqa: F401

Z9 = "HP DesignJet Z9+ 24in"
PRO = "HP DesignJet Z9 Pro 64in PS"


def _printer(model=Z9, source="ROLL", ge_capable=None):
    z9 = _fake_z9(model=model, source=source)
    z9.device.status.return_value["identification"] = {"SerialNumber": "CNXXXXXXXX",
                                                       "ModelName": model}
    if ge_capable is not None:
        z9.paper.capabilities.return_value = {"supports_gloss_enhancer": ge_capable}
    return z9


def _patches(d: Path) -> np.ndarray:
    """Give the chart's TIFF patch values off the 8-bit grid, pure black and white included."""
    a = tifffile.imread(d / "chart.tif")
    h, w, _ = a.shape
    vals = np.array([0, 65535, 30000, 12345, 257 * 200, 257 * 200 + 128, 40000, 1], np.uint16)
    for i, v in enumerate(vals):
        a[:, i * w // len(vals):(i + 1) * w // len(vals), :] = v
    a[:, :, 1] = a[:, :, 0][:, ::-1]
    with tifffile.TiffFile(d / "chart.tif") as t:
        icc = t.pages[0].tags[34675].value
    tifffile.imwrite(d / "chart.tif", a, photometric="rgb", resolution=(300, 300),
                     resolutionunit="INCH", extratags=[(34675, "B", len(icc), icc, False)])
    return a


@pytest.fixture
def sent(monkeypatch, tmp_path):
    """PrintOps.send replaced: the job is validated as the real send does, and a PCL3GUI job's
    PRN is really built (and kept for decoding)."""
    jobs = []

    def _send(self, job, **kw):
        job.validate()
        jobs.append(job)
        if job.pdl != "PCL3GUI":
            return SimpleNamespace(duration_seconds=1.0, prn_size_bytes=1)
        b = pcl3gui.build_prn(job, tmp_path / f"chart{len(jobs)}.prn", pjl_geometry(job),
                              username="u", timestamp="t", job_uuid="0" * 32, job_name="chart",
                              check_disk=False)
        job._built = b
        return SimpleNamespace(duration_seconds=1.0, prn_size_bytes=b.size,
                               quantization=dict(b.quantization))
    monkeypatch.setattr("lib.z9_client.printing.PrintOps.send", _send)
    return jobs


def _print(client, body, model=Z9, source="ROLL", printer=None):  # noqa: F811
    printer = printer or _printer(model, source)
    app.dependency_overrides[charts_routes.get_chart_z9] = lambda: printer
    return client.post(f"/api/charts/{CID}/print", json={"quality": "HIGH", **body})


def _desc(d):
    return json.loads((d / "chart.json").read_text())


def test_pdf_stays_the_default_and_is_recorded(client, sent):  # noqa: F811
    d = _install_chart()
    r = _print(client, {})
    assert r.status_code == 200, r.text
    assert r.json()["pdl"] == "PDF" and sent[0].pdl == "PDF"
    assert sent[0].icc_override is not None                     # the resident, as before
    pp = _desc(d)["print_params"]
    assert pp["pdl"] == "PDF" and "quantization" not in pp


def test_pcl3gui_prints_the_chart_tiff_rounded_and_records_it(client, sent):  # noqa: F811
    d = _install_chart(width_mm=60.0, height_mm=20.0)
    src = _patches(d)
    r = _print(client, {"pdl": "PCL3GUI"})
    assert r.status_code == 200, r.text
    job = sent[0]
    assert (job.pdl, job.quantization, job.page_layout, job.media_source) == \
        ("PCL3GUI", "round", "paperwidth", "ROLL")
    rows = []
    pcl3gui.decode_prn(job._built.prn_path, rows.append)
    raster = np.frombuffer(b"".join(rows), np.uint8).reshape(src.shape)
    want = ((src.astype(np.uint32) * 255 + 32767) // 65535).astype(np.uint8)
    assert np.array_equal(raster, want)                         # no conversion, no resampling
    assert raster.min() == 0 and raster.max() == 255
    pp = _desc(d)["print_params"]
    assert pp["pdl"] == "PCL3GUI"
    assert (pp["quantization"]["source_bits"], pp["quantization"]["requested"],
            pp["quantization"]["applied"]) == (16, "round", "round")


def test_printing_again_keeps_each_print_engine(client, sent):  # noqa: F811
    d = _install_chart()
    assert _print(client, {}).status_code == 200
    first = {k: v for k, v in _desc(d).items() if k not in ("print_params", "printed_at",
                                                              "print_history")}
    assert _print(client, {"pdl": "PCL3GUI"}).status_code == 200
    desc = _desc(d)
    assert [p["pdl"] for p in desc["print_history"]] == ["PDF"]
    assert desc["print_params"]["pdl"] == "PCL3GUI"
    # what a measurement reads from the chart is untouched by the engine
    assert {k: v for k, v in desc.items() if k not in ("print_params", "printed_at",
                                                       "print_history")} == first


def test_a_chart_read_by_the_built_in_spectrophotometer_refuses_pcl3gui(client, sent):  # noqa: F811
    d = _install_chart()
    desc = _desc(d)
    desc["layout"] = "sol"
    (d / "chart.json").write_text(json.dumps(desc))
    r = _print(client, {"pdl": "PCL3GUI"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "chart_engine_pdf_only"
    assert sent == [] and "printed_at" not in _desc(d)           # refused, never switched to PDF


def _chart_ge(d, ge):
    desc = _desc(d)
    desc["color_management"]["gloss_enhancer"] = ge
    (d / "chart.json").write_text(json.dumps(desc))


@pytest.mark.parametrize("ge", ["OFF", "FULLPAGE"])
def test_the_z9pro_prints_the_chart_through_pcl3gui_with_its_gloss_enhancer(client, sent,  # noqa: F811
                                                                            ge):
    d = _install_chart()
    _chart_ge(d, ge)
    printer = _printer(PRO, ge_capable=True)
    r = _print(client, {"pdl": "PCL3GUI"}, printer=printer)
    assert r.status_code == 200, r.text
    job = sent[0]
    assert (job.pdl, job.gloss, job.page_layout) == ("PCL3GUI", ge, "paperwidth")
    assert pjl(job._built.prn_path.read_bytes())["GLOSSENHANCER"] == ge
    assert printer.soap.get_profile.call_args.kwargs["gloss_enhancer"] == ge   # its resident
    pp = _desc(d)["print_params"]
    assert (pp["pdl"], pp["gloss_enhancer"]) == ("PCL3GUI", ge)


@pytest.mark.parametrize("capable,code", [(False, "gloss_unsupported"),
                                          (None, "gloss_unverified")])
def test_the_z9pro_refuses_a_gloss_enhancer_the_paper_does_not_take(client, sent,  # noqa: F811
                                                                    capable, code):
    d = _install_chart()
    _chart_ge(d, "FULLPAGE")
    printer = _printer(PRO, ge_capable=capable)
    r = _print(client, {"pdl": "PCL3GUI"}, printer=printer)
    assert r.status_code == 409 and r.json()["detail"]["code"] == code, r.text
    assert sent == [] and "printed_at" not in _desc(d)          # never printed without it
    assert not printer.soap.get_profile.called


def test_another_designjet_is_refused_and_nothing_falls_back_to_pdf(client, sent):  # noqa: F811
    d = _install_chart()
    r = _print(client, {"pdl": "PCL3GUI", "pcl3gui_z9pro": True}, model="HP DesignJet T1700 44in")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "pcl3gui_model_unsupported"
    assert sent == [] and "printed_at" not in _desc(d)


@pytest.mark.parametrize("first,later,blocked", [
    ({}, {"pdl": "PDF"}, False),                 # a first pass printed before the engine was kept
    ({}, {"pdl": "PCL3GUI"}, True),
    ({"pdl": "PCL3GUI"}, {"pdl": "PCL3GUI"}, False),
    ({"pdl": "PCL3GUI"}, {"pdl": "PDF"}, True),
])
def test_a_later_pass_uses_the_first_pass_engine(monkeypatch, first, later, blocked):
    base = {"paper_media_id": "M", "gloss_enhancer": "OFF", "quality": "HIGH",
            "rendermode": "COLOR"}
    monkeypatch.setattr(charts_routes._cache, "locate_chart_dir", lambda run: Path("/first"))
    monkeypatch.setattr(charts_routes, "_read_chart_json",
                        lambda d: {"print_params": {**base, **first}})
    desc = {"strategy": {"run": "CHT-FIRST", "inherited": {"paper_media_id": "M",
                                                            "gloss_enhancer": "OFF"}}}
    if not blocked:
        assert charts_routes._strategy_print_check(desc, {**base, **later}, False) == []
        return
    with pytest.raises(Exception) as e:
        charts_routes._strategy_print_check(desc, {**base, **later}, False)
    detail = e.value.detail
    assert detail["code"] == "strategy_print_conditions_changed"
    assert [x["code"] for x in detail["differences"]] == ["pdl_differs"]
