"""Copies (lot 186, freeglaz note 197 §B): one job, one PRN, one transmission on both paths;
the printer makes the copies (COPIES = N, PAGECOPIES = 1). What the interface tells apart:
copies asked for, copies and sheets the printer reports, paper estimated, paper reported.
Offline: a local one-connection sink stands for the printer."""
from __future__ import annotations

import asyncio
import re

import numpy as np
import pytest
import tifffile
from PIL import ImageCms

from lib.z9_client import pcl3gui
from lib.z9_client.job_statistics import parse_job_statistics, recorded_mode
from lib.z9_client.printing import PrintJob
from webapp.backend.tests.test_pcl3gui import (IDENT, _ops_to, _Sink, build, golden_image,
                                               make_job, write_tiff)

FIX = __import__("pathlib").Path(__file__).parent / "fixtures"


def _pjl(data: bytes) -> list:
    head = data.split(b"@PJL ENTER LANGUAGE")[0].decode("utf-8", "replace")
    return [l.strip() for l in head.splitlines() if l.strip().startswith("@PJL")]


# ─── PCL3GUI stream ──────────────────────────────────────────────────────

@pytest.mark.parametrize("copies", [1, 2, 99])
def test_pcl3gui_header_job_copies_page_once(tmp_path, copies):
    tif = write_tiff(tmp_path / "g.tif", golden_image())
    job = make_job(tif, 300, 250, copies=copies)
    job.validate()
    lines = _pjl(build(job, tmp_path / "o.prn").prn_path.read_bytes())
    assert lines.count(f"@PJL SET COPIES = {copies}") == 1
    assert lines.count("@PJL SET PAGECOPIES = 1") == 1
    assert sum("COPIES" in l for l in lines) == 2


def test_pcl3gui_copies_change_the_copies_line_only(tmp_path):
    tif = write_tiff(tmp_path / "g.tif", golden_image())
    one = build(make_job(tif, 300, 250), tmp_path / "1.prn").prn_path.read_bytes()
    two = build(make_job(tif, 300, 250, copies=2), tmp_path / "2.prn").prn_path.read_bytes()
    assert two == one.replace(b"@PJL SET COPIES = 1\n", b"@PJL SET COPIES = 2\n", 1)


@pytest.mark.parametrize("copies,ok", [(1, True), (2, True), (99, True), (0, False),
                                       (100, False), (-1, False), (2.5, False)])
def test_pcl3gui_copies_range(copies, ok):
    from types import SimpleNamespace
    job = SimpleNamespace(tiff_path="x.tif", media_source="MANUALFEED", page_layout="paperwidth",
                          quality="HIGH", extra_passes="OFF", rendermode="COLOR", copies=copies)
    issues = pcl3gui.static_issues(job)
    assert (issues == []) is ok, issues
    if not ok:
        assert any("1 to 99 copies" in i for i in issues)


def test_the_cost_of_a_job_does_not_depend_on_copies(tmp_path):
    """PRN size, disk, memory and preparation are those of one copy: never multiplied."""
    tif = write_tiff(tmp_path / "g.tif", golden_image())
    with pcl3gui.TiffRaster(tif) as r:
        cost = pcl3gui.job_cost(r.info, 0, "round")
    assert "copies" not in str(sorted(cost))
    a = build(make_job(tif, 300, 250), tmp_path / "1.prn")
    b = build(make_job(tif, 300, 250, copies=7), tmp_path / "7.prn")
    assert a.size == b.size and a.max_row_bytes == b.max_row_bytes


def test_pcl3gui_three_copies_one_transmission(tmp_path):
    """The sink accepts one connection: a second job from the host would fail."""
    sink = _Sink()
    tif = write_tiff(tmp_path / "g.tif", golden_image())
    job = make_job(tif, 300, 250, copies=3, source_filename="g.tif")
    res = _ops_to(sink).send(job, work_dir=tmp_path / "spool")
    sink.thread.join(5)
    data = bytes(sink.data)
    assert res.sent and sink.connections == 1 and res.prn_path.read_bytes() == data
    assert data.count(b"@PJL JOB NAME=") == 1 and data.count(b"\x1b*r1A") == 1
    assert "@PJL SET COPIES = 3" in _pjl(data) and "@PJL SET PAGECOPIES = 1" in _pjl(data)


# ─── PDF path ────────────────────────────────────────────────────────────

def _pdf_job(tmp_path, copies):
    arr = np.full((600, 400, 3), 30000, np.uint16)
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    tif = tmp_path / "p.tif"
    tifffile.imwrite(tif, arr, resolution=(300, 300), resolutionunit="INCH",
                     extratags=[(34675, "B", len(icc), icc, False)])
    return PrintJob(tiff_path=tif, paper_id="2001", paper_name="HP Premium",
                    media_source="MANUALFEED", sheet_w_mm=210.0, sheet_h_mm=297.0,
                    image_w_mm=400 / 300 * 25.4, image_h_mm=600 / 300 * 25.4,
                    offset_x_mm=40.0, offset_y_mm=50.0, gloss="OFF", quality="HIGH",
                    rendermode="COLOR", max_detail="OFF", drytime="NORMAL", cutter="ON",
                    copies=copies, username="t", source_filename="p.tif")


def test_pdf_three_copies_one_transmission(tmp_path):
    sink = _Sink()
    res = _ops_to(sink).send(_pdf_job(tmp_path, 3), work_dir=tmp_path / "spool")
    sink.thread.join(5)
    data = bytes(sink.data)
    assert res.sent and sink.connections == 1
    assert data.count(b"@PJL JOB NAME=") == 1 and data.count(b"%PDF-") == 1
    lines = _pjl(data)
    assert "@PJL SET COPIES = 3" in lines and "@PJL SET PAGECOPIES = 1" in lines


# ─── API limits ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("copies,status", [(1, 200), (2, 200), (99, 200), (0, 422), (100, 422),
                                           (-1, 422), ("two", 422), (2.5, 422), (None, 422)])
def test_api_copies_limits(monkeypatch, tmp_path, copies, status):
    from webapp.backend.tests.test_pcl3gui_webapp import _preview
    if status == 200:
        data = _preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI", "copies": copies})
        assert data["copies"]["requested"] == copies
        return
    from fastapi.testclient import TestClient
    from webapp.backend.main import app
    from webapp.backend.routes.printing import get_job_store
    from webapp.backend.routes.status import get_z9
    started = []

    class Store:                                # no job may be created
        def create(self, *a, **k):
            started.append(a)

    app.dependency_overrides[get_z9] = lambda: None
    app.dependency_overrides[get_job_store] = lambda: Store()
    try:
        for path in ("/api/print/preview", "/api/print"):
            r = TestClient(app).post(path, json={"file_id": "x", "params": {"copies": copies}})
            assert r.status_code == 422, (path, r.status_code, r.text)
            assert "copies" in r.text
    finally:
        app.dependency_overrides.clear()
    assert started == []                        # refused before any job exists


# ─── preview: estimate, reserve, both paths ─────────────────────────────

def test_preview_sheet_estimate_and_pcl3gui_reserve(monkeypatch, tmp_path):
    from webapp.backend.tests.test_pcl3gui_webapp import _preview
    data = _preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI", "copies": 3})
    assert data["can_print"] is True, data["blocking_issues"]
    assert data["copies"] == {"requested": 3, "estimate": True, "kind": "sheets", "sheets": 3,
                              "sheet_mm": [210.0, 297.0]}
    codes = [r["code"] for r in data["pcl3gui"]["reserves"]]
    assert "copies" in codes
    r = next(r for r in data["pcl3gui"]["reserves"] if r["code"] == "copies")
    assert r["copies"] == 3 and "not verified" in r["text"]
    one = _preview(monkeypatch, tmp_path / "one", {"pdl": "PCL3GUI"})
    assert "copies" not in [r["code"] for r in one["pcl3gui"]["reserves"]]
    assert one["copies"]["requested"] == 1
    # the cost is that of one copy
    assert one["pcl3gui"]["cost"]["prn_max_bytes"] == data["pcl3gui"]["cost"]["prn_max_bytes"]


def test_preview_roll_estimate_is_n_pages(monkeypatch, tmp_path):
    from webapp.backend.tests.test_pcl3gui_roll import _roll_preview
    data = _roll_preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI", "copies": 4})
    c = data["copies"]
    page = data["geometry"]["sheet_height_mm"]
    assert c["kind"] == "roll" and c["per_copy_mm"] == pytest.approx(page, abs=0.05)
    assert c["total_mm"] == pytest.approx(4 * page, abs=0.2) and c["estimate"] is True
    pdf = _roll_preview(monkeypatch, tmp_path / "pdf", {"copies": 4})      # PDF path too
    assert pdf["copies"]["kind"] == "roll" and pdf["copies"]["requested"] == 4


# ─── worker: one job, never multiplied ──────────────────────────────────

@pytest.mark.parametrize("pdl", ["PCL3GUI", "PDF"])
def test_worker_sends_one_job_with_n_copies(monkeypatch, tmp_path, pdl):
    from webapp.backend.tests.test_pcl3gui_webapp import _run_worker
    calls = []

    def send(job, on_progress=None, **_):
        calls.append((job.pdl, job.copies))
        on_progress("done", {})

    _fid, events, coro = _run_worker(monkeypatch, tmp_path, send,
                                     params={"pdl": pdl, "copies": 5})
    asyncio.run(coro)
    assert calls == [(pdl, 5)]
    assert events[-1].stage.value == "done"


# ─── statistics: copies and sheets reported ─────────────────────────────

def test_job_statistics_read_copies_and_sheets():
    jobs = parse_job_statistics((FIX / "job_statistics_roll.xml").read_text(encoding="utf-8"))
    done = [r for r in jobs.values() if r["state"] == "Completed"]
    assert done and all(r["copies"] == 1 and r["sheets"] == 1 for r in done)
    cancelled = [r for r in jobs.values() if r["state"] != "Completed"]
    assert all(r["copies"] in (0, None) for r in cancelled)
    mode = recorded_mode(next(r for r in done if r["passes"]))
    assert mode["copies"] == 1 and mode["sheets"] == 1
