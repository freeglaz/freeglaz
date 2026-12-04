"""After the print: job thumbnail without decoding the full image, Gloss Enhancer on
the page composite, and the demo client's job queue shape."""
from __future__ import annotations

import asyncio
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from webapp.backend.services import job_preview
from webapp.backend.tests.test_pcl3gui import golden_image, write_tiff


def test_thumbnail_never_decodes_the_full_tiff_with_pillow(tmp_path, monkeypatch):
    src = write_tiff(tmp_path / "big.tif", golden_image().astype(np.uint16) * 257)
    # Pillow would refuse this image (DecompressionBombError past 2 x the limit):
    # the loader must not go through Pillow for the TIFF.
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    monkeypatch.setattr(job_preview, "_LOAD_MAX_SIDE_PX", 64)
    img = job_preview._load_first_page(src)
    assert img is not None and img.mode == "RGB" and max(img.size) == 64
    # 16-bit scaled down to 8 bits, not truncated to the low byte
    assert np.asarray(img).mean() > 50


def test_thumbnail_reads_lzw(tmp_path):
    import pyvips
    arr = golden_image()
    p = tmp_path / "lzw.tif"
    pyvips.Image.new_from_array(arr).copy(interpretation="srgb").tiffsave(str(p), compression="lzw")
    out = job_preview._load_first_page(p)
    assert out is not None and out.size == (300, 250)


def _run_with_finalize_spy(monkeypatch, tmp_path, gloss, **extra):
    from webapp.backend.services import job_lifecycle
    from webapp.backend.tests.test_pcl3gui_webapp import _run_worker
    seen = {}

    async def finalize(z9, source, prn, before, composite_kwargs=None):
        seen.update(composite_kwargs)

    monkeypatch.setattr(job_lifecycle, "finalize_submitted_job_async", finalize)

    def send(job, on_progress=None, work_dir=None, control=None, **_):
        prn = Path(work_dir) / "source.prn"
        prn.write_bytes(b"x")
        on_progress("send", {"prn": prn})
        on_progress("done", {})

    _fid, events, coro = _run_worker(monkeypatch, tmp_path, send,
                                     params={"gloss_enhancer": gloss, **extra})
    asyncio.run(coro)
    return seen


def test_composite_shows_the_gloss_enhancer_when_on(monkeypatch, tmp_path):
    assert _run_with_finalize_spy(monkeypatch, tmp_path, "FULLPAGE")["gloss_enhancer"] is True


def test_composite_hides_the_gloss_enhancer_when_off(monkeypatch, tmp_path):
    assert _run_with_finalize_spy(monkeypatch, tmp_path, "OFF")["gloss_enhancer"] is False


@pytest.mark.parametrize("orientation", [0, 90, 180, 270])
def test_composite_gets_the_job_orientation(monkeypatch, tmp_path, orientation):
    """The thumbnail turns the source as the print does: the worker passes the orientation
    with the oriented dimensions."""
    seen = _run_with_finalize_spy(monkeypatch, tmp_path, "OFF", orientation=orientation)
    ref = _run_with_finalize_spy(monkeypatch, tmp_path / "ref", "OFF")
    assert seen["orientation"] == orientation
    turned = orientation in (90, 270)
    assert (seen["image_w_mm"], seen["image_h_mm"]) == (
        (ref["image_h_mm"], ref["image_w_mm"]) if turned else (ref["image_w_mm"], ref["image_h_mm"]))


def test_demo_job_queue_has_the_real_shape():
    from webapp.backend.services.mock_z9 import MockZ9Client
    from webapp.backend.services.z9_jobs_subscriber import Z9JobsSubscriber
    snap = MockZ9Client().jobs.get_jobs_snapshot()
    assert set(Z9JobsSubscriber.EMPTY_SNAPSHOT) <= set(snap) and snap["jobs"] == []


def test_demo_job_queue_polls_and_serves(monkeypatch):
    from webapp.backend.services.mock_z9 import MockZ9Client
    from webapp.backend.services.z9_jobs_subscriber import Z9JobsSubscriber

    async def scenario():
        sub = Z9JobsSubscriber(MockZ9Client(), poll_interval=0.01)
        await sub.start()
        await asyncio.sleep(0.1)
        snap = sub.current_snapshot()
        failures = sub._consecutive_failures
        await sub.stop()
        return snap, failures

    snap, failures = asyncio.run(scenario())
    assert failures == 0 and snap["queue_status"] == "Running" and snap["jobs"] == []
