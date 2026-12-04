"""Experimental PCL3GUI print path in the web app: preview checks and worker wiring.

The print preview refuses what the PCL3GUI path does not support, with the reason;
the worker builds every job in its own folder of the on-disk working storage, maps the
streamed progress of PCL3GUI, and
tells the worker thread to stop when the job is cancelled. Nothing reaches a printer.
"""
from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import ImageCms

from lib.z9_client import pcl3gui
from lib.z9_client.exceptions import Z9ConnectionError
from lib.z9_client.printing import PrintControl
from webapp.backend.tests.test_pcl3gui import golden_image, golden_image16, write_tiff


def _srgb_icc() -> bytes:
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def _fake_z9(model="HP DesignJet Z9+ 44in", send=None, modes=None, ge_capable=True):
    dashboard = {
        "identification": {"ModelName": model, "SerialNumber": "S", "FwReleaseName": "F"},
        "ink_levels": {}, "ink_warnings": [], "global_status": "Ready",
        "loaded_paper_id": "P", "loaded_paper_name": "FakePaper",
        "loaded_paper_source": "MANUAL_FEED",
        "loaded_paper_width_mm": 210.0, "loaded_paper_length_mm": 297.0,
    }

    class _Device:
        def status(self):
            return dashboard

        def device_status(self):
            return {"ActivitiesOverview": {"MostRelevantActivity": {"Name": "NoActivity"}}}

    class _Paper:
        def get(self, _):
            return {"id": "P", "name": "FakePaper", "category_id": "PHOTO", "is_factory": False}

        def capabilities(self, _):
            # a glossy paper: these jobs print with the Gloss Enhancer on (the default), which
            # is sent only to a paper the printer confirms capable (note 198 §14)
            return {"supports_gloss_enhancer": True} if ge_capable else None

        def supported_printmodes(self, _):
            if modes is None:
                raise Z9ConnectionError("modes not read in this test")
            return modes

    class _Jobs:
        def get_jobs_snapshot(self):
            return {"queue_status": "Running", "number_of_jobs": 0, "modification_number": 0,
                    "timestamp": "", "jobs": []}

    class _Soap:
        def get_profile(self, medium_id, gloss_enhancer="FULLPAGE", color_space="PRINTER_RGB"):
            return {"outcome": "OK", "icc_bytes": _srgb_icc()}

    return SimpleNamespace(device=_Device(), paper=_Paper(), jobs=_Jobs(), soap=_Soap(),
                           print=SimpleNamespace(send=send), host="fake")


def _upload_600ppi(storage_root: Path, ppi=600, arr=None):
    from webapp.backend.services import file_storage
    fid, d = file_storage.new_storage()
    write_tiff(d / "source.tif", golden_image() if arr is None else arr, ppi=ppi)
    return fid


def _preview(monkeypatch, tmp_path, params, model="HP DesignJet Z9+ 44in", ppi=600, arr=None,
             modes=None):
    from fastapi.testclient import TestClient
    from webapp.backend.main import app
    from webapp.backend.routes.status import get_z9
    monkeypatch.setattr("webapp.backend.services.file_storage.ROOT", tmp_path / "storage")
    fid = _upload_600ppi(tmp_path, ppi, arr)
    app.state.capabilities_cache = {}
    app.state.printmodes_cache = {}
    app.state.paper_icc_cache = {}
    app.dependency_overrides[get_z9] = lambda: _fake_z9(model, modes=modes)
    try:
        r = TestClient(app).post("/api/print/preview", json={"file_id": fid, "params": params})
    finally:
        app.dependency_overrides.clear()
    assert r.status_code == 200, r.text
    return r.json()


def _warning_codes(data):
    return [m["code"] for m in data["messages"] if m["level"] == "warning"]


def _notices(data):
    """The PCL3GUI notice (qualified or not, reserves, declared mode): a technical message
    for the technical details and the logs, never a warning of the preview (note 198)."""
    assert not any(w.startswith("PCL3GUI") for w in data["warnings"]), data["warnings"]
    found = [m for m in data["messages"] if m["code"] in ("pcl3gui_qualified",
                                                          "pcl3gui_not_qualified")]
    assert all(m["level"] == "technical" for m in found), found
    return [m["text"] for m in found]


def test_preview_pcl3gui_ok_on_z9_sheet(monkeypatch, tmp_path):
    """An ordinary PCL3GUI print: printable, and no warning of its own (note 198); the test
    file carries no profile, which is the one warning."""
    data = _preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI"})
    assert data["can_print"] is True, data["blocking_issues"]
    assert _warning_codes(data) == ["icc_none"], data["warnings"]   # the test file has no profile
    assert len(_notices(data)) == 1 and "experimental" in _notices(data)[0]
    assert not any(m["code"] == "pdf_promoted_16bit" for m in data["messages"])


def test_preview_pdf_default_unchanged(monkeypatch, tmp_path):
    data = _preview(monkeypatch, tmp_path, {})
    assert data["can_print"] is True
    assert not any("PCL3GUI" in w for w in data["warnings"])


@pytest.mark.parametrize("params,model,ppi,needle", [
    ({"pdl": "PCL3GUI"}, "HP DesignJet Z9+ Pro 64in", 600, "roll only"),   # first roll only
    ({"pdl": "PCL3GUI"}, "HP DesignJet T1700 44in", 600, "the Z9 (base model) and the Z9 Pro only"),
])
def test_preview_pcl3gui_blocks(monkeypatch, tmp_path, params, model, ppi, needle):
    data = _preview(monkeypatch, tmp_path, params, model=model, ppi=ppi)
    assert data["can_print"] is False
    assert any(needle in m for m in data["blocking_issues"]), data["blocking_issues"]


@pytest.mark.parametrize("ppi,status,needle", [
    (600, "qualified", "notes 181-183, 193"),
    (300, "qualified", "note 194 §11 (E1a)"),
    (150, "not_qualified", "Combination not qualified"),
    (1200, "not_qualified", "finer than the rendering"),   # Max Detail OFF
    (50, "not_qualified", "Combination not qualified"),
])
def test_preview_pcl3gui_resolutions(monkeypatch, tmp_path, ppi, status, needle):
    data = _preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI"}, ppi=ppi)
    assert data["can_print"] is True, data["blocking_issues"]
    notices = _notices(data)
    assert len(notices) == 1 and needle in notices[0], data["messages"]
    p = data["pcl3gui"]
    assert p["status"] == status and p["raster_ppi"] == ppi
    assert p["source_ppi"] == [pytest.approx(ppi), pytest.approx(ppi)]
    assert p["requested"] == {"quality": "HIGH", "max_detail": "OFF", "extra_passes": "OFF"}
    if status == "qualified":
        assert p["qualification"]["media"] == "Canson Photolustre RC"
        assert p["same_media"] is False      # the fake printer has paper "P" loaded
    else:
        assert p["qualification"] is None
    if ppi < 72:
        assert any("Low resolution" in w for w in data["warnings"])


@pytest.mark.parametrize("ppi,status,needle", [
    (600, "qualified", "note 194 §11 (E1b)"),
    (1200, "qualified", "note 194 §11 (E1c)"),
    (300, "not_qualified", "Combination not qualified (quality HIGH, Max Detail ON)"),
])
def test_preview_pcl3gui_max_detail_on(monkeypatch, tmp_path, ppi, status, needle):
    """Max Detail is no longer refused on PCL3GUI, and is never changed: the user's
    choice goes as it is, with the status of the combination."""
    data = _preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI", "max_detail": "ON"}, ppi=ppi)
    assert data["can_print"] is True, data["blocking_issues"]
    notices = _notices(data)
    assert len(notices) == 1 and needle in notices[0], data["messages"]
    assert data["pcl3gui"]["status"] == status
    assert data["pcl3gui"]["requested"]["max_detail"] == "ON"
    assert data["pcl3gui"]["declared_rendering_ppi"] == 1200


def test_preview_pcl3gui_cost_is_information(monkeypatch, tmp_path):
    data = _preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI"})
    c = data["pcl3gui"]["cost"]
    assert c["pixels"] == 300 * 250 and c["raster_bytes"] == 300 * 250 * 3
    assert c["notes"] == [] and c["disk_free_bytes"] > 0
    assert not any("disk" in w for w in data["warnings"])


@pytest.mark.parametrize("free,blocked,warned", [
    (10**12, False, False),
    (100_000_000, False, True),     # the job needs ~67 MB (margin + PRN): more than half
    (1_000_000, True, False),
])
def test_preview_pcl3gui_disk_space(monkeypatch, tmp_path, free, blocked, warned):
    from webapp.backend.services import print_worker
    monkeypatch.setattr(print_worker, "_free_bytes", lambda _p: free)
    data = _preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI"})
    assert data["can_print"] is (not blocked)
    assert any("Not enough free space" in m for m in data["blocking_issues"]) is blocked
    assert any("more than half" in w for w in data["warnings"]) is warned


def test_preview_pcl3gui_anisotropic_is_refused(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from webapp.backend.main import app
    from webapp.backend.routes.status import get_z9
    from webapp.backend.services import file_storage
    import tifffile
    monkeypatch.setattr("webapp.backend.services.file_storage.ROOT", tmp_path / "storage")
    fid, d = file_storage.new_storage()
    tifffile.imwrite(d / "source.tif", golden_image(), photometric="rgb", metadata=None,
                     resolution=(300, 600), resolutionunit="INCH")
    app.state.capabilities_cache = {}
    app.state.paper_icc_cache = {}
    app.dependency_overrides[get_z9] = lambda: _fake_z9()
    try:
        data = TestClient(app).post("/api/print/preview",
                                    json={"file_id": fid, "params": {"pdl": "PCL3GUI"}}).json()
        pdf = TestClient(app).post("/api/print/preview",
                                   json={"file_id": fid, "params": {}}).json()
    finally:
        app.dependency_overrides.clear()
    assert data["can_print"] is False
    assert any("resolutions differ" in m for m in data["blocking_issues"]), data["blocking_issues"]
    assert data["pcl3gui"]["status"] == "incompatible"
    assert pdf["can_print"] is True and pdf["pcl3gui"] is None


def _run_worker(monkeypatch, tmp_path, send, params=None, model="HP DesignJet Z9+ 44in"):
    from webapp.backend.models import PrintParams
    from webapp.backend.services.print_worker import run_real_job
    monkeypatch.setattr("webapp.backend.services.file_storage.ROOT", tmp_path / "storage")
    monkeypatch.setenv("FREEGLAZ_WORK_DIR", str(tmp_path / "work"))
    fid = _upload_600ppi(tmp_path)
    events = []
    params = {"pdl": "PCL3GUI"} if params is None else params
    coro = run_real_job(fid, PrintParams(**params), sink=events.append,
                        z9=_fake_z9(model, send), capabilities_cache={})
    return fid, events, coro


def test_worker_pcl3gui_spool_on_disk_progress_and_cleanup(monkeypatch, tmp_path):
    seen = {}

    def send(job, on_progress=None, work_dir=None, control=None, **_):
        seen.update(pdl=job.pdl, work_dir=Path(work_dir), control=control,
                    max_detail=job.max_detail)
        assert Path(work_dir).is_dir()
        on_progress("raster", {"done": 50, "total": 100})
        on_progress("raster_check", {"done": 1, "total": 4})
        on_progress("sending", {"done": 3, "total": 4})
        on_progress("done", {})

    _fid, events, coro = _run_worker(monkeypatch, tmp_path, send)
    asyncio.run(coro)
    assert seen["pdl"] == "PCL3GUI" and isinstance(seen["control"], PrintControl)
    assert seen["work_dir"].parent == tmp_path / "work" / "jobs"
    assert not seen["work_dir"].exists()                     # removed after the job
    progress = [(e.stage.value, e.progress) for e in events]
    assert ("rendering", 44) in progress and ("preflight", 73) in progress
    assert ("sending", 95) in progress and progress[-1] == ("done", 100)
    # the measured steps carry what was done of what: the interface's only percentages
    measured = [(e.data["step"], e.data["done"], e.data["total"]) for e in events
                if e.data and "total" in e.data]
    assert measured == [("raster", 50, 100), ("raster_check", 1, 4), ("sending", 3, 4)]
    assert events[0].data == {"step": "init"}


def test_worker_pcl3gui_sends_max_detail_as_chosen(monkeypatch, tmp_path):
    seen = {}

    def send(job, on_progress=None, **_):
        seen["max_detail"] = job.max_detail
        on_progress("done", {})

    _fid, _events, coro = _run_worker(monkeypatch, tmp_path, send,
                                      params={"pdl": "PCL3GUI", "max_detail": "ON"})
    asyncio.run(coro)
    assert seen["max_detail"] == "ON"


def test_worker_pdf_path_job_folder_and_control(monkeypatch, tmp_path):
    seen = {}

    def send(job, on_progress=None, **kw):
        seen.update(kw=kw, pdl=job.pdl)
        assert Path(kw["work_dir"]).is_dir()
        (Path(kw["work_dir"]) / "source.pdf").write_bytes(b"%PDF")

    _fid, events, coro = _run_worker(monkeypatch, tmp_path, send, params={})
    asyncio.run(coro)
    assert seen["pdl"] == "PDF" and sorted(seen["kw"]) == ["control", "work_dir"]
    assert isinstance(seen["kw"]["control"], PrintControl)
    assert Path(seen["kw"]["work_dir"]).parent == tmp_path / "work" / "jobs"
    assert not Path(seen["kw"]["work_dir"]).exists()          # removed after the job


def test_worker_pcl3gui_refused_on_the_z9pro_manual_feed(monkeypatch, tmp_path):
    def send(*a, **k):
        raise AssertionError("must not be called")

    _fid, events, coro = _run_worker(monkeypatch, tmp_path, send, model="HP DesignJet Z9+ Pro 64in")
    asyncio.run(coro)
    assert events[-1].stage.value == "error"
    assert "roll only" in events[-1].message


def test_worker_task_cancel_cancels_the_control(monkeypatch, tmp_path):
    started, release, seen = threading.Event(), threading.Event(), {}

    def send(job, on_progress=None, work_dir=None, control=None, **_):
        seen["cancel"] = control
        started.set()
        release.wait(5)

    async def scenario():
        _fid, _events, coro = _run_worker(monkeypatch, tmp_path, send)
        task = asyncio.ensure_future(coro)
        for _ in range(500):
            if started.is_set() or task.done():
                break
            await asyncio.sleep(0.01)
        assert started.is_set(), _events
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert seen["cancel"].is_set()
        release.set()

    asyncio.run(scenario())


# ─── 16 -> 8-bit quantisation (lib/z9_client/quantize.py) ──────────────────

def test_params_quantization_default_and_values():
    from pydantic import ValidationError
    from webapp.backend.models import PrintParams
    assert PrintParams().quantization == "round"
    for m in ("round", "bluenoise", "ostromoukhov", "bluenoise_tri"):
        assert PrintParams(pdl="PCL3GUI", quantization=m).quantization == m
    with pytest.raises(ValidationError):
        PrintParams(pdl="PCL3GUI", quantization="floyd")


@pytest.mark.parametrize("method", ["round", "bluenoise", "bluenoise_tri"])
def test_preview_16bit_reduction_is_no_warning(monkeypatch, tmp_path, method):
    """The 16 -> 8-bit reduction is how the path sends a 16-bit file, not a risk: the
    preview gives the source depth, the interface shows the chosen method by its control."""
    data = _preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI", "quantization": method}, arr=golden_image16())
    assert data["can_print"] is True, data["blocking_issues"]
    assert _warning_codes(data) == ["icc_none"], data["warnings"]   # the test file has no profile
    assert data["pcl3gui"]["source_bits"] == 16 and data["source"]["bits"] == 16


def test_preview_blocks_ostromoukhov_without_kernel_16bit_only(monkeypatch, tmp_path):
    from lib.z9_client import native
    monkeypatch.setattr(native, "library_path", lambda: tmp_path / "missing.so")
    native._reset_for_tests()
    try:
        params = {"pdl": "PCL3GUI", "quantization": "ostromoukhov"}
        data = _preview(monkeypatch, tmp_path / "a", params, arr=golden_image16())
        assert data["can_print"] is False
        assert any("Ostromoukhov" in m and "unavailable" in m for m in data["blocking_issues"])
        data = _preview(monkeypatch, tmp_path / "b", params)          # 8-bit: nothing to quantise
        assert data["can_print"] is True, data["blocking_issues"]
    finally:
        native._reset_for_tests()


def test_worker_passes_the_quantization_to_the_job(monkeypatch, tmp_path):
    seen = {}

    def send(job, on_progress=None, **_):
        seen.update(quantization=job.quantization, pdl=job.pdl)
        on_progress("done", {"quant_requested": job.quantization, "quant_applied": "none"})

    _fid, events, coro = _run_worker(monkeypatch, tmp_path, send,
                                     params={"pdl": "PCL3GUI", "quantization": "bluenoise_tri"})
    asyncio.run(coro)
    assert seen == {"quantization": "bluenoise_tri", "pdl": "PCL3GUI"}
    done = events[-1]
    assert done.stage.value == "done"


def test_preview_pcl3gui_larger_than_printed_keeps_one_notice(monkeypatch, tmp_path):
    """1200 ppi, Max Detail ON (qualified by E1c, 8976 px wide): a 9000 px raster is beyond
    the printed size and its rows beyond any received; said in the one notice, not refused."""
    arr = np.ascontiguousarray(np.tile(golden_image(), (2, 30, 1))[:480, :9000])
    data = _preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI", "max_detail": "ON"}, ppi=1200,
                    arr=arr)
    assert data["can_print"] is True, data["blocking_issues"]
    p = data["pcl3gui"]
    assert p["status"] == "qualified" and p["raster_px"] == [9000, 480]
    assert [r["code"] for r in p["reserves"]] == ["size", "rows"]
    assert p["row_bytes_estimate"] == pcl3gui.row_bytes_estimate(9000)
    assert p["page_length_mm"] > 0
    notices = _notices(data)
    assert len(notices) == 1 and "8976 x 3780 px" in notices[0] and "20192 bytes" in notices[0]
    codes = [m["code"] for m in data["messages"] if m["level"] == "technical"]
    assert "pcl3gui_reserve_size" in codes and "pcl3gui_reserve_rows" in codes


def test_preview_pcl3gui_within_printed_size_has_no_reserve(monkeypatch, tmp_path):
    data = _preview(monkeypatch, tmp_path, {"pdl": "PCL3GUI"})
    assert data["pcl3gui"]["reserves"] == [] and data["pcl3gui"]["raster_px"] == [300, 250]
