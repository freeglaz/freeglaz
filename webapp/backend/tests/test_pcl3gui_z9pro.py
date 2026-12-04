# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""PCL3GUI on the Z9 Pro: experimental, opt-in, roll and Gloss Enhancer OFF only (note 200).

Never printed on a Z9 Pro. The opt-in (``PrintParams.pcl3gui_z9pro``, off by default) lets a
printer identified as a Z9 Pro take the path on the roll with the Gloss Enhancer OFF; every
other protection stays. The Z9 (base model) and the PDF path ignore it. The Pro roll job
carries the historical page (``paperwidth``), so its PJL page is the PDF path's. Nothing
reaches a printer.
"""
from __future__ import annotations

import asyncio

import pytest

from lib.z9_client import pcl3gui
from lib.z9_client.printing import pjl_geometry
from webapp.backend.tests.test_pcl3gui_roll import ROLL_24, _roll_preview, _roll_z9
from webapp.backend.tests.test_pcl3gui_webapp import _preview, _upload_600ppi, _warning_codes

PRO = "HP DesignJet Z9+ Pro 64in"
OPT_IN = {"pdl": "PCL3GUI", "pcl3gui_z9pro": True, "gloss_enhancer": "OFF"}


def test_the_opt_in_is_off_by_default():
    from webapp.backend.models import PrintParams
    assert PrintParams().pcl3gui_z9pro is False


def test_preview_pro_roll_opted_in_is_printable_with_a_warning(monkeypatch, tmp_path):
    data = _roll_preview(monkeypatch, tmp_path, OPT_IN, model=PRO)
    assert data["can_print"] is True, data["blocking_issues"]
    assert "pcl3gui_z9pro_experimental" in _warning_codes(data), data["messages"]
    assert data["pcl3gui"]["status"] == "not_qualified"        # never printed on a Z9 Pro
    g = data["geometry"]
    assert g["media_source"] == "ROLL" and g["page_layout"] == "paperwidth"
    assert g["pjl_left_margin_mm"] == pytest.approx(5.0)


@pytest.mark.parametrize("params,source,needle", [
    ({"pdl": "PCL3GUI", "gloss_enhancer": "OFF"}, "ROLL", "Z9 (base model) only"),
    ({"pdl": "PCL3GUI", "pcl3gui_z9pro": True}, "ROLL", "Gloss Enhancer OFF only"),
    (OPT_IN, "ROLL2", "ROLL2"),
])
def test_preview_pro_roll_refusals(monkeypatch, tmp_path, params, source, needle):
    data = _roll_preview(monkeypatch, tmp_path, params, model=PRO, source=source)
    assert data["can_print"] is False
    assert any(needle in m for m in data["blocking_issues"]), data["blocking_issues"]
    assert "pcl3gui_z9pro_experimental" not in _warning_codes(data)


def test_preview_pro_manual_feed_is_refused_even_opted_in(monkeypatch, tmp_path):
    data = _preview(monkeypatch, tmp_path, OPT_IN, model=PRO)
    assert data["can_print"] is False
    assert any("roll only" in m for m in data["blocking_issues"]), data["blocking_issues"]


def test_preview_another_designjet_is_refused_even_opted_in(monkeypatch, tmp_path):
    data = _roll_preview(monkeypatch, tmp_path, OPT_IN, model="HP DesignJet T1700 44in")
    assert data["can_print"] is False
    assert any("Z9 (base model) only" in m for m in data["blocking_issues"])


_SAME_KEYS = ("can_print", "blocking_issues", "warnings", "messages", "geometry", "pcl3gui")


@pytest.mark.parametrize("model,roll,params", [
    ("HP DesignJet Z9+ 24in", True, {"pdl": "PCL3GUI"}),
    ("HP DesignJet Z9+ 24in", True, {"pdl": "PCL3GUI", "gloss_enhancer": "OFF"}),
    ("HP DesignJet Z9+ 44in", False, {"pdl": "PCL3GUI"}),
    ("HP DesignJet Z9+ 24in", True, {}),
    (PRO, True, {"gloss_enhancer": "OFF"}),                 # the PDF path on the Pro
])
def test_the_opt_in_changes_nothing_elsewhere(monkeypatch, tmp_path, model, roll, params):
    run = (lambda p: _roll_preview(monkeypatch, tmp_path, p, model=model)) if roll else \
          (lambda p: _preview(monkeypatch, tmp_path, p, model=model))
    off, on = _steady(run(params)), _steady(run({**params, "pcl3gui_z9pro": True}))
    for key in _SAME_KEYS:
        assert on.get(key) == off.get(key), key


def _steady(data):
    """The preview without the free disk space, measured anew at each call (CI writes meanwhile)."""
    cost = (data.get("pcl3gui") or {}).get("cost")
    if cost:
        cost.pop("disk_free_bytes", None)
    return data


def _worker(monkeypatch, tmp_path, params, model=PRO):
    from webapp.backend.models import PrintParams
    from webapp.backend.services.print_worker import run_real_job
    monkeypatch.setattr("webapp.backend.services.file_storage.ROOT", tmp_path / "storage")
    monkeypatch.setenv("FREEGLAZ_WORK_DIR", str(tmp_path / "work"))
    seen = []

    def send(job, on_progress=None, **_):
        seen.append(job)
        on_progress("done", {})

    fid = _upload_600ppi(tmp_path)
    events = []
    asyncio.run(run_real_job(fid, PrintParams(**params), sink=events.append,
                             z9=_roll_z9(model, send), capabilities_cache={}))
    return seen, events


def test_worker_sends_the_opted_in_pro_roll_job_with_the_pdf_page(monkeypatch, tmp_path):
    raster, events = _worker(monkeypatch, tmp_path, OPT_IN)
    assert events[-1].stage.value == "done", events[-1].message
    job = raster[0]
    assert (job.pdl, job.media_source, job.page_layout, job.gloss) == \
        ("PCL3GUI", "ROLL", "paperwidth", "OFF")
    assert job.sheet_w_mm == ROLL_24 and job.offset_x_mm == pytest.approx(5.0)
    assert pcl3gui.static_issues(job) == []
    # the same page as the PDF path's corrected job (rc.4): same PJL geometry
    pdf, _ = _worker(monkeypatch, tmp_path, {**OPT_IN, "pdl": "PDF"})
    assert pdf[0].pdl == "PDF" and pjl_geometry(job) == pjl_geometry(pdf[0])


@pytest.mark.parametrize("params,needle", [
    ({"pdl": "PCL3GUI", "pcl3gui_z9pro": True}, "Gloss Enhancer OFF only"),
    ({"pdl": "PCL3GUI", "gloss_enhancer": "OFF"}, "Z9 (base model) only"),
])
def test_worker_refuses_the_pro_without_its_conditions(monkeypatch, tmp_path, params, needle):
    sent, events = _worker(monkeypatch, tmp_path, params)
    assert sent == [] and events[-1].stage.value == "error"
    assert needle in events[-1].message
