"""Experimental PCL3GUI raster path (lib/z9_client/pcl3gui.py and its wiring).

Round trips through the streaming decoder, reference fingerprints computed by the
laboratory's reference encoder on the same rows, PJL geometry shared with the PDF path,
refusals of everything not validated, cancellation, full disk and transmission over a
loopback socket. Nothing here can reach a printer.
"""
from __future__ import annotations

import errno
import functools
import hashlib
import socket
import threading
import tracemalloc
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import tifffile
from PIL import Image

from lib.z9_client import Z9Client, pcl3gui
from lib.z9_client.exceptions import (
    Z9GeometryError, Z9PrintCancelled, Z9PrintError, Z9SendError,
)
from lib.z9_client.printing import PrintControl, PrintJob, pjl_geometry

PAPER = "0123456789ABCDEF0123456789ABCDEF"
IDENT = dict(username="tester", timestamp="20261128000000",
             job_uuid="00000000-0000-4000-8000-000000000001",
             job_name="golden.tif PCL3GUI (1 page) - freeglaz")

# PRN fingerprints of the reference encoder (laboratory, note 184) on the same rows,
# with the same identity, at offsets (12.5, 20) mm (8-bit) and (5, 5) mm (16-bit).
GOLDEN = {
    ("8", 0): "a8cc66afed551c763bf33e724740664a59fb1b4e063c881c5eb5dcb7431f53e0",
    ("8", 90): "3d0d854662ecebc2873c8594f895bbc99c49ca50cac1ae276c21314bab437147",
    ("8", 180): "2b1219547cc6afa885c90031a598097f4afffd8e34bd5c5c807813e39dba2a1b",
    ("8", 270): "8bc1ace5a10e04be75384c4038c17ad1c73ed6db29507eb6d462b4486d9e6f91",
    ("16", 0): "7908a65d3b33490ea6d51376eb97ede7e104e1b8b7c04f932398bcfa13ae68d2",
}


def golden_image() -> np.ndarray:
    y, x = np.mgrid[0:250, 0:300]
    r = (x * 7 + y * 3) % 256
    g = np.where((x // 40 + y // 30) % 2 == 0, 200, (x * y) % 256)
    b = ((x ^ y) * 13) % 256
    img = np.stack([r, g, b], -1).astype(np.uint8)
    img[100:140, 50:250] = (255, 255, 255)
    img[180:200, :] = (10, 20, 30)
    return img


def golden_image16() -> np.ndarray:
    img = golden_image().astype(np.int32) * 257
    y, x = np.mgrid[0:250, 0:300]
    img += ((x * 5 + y * 11) % 257 - 128)[..., None]
    return np.clip(img, 0, 65535).astype(np.uint16)


def write_tiff(path: Path, arr: np.ndarray, *, ppi=600.0, unit="INCH", **kw) -> Path:
    photometric = "minisblack" if arr.ndim == 2 or arr.shape[-1] == 1 else "rgb"
    extra = {}
    if arr.ndim == 3 and arr.shape[-1] == 4:
        extra["extrasamples"] = ("unassalpha",)
    tifffile.imwrite(path, arr, photometric=photometric, resolution=(ppi, ppi),
                     resolutionunit=unit, metadata=None, **extra, **kw)
    return path


def make_job(tiff: Path, w_px: int, h_px: int, *, orientation=0, offset=(12.5, 20.0), **kw) -> PrintJob:
    wo, ho = (h_px, w_px) if orientation in (90, 270) else (w_px, h_px)
    fields = dict(tiff_path=tiff, paper_id=PAPER, media_source="MANUALFEED", sheet_w_mm=210.0,
                  sheet_h_mm=297.0, image_w_mm=wo / 600 * 25.4, image_h_mm=ho / 600 * 25.4,
                  offset_x_mm=offset[0], offset_y_mm=offset[1], gloss="FULLPAGE", quality="HIGH",
                  rendermode="COLOR", max_detail="OFF", drytime="NORMAL", cutter="ON", copies=1,
                  orientation=orientation, pdl="PCL3GUI")
    fields.update(kw)
    return PrintJob(**fields)


def build(job: PrintJob, out: Path, **kw) -> pcl3gui.BuildInfo:
    return pcl3gui.build_prn(job, out, pjl_geometry(job), **IDENT, **kw)


def decoded(prn: Path) -> np.ndarray:
    rows = []
    info = pcl3gui.decode_prn(prn, rows.append)
    return np.frombuffer(b"".join(rows), np.uint8).reshape(info["rows"], info["width"], 3)


def expected_rows(arr: np.ndarray, orientation: int = 0) -> np.ndarray:
    a = arr if arr.ndim == 3 else arr[..., None]
    q = pcl3gui.quantize_rgb8(a, 16 if a.dtype == np.uint16 else 8)
    return np.rot90(q, orientation // 90) if orientation else q


# ─── quantisation ──────────────────────────────────────────────────────────

def test_quantize_16_to_8_rounds_to_nearest_without_overflow():
    v = np.array([0, 128, 129, 385, 386, 65406, 65407, 65535], np.uint16).reshape(1, -1, 1)
    q = pcl3gui.quantize_rgb8(np.repeat(v, 3, axis=2), 16)[0, :, 0]
    assert q.tolist() == [0, 0, 1, 1, 2, 254, 255, 255]
    # exact inverse of the PDF path's 8 -> 16-bit promotion (v * 257)
    all8 = np.arange(256, dtype=np.uint16).reshape(1, -1, 1) * 257
    assert pcl3gui.quantize_rgb8(np.repeat(all8, 3, axis=2), 16)[0, :, 0].tolist() == list(range(256))


# ─── fingerprints against the reference encoder ────────────────────────────

@pytest.mark.parametrize("orientation", [0, 90, 180, 270])
def test_prn_bytes_match_reference_encoder_8bit(tmp_path, orientation):
    img = golden_image()
    tif = write_tiff(tmp_path / "golden.tif", img, rowsperstrip=37)
    job = make_job(tif, 300, 250, orientation=orientation)
    job.validate()
    b = build(job, tmp_path / "golden.prn")
    assert hashlib.sha256(b.prn_path.read_bytes()).hexdigest() == GOLDEN[("8", orientation)]
    pcl3gui.verify_prn(b)
    assert not list(tmp_path.glob("*.part")) and not list(tmp_path.glob("*.raster"))


def test_prn_bytes_match_reference_encoder_16bit(tmp_path):
    tif = write_tiff(tmp_path / "golden.tif", golden_image16(), compression="zlib", predictor=True,
                     rowsperstrip=16)
    job = make_job(tif, 300, 250, offset=(5.0, 5.0))
    b = build(job, tmp_path / "golden.prn")
    assert hashlib.sha256(b.prn_path.read_bytes()).hexdigest() == GOLDEN[("16", 0)]


# ─── round trips over TIFF layouts ─────────────────────────────────────────

def _pattern(h, w, c, dtype):
    y, x = np.mgrid[0:h, 0:w]
    planes = [(x * 37 + y * 11 + k * 59) % 256 for k in range(c)]
    a = np.stack(planes, -1)
    a[h // 3:h // 2, :] = 255
    if dtype == np.uint16:
        a = a * 257 + (x % 200)[..., None]
    return a.astype(dtype)


LAYOUTS = [
    ("rgb8_strips", 3, np.uint8, dict(rowsperstrip=19)),
    ("rgb8_one_strip", 3, np.uint8, dict(rowsperstrip=10_000)),
    ("rgb16_strips", 3, np.uint16, dict(rowsperstrip=7)),
    ("rgb16_bigendian", 3, np.uint16, dict(rowsperstrip=23, byteorder=">")),
    ("rgb8_tiles", 3, np.uint8, dict(tile=(32, 48))),
    ("rgb16_tiles_zlib", 3, np.uint16, dict(tile=(16, 16), compression="zlib")),
    ("rgb8_zlib_predictor", 3, np.uint8, dict(rowsperstrip=8, compression="zlib", predictor=True)),
    ("rgb8_lzma", 3, np.uint8, dict(rowsperstrip=64, compression="lzma")),
    ("rgba8_alpha_dropped", 4, np.uint8, dict(rowsperstrip=40)),
    ("grey8", 1, np.uint8, dict(rowsperstrip=40)),
    ("grey16", 1, np.uint16, dict(rowsperstrip=40)),
]


@pytest.mark.parametrize("name,channels,dtype,kw", LAYOUTS, ids=[x[0] for x in LAYOUTS])
def test_round_trip_layouts(tmp_path, name, channels, dtype, kw):
    h, w = 245, 251
    arr = _pattern(h, w, channels, dtype)
    if channels == 1:
        arr = arr[..., 0]
    tif = write_tiff(tmp_path / "in.tif", arr, **kw)
    b = build(make_job(tif, w, h), tmp_path / "out.prn")
    np.testing.assert_array_equal(decoded(b.prn_path), expected_rows(arr))
    pcl3gui.verify_prn(b)


def test_round_trip_packbits(tmp_path):
    arr = _pattern(250, 260, 3, np.uint8)
    tif = tmp_path / "pb.tif"
    Image.fromarray(arr).save(tif, compression="packbits", dpi=(600, 600))
    b = build(make_job(tif, 260, 250), tmp_path / "out.prn")
    np.testing.assert_array_equal(decoded(b.prn_path), arr)


@pytest.mark.parametrize("orientation", [90, 180, 270])
def test_rotation_matches_numpy_rot90(tmp_path, orientation, monkeypatch):
    # tiny rotation bands so the band stitching is exercised
    monkeypatch.setattr(pcl3gui, "ROTATE_BAND_BYTES", 3 * 251 * 10)
    arr = _pattern(245, 251, 3, np.uint16)
    tif = write_tiff(tmp_path / "in.tif", arr, rowsperstrip=7)
    b = build(make_job(tif, 251, 245, orientation=orientation), tmp_path / "out.prn")
    np.testing.assert_array_equal(decoded(b.prn_path), expected_rows(arr, orientation))
    assert not (tmp_path / "out.prn.raster").exists()


# ─── PJL: same geometry as the PDF path ────────────────────────────────────

GEOMETRY_KEYS = ("PAPERWIDTH", "PAPERLENGTH", "TOPMARGIN", "LEFTMARGIN", "BOTTOMMARGIN",
                 "RIGHTMARGIN", "EFFECTIVEBOTTOMMARGIN", "EFFECTIVELEFTMARGIN", "EFFECTIVELENGTH",
                 "EFFECTIVERIGHTMARGIN", "EFFECTIVETOPMARGIN", "EFFECTIVEWIDTH", "GLOSSENHANCER",
                 "MEDIAID", "MEDIASOURCE", "MAXDETAIL", "PRINTQUALITY", "DRYTIME", "COPIES")


@pytest.mark.parametrize("source,offset", [("MANUALFEED", (5, 5)), ("MANUALFEED", (25, 25)),
                                           ("MANUALFEED", (37.3, 61.9)), ("ROLL", (5, 5))])
def test_pjl_geometry_identical_to_pdf_path(tmp_path, source, offset):
    job = make_job(tmp_path / "x.tif", 3539, 2362, offset=offset, media_source=source)
    g = pjl_geometry(job)
    ops = Z9Client("127.0.0.1").print
    pdf_lines = ops._build_pjl_header(
        job=job, username="u", timestamp="t", job_uuid="j", job_filename="f",
        **{k: g[k] for k in ("paperwidth", "paperlength", "topmargin", "leftmargin",
                             "bottommargin_pjl", "etm", "elm", "erm", "ebm", "ew", "el")})
    pdf_pjl, pdf_lang = pcl3gui.parse_pjl("\n".join(pdf_lines))
    pcl_pjl, pcl_lang = pcl3gui.parse_pjl(
        pcl3gui.build_pjl_header(job, g, **IDENT).decode())
    assert (pdf_lang, pcl_lang) == ("PDF", "PCL3GUI")
    for key in GEOMETRY_KEYS:
        assert pcl_pjl[key] == pdf_pjl[key], key


def test_validated_print_geometry():
    """The physically validated sheet print of note 181: PW 4531, PL 3469, margins 142."""
    job = make_job(Path("x.tif"), 3539, 2362, offset=(5, 5))
    g = pjl_geometry(job)
    assert (g["paperwidth"], g["paperlength"], g["leftmargin"], g["topmargin"], g["ew"], g["el"]) \
        == (4531, 3469, 142, 142, 4247, 2834)


# ─── refusals ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("change,needle", [
    (dict(copies=100), "1 to 99 copies"),
    (dict(page_layout="z9pro_roll", media_source="ROLL", sheet_w_mm=610.0, sheet_h_mm=500.0),
     "page layout"),
])
def test_static_refusals(tmp_path, change, needle):
    tif = write_tiff(tmp_path / "in.tif", golden_image())
    job = make_job(tif, 300, 250, **change)
    issues = pcl3gui.static_issues(job)
    assert any(needle in i for i in issues), issues
    with pytest.raises(Z9GeometryError):
        job.validate()


def test_pdf_source_refused(tmp_path):
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.6\n")
    job = make_job(None, 300, 250, pdf_path=pdf)
    assert any("TIFF files only" in i for i in pcl3gui.static_issues(job))


def test_resolution_and_unit_checks(tmp_path):
    img = golden_image()
    # 300 ppi is now sent as such (lot 187): only the size the job asks for must match it
    tif = write_tiff(tmp_path / "a.tif", img, ppi=300)
    with pcl3gui.TiffRaster(tif) as r:
        issues = pcl3gui.raster_issues(make_job(tif, 300, 250), r.info)
    assert any("differs from the raster at 300 ppi" in i for i in issues), issues
    tif = write_tiff(tmp_path / "b.tif", img, unit="NONE")
    with pcl3gui.TiffRaster(tif) as r:
        issues = pcl3gui.raster_issues(make_job(tif, 300, 250), r.info)
    assert any("no physical resolution unit" in i for i in issues), issues
    # 236.2205 pixels per centimetre is 600 ppi: accepted
    tif = write_tiff(tmp_path / "c.tif", img, ppi=600 / 2.54, unit="CENTIMETER")
    with pcl3gui.TiffRaster(tif) as r:
        assert pcl3gui.raster_issues(make_job(tif, 300, 250), r.info) == []
    # a requested size that does not match the pixels at 600 ppi
    job = make_job(tif, 300, 250)
    job.image_w_mm += 1.0
    with pcl3gui.TiffRaster(tif) as r:
        assert any("differs" in i for i in pcl3gui.raster_issues(job, r.info))
    with pytest.raises(Z9GeometryError):
        build(job, tmp_path / "out.prn")
    assert not list(tmp_path.glob("out.prn*"))


def test_unsupported_formats_refused(tmp_path):
    cmyk = tmp_path / "cmyk.tif"
    tifffile.imwrite(cmyk, np.zeros((250, 300, 4), np.uint8), photometric="separated",
                     resolution=(600, 600), resolutionunit="INCH")
    with pytest.raises(Z9PrintError, match="photometric"):
        pcl3gui.TiffRaster(cmyk)
    f32 = write_tiff(tmp_path / "f.tif", np.zeros((250, 300, 3), np.float32))
    with pytest.raises(Z9PrintError, match="unsigned"):
        pcl3gui.TiffRaster(f32)


def test_undecodable_compression_refused_before_work(tmp_path, monkeypatch):
    """A compression neither tifffile nor libvips can decode is refused when the TIFF is
    opened, with a way out, before any file is written."""
    from lib.z9_client import tiff_codecs
    lzw = tmp_path / "lzw.tif"
    Image.fromarray(golden_image()).save(lzw, compression="tiff_lzw", dpi=(600, 600))
    monkeypatch.setattr(tiff_codecs, "tifffile_decodes", lambda c: int(c) != 5)

    def no_vips(path):
        raise ValueError("no decoder for this compression")

    monkeypatch.setattr(tiff_codecs, "SequentialBands", no_vips)
    with pytest.raises(Z9PrintError, match="cannot be read here.*uncompressed"):
        pcl3gui.TiffRaster(lzw)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["lzw.tif"]


# ─── cancellation, disk ────────────────────────────────────────────────────

@pytest.mark.parametrize("orientation", [0, 90])
def test_cancel_during_encoding_leaves_nothing(tmp_path, orientation, monkeypatch):
    monkeypatch.setattr(pcl3gui, "PROGRESS_INTERVAL_S", 0.0)
    arr = _pattern(1200, 300, 3, np.uint8)
    tif = write_tiff(tmp_path / "in.tif", arr, rowsperstrip=16)
    cancel = threading.Event()

    def on_progress(done, total):
        if done >= total // 3:
            cancel.set()

    with pytest.raises(Z9PrintCancelled):
        build(make_job(tif, 300, 1200, orientation=orientation, offset=(5, 5)),
              tmp_path / "out.prn", on_progress=on_progress, cancel=cancel)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in.tif"]


def test_disk_full_while_writing_cleans_up(tmp_path, monkeypatch):
    tif = write_tiff(tmp_path / "in.tif", golden_image())
    calls = {"n": 0}
    real = pcl3gui.encode_row

    def failing(*a):
        calls["n"] += 1
        if calls["n"] == 100:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(*a)

    monkeypatch.setattr(pcl3gui, "encode_row", failing)
    with pytest.raises(Z9PrintError, match="Disk full"):
        build(make_job(tif, 300, 250), tmp_path / "out.prn")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in.tif"]


def test_disk_precheck_refuses_before_writing(tmp_path, monkeypatch):
    tif = write_tiff(tmp_path / "in.tif", golden_image())
    monkeypatch.setattr(pcl3gui.shutil, "disk_usage",
                        lambda p: SimpleNamespace(total=10**9, used=10**9 - 1000, free=1000))
    with pytest.raises(Z9PrintError, match="Not enough free space"):
        build(make_job(tif, 300, 250), tmp_path / "out.prn")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in.tif"]


def test_verify_detects_a_corrupted_prn(tmp_path):
    tif = write_tiff(tmp_path / "in.tif", golden_image())
    b = build(make_job(tif, 300, 250), tmp_path / "out.prn")
    data = bytearray(b.prn_path.read_bytes())
    i = data.index(b"\x1b*b", len(b.header) + 40) + 12
    data[i] ^= 0x01
    b.prn_path.write_bytes(bytes(data))
    with pytest.raises(Z9PrintError):
        pcl3gui.verify_prn(b)


def test_memory_does_not_grow_with_height(tmp_path, monkeypatch):
    # Small bands (40 rows at this width) so that both heights span many bands while
    # tracemalloc, which slows every allocation down, stays fast.
    monkeypatch.setattr(pcl3gui, "QUANT_BAND_BYTES", 12 * 400 * 40)
    peaks = []
    for h in (300, 1200):
        arr = _pattern(h, 400, 3, np.uint16)
        tif = write_tiff(tmp_path / f"m{h}.tif", arr, rowsperstrip=h)   # one huge strip
        job = make_job(tif, 400, h, offset=(5, 5))
        tracemalloc.start()
        b = build(job, tmp_path / f"m{h}.prn")
        pcl3gui.verify_prn(b)
        peaks.append(tracemalloc.get_traced_memory()[1])
        tracemalloc.stop()
    assert peaks[1] < peaks[0] * 1.2 + 500_000, peaks


# ─── PrintOps.send over a loopback socket ──────────────────────────────────

class _Sink:
    """One-connection TCP server on 127.0.0.1 that stores what it receives."""

    def __init__(self, cut_after=None):
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        self.data, self.connections, self.cut_after = bytearray(), 0, cut_after
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        self.srv.settimeout(10)
        try:
            conn, _ = self.srv.accept()
        except OSError:
            return
        try:
            self.connections += 1
            with conn:
                while True:
                    chunk = conn.recv(1 << 16)
                    if not chunk:
                        break
                    self.data += chunk
                    if self.cut_after and len(self.data) >= self.cut_after:
                        # reset the connection mid-transfer (linger 0)
                        conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                        b"\x01\x00\x00\x00\x00\x00\x00\x00")
                        return
        finally:
            self.srv.close()


def _ops_to(sink: _Sink):
    ops = Z9Client("127.0.0.1").print
    ops.send_raw = functools.partial(ops.send_raw, port=sink.port)
    ops._gloss_enhancer_capable = lambda paper_id: True   # GE ON on a capable paper (§14)
    return ops


def test_send_streams_the_verified_prn(tmp_path, caplog):
    import logging
    import re
    sink = _Sink()
    tif = write_tiff(tmp_path / "golden.tif", golden_image())
    job = make_job(tif, 300, 250, source_filename="golden.tif")
    stages = []
    with caplog.at_level(logging.INFO, logger="lib.z9_client.printing"):
        res = _ops_to(sink).send(job, work_dir=tmp_path / "spool",
                                 on_progress=lambda s, d: stages.append(s))
    sink.thread.join(5)
    assert res.sent and res.prn_path.read_bytes() == bytes(sink.data)
    # The longest row is measured on the PRN built, beside the preview's estimate.
    longest = max(int(n) for n in re.findall(rb"\x1b\*b(\d+)W", bytes(sink.data)))
    assert (f"PCL3GUI raster 300 x 250 px at 600 ppi; longest row measured: {longest} bytes "
            f"(estimated before encoding: at most about {pcl3gui.row_bytes_estimate(300)})"
            ) in caplog.text
    assert sink.data.startswith(pcl3gui.UEL + b"@PJL SET STRINGCODESET=UTF8\n")
    assert b'@PJL JOB NAME="golden.tif PCL3GUI (1 page) - freeglaz"' in sink.data
    order = [s for i, s in enumerate(stages) if i == 0 or stages[i - 1] != s]
    assert order == ["validate", "raster", "raster_check", "send", "sending", "done"]
    assert not (tmp_path / "spool" / "golden.pdf").exists()


def test_send_cancelled_before_transmission_sends_nothing(tmp_path):
    sink = _Sink()
    tif = write_tiff(tmp_path / "in.tif", golden_image())
    control = PrintControl()

    def on_progress(stage, data):
        if stage == "raster_check":
            assert control.cancel()

    with pytest.raises(Z9PrintCancelled):
        _ops_to(sink).send(make_job(tif, 300, 250), work_dir=tmp_path / "spool",
                           on_progress=on_progress, control=control)
    sink.srv.close()
    assert sink.connections == 0 and not sink.data
    assert list((tmp_path / "spool").iterdir()) == []


def test_interrupted_transmission_is_reported_and_never_retried(tmp_path):
    arr = _pattern(1500, 1200, 3, np.uint8)
    tif = write_tiff(tmp_path / "in.tif", arr, rowsperstrip=64)
    sink = _Sink(cut_after=200_000)
    with pytest.raises(Z9SendError) as e:
        _ops_to(sink).send(make_job(tif, 1200, 1500, offset=(5, 5)), work_dir=tmp_path / "spool")
    msg = str(e.value)
    assert "Transmission interrupted after" in msg and "never resends" in msg
    assert sink.connections == 1


def test_send_raw_refused_connection_says_nothing_was_sent(tmp_path):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                                     # nothing listens there any more
    ops = Z9Client("127.0.0.1").print
    ops.send_raw = functools.partial(ops.send_raw, port=port)
    ops._gloss_enhancer_capable = lambda paper_id: True   # GE ON on a capable paper (§14)
    tif = write_tiff(tmp_path / "in.tif", golden_image())
    with pytest.raises(Z9SendError, match="No byte of the job was sent"):
        ops.send(make_job(tif, 300, 250), work_dir=tmp_path / "spool")


# ─── TIFF resolution unit (shared by both print paths) ─────────────────────

def test_tiffinfo_reads_centimetre_resolution(tmp_path):
    from lib.z9_client.printing import TiffInfo
    cm = write_tiff(tmp_path / "cm.tif", golden_image(), ppi=600 / 2.54, unit="CENTIMETER")
    inch = write_tiff(tmp_path / "in.tif", golden_image())
    a, b = TiffInfo.from_path(cm), TiffInfo.from_path(inch)
    assert a.xdpi == pytest.approx(600, abs=1e-3) and a.ydpi == pytest.approx(600, abs=1e-3)
    assert a.width_mm == pytest.approx(b.width_mm, abs=1e-3) == pytest.approx(300 / 600 * 25.4)
