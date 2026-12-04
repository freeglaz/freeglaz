# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Memory and disk of the PDF path, estimated before anything costly (freeglaz note 199).

1. The estimate never falls below what was measured with this code (note 199 §14: full builds
   from 23 to 301 Mpx, and the reading paths: tifffile, libvips, one strip or many, 8 or 16
   bits, alpha, rotation), and stays within reason above it.
2. The assessment refuses only what is established (the prepared pixels alone beyond the
   hard ceiling), warns on a risk, and says nothing for an ordinary job.
3. At print time: memory refused before the TIFF is read; the disk checked once the stream is
   compressed and before anything is written, then before the PRN; nothing sent.
4. The preview and the worker carry the codes and the figures. Resources are simulated: no
   real exhaustion of memory or disk.
"""
from __future__ import annotations

import functools
from pathlib import Path

import numpy as np
import pytest

from lib.z9_client import Z9Client, host_resources, pdf_resources
from lib.z9_client.exceptions import Z9ResourceError
from lib.z9_client.printing import PrintJob, PrintOps
from webapp.backend.tests.test_pcl3gui import PAPER, _Sink, write_tiff

MB = 1_000_000
ICC = (Path(__file__).resolve().parents[3] / "lib" / "z9_client" / "assets"
       / "sRGB_IEC61966-2.1.icc").read_bytes()
PLENTY = host_resources.Memory(available=64 * 10**9, ceiling=128 * 10**9, total=64 * 10**9,
                               source="test")

# ── 1. against the measurements ───────────────────────────────────────────────
# Full builds (note 199 §14, bench_pdf.py; the pixels freed once compressed, no tobytes()
# copy): peak above the process baseline, Flate ratio.
#   name, W, H, channels, bits, compression, libvips, largest stored segment, peak MB, ratio
BUILDS = [
    ("E2 VIF RGBA 16", 3933, 5906, 4, 16, "NONE", False, 31_464, 393.1, 0.911),
    ("E4 61 Mpx", 9504, 6336, 3, 16, "NONE", False, 3_649_536, 1025.4, 0.917),
    ("P8 61 Mpx 8-bit photo", 9504, 6336, 3, 8, "NONE", False, 1_824_768, 904.5, 0.409),
    ("E5 150 Mpx", 15000, 10000, 3, 16, "NONE", False, 11_520_000, 2560.8, 0.922),
    ("E5r rotated", 15000, 10000, 3, 16, "NONE", False, 11_520_000, 2566.8, 0.925),
    ("E6 60x90 600 ppi", 14173, 21260, 3, 16, "NONE", False, 21_769_728, 5212.6, 0.941),
    ("E9 poster 8-bit LZW", 19866, 14034, 3, 8, "LZW", True, 31_740, 4292.1, 0.097),
    # noise, one LZW strip: compresses far worse than a photograph, beyond the typical ratio:
    # only the incompressible bound must hold
    ("noise 16-bit LZW one strip", 5000, 5000, 3, 16, "LZW", True, 169_416_999, 533.8, 1.000),
    ("noise 8-bit LZW one strip", 5000, 5000, 3, 8, "LZW", True, 84_708_504, 599.8, 0.861),
]
# The 501 Mpx build of note 199 (9.88 GB, N + 3 C then) was not replayed with this code.
# Reading only (_load_tiff_for_pdf, 5000 x 5000, note 199 §14, lecture2.py).
READS = [
    ("LZW 16 one strip", 3, 16, "LZW", True, 169_417_000, 368.4),
    ("LZW 16 strips", 3, 16, "LZW", True, 5_300_000, 322.9),
    ("LZW 8 one strip", 3, 8, "LZW", True, 84_700_000, 575.9),
    ("LZW 8 strips", 3, 8, "LZW", True, 2_600_000, 475.3),
    ("LZW 16 RGBA strips", 4, 16, "LZW", True, 5_700_000, 427.5),
    ("Deflate 16 one strip", 3, 16, "ADOBE_DEFLATE", False, 150_000_000, 449.7),
    ("Deflate 16 strips", 3, 16, "ADOBE_DEFLATE", False, 500_000, 459.1),
    ("none 16 one strip", 3, 16, "NONE", False, 150_000_000, 299.9),
]


def _cost(W, H, S, bits, comp, vips, stored):
    return pdf_resources.estimate_from(width=W, height=H, channels=S, bits=bits, compression=comp,
                                       compressed=comp != "NONE", libvips=vips,
                                       stored_max_segment=stored, source_bytes=W * H * S * bits // 8)


@pytest.mark.parametrize("name,W,H,S,bits,comp,vips,stored,peak_mb,ratio", BUILDS,
                         ids=[b[0] for b in BUILDS])
def test_the_estimate_covers_every_measured_build(name, W, H, S, bits, comp, vips, stored,
                                                  peak_mb, ratio):
    c = _cost(W, H, S, bits, comp, vips, stored)
    assert c.memory_max_bytes >= peak_mb * MB, name                 # any content
    if ratio <= pdf_resources.TYPICAL_STREAM_RATIO[bits]:           # photographs, renders
        assert c.memory_estimate_bytes >= peak_mb * MB, name
    assert c.memory_estimate_bytes <= 1.25 * peak_mb * MB + 200 * MB, name    # not absurdly high
    assert c.memory_min_bytes <= peak_mb * MB, name                 # a true lower bound
    assert c.memory_max_bytes >= c.memory_estimate_bytes


@pytest.mark.parametrize("name,S,bits,comp,vips,stored,peak_mb", READS, ids=[r[0] for r in READS])
def test_the_estimate_covers_every_measured_reading(name, S, bits, comp, vips, stored, peak_mb):
    c = _cost(5000, 5000, S, bits, comp, vips, stored)
    assert c.memory_reading_bytes + pdf_resources.PROCESS_MARGIN_BYTES >= peak_mb * MB, name
    # the libvips allowance covers the most it was seen to keep (an 8-bit single strip: about
    # 200 MB beyond the arrays) and so over-covers the other libvips readings
    assert c.memory_reading_bytes <= 1.6 * peak_mb * MB + 100 * MB, name
    # exactly 2 N of arrays; the measured RSS can be a few hundred kB lower (the allocator
    # reuses pages already counted in the baseline): 0.5 % of measurement resolution
    assert c.memory_min_bytes <= peak_mb * MB * 1.005, name


def test_the_estimate_reads_the_header_only(tmp_path):
    tif = write_tiff(tmp_path / "a.tif", np.zeros((40, 50, 3), np.uint16), ppi=300)
    c = pdf_resources.estimate(tif, icc_bytes=1_000_000)
    assert (c.width, c.height, c.channels, c.bits, c.reader) == (50, 40, 3, 16, "tifffile")
    assert c.pdf_pixel_bytes == 50 * 40 * 6 and c.extra_channels == 0
    assert c.pdf_estimate_bytes > 1_000_000                          # the resident counts
    assert c.temp_disk_estimate_bytes == 2 * c.pdf_estimate_bytes + pdf_resources.PRN_HEADER_BYTES


# ── 2. the assessment ─────────────────────────────────────────────────────────
BIG = _cost(7075, 70866, 3, 16, "NONE", False, 2_716_800)          # 501 Mpx, 16-bit
SMALL = _cost(6000, 4000, 3, 16, "NONE", False, 100_000)            # 24 Mpx


def _codes(found):
    return [(f.kind, f.code) for f in found]


def test_an_ordinary_job_says_nothing():
    assert pdf_resources.assess(SMALL, "/w", memory=PLENTY, free=10**12, in_memory=False) == []


def test_unknown_resources_say_nothing():
    unknown = host_resources.Memory(None, None, None, "unknown")
    assert _codes(pdf_resources.assess(SMALL, "/w", memory=unknown, free=None,
                                       in_memory=None)) == []


def test_memory_is_refused_only_when_established():
    # the prepared pixels alone (2 N = 6 GB) exceed the hard ceiling: refused
    tight = host_resources.Memory(available=4 * 10**9, ceiling=5 * 10**9, total=4 * 10**9,
                                  source="test")
    found = pdf_resources.assess(BIG, "/w", memory=tight, free=10**12, in_memory=False)
    assert ("refusal", "memory_insufficient") in _codes(found)
    f = next(f for f in found if f.code == "memory_insufficient")
    assert f.params == {"need_bytes": BIG.memory_min_bytes, "ceiling_bytes": 5 * 10**9}
    # the estimate (8.8 GB) beyond what is available now, the ceiling above the minimum:
    # a risk, never a refusal
    short = host_resources.Memory(available=6 * 10**9, ceiling=40 * 10**9, total=32 * 10**9,
                                  source="test")
    found = pdf_resources.assess(BIG, "/w", memory=short, free=10**12, in_memory=False)
    assert _codes(found)[0] == ("risk", "memory_risk") and "refusal" not in str(_codes(found))
    # no hard ceiling known (macOS, Windows): never refused
    soft = host_resources.Memory(available=2 * 10**9, ceiling=None, total=8 * 10**9, source="test")
    assert ("refusal", "memory_insufficient") not in _codes(
        pdf_resources.assess(BIG, "/w", memory=soft, free=10**12, in_memory=False))


def test_the_disk_is_a_risk_before_compression_never_a_refusal():
    need = BIG.temp_disk_estimate_bytes
    assert _codes(pdf_resources.assess(BIG, "/w", memory=PLENTY, free=need - 1,
                                       in_memory=False))[0] == ("risk", "disk_short")
    assert ("risk", "disk_over_half") in _codes(
        pdf_resources.assess(BIG, "/w", memory=PLENTY, free=need + 1, in_memory=False))
    assert not any(c.startswith("disk") for _k, c in _codes(
        pdf_resources.assess(BIG, "/w", memory=PLENTY, free=3 * need, in_memory=False)))


def test_a_folder_in_memory_counts_its_files_as_memory():
    mem = host_resources.Memory(available=BIG.memory_estimate_bytes + 10**9, ceiling=10**12,
                                total=10**12, source="test")
    assert "memory_risk" not in [c for _k, c in _codes(
        pdf_resources.assess(BIG, "/w", memory=mem, free=10**12, in_memory=False))]
    found = pdf_resources.assess(BIG, "/tmpfs", memory=mem, free=10**12, in_memory=True)
    assert ("risk", "memory_risk") in _codes(found) and ("info", "workdir_in_memory") in _codes(found)


def test_long_jobs_are_said_as_on_pcl3gui():
    found = _codes(pdf_resources.assess(BIG, "/w", memory=PLENTY, free=10**12, in_memory=False))
    assert ("info", "long_transmission") in found                 # PDF about 2.9 GB
    assert ("info", "long_preparation") not in found              # about 64 s


# ── 3. at print time ──────────────────────────────────────────────────────────
def _job(tif, w_px=500, h_px=600) -> PrintJob:
    job = PrintJob(tiff_path=tif, paper_id=PAPER, media_source="MANUALFEED", sheet_w_mm=210.0,
                   sheet_h_mm=297.0, image_w_mm=w_px / 600 * 25.4, image_h_mm=h_px / 600 * 25.4,
                   offset_x_mm=12.5, offset_y_mm=20.0, gloss="OFF", pdl="PDF")
    job.icc_override = ICC
    return job


@pytest.fixture
def noise(tmp_path):
    arr = np.random.default_rng(3).integers(0, 65536, (600, 500, 3), dtype=np.uint16)
    return write_tiff(tmp_path / "noise.tif", arr)                 # PDF ≈ 1.8 MB


def _ops(sink):
    ops = Z9Client("127.0.0.1").print
    ops.send_raw = functools.partial(ops.send_raw, port=sink.port)
    return ops


def test_memory_is_refused_before_the_tiff_is_read(noise, tmp_path, monkeypatch):
    monkeypatch.setattr(host_resources, "memory", lambda: host_resources.Memory(
        available=10**6, ceiling=2 * 10**6, total=10**6, source="test"))
    monkeypatch.setattr(PrintOps, "_load_tiff_for_pdf",
                        lambda *a, **k: pytest.fail("the TIFF was read"))
    sink = _Sink()
    with pytest.raises(Z9ResourceError) as e:
        _ops(sink).send(_job(noise), work_dir=tmp_path / "spool")
    sink.srv.close()
    assert e.value.code == "memory_insufficient" and e.value.params["ceiling_bytes"] == 2 * 10**6
    assert sink.connections == 0 and list((tmp_path / "spool").iterdir()) == []


def test_a_memory_risk_goes_on_with_a_warning(noise, tmp_path, monkeypatch):
    monkeypatch.setattr(host_resources, "memory", lambda: host_resources.Memory(
        available=10**6, ceiling=None, total=10**6, source="test"))
    sink = _Sink()
    res = _ops(sink).send(_job(noise), work_dir=tmp_path / "spool")
    sink.thread.join(5)
    assert res.sent and any("memory" in w for w in res.warnings)


def test_the_disk_is_checked_once_compressed_and_before_writing(noise, tmp_path, monkeypatch):
    real = host_resources.free_space
    state = {"free": None}
    monkeypatch.setattr(host_resources, "free_space",
                        lambda p: state["free"] if state["free"] is not None else real(p))
    ops = PrintOps(None)
    # room for the PDF alone, not for the PDF and the PRN: build_pdfx4 alone goes on...
    pdf_bytes = ops.build_pdfx4(_job(noise), tmp_path / "alone.pdf").stat().st_size
    state["free"] = pdf_bytes + 200_000
    ops.build_pdfx4(_job(noise), tmp_path / "again.pdf")
    # ...a print refuses before writing anything (the PRN must fit beside the PDF)
    sink = _Sink()
    with pytest.raises(Z9ResourceError) as e:
        _ops(sink).send(_job(noise), work_dir=tmp_path / "spool")
    sink.srv.close()
    assert e.value.code == "disk_insufficient"
    assert e.value.params["need_bytes"] > e.value.params["free_bytes"] == state["free"]
    assert sink.connections == 0 and list((tmp_path / "spool").iterdir()) == []
    # the PRN alone is checked before it is written, the PDF being already there
    state["free"] = 1000
    with pytest.raises(Z9ResourceError, match="the PRN") as e:
        ops.build_prn(_job(noise), tmp_path / "alone.pdf", tmp_path / "o.prn")
    assert "The PDF was written, not the PRN" in str(e.value)
    assert not (tmp_path / "o.prn").exists()


def test_a_previous_print_s_files_count_as_freed(noise, tmp_path, monkeypatch):
    """The CLI writes the PDF and the PRN beside the TIFF: printing it again replaces them.
    The new PDF is written beside the old one (pikepdf renames it at the end); the PRN replaces
    the old one in place."""
    import hashlib
    spool = tmp_path / "spool"
    sink = _Sink()
    first = _ops(sink).send(_job(noise), work_dir=spool)
    sink.thread.join(5)
    pdf, prn = first.pdf_path, first.prn_path
    pdf_bytes = pdf.stat().st_size
    state = {}
    monkeypatch.setattr(host_resources, "free_space", lambda p: state["free"])
    # room for the new PDF beside the old one, not for both new files: the old ones go first
    state["free"] = pdf_bytes + 300_000
    sink = _Sink()
    again = _ops(sink).send(_job(noise), work_dir=spool)
    sink.thread.join(5)
    assert again.sent and again.pdf_path == pdf
    # not even room for the new PDF beside the old one: refused, the old files untouched
    digest = lambda: [hashlib.sha256(f.read_bytes()).digest() for f in (pdf, prn)]  # noqa: E731
    kept = digest()
    state["free"] = pdf_bytes // 2
    sink = _Sink()
    with pytest.raises(Z9ResourceError, match="the PDF"):
        _ops(sink).send(_job(noise), work_dir=spool)
    sink.srv.close()
    assert sink.connections == 0 and digest() == kept


def test_a_file_system_without_figures_is_unknown_space(monkeypatch, tmp_path):
    """Some FUSE mounts report a size of 0 and 0 free: unknown, never "full"."""
    import collections
    import shutil
    usage = collections.namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda p: usage(0, 0, 0))
    assert host_resources.free_space(tmp_path) is None
    monkeypatch.setattr(shutil, "disk_usage", lambda p: usage(100, 100, 0))
    assert host_resources.free_space(tmp_path) == 0                  # a full disk is known


def test_the_pdf_bytes_do_not_change(noise, tmp_path):
    """Checking the space changes nothing in the PDF: the same bytes but for the /ID QPDF
    draws for each file (the lab's reference PDFs are compared with it frozen)."""
    import re
    strip = lambda b: re.sub(rb"/ID \[<[0-9a-f]+><[0-9a-f]+>\]", b"", b)  # noqa: E731
    a = PrintOps(None).build_pdfx4(_job(noise), tmp_path / "a.pdf").read_bytes()
    b = PrintOps(None).build_pdfx4(_job(noise), tmp_path / "b.pdf", prn_follows=True).read_bytes()
    assert strip(a) == strip(b) and len(a) == len(b)


# ── 4. the preview and the worker ─────────────────────────────────────────────
def test_the_preview_gives_the_facts_and_the_coded_risk(monkeypatch, tmp_path):
    from webapp.backend.tests.test_preview_messages import _preview, _srgb_icc
    data = _preview(monkeypatch, tmp_path / "a", {"pdl": "PDF"}, icc=_srgb_icc())
    pdf = data["pdf"]
    assert pdf["pdf_pixel_bytes"] == pdf["width"] * pdf["height"] * 6
    assert pdf["memory_estimate_bytes"] > pdf["memory_min_bytes"] > 0
    assert {"memory_available_bytes", "disk_free_bytes", "folder"} <= set(pdf)
    monkeypatch.setattr(host_resources, "memory", lambda: host_resources.Memory(
        available=1000, ceiling=None, total=1000, source="test"))
    data = _preview(monkeypatch, tmp_path / "b", {"pdl": "PDF"}, icc=_srgb_icc())
    risk = [m for m in data["messages"] if m["code"] == "memory_risk"]
    assert len(risk) == 1 and risk[0]["level"] == "warning" and data["can_print"] is True
    assert risk[0]["params"]["available_bytes"] == 1000
    assert _preview(monkeypatch, tmp_path / "c", {"pdl": "PCL3GUI"}, icc=_srgb_icc())["pdf"] is None


def test_the_preview_refuses_what_is_established(monkeypatch, tmp_path):
    from webapp.backend.tests.test_preview_messages import _preview, _srgb_icc
    monkeypatch.setattr(host_resources, "memory", lambda: host_resources.Memory(
        available=1000, ceiling=2000, total=1000, source="test"))
    data = _preview(monkeypatch, tmp_path, {"pdl": "PDF"}, icc=_srgb_icc())
    assert data["can_print"] is False
    assert [m["code"] for m in data["messages"] if m["level"] == "error"] == ["memory_insufficient"]


@pytest.mark.asyncio
async def test_the_worker_passes_the_code_and_the_figures(tmp_path, monkeypatch):
    from webapp.backend.models import JobStage, PrintParams
    from webapp.backend.services import file_storage
    from webapp.backend.services.print_jobs import JobStore
    from webapp.backend.services.print_worker import run_real_job
    from webapp.backend.tests.test_print_jobs_smoke import _fake_z9_for_real, _make_tiff_16bit
    monkeypatch.setattr("webapp.backend.services.file_storage.ROOT", tmp_path / "storage")
    fid, d = file_storage.new_storage()
    _make_tiff_16bit(d / "source.tif")
    store = JobStore()
    state = store.create("R1", fid, PrintParams())
    refusal = Z9ResourceError("disk_insufficient", "Not enough disk space (test)",
                              need_bytes=3 * 10**9, free_bytes=10**9, folder="/w")
    z9 = _fake_z9_for_real(loaded={
        "loaded_paper_id": "P", "loaded_paper_name": "FakePaper",
        "loaded_paper_source": "MANUAL_FEED",
        "loaded_paper_width_mm": 210.0, "loaded_paper_length_mm": 297.0}, send_raises=refusal)
    await run_real_job(fid, state.params, sink=lambda e: store.publish("R1", e), z9=z9,
                       capabilities_cache={})
    final = store.get("R1")
    assert final.status == JobStage.ERROR
    data = final.events[-1].data
    assert data["code"] == "Z9ResourceError" and data["message_code"] == "disk_insufficient"
    assert data["message_params"] == {"need_bytes": 3 * 10**9, "free_bytes": 10**9, "folder": "/w"}
