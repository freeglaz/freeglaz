# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Large PDFs: what is not verified on the Z9 is said, never refused (freeglaz note 199).

ISO 32000-1 advises PDF writers to keep a page within 14,400 units (200 inches, 5080 mm) and
expects 32-bit readers to handle integers up to 2^31 − 1 (an image stream's /Length). pikepdf,
QPDF and the preflight go beyond both; the Z9's interpreter was never shown such a PDF. The
technical details say so, from the real MediaBox (not the image, not the PJL page) and, once
compressed, the real length of the stream (not the raw volume); the job goes on unchanged:
no UserUnit, same geometry.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pikepdf
import pytest

from lib.z9_client import pdf_resources
from lib.z9_client.printing import PrintJob, PrintOps, pdf_page_mm, pjl_geometry, PJL_PER_MM
from webapp.backend.tests.test_pcl3gui import PAPER, _Sink, write_tiff
from webapp.backend.tests.test_pdf_resources import ICC, _ops


def _job(tif, **kw) -> PrintJob:
    fields = dict(tiff_path=tif, paper_id=PAPER, media_source="MANUALFEED", sheet_w_mm=210.0,
                  sheet_h_mm=297.0, image_w_mm=120 / 300 * 25.4, image_h_mm=150 / 300 * 25.4,
                  offset_x_mm=12.5, offset_y_mm=20.0, gloss="OFF", pdl="PDF")
    fields.update(kw)
    job = PrintJob(**fields)
    job.icc_override = ICC
    return job


@pytest.fixture
def tif(tmp_path):
    arr = np.random.default_rng(11).integers(0, 65536, (150, 120, 3), dtype=np.uint16)
    return write_tiff(tmp_path / "small.tif", arr, ppi=300)


@pytest.mark.parametrize("kw", [
    {},
    {"media_source": "ROLL", "sheet_w_mm": 610.0, "sheet_h_mm": 140.0, "offset_x_mm": 5.0,
     "offset_y_mm": 5.0},
    {"media_source": "ROLL", "sheet_w_mm": 609.6, "sheet_h_mm": 6010.0, "offset_x_mm": 5.0,
     "offset_y_mm": 5.0},
    {"media_source": "ROLL", "sheet_w_mm": 609.6, "sheet_h_mm": 140.0, "offset_x_mm": 5.0,
     "offset_y_mm": 5.0, "page_layout": "z9pro_roll"},
], ids=["sheet", "roll", "roll 6 m page", "z9pro roll"])
def test_the_page_size_is_the_mediabox_written(tif, tmp_path, kw):
    job = _job(tif, **kw)
    job.validate()
    pdf = PrintOps(None).build_pdfx4(job, tmp_path / "o.pdf")
    with pikepdf.open(pdf) as p:
        box = [float(v) for v in p.pages[0].obj.MediaBox]
        assert "/UserUnit" not in p.pages[0].obj                   # never added
    w_mm, h_mm = pdf_page_mm(job)
    assert box[2] == pytest.approx(w_mm / 25.4 * 72, abs=1e-6)
    assert box[3] == pytest.approx(h_mm / 25.4 * 72, abs=1e-6)


def test_the_page_threshold_is_200_inches_of_mediabox():
    assert pdf_resources.page_finding(600.0, 5080.0) is None
    f = pdf_resources.page_finding(600.0, 5081.0, pjl_length_mm=5071.0)
    assert (f.kind, f.code) == ("unverified", "pdf_page_over_200in")
    assert f.params == {"page_w_mm": 600.0, "page_h_mm": 5081.0, "advised_mm": 5080.0,
                        "pjl_length_mm": 5071.0}
    assert "not verified" in f.text and "UserUnit" in f.text


def test_the_stream_threshold_is_the_largest_32_bit_integer():
    limit = pdf_resources.PDF_ADVISED_MAX_INT
    assert limit == 2_147_483_647
    assert pdf_resources.stream_finding(limit, 3 * 10**9, measured=True) is None
    est = pdf_resources.stream_finding(limit + 1, 3 * 10**9, measured=False)
    real = pdf_resources.stream_finding(limit + 1, 3 * 10**9, measured=True)
    assert est.code == real.code == "pdf_stream_over_2gib"
    assert "estimate" in est.text and "checked once compressed" in est.text
    assert "image stream is" in real.text and real.params["measured"] is True


def test_a_print_beyond_200_inches_goes_on_with_its_notice(tif, tmp_path):
    """A small image on a 6 m roll page (virtual document): sent unchanged, said once."""
    job = _job(tif, media_source="ROLL", sheet_w_mm=609.6, sheet_h_mm=6010.0, offset_x_mm=5.0,
               offset_y_mm=5.0)
    sink = _Sink()
    res = _ops(sink).send(job, work_dir=tmp_path / "spool")
    sink.thread.join(5)
    assert res.sent
    notes = [w for w in res.warnings if "200 inches" in w]
    assert len(notes) == 1 and "6010.0 mm" in notes[0]
    with pikepdf.open(res.pdf_path) as p:
        assert float(p.pages[0].obj.MediaBox[3]) == pytest.approx(6010.0 / 25.4 * 72)


def test_the_real_stream_length_is_checked_once_compressed(tmp_path, monkeypatch):
    """A flat image: its stream is far shorter than its pixels. With the threshold lowered
    between the two, only the measured length decides, and it is the PDF's own."""
    flat = write_tiff(tmp_path / "flat.tif", np.full((150, 120, 3), 30000, np.uint16), ppi=300)
    raw = 150 * 120 * 6
    seen = []
    real = pdf_resources.stream_finding
    monkeypatch.setattr(pdf_resources, "stream_finding",
                        lambda *a, **k: seen.append((a, k)) or real(*a, **k))

    def send(spool):
        sink = _Sink()
        res = _ops(sink).send(_job(flat), work_dir=tmp_path / spool)
        sink.thread.join(5)
        with pikepdf.open(res.pdf_path) as pdf:
            img = next(iter(pdf.pages[0].obj.Resources.XObject.values()))
            length = len(img.read_raw_bytes())
        return res, length, [w for w in res.warnings if "image stream is" in w]

    monkeypatch.setattr(pdf_resources, "PDF_ADVISED_MAX_INT", raw // 2)     # pixels beyond it
    res, length, notes = send("a")
    assert res.sent and length < raw // 100 and notes == []                # the stream is not
    assert seen[-1] == ((length, raw), {"measured": True})
    monkeypatch.setattr(pdf_resources, "PDF_ADVISED_MAX_INT", length - 1)
    res, _, notes = send("b")
    assert res.sent and len(notes) == 1


def test_the_preview_says_both_in_the_technical_details(tif, monkeypatch):
    from webapp.backend.routes.printing import pdf_resources_preview
    job = _job(tif, media_source="ROLL", sheet_w_mm=609.6, sheet_h_mm=6010.0, offset_x_mm=5.0,
               offset_y_mm=5.0)
    msgs, facts = pdf_resources_preview(tif, job)
    page = [m for m in msgs if m.code == "pdf_page_over_200in"]
    assert len(page) == 1 and page[0].level == "technical"
    assert page[0].params["pjl_length_mm"] == pytest.approx(
        pjl_geometry(job)["paperlength"] / PJL_PER_MM, abs=0.05)
    assert not [m for m in msgs if m.code == "pdf_stream_over_2gib"]
    monkeypatch.setattr(pdf_resources, "PDF_ADVISED_MAX_INT", 10_000)
    msgs, _ = pdf_resources_preview(tif, job)
    stream = [m for m in msgs if m.code == "pdf_stream_over_2gib"]
    assert len(stream) == 1 and stream[0].level == "technical"
    assert stream[0].params["raw_bytes"] == facts["pdf_pixel_bytes"]
    assert stream[0].params["measured"] is False
