# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""16 -> 8-bit quantisation methods of the PCL3GUI path (lib/z9_client/quantize.py).

The expected fingerprints were computed with the LABORATORY PROTOTYPES of freeglaz note 193
(``pcl3gui_high_precision/integration/reference_hashes.py``: the bench's independent
rounding, float blue-noise mask, ``ed.c`` Ostromoukhov kernel and triangular mask), on the
integer-only images of ``quant_reference_images.py``, in one band. The integrated code must
give the same bytes in any band layout. ``bluenoise_tri`` is version 2 (uniform blue noise in
the outer half levels), referenced by ``integration/triangular_v2_reference.py`` from the
bench's triangular and uniform masks; ``bluenoise_tri_v1`` is the laboratory version printed
on 2026-11-30.

The Ostromoukhov kernel is native (``lib/z9_client/native``). When it is not built, these
tests build it in a temporary directory with the platform C compiler; without a compiler
they are skipped, unless FREEGLAZ_REQUIRE_NATIVE=1 (CI), which turns that into a failure.
"""
from __future__ import annotations

import hashlib
import os
import time
import tracemalloc
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from lib.z9_client import native, pcl3gui, quantize
from lib.z9_client.exceptions import Z9PrintError
from lib.z9_client.printing import PrintJob, PrintOps

from . import quant_reference_images as R
from .test_pcl3gui import build, decoded, make_job, write_tiff

METHODS = quantize.METHODS

# Laboratory prototypes, one band (see the module docstring).
EXPECTED = {
    "ramps": {
        "image": "ec6314b4a59b076ff7fe004214787567d014e7ed852c5e11f3300a597189e127",
        "round": "7f4e1b04cee44674ee3806826657468f0f990c0603088d3e74e886a96045f166",
        "bluenoise": "134fd05d9baa5c9b99c1eb23c60b065abab21599289198d7c282fd993b0039be",
        "ostromoukhov_prototype": "b50e889bcc4d6d1cd4b3949c3cc91bafd8266d74ae1476d8c82f9083ed7f7fe3",
        "bluenoise_tri_v1": "f4fee8f62d830097d8243d117149ad8a60d2ffca4273067e269617c945eaf102",
        "bluenoise_tri": "f4fee8f62d830097d8243d117149ad8a60d2ffca4273067e269617c945eaf102",
    },
    "photo": {
        "image": "c9f2ce05a6c4ede2a8062905271259e2633844b0393588bf5ff143719e8c35b3",
        "round": "d5e2ed7f2cd5e5fbc5414373e0a05e991f09bc8469d69a15b49d8af314dc10df",
        "bluenoise": "4d21126158ccb85ab12d7c6c342132f5ea31e9eaca55aa37448d418b9812a914",
        "ostromoukhov_prototype": "32f98978d451a82d675a63745a955aaffe8a20a8760428c8cad7aaa5a5a281fd",
        "bluenoise_tri_v1": "14db667aae3fea771989186462d13c942db35d2695e7cf29811f04636a0798b9",
        "bluenoise_tri": "14db667aae3fea771989186462d13c942db35d2695e7cf29811f04636a0798b9",
    },
    "extremes": {
        "image": "cc6f41a24cd40828aa942c167c21987799456961644e40719e0d8f0e1e66eee8",
        "round": "ebc737fca7695e8a13ff3b6b1d3c85e392910d02098a7f77b0d5356ace5b0306",
        "bluenoise": "9811d8937b7f39f03e66bcc6aec211f3cb28bf17175f01f251508ac1106a5a37",
        "ostromoukhov_prototype": "9c88bd4da6f4d0fb4ceb5499955273aa1a0a50357225d4f0b42a59cc189161b7",
        "bluenoise_tri_v1": "bb9c0318e0ccdca5e71677b45bc374a8df7726db2b2198669da91055ac359dce",
        "bluenoise_tri": "3726fbfcdde0ec7260e1ed5bc4c820997c8da46dc3c10369152dc4bc50f639db",
    },
    "promoted8": {
        "image": "de6b7e9ca3e6544f96f2463145a8387ca6deee7a370632871edfcba41d142fbb",
        "round": "15e93fe044411cfbff111aeb8c11a46d36ce32be209b971041a444d4bb4fe29d",
        "bluenoise": "15e93fe044411cfbff111aeb8c11a46d36ce32be209b971041a444d4bb4fe29d",
        "ostromoukhov_prototype": "15e93fe044411cfbff111aeb8c11a46d36ce32be209b971041a444d4bb4fe29d",
        "bluenoise_tri_v1": "88475a37554d22a0237d2fdc6bd64a261b19edeced2e2e1690a916e411bdcce5",
        "bluenoise_tri": "2f14761df3244329501063bba773f803935186de093afd7914a4a77de01fe566",
    },
    "grey": {
        "image": "4ff0d2eec4489187fed7742958ae141f71f8170204dddff0d3cee8aa4125c175",
        "round": "caee638e66d3efb7bef51435fd6aaae8d32fe5de9158a154530d5ead520c4225",
        "bluenoise": "fbd60482749014c3299c767fd7e139504f9b85e56fa138abfa315a2455c3bfd3",
        "ostromoukhov_prototype": "b04640304b4e77fe8ee4d4af3676ff07847721b0c1d53a1ba5ee0784ef3ad366",
        "bluenoise_tri_v1": "c0dfdbfa77adaba76d42b542e0b075766e880fc29cf81bdc9f0ea7d461a34fa3",
        "bluenoise_tri": "c4ffbd15e1d5a6ca52c5163a4d329f91ce4c80743efb4a405ca0693994733db6",
    },
    "mixed": {
        "image": "088977f8eec45cfb271a19df7c480b4ae4b252a5818de538805eb09ff086cb9b",
        "round": "e208c7ad31c39dad71ec16dbd15790b44145007ae9192866fcf5ff32fedda39c",
        "bluenoise": "08041b610009e4a9edfbb980f779a8c8f3928626c56ff0113c1a2a1902f75580",
        "ostromoukhov_prototype": "4c84629dd8d1baab0c4b49676045b825fb4142892fd03f1bdce46c66259af8f5",
        "bluenoise_tri_v1": "9887c017c60252ca72a046f377b450df198f26ac9cd34100bc1438d346a570e1",
        "bluenoise_tri": "9887c017c60252ca72a046f377b450df198f26ac9cd34100bc1438d346a570e1",
    },
}
# Images in which the neutral lock never acts (no neutral pixel receives unequal channel
# errors): the shipped Ostromoukhov must equal the prototype there.
LOCK_NEUTRAL_FOR = ("ramps", "photo", "promoted8", "grey")
# Shipped Ostromoukhov (neutral lock) where it differs from the prototype: pinned against
# regressions (computed with the integrated kernel; properties checked separately).
LOCKED = {
    "extremes": "ee28922f0c1982d5fcf0923f6659c27bb54fe4bee622f0b2b9962343335405e1",
    "mixed": "14c3a0df45fb63b83150fb91509d3b3a1c80f97f52e90e769fd0c22c1e5a2b93",
}

IRREGULAR = [1, 7, 64, 3, 250, 2, 31]


def sha(a: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(a).tobytes()).hexdigest()


def run(q: quantize.Quantizer, img: np.ndarray, bands=None) -> np.ndarray:
    """Quantise ``img`` band by band, top to bottom (``bands``: list of heights, cycled)."""
    h = img.shape[0]
    out = np.empty(img.shape[:2] + (3,), np.uint8)
    bands = bands or [h]
    y, i = 0, 0
    while y < h:
        n = min(bands[i % len(bands)], h - y)
        out[y:y + n] = q(img[y:y + n], y)
        y, i = y + n, i + 1
    return out


@pytest.fixture(scope="session")
def native_kernel(tmp_path_factory):
    """The native kernel loaded (built in a temporary directory if needed)."""
    ok, reason = native.status()
    if ok:
        return native.library_path()
    try:
        from lib.z9_client.native import build as nbuild
        path = nbuild.build(tmp_path_factory.mktemp("native"), verbose=False)
        native.load(path)
        return path
    except Exception as e:  # noqa: BLE001 — no compiler, build failure
        msg = f"native quantisation kernel unavailable ({reason}; build: {e})"
        if os.environ.get("FREEGLAZ_REQUIRE_NATIVE") == "1":
            pytest.fail(msg)
        pytest.skip(msg)


def make(method: str, native_kernel=None, **kw) -> quantize.Quantizer:
    if method == "ostromoukhov_prototype":
        return quantize.OstromoukhovQuantizer(neutral_lock=False)
    if method == "bluenoise_tri_v1":
        return quantize.TriangularBlueNoiseQuantizer(extremes_fix=False)
    return quantize.make(method) if not kw else quantize._CLASSES[method](**kw)


def _needs_native(method: str) -> bool:
    return method.startswith("ostromoukhov")


ALL = ("round", "bluenoise", "ostromoukhov", "ostromoukhov_prototype", "bluenoise_tri")


@pytest.fixture
def q_for(request):
    def _make(method):
        if _needs_native(method):
            request.getfixturevalue("native_kernel")
        return make(method)
    return _make


# ─── identity with the laboratory prototypes ───────────────────────────────

@pytest.mark.parametrize("image", list(R.IMAGES))
def test_reference_images_are_the_laboratory_ones(image):
    assert sha(R.IMAGES[image]()) == EXPECTED[image]["image"]


@pytest.mark.parametrize("image", list(R.IMAGES))
@pytest.mark.parametrize("method", ["round", "bluenoise", "ostromoukhov_prototype", "bluenoise_tri",
                                    "bluenoise_tri_v1"])
@pytest.mark.parametrize("bands", [None, [37], IRREGULAR], ids=["one", "regular", "irregular"])
def test_identical_to_laboratory_prototypes(q_for, image, method, bands):
    img = R.IMAGES[image]()
    assert sha(run(q_for(method), img, bands)) == EXPECTED[image][method]


@pytest.mark.parametrize("image", LOCK_NEUTRAL_FOR)
def test_shipped_ostromoukhov_equals_prototype_where_the_lock_is_idle(q_for, image):
    img = R.IMAGES[image]()
    assert sha(run(q_for("ostromoukhov"), img, IRREGULAR)) == EXPECTED[image]["ostromoukhov_prototype"]


@pytest.mark.parametrize("image", sorted(LOCKED))
def test_shipped_ostromoukhov_pinned_where_the_lock_acts(q_for, image):
    img = R.IMAGES[image]()
    got = sha(run(q_for("ostromoukhov"), img, IRREGULAR))
    assert got != EXPECTED[image]["ostromoukhov_prototype"]      # the lock does act here
    assert got == LOCKED[image]


def test_production_rounding_unchanged():
    # The default method is the historical (v + 128) // 257, as pcl3gui.quantize_rgb8.
    img = R.extremes()
    assert np.array_equal(quantize.make("round")(img, 0), pcl3gui.quantize_rgb8(img, 16))
    v = np.arange(65536, dtype=np.uint32)
    q = quantize.round16(np.repeat(v.astype(np.uint16).reshape(1, -1, 1), 3, 2))[0, :, 0]
    assert np.array_equal(q, ((v + 128) // 257).astype(np.uint8))


# ─── properties ─────────────────────────────────────────────────────────────

def test_integer_blue_noise_equals_float_threshold_for_every_value():
    # (v + D) // 257 == floor(v / 257 + t) for all 65536 inputs and every threshold of the
    # mask (t = (r + 0.5) / 65536): the integer form is the validated float one, exactly.
    r = np.arange(65536, dtype=np.int64)
    D = (257 * (2 * r + 1)) // 131072
    t = ((r + 0.5) / 65536).astype(np.float32).astype(np.float64)
    v = np.arange(65536, dtype=np.int64)
    for chunk in np.array_split(np.arange(65536), 64):
        integer = (v[None, :] + D[chunk, None]) // 257
        flt = np.floor(v[None, :] / 257.0 + t[chunk, None])
        assert np.array_equal(integer, flt)
    assert D.min() == 0 and D.max() == 256 and (65535 + 256) // 257 == 255


@pytest.mark.parametrize("method", ALL)
def test_strictly_neutral_sources_stay_neutral(q_for, method):
    for img in (R.grey(), R.mixed(), R.ramps(), R.extremes(), R.promoted8()):
        q = run(q_for(method), img, IRREGULAR)
        neutral_in = (img[..., 0] == img[..., 1]) & (img[..., 1] == img[..., 2])
        neutral_out = (q[..., 0] == q[..., 1]) & (q[..., 1] == q[..., 2])
        if method == "ostromoukhov_prototype" and img is not None and not neutral_in.all():
            continue                     # the prototype only keeps fully neutral images neutral
        assert neutral_out[neutral_in].all(), method


def test_prototype_ostromoukhov_breaks_neutral_areas_next_to_colour(q_for):
    # Why the shipped kernel has a neutral lock (documented, freeglaz note 193).
    img = R.mixed()
    neutral_in = (img[..., 0] == img[..., 1]) & (img[..., 1] == img[..., 2])
    q = run(q_for("ostromoukhov_prototype"), img)
    bad = ((q[..., 0] != q[..., 1]) | (q[..., 1] != q[..., 2])) & neutral_in
    assert bad.sum() / neutral_in.sum() > 0.05


@pytest.mark.parametrize("method", ALL)
def test_grey_tiff_samples_replicated_like_rgb_neutral(q_for, method):
    g = R.grey()
    a = run(q_for(method), g[..., :1], [33])
    b = run(q_for(method), g, [33])
    assert np.array_equal(a, b)


@pytest.mark.parametrize("method", ALL)
def test_extremes_and_range(q_for, method):
    img = R.extremes()
    q = run(q_for(method), img, IRREGULAR)
    assert q.dtype == np.uint8
    assert (q[8:12] == 0).all() and (q[12:16] == 255).all()       # 0 -> 0 and 65535 -> 255
    d = q.astype(np.int64) - img.astype(np.int64) / 257.0
    # Per pixel: under one level for the masks and rounding, under 1.5 for the triangular
    # (+-1 level of noise), under 2 for error diffusion (the accumulated error, up to about
    # 1.5 level on high-contrast noise, is legitimate there).
    limit = {"bluenoise_tri": 1.5, "ostromoukhov": 2.0, "ostromoukhov_prototype": 2.0}.get(method, 1.0)
    assert np.abs(d).max() < limit


@pytest.mark.parametrize("method", ALL)
def test_unbiased_on_slow_ramps(q_for, method):
    img = R.ramps()
    q = run(q_for(method), img, [50])
    err = q.astype(np.float64) - img / 257.0
    if method == "round":
        assert abs(err.mean()) < 0.02
        return
    # The dithered methods follow the 16-bit mean locally (2 mm windows along the ramps).
    col = err.reshape(6, 24, -1, 3).mean(axis=1)                  # mean over each strip height
    k = 47
    win = np.cumsum(np.pad(col, ((0, 0), (1, 0), (0, 0))), axis=1)
    local = (win[:, k:] - win[:, :-k]) / k
    assert np.abs(local).max() < 0.06, method


def test_exact_values_of_promoted_8bit_sources():
    img = R.promoted8()
    src8 = (img // 257).astype(np.uint8)
    for m in ("round", "bluenoise"):
        assert np.array_equal(run(quantize.make(m), img, IRREGULAR), src8)
    tri = run(quantize.make("bluenoise_tri"), img, IRREGULAR)
    changed = (tri != src8).mean()
    assert 0.20 < changed < 0.30 and np.abs(tri.astype(int) - src8).max() == 1


def test_exact_values_of_promoted_8bit_sources_ostromoukhov(q_for):
    img = R.promoted8()
    assert np.array_equal(run(q_for("ostromoukhov"), img, IRREGULAR), (img // 257).astype(np.uint8))


@pytest.mark.parametrize("method", ALL)
def test_deterministic_and_reset(q_for, method):
    img = R.photo()
    q = q_for(method)
    a = run(q, img, [40])
    q.reset()
    b = run(q, img, [40])
    c = run(q_for(method), img, [40])
    assert np.array_equal(a, b) and np.array_equal(a, c)


def test_error_diffusion_refuses_a_band_out_of_order(q_for):
    q = q_for("ostromoukhov")
    img = R.photo()
    q(img[:10], 0)
    with pytest.raises(Z9PrintError, match="does not follow"):
        q(img[20:30], 20)


def test_mask_integrity_checked(tmp_path, monkeypatch):
    bad = tmp_path / "mask.npy"
    r = np.load(quantize.MASK_FILE)
    r = r.copy()
    r[0, 0], r[0, 1] = r[0, 1], r[0, 0]
    np.save(bad, r)
    monkeypatch.setattr(quantize, "MASK_FILE", bad)
    monkeypatch.setattr(quantize, "_ranks", None)
    with pytest.raises(quantize.QuantizationUnavailable, match="SHA-256"):
        quantize.make("bluenoise")
    ok, reason = quantize.availability("bluenoise_tri")
    assert not ok and "SHA-256" in reason


def test_shipped_mask_is_a_permutation():
    r = quantize.mask_ranks()
    assert r.shape == (256, 256) and np.array_equal(np.sort(r.ravel()), np.arange(65536))


# ─── through the PCL3GUI build (Mode 12 round trip, rotation, 8-bit sources) ──

def _job(tif, arr, method, **kw):
    h, w = arr.shape[:2]
    return make_job(tif, w, h, offset=(5.0, 5.0), quantization=method, **kw)


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("orientation", [0, 90, 180, 270])
def test_build_round_trip_and_rotation(tmp_path, q_for, method, orientation, monkeypatch):
    monkeypatch.setattr(pcl3gui, "QUANT_BAND_BYTES", 30 * 480 * 7)    # several small bands
    img = np.tile(R.photo(), (2, 1, 1))                                 # 13.5 x 20.3 mm
    img[100:140, 10:200] = img[100:140, 10:200, :1]                     # a neutral area too
    tif = write_tiff(tmp_path / "p.tif", img, rowsperstrip=23)
    job = _job(tif, img, method, orientation=orientation)
    job.validate()
    b = build(job, tmp_path / "p.prn")
    pcl3gui.verify_prn(b)                                               # Mode 12 decode check
    expected = run(q_for(method), img)
    if orientation:
        expected = np.rot90(expected, orientation // 90)
    assert np.array_equal(decoded(b.prn_path), expected)
    q = b.quantization
    assert q["source_bits"] == 16 and q["requested"] == method and q["applied"] == method
    assert q["algorithm"] and q["prn_bytes"] == b.size and q["seconds"] >= 0
    if method in ("bluenoise", "bluenoise_tri"):
        assert q["mask_sha256"] == quantize.MASK_SHA256
    if method == "ostromoukhov":
        assert q["native_sha256"]


@pytest.mark.parametrize("method", METHODS)
def test_8bit_sources_pass_unchanged(tmp_path, method, monkeypatch):
    # Even when the method could not run here: an 8-bit source is never quantised.
    monkeypatch.setattr(native, "library_path", lambda: tmp_path / "missing.so")
    native._reset_for_tests()
    try:
        img = (R.photo() // 257).astype(np.uint8)
        tif = write_tiff(tmp_path / "e.tif", img)
        b = build(_job(tif, img, method), tmp_path / "e.prn")
        assert np.array_equal(decoded(b.prn_path), img)
        assert b.quantization["applied"] == "none" and b.quantization["requested"] == method
        assert b.quantization["source_bits"] == 8
    finally:
        native._reset_for_tests()


def test_missing_kernel_refuses_16bit_jobs_without_substitution(tmp_path, monkeypatch, native_kernel):
    monkeypatch.setattr(native, "library_path", lambda: tmp_path / "missing.so")
    native._reset_for_tests()
    try:
        ok, reason = quantize.availability("ostromoukhov")
        assert not ok and "unavailable" in reason and "build.py" in reason
        img = R.photo()
        tif = write_tiff(tmp_path / "m.tif", img)
        with pytest.raises(Z9PrintError, match="Ostromoukhov"):
            build(_job(tif, img, "ostromoukhov"), tmp_path / "m.prn")
        assert not list(tmp_path.glob("m.prn*"))
        with pcl3gui.TiffRaster(tif) as r:
            issues = pcl3gui.quantization_issues(SimpleNamespace(quantization="ostromoukhov"), r.info)
        assert issues and "unavailable" in issues[0]
    finally:
        native._reset_for_tests()
        native.load(native_kernel)


def test_unknown_method_refused(tmp_path):
    img = R.photo()
    tif = write_tiff(tmp_path / "u.tif", img)
    job = _job(tif, img, "floyd")
    with pytest.raises(Z9PrintError) as ei:
        job.validate()
    assert any("quantization" in d for d in ei.value.details)


def test_default_job_is_rounding(tmp_path):
    img = R.ramps()
    tif = write_tiff(tmp_path / "d.tif", img)
    h, w = img.shape[:2]
    job = make_job(tif, w, h, offset=(5.0, 5.0))
    assert job.quantization == "round"
    b = build(job, tmp_path / "d.prn")
    assert np.array_equal(decoded(b.prn_path), pcl3gui.quantize_rgb8(img, 16))


@pytest.mark.parametrize("method", METHODS)
def test_memory_bounded(tmp_path, q_for, method, monkeypatch):
    q_for(method)                                    # the kernel is there for ostromoukhov
    monkeypatch.setattr(pcl3gui, "QUANT_BAND_BYTES", 24 * 400 * 40)
    peaks = []
    for h in (300, 1200):
        arr = np.tile(R.ramps(24, 400), (h // 144 + 1, 1, 1))[:h]
        tif = write_tiff(tmp_path / f"m{h}.tif", arr, rowsperstrip=h)
        job = make_job(tif, 400, h, offset=(5, 5), quantization=method)
        tracemalloc.start()
        b = build(job, tmp_path / f"m{h}.prn")
        peaks.append(tracemalloc.get_traced_memory()[1])
        tracemalloc.stop()
        pcl3gui.verify_prn(b)
    assert peaks[1] < peaks[0] * 1.2 + 500_000, (method, peaks)


# ─── PDF path untouched ─────────────────────────────────────────────────────

def test_pdf_path_ignores_the_setting(tmp_path):
    import tifffile
    arr = R.photo()[:40, :64]
    tif = tmp_path / "pdf.tif"
    icc = (Path(__file__).resolve().parents[3] / "lib/z9_client/assets/sRGB2014.icc").read_bytes()
    tifffile.imwrite(tif, arr, photometric="rgb", extratags=[(34675, "B", len(icc), icc, False)],
                     resolution=(300, 300))
    ops = PrintOps(client=None)
    pdfs = []
    for m in METHODS:
        job = PrintJob(tiff_path=tif, paper_id="DEADBEEF", paper_name="t", media_source="MANUALFEED",
                       sheet_w_mm=210.0, sheet_h_mm=297.0, image_w_mm=64 / 300 * 25.4,
                       image_h_mm=40 / 300 * 25.4, offset_x_mm=10.0, offset_y_mm=10.0, quantization=m)
        out = tmp_path / f"{m}.pdf"
        ops.build_pdfx4(job, out)
        pdfs.append(out.read_bytes())
    assert all(p == pdfs[0] for p in pdfs)


# ─── performance (indicative bounds, generous for CI machines) ──────────────

@pytest.mark.parametrize("method", METHODS)
def test_throughput(q_for, method):
    img = np.tile(R.photo(), (4, 4, 1))                 # 640 x 1920 = 1.2 Mpx
    q = q_for(method)
    t0 = time.perf_counter()
    run(q, img, [128])
    mpx_s = img.shape[0] * img.shape[1] / 1e6 / (time.perf_counter() - t0)
    assert mpx_s > 2.0, f"{method}: {mpx_s:.1f} Mpx/s"


# ─── self-test and API (packaging checks) ──────────────────────────────────

def test_selftest_identical_on_this_platform(native_kernel):
    st = quantize.selftest()
    assert set(st) == set(METHODS)
    assert all(v["available"] and v["ok"] for v in st.values()), st


def test_selftest_reports_a_missing_kernel(tmp_path, monkeypatch, native_kernel):
    monkeypatch.setattr(native, "library_path", lambda: tmp_path / "missing.so")
    native._reset_for_tests()
    try:
        st = quantize.selftest()
        assert st["ostromoukhov"]["available"] is False and "unavailable" in st["ostromoukhov"]["reason"]
        assert all(st[m]["ok"] for m in ("round", "bluenoise", "bluenoise_tri"))
    finally:
        native._reset_for_tests()
        native.load(native_kernel)


def test_api_quantization_route(native_kernel):
    from fastapi.testclient import TestClient
    from webapp.backend.main import app
    r = TestClient(app).get("/api/print/quantization")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["default"] == "round" and set(data["methods"]) == set(METHODS)
    assert all(v["ok"] for v in data["methods"].values())


# ─── triangular version 2: uniform blue noise in the outer half levels ──────

def test_triangular_v1_lost_pure_black_and_white():
    # Why version 2 exists: version 1 clamped, 1 pixel in 8 turned 0 into 1 and 255 into 254.
    img = R.extremes()
    q = run(make("bluenoise_tri_v1"), img)
    assert (q[8:12] == 1).mean() == pytest.approx(0.125, abs=0.01)
    assert (q[12:16] == 254).mean() == pytest.approx(0.125, abs=0.01)


def test_triangular_v2_equals_v1_in_the_central_levels():
    for img in (R.extremes(), R.promoted8(), R.grey(), R.photo()):
        a = run(quantize.make("bluenoise_tri"), img, IRREGULAR)
        b = run(make("bluenoise_tri_v1"), img, IRREGULAR)
        central = (img > quantize.TRI_UNIFORM_LOW_MAX) & (img < quantize.TRI_UNIFORM_HIGH_MIN)
        assert np.array_equal(a[central], b[central])
        u = run(quantize.make("bluenoise"), img, IRREGULAR)
        assert np.array_equal(a[~central], u[~central])           # outer: the uniform method


def _tile_of(v: int, c: int = 3) -> np.ndarray:
    return np.full((256, 256, c), v, np.uint16)                   # one full mask period


def test_triangular_v2_outer_levels_unbiased_and_monotone():
    q = quantize.make("bluenoise_tri")
    prev = None
    for v in list(range(0, 400)) + list(range(65200, 65536)):
        out = q(_tile_of(v, 1), 0)[..., 0].astype(np.int64)
        assert abs(out.mean() - v / 257.0) < 1e-3, v
        if prev is not None and prev[0] == v - 1:
            assert (out >= prev[1]).all(), f"tone inversion at {v}"
        prev = (v, out)
    assert (q(_tile_of(0), 0) == 0).all() and (q(_tile_of(65535), 0) == 255).all()


def test_triangular_v2_junction_has_no_contour():
    # At v/257 = 0.5 and 254.5 the uniform and triangular rules give the same pattern: the
    # neighbouring 16-bit codes on each side differ only where a threshold lies in between.
    q = quantize.make("bluenoise_tri")
    for lo in (128, 65406):
        a = q(_tile_of(lo, 1), 0)[..., 0]
        b = q(_tile_of(lo + 1, 1), 0)[..., 0]
        assert (b >= a).all() and (b != a).mean() < 0.01, lo


def test_triangular_v2_saturated_components_kept():
    img = np.zeros((64, 512, 3), np.uint16)
    img[..., 0] = 65535
    img[..., 1] = (np.arange(512) * 128).astype(np.uint16)[None]
    img[..., 2] = 0
    q = run(quantize.make("bluenoise_tri"), img, IRREGULAR)
    assert (q[..., 0] == 255).all() and (q[..., 2] == 0).all()


# ─── native loader: explicit errors ─────────────────────────────────────────

def test_native_wrong_interface_refused(tmp_path, native_kernel):
    import shutil
    import subprocess
    cc = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not cc:
        pytest.skip("no C compiler to build a fake kernel")
    src = tmp_path / "fake.c"
    src.write_text("int fgq_abi_version(void) { return 1; }\n")      # the previous interface
    lib = tmp_path / "libfgquant_fake.so"
    subprocess.run([cc, "-shared", "-fPIC", "-o", str(lib), str(src)], check=True)
    native._reset_for_tests()
    try:
        with pytest.raises(native.NativeUnavailable, match="interface 1, 2 expected"):
            native.load(lib)
    finally:
        native._reset_for_tests()
        native.load(native_kernel)


def test_native_invalid_file_refused(tmp_path, native_kernel):
    bad = tmp_path / "libfgquant.so"
    bad.write_text("not a library")
    native._reset_for_tests()
    try:
        with pytest.raises(native.NativeUnavailable, match="cannot be loaded"):
            native.load(bad)
    finally:
        native._reset_for_tests()
        native.load(native_kernel)


# ─── Ostromoukhov version 2: exact extremes (output forced, diffusion state unchanged) ─

def _adverse_extremes() -> np.ndarray:
    """Pure white and black next to near-extreme values: version 1 turned some 0 into 1 and
    65535 into 254 (note 193, consolidation of 2026-12-01)."""
    h, w = 256, 768
    img = np.zeros((h, w, 3), np.int64)
    nw, nb = int(254.9 * 257), int(0.1 * 257)
    img[:, :256] = 65535
    img[::17, :256] = nw
    img[:, 256:512] = (60000, 3000, 2500)
    img[h // 2:, 256:512] = nb
    img[:, 512:640] = 0
    img[::19, 512:640] = nb
    img[:, 640:] = (116 * 257 + ((np.arange(w)[None, 640:] - 640) * 8 * 257) // 128)[..., None]
    img[200:, 640:700] = 65535                        # a neutral white patch inside the grey
    return img.astype(np.uint16)


def test_ostromoukhov_v1_altered_pure_white_and_black(q_for):
    img = _adverse_extremes()
    q_for("ostromoukhov")
    v1 = run(quantize.OstromoukhovQuantizer(exact_extremes=False), img)
    altered = ((img == 0) & (v1 != 0)) | ((img == 65535) & (v1 != 255))
    assert altered.sum() > 100                        # why version 2 exists


def test_ostromoukhov_v2_keeps_exact_extremes_and_nothing_else_changes(q_for):
    img = _adverse_extremes()
    v2 = run(q_for("ostromoukhov"), img, IRREGULAR)
    v1 = run(quantize.OstromoukhovQuantizer(exact_extremes=False), img, IRREGULAR)
    assert ((v2 == 0) | (img != 0)).all() and ((v2 == 255) | (img != 65535)).all()
    extreme = (img == 0) | (img == 65535)
    assert np.array_equal(v2[~extreme], v1[~extreme])          # diffusion state unchanged
    changed = v2 != v1
    assert (changed <= extreme).all() and np.abs(v2.astype(int) - v1)[changed].max() == 1
    neutral_in = (img[..., 0] == img[..., 1]) & (img[..., 1] == img[..., 2])
    assert ((v2[..., 0] == v2[..., 1]) & (v2[..., 1] == v2[..., 2]))[neutral_in].all()
    assert np.array_equal(v2, run(q_for("ostromoukhov"), img))   # any band layout


def test_ostromoukhov_algorithm_identifiers():
    assert quantize.OstromoukhovQuantizer.algorithm.endswith("exact-extremes/2")


def test_full_selftest_reference_images(native_kernel):
    st = quantize.selftest(full=True)
    assert all(v["ok"] and all(v["reference"].values()) and len(v["reference"]) == 6 for v in st.values()), st


def test_shipped_reference_fingerprints_match_the_test_references():
    from lib.z9_client import quantize_reference as QR
    for img, d in QR.SHIPPED_SHA256.items():
        assert d["image"] == EXPECTED[img]["image"]
        assert d["round"] == EXPECTED[img]["round"] and d["bluenoise"] == EXPECTED[img]["bluenoise"]
        assert d["bluenoise_tri"] == EXPECTED[img]["bluenoise_tri"]
        assert d["ostromoukhov"] == LOCKED.get(img, EXPECTED[img]["ostromoukhov_prototype"])


def test_api_quantization_full_reports_installation(native_kernel):
    from fastapi.testclient import TestClient
    from webapp.backend.main import app
    data = TestClient(app).get("/api/print/quantization?full=true").json()
    assert all(v["ok"] for v in data["methods"].values())
    inst = data["installation"]
    assert inst["native_loaded"] and inst["provenance_exists"] and inst["native_abi"] == 2
    assert inst["mask_sha256_expected"] == quantize.MASK_SHA256
