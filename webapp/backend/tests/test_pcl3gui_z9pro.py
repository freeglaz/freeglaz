# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""PCL3GUI on the Z9 Pro: experimental, on the first roll (note 200).

Never printed on a Z9 Pro, which the preview says. The engine chosen in Settings is the only
choice: the Z9 Pro opt-in of 0.1.17-rc.4 is gone, and a request still carrying it is accepted
and treated the same. The Gloss Enhancer follows the policy of every path: ON only on a paper
the printer confirms capable, read with the resident profile of the same Gloss Enhancer, never
changed silently. The model identification, the roll geometry and the first roll stay
required. The Pro roll job carries the historical page (``paperwidth``), so its PJL page is the
PDF path's; the PDF path on a Pro roll warns about its known cropping. Nothing reaches a
printer.
"""
from __future__ import annotations

import asyncio

import pytest
from pydantic import ValidationError

from lib.z9_client import pcl3gui
from lib.z9_client.printing import pjl_geometry
from webapp.backend.tests.test_pcl3gui_roll import ROLL_24, _roll_preview, _roll_z9, pjl
from webapp.backend.tests.test_pcl3gui_webapp import _preview, _upload_600ppi, _warning_codes

PRO = "HP DesignJet Z9+ Pro 64in"
Z9 = "HP DesignJet Z9+ 24in"
PCL3GUI = {"pdl": "PCL3GUI"}
GE = pytest.mark.parametrize("ge", ["OFF", "FULLPAGE"])


def test_the_removed_opt_in_is_accepted_and_ignored():
    from webapp.backend.models import PrintParams
    for value in (True, False):
        p = PrintParams(pdl="PCL3GUI", pcl3gui_z9pro=value)
        assert "pcl3gui_z9pro" not in p.model_dump() and p.pdl == "PCL3GUI"
    with pytest.raises(ValidationError):             # every other unknown field is still refused
        PrintParams(pcl3gui_z9pro_typo=True)


@GE
def test_preview_pro_roll_is_printable_with_a_warning(monkeypatch, tmp_path, ge):
    data = _roll_preview(monkeypatch, tmp_path, {**PCL3GUI, "gloss_enhancer": ge}, model=PRO)
    assert data["can_print"] is True, data["blocking_issues"]
    codes = _warning_codes(data)
    assert "pcl3gui_z9pro_experimental" in codes, data["messages"]
    assert "z9pro_pdf_crop_risk" not in codes                  # the PDF path's, not this one's
    assert data["pcl3gui"]["status"] == "not_qualified"        # never printed on a Z9 Pro
    g = data["geometry"]
    assert g["media_source"] == "ROLL" and g["page_layout"] == "paperwidth"
    assert g["pjl_left_margin_mm"] == pytest.approx(5.0)


@pytest.mark.parametrize("model,source,needle", [
    (PRO, "ROLL2", "ROLL2"),                                   # first roll only
    ("HP DesignJet T1700 44in", "ROLL", "the Z9 (base model) and the Z9 Pro only"),
])
def test_preview_refusals_kept(monkeypatch, tmp_path, model, source, needle):
    data = _roll_preview(monkeypatch, tmp_path, {**PCL3GUI, "pcl3gui_z9pro": True},
                         model=model, source=source)
    assert data["can_print"] is False
    assert any(needle in m for m in data["blocking_issues"]), data["blocking_issues"]
    assert "pcl3gui_z9pro_experimental" not in _warning_codes(data)


def test_preview_pro_manual_feed_is_refused(monkeypatch, tmp_path):
    data = _preview(monkeypatch, tmp_path, PCL3GUI, model=PRO)
    assert data["can_print"] is False
    assert any("roll only" in m for m in data["blocking_issues"]), data["blocking_issues"]


@pytest.mark.parametrize("model,roll,params,warned", [
    (PRO, True, {}, True),                                     # PDF on a Pro roll
    (PRO, True, {"gloss_enhancer": "OFF"}, True),
    (PRO, False, {}, False),                                   # not seen on a sheet
    (Z9, True, {}, False),
    (PRO, True, PCL3GUI, False),
])
def test_preview_pdf_on_a_pro_roll_warns_about_cropping(monkeypatch, tmp_path, model, roll,
                                                        params, warned):
    data = (_roll_preview(monkeypatch, tmp_path, params, model=model) if roll
            else _preview(monkeypatch, tmp_path, params, model=model))
    assert ("z9pro_pdf_crop_risk" in _warning_codes(data)) is warned, data["messages"]
    if warned:
        assert data["can_print"] is True, data["blocking_issues"]     # said, never refused


_SAME_KEYS = ("can_print", "blocking_issues", "warnings", "messages", "geometry", "pcl3gui")


@pytest.mark.parametrize("model,roll,params", [
    (Z9, True, PCL3GUI),
    (Z9, True, {**PCL3GUI, "gloss_enhancer": "OFF"}),
    ("HP DesignJet Z9+ 44in", False, PCL3GUI),
    (Z9, True, {}),
    (PRO, True, PCL3GUI),
    (PRO, True, {"gloss_enhancer": "OFF"}),
])
def test_the_removed_opt_in_changes_nothing(monkeypatch, tmp_path, model, roll, params):
    run = (lambda p: _roll_preview(monkeypatch, tmp_path, p, model=model)) if roll else \
          (lambda p: _preview(monkeypatch, tmp_path, p, model=model))
    without, with_key = _steady(run(params)), _steady(run({**params, "pcl3gui_z9pro": True}))
    for key in _SAME_KEYS:
        assert with_key.get(key) == without.get(key), key


def _steady(data):
    """The preview without the free disk space, measured anew at each call (CI writes meanwhile)."""
    cost = (data.get("pcl3gui") or {}).get("cost")
    if cost:
        cost.pop("disk_free_bytes", None)
    return data


def _worker(monkeypatch, tmp_path, params, model=PRO, ge_capable=True):
    """Run a real print job on a fake printer; return the jobs sent, the events and the Gloss
    Enhancer of each resident profile read."""
    from webapp.backend.models import PrintParams
    from webapp.backend.services.print_worker import run_real_job
    monkeypatch.setattr("webapp.backend.services.file_storage.ROOT", tmp_path / "storage")
    monkeypatch.setenv("FREEGLAZ_WORK_DIR", str(tmp_path / "work"))
    seen, residents = [], []

    def send(job, on_progress=None, **_):
        seen.append(job)
        on_progress("done", {})

    z9 = _roll_z9(model, send)
    z9.paper.capabilities = lambda _: {"supports_gloss_enhancer": ge_capable}
    get_profile = z9.soap.get_profile
    z9.soap.get_profile = lambda **kw: (residents.append(kw["gloss_enhancer"]),
                                        get_profile(**kw))[1]
    fid = _upload_600ppi(tmp_path)
    events = []
    asyncio.run(run_real_job(fid, PrintParams(**params), sink=events.append,
                             z9=z9, capabilities_cache={}))
    return seen, events, residents


@GE
def test_worker_sends_the_pro_roll_job_with_the_pdf_page(monkeypatch, tmp_path, ge):
    params = {**PCL3GUI, "gloss_enhancer": ge}
    raster, events, residents = _worker(monkeypatch, tmp_path, params)
    assert events[-1].stage.value == "done", events[-1].message
    job = raster[0]
    assert (job.pdl, job.media_source, job.page_layout, job.gloss) == \
        ("PCL3GUI", "ROLL", "paperwidth", ge)                  # the Gloss Enhancer as asked
    assert residents == [ge]                                   # its resident, read with it
    assert job.sheet_w_mm == ROLL_24 and job.offset_x_mm == pytest.approx(5.0)
    assert pcl3gui.static_issues(job) == []
    b = pcl3gui.build_prn(job, tmp_path / "pro.prn", pjl_geometry(job), username="u",
                          timestamp="t", job_uuid="0" * 32, job_name="pro", check_disk=False)
    assert pjl(b.prn_path.read_bytes())["GLOSSENHANCER"] == ge
    # the same page as the PDF path's job (rc.4): same PJL geometry
    pdf, _, _ = _worker(monkeypatch, tmp_path, {**params, "pdl": "PDF"})
    assert pdf[0].pdl == "PDF" and pjl_geometry(job) == pjl_geometry(pdf[0])


@pytest.mark.parametrize("capable,code", [(False, "gloss_unsupported"),
                                          (None, "gloss_unverified")])
def test_worker_refuses_the_gloss_enhancer_the_paper_does_not_take(monkeypatch, tmp_path,
                                                                  capable, code):
    sent, events, residents = _worker(monkeypatch, tmp_path,
                                      {**PCL3GUI, "gloss_enhancer": "FULLPAGE"}, ge_capable=capable)
    assert sent == [] and residents == []                      # refused before anything is read
    assert events[-1].stage.value == "error"
    assert events[-1].data["message_code"] == code             # never switched to OFF


def test_worker_refuses_another_designjet(monkeypatch, tmp_path):
    sent, events, _ = _worker(monkeypatch, tmp_path,
                              {**PCL3GUI, "gloss_enhancer": "OFF", "pcl3gui_z9pro": True},
                              model="HP DesignJet T1700 44in")
    assert sent == [] and events[-1].stage.value == "error"
    assert "the Z9 (base model) and the Z9 Pro only" in events[-1].message
