"""Cancellation of a print job, on both print paths (PDF and PCL3GUI).

Before transmission a cancel is effective and nothing reaches the printer; the start
of transmission and the cancel share one lock, so exactly one of them wins; once the
job is being sent, the cancel is refused (409) and the job is never reported as
cancelled nor resent. Nothing here can reach a printer.
"""
from __future__ import annotations

import asyncio
import functools
import json
import threading
from pathlib import Path

import numpy as np
import pytest
import tifffile
from fastapi.testclient import TestClient
from PIL import ImageCms

from lib.z9_client import Z9Client
from lib.z9_client.exceptions import Z9PrintCancelled
from lib.z9_client.printing import PrintControl, PrintJob, TiffInfo
from webapp.backend.main import app
from webapp.backend.routes.status import get_z9
from webapp.backend.services.print_jobs import JobStore
from webapp.backend.tests.test_pcl3gui import _Sink
from webapp.backend.tests.test_pcl3gui_webapp import _fake_z9


# ─── PrintControl ──────────────────────────────────────────────────────────

def test_control_cancel_before_transmission_wins():
    c = PrintControl()
    assert c.cancel() and c.is_set()
    with pytest.raises(Z9PrintCancelled):
        c.check()
    with pytest.raises(Z9PrintCancelled):
        c.begin_transmission()
    assert not c.transmitting


def test_control_refuses_cancel_once_transmitting():
    c = PrintControl()
    c.check()
    c.begin_transmission()
    assert c.transmitting
    assert c.cancel() is False and not c.is_set()


def test_control_race_has_exactly_one_winner():
    for _ in range(500):
        c, barrier, out = PrintControl(), threading.Barrier(2), {}

        def cancel():
            barrier.wait()
            out["cancel"] = c.cancel()

        def transmit():
            barrier.wait()
            try:
                c.begin_transmission()
                out["sent"] = True
            except Z9PrintCancelled:
                out["sent"] = False

        threads = [threading.Thread(target=cancel), threading.Thread(target=transmit)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert out["cancel"] != out["sent"], out


def test_store_shutdown_cancels_controls():
    from webapp.backend.models import PrintParams
    store = JobStore()
    store.create("J", "F", PrintParams())
    c = PrintControl()
    store.attach_control("J", c)
    assert store.get_control("J") is c
    asyncio.run(store.cancel_all())
    assert c.is_set()


# ─── PDF path: PrintOps.send ───────────────────────────────────────────────

def _srgb_icc() -> bytes:
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def _pdf_job(tmp_path: Path) -> PrintJob:
    tif = tmp_path / "photo.tif"
    icc = _srgb_icc()
    y, x = np.mgrid[0:300, 0:400]
    arr = np.stack([x % 256, y % 256, (x + y) % 256], -1).astype(np.uint8)
    tifffile.imwrite(tif, arr, photometric="rgb", resolution=(300, 300), resolutionunit="INCH",
                     extratags=[(34675, "B", len(icc), icc, True)])
    ti = TiffInfo.from_path(tif)
    job = PrintJob(tiff_path=tif, paper_id="0123456789ABCDEF0123456789ABCDEF",
                   media_source="MANUALFEED", sheet_w_mm=210.0, sheet_h_mm=297.0,
                   image_w_mm=ti.width_mm, image_h_mm=ti.height_mm, offset_x_mm=10, offset_y_mm=10,
                   gloss="FULLPAGE", quality="HIGH", rendermode="COLOR", max_detail="OFF")
    job.icc_override = icc
    return job


def _ops(sink: _Sink):
    ops = Z9Client("127.0.0.1").print
    ops.send_raw = functools.partial(ops.send_raw, port=sink.port)
    ops._gloss_enhancer_capable = lambda paper_id: True
    return ops


@pytest.mark.parametrize("stage", ["validate", "pdf", "preflight", "prn"])
def test_pdf_path_cancelled_sends_nothing_and_cleans_up(tmp_path, stage):
    sink = _Sink()
    job, work, control = _pdf_job(tmp_path), tmp_path / "work", PrintControl()

    def on_progress(s, data):
        if s == stage:
            assert control.cancel()

    with pytest.raises(Z9PrintCancelled):
        _ops(sink).send(job, work_dir=work, on_progress=on_progress, control=control)
    sink.srv.close()
    assert sink.connections == 0 and not sink.data
    assert list(work.iterdir()) == []                     # no PDF, no PRN left behind
    assert job.tiff_path.exists()


def test_pdf_path_keeps_a_user_provided_pdf(tmp_path):
    sink = _Sink()
    job = _pdf_job(tmp_path)
    work, control = tmp_path / "work", PrintControl()
    pdf = Z9Client("127.0.0.1").print.build_pdfx4(job, tmp_path / "mine.pdf")
    user_job = PrintJob(pdf_path=pdf, paper_id=job.paper_id, media_source="MANUALFEED",
                        sheet_w_mm=210.0, sheet_h_mm=297.0, image_w_mm=job.image_w_mm,
                        image_h_mm=job.image_h_mm, offset_x_mm=10, offset_y_mm=10)

    def on_progress(s, data):
        if s == "prn":
            control.cancel()

    with pytest.raises(Z9PrintCancelled):
        _ops(sink).send(user_job, work_dir=work, on_progress=on_progress, control=control)
    sink.srv.close()
    assert pdf.exists() and sink.connections == 0
    assert list(work.iterdir()) == []


def test_pdf_path_not_cancelled_is_sent_whole(tmp_path):
    sink = _Sink()
    control = PrintControl()
    res = _ops(sink).send(_pdf_job(tmp_path), work_dir=tmp_path / "work", control=control)
    sink.thread.join(5)
    assert res.sent and bytes(sink.data) == res.prn_path.read_bytes()
    assert control.transmitting and control.cancel() is False


# ─── HTTP: cancel route against a running real worker ──────────────────────

class _GatedSend:
    """Fake ``z9.print.send`` that follows the real contract: checks the control,
    then passes the point of no return, with pauses the test controls."""

    def __init__(self):
        self.started, self.go = threading.Event(), threading.Event()
        self.transmitting, self.go_send = threading.Event(), threading.Event()
        self.sent = False

    def __call__(self, job, on_progress=None, control=None, **_):
        on_progress("validate", {})
        self.started.set()
        assert self.go.wait(10)
        control.check()
        control.begin_transmission()
        on_progress("send", {})
        self.transmitting.set()
        assert self.go_send.wait(10)
        self.sent = True
        on_progress("done", {})


def _start(client, tmp_path, send):
    from webapp.backend.tests.test_pcl3gui import golden_image, write_tiff
    tif = write_tiff(tmp_path / "in.tif", golden_image())
    app.state.use_mock_print = False
    app.state.capabilities_cache = {}
    app.state.paper_icc_cache = {}
    app.dependency_overrides[get_z9] = lambda: _fake_z9(send=send)
    with open(tif, "rb") as f:
        fid = client.post("/api/files", files={"file": ("in.tif", f, "image/tiff")}).json()["file_id"]
    r = client.post("/api/print", json={"file_id": fid, "params": {}})
    assert r.status_code == 202, r.text
    return r.json()["job_id"]


def _terminal(client, job_id):
    with client.stream("GET", f"/api/print/{job_id}/events") as resp:
        for line in resp.iter_lines():
            if line.startswith("data:"):
                payload = json.loads(line[len("data:"):].strip())
                if payload["stage"] in ("cancelled", "done", "error"):
                    return payload
    return None


def test_http_cancel_before_transmission(tmp_path, monkeypatch):
    monkeypatch.setattr("webapp.backend.services.file_storage.ROOT", tmp_path / "storage")
    send = _GatedSend()
    try:
        with TestClient(app) as client:
            job_id = _start(client, tmp_path, send)
            assert send.started.wait(10)
            r = client.post(f"/api/print/{job_id}/cancel")
            assert r.status_code == 202 and r.json() == {"ok": True, "status": "cancelling"}
            send.go.set()
            final = _terminal(client, job_id)
    finally:
        app.dependency_overrides.clear()
        app.state.use_mock_print = False
    assert final["stage"] == "cancelled" and "nothing was sent" in final["message"]
    assert not send.transmitting.is_set() and not send.sent


def test_http_cancel_during_transmission_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr("webapp.backend.services.file_storage.ROOT", tmp_path / "storage")
    send = _GatedSend()
    try:
        with TestClient(app) as client:
            job_id = _start(client, tmp_path, send)
            send.go.set()
            assert send.transmitting.wait(10)
            r = client.post(f"/api/print/{job_id}/cancel")
            assert r.status_code == 409, r.text
            assert r.json()["detail"]["code"] == "transmission_in_progress"
            assert client.get(f"/api/print/{job_id}").json()["status"] != "cancelled"
            send.go_send.set()
            final = _terminal(client, job_id)
    finally:
        app.dependency_overrides.clear()
    assert final["stage"] == "done" and send.sent
