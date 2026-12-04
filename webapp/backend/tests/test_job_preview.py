"""Tests 14 P2.B — job_preview service (thumbnail generation)."""
import io
from pathlib import Path

import pytest
from PIL import Image

from webapp.backend.services import job_preview


@pytest.fixture(autouse=True)
def _isolate_previews(tmp_path, monkeypatch):
    """Redirect PREVIEWS_DIR to tmp_path per test."""
    monkeypatch.setattr(job_preview, "DATA_DIR", tmp_path)
    monkeypatch.setattr(job_preview, "PREVIEWS_DIR", tmp_path / "job_previews")
    yield


def _make_tiff(path: Path, w: int = 2400, h: int = 1800, mode: str = "RGB") -> None:
    """Create a synthetic TIFF on disk."""
    img = Image.new(mode, (w, h), color=(120, 90, 60))
    img.save(path, format="TIFF")


def test_thumbnail_path_returns_expected_filename():
    p = job_preview.thumbnail_path("ABC-123")
    assert p.name == "ABC-123.jpg"
    assert p.parent == job_preview.PREVIEWS_DIR


def test_generate_thumbnail_from_tiff_succeeds(tmp_path):
    src = tmp_path / "source.tif"
    _make_tiff(src, w=2400, h=1800)

    out = job_preview.generate_thumbnail(src, "JA5-1")
    assert out is not None
    assert out.exists()
    assert out.name == "JA5-1.jpg"


def test_generated_thumbnail_respects_max_side(tmp_path):
    src = tmp_path / "source.tif"
    _make_tiff(src, w=2400, h=1800)

    out = job_preview.generate_thumbnail(src, "JA5-1", max_side_px=512)
    with Image.open(out) as img:
        # The largest side must not exceed 512
        assert max(img.size) <= 512
        # The ratio must be preserved (4:3 here)
        assert abs(img.size[0] / img.size[1] - 2400 / 1800) < 0.05


def test_generated_thumbnail_is_reasonable_size(tmp_path):
    src = tmp_path / "source.tif"
    _make_tiff(src, w=2400, h=1800)

    out = job_preview.generate_thumbnail(src, "JA5-1")
    size = out.stat().st_size
    # Indicative 20-80 KB target — flat colors, little detail = rather small
    assert size < 100_000, f"thumb {size} bytes > 100 KB"


def test_generated_thumbnail_opens_as_jpeg(tmp_path):
    src = tmp_path / "source.tif"
    _make_tiff(src, w=2400, h=1800)

    out = job_preview.generate_thumbnail(src, "JA5-1")
    with Image.open(out) as img:
        assert img.format == "JPEG"
        assert img.mode == "RGB"


def test_generate_handles_missing_source(tmp_path):
    out = job_preview.generate_thumbnail(tmp_path / "nope.tif", "JA5-1")
    assert out is None


def test_generate_handles_unsupported_format(tmp_path):
    bad = tmp_path / "source.exe"
    bad.write_bytes(b"\x00")
    out = job_preview.generate_thumbnail(bad, "JA5-1")
    assert out is None


def test_generate_tiff_16bit_converts_to_8bit(tmp_path):
    """16-bit TIFF must be cleanly converted to 8-bit JPEG (no crash)."""
    src = tmp_path / "source.tif"
    img = Image.new("I;16", (2000, 1500), color=42000)
    img.save(src, format="TIFF")

    out = job_preview.generate_thumbnail(src, "JA5-1")
    assert out is not None
    with Image.open(out) as o:
        assert o.mode == "RGB"


def test_delete_thumbnail_idempotent(tmp_path):
    src = tmp_path / "source.tif"
    _make_tiff(src)
    job_preview.generate_thumbnail(src, "JA5-1")

    assert job_preview.delete_thumbnail("JA5-1") is True
    # 2nd delete does not crash
    assert job_preview.delete_thumbnail("JA5-1") is False


def test_list_thumbnails_returns_empty_when_dir_absent(tmp_path):
    # Not generated yet -> dir does not exist
    assert job_preview.list_thumbnails() == []


def test_list_thumbnails_returns_existing_jpg(tmp_path):
    src = tmp_path / "source.tif"
    _make_tiff(src)
    job_preview.generate_thumbnail(src, "JA5-A")
    job_preview.generate_thumbnail(src, "JA5-B")

    names = [p.name for p in job_preview.list_thumbnails()]
    assert sorted(names) == ["JA5-A.jpg", "JA5-B.jpg"]


# ─── render_page_composite (P3.G) ────────────────────────────────────


def _composite_args(**overrides) -> dict:
    """Helper : standard composite parameter set (A4 portrait, centered
    image). Tests just pass the relevant overrides."""
    defaults = {
        "sheet_w_mm":   210.0,
        "sheet_h_mm":   297.0,
        "image_w_mm":   180.0,
        "image_h_mm":   240.0,
        "image_x_mm":   15.0,
        "image_y_mm":   28.5,
        "media_source": "SHEET",
        "gloss_enhancer": False,
    }
    defaults.update(overrides)
    return defaults


def test_render_composite_a4_portrait_proportions(tmp_path):
    """A4 portrait (210 × 297 mm) -> paper ratio ~1.41. The final canvas
    must have a close ratio, with ~20 px of external margin."""
    src = tmp_path / "src.tif"
    _make_tiff(src, w=1800, h=2400)

    out = job_preview.render_page_composite(src, "JA5-A4", **_composite_args())
    assert out is not None and out.exists()
    with Image.open(out) as img:
        assert img.format == "JPEG"
        # Large side ~= max_paper_dim + 2*margin = 512 + 40 = 552 px
        # Small side = (210/297) * 512 + 40 = ~ 402 px
        # Check within tolerance that canvas ratio ≈ paper ratio
        w, h = img.size
        paper_ratio = 210.0 / 297.0
        # canvas includes the gray borders ; the ratio stays close
        canvas_ratio = w / h
        assert abs(canvas_ratio - paper_ratio) < 0.08


def test_render_composite_roll_landscape(tmp_path):
    """Roll 610 × 200 mm (sheet height auto = image_h + 10 mm
    to save paper). Landscape ratio expected."""
    src = tmp_path / "src.tif"
    _make_tiff(src, w=3000, h=1000)
    out = job_preview.render_page_composite(
        src, "JA5-ROLL",
        **_composite_args(
            sheet_w_mm=610.0, sheet_h_mm=200.0,
            image_w_mm=600.0, image_h_mm=190.0,
            image_x_mm=5.0,   image_y_mm=5.0,
            media_source="ROLL",
        ),
    )
    with Image.open(out) as img:
        w, h = img.size
        assert w > h  # landscape


def test_render_composite_output_size_below_100kb(tmp_path):
    src = tmp_path / "src.tif"
    _make_tiff(src, w=2000, h=2800)
    out = job_preview.render_page_composite(src, "JA5-S", **_composite_args())
    assert out.stat().st_size < 100_000


def test_render_composite_with_gloss_enhancer_differs_from_without(tmp_path):
    """With GE we draw a dashed HP Blue overlay on the image area
    -> the resulting image must have different pixels at least on
    the edges of the image area."""
    src = tmp_path / "src.tif"
    _make_tiff(src, w=1200, h=1600)

    out_no_ge = job_preview.render_page_composite(
        src, "JA5-noge", **_composite_args(gloss_enhancer=False),
    )
    out_ge = job_preview.render_page_composite(
        src, "JA5-ge", **_composite_args(gloss_enhancer=True),
    )
    # The JPEG files must differ
    assert out_no_ge.read_bytes() != out_ge.read_bytes()


def test_render_composite_manual_feed_draws_bottom_margin_hint(tmp_path):
    """MANUAL_FEED -> bottom dashed line to visualize the 17.4 mm
    asymmetry. We check the composite differs vs ROLL (same sheet
    dims -> only the margin overlay changes)."""
    src = tmp_path / "src.tif"
    _make_tiff(src, w=2000, h=2800)

    out_roll = job_preview.render_page_composite(
        src, "JA5-roll", **_composite_args(media_source="ROLL"),
    )
    out_mf = job_preview.render_page_composite(
        src, "JA5-mf", **_composite_args(media_source="MANUAL_FEED"),
    )
    assert out_roll.read_bytes() != out_mf.read_bytes()


def test_render_composite_handles_missing_source(tmp_path):
    out = job_preview.render_page_composite(
        tmp_path / "nope.tif", "JA5-x", **_composite_args(),
    )
    assert out is None


def test_render_composite_handles_zero_paper_dims(tmp_path):
    src = tmp_path / "src.tif"
    _make_tiff(src)
    out = job_preview.render_page_composite(
        src, "JA5-zero", **_composite_args(sheet_w_mm=0, sheet_h_mm=0),
    )
    assert out is None


def test_render_composite_image_position_respected(tmp_path):
    """The image must be placed at the absolute position, not centered
    automatically. Checked indirectly by comparing pixels when
    image_x changes without changing the rest."""
    src = tmp_path / "src.tif"
    _make_tiff(src, w=600, h=600)

    out_left = job_preview.render_page_composite(
        src, "JA5-L", **_composite_args(image_x_mm=5.0),
    )
    out_right = job_preview.render_page_composite(
        src, "JA5-R", **_composite_args(image_x_mm=25.0),
    )
    assert out_left.read_bytes() != out_right.read_bytes()


def test_generate_thumbnail_from_pdf_succeeds(tmp_path):
    """Single-page PDF rendered via pypdfium2."""
    import pypdfium2 as pdfium

    src = tmp_path / "source.pdf"
    # Generate a blank 1-page A4 PDF via pikepdf (already in deps)
    import pikepdf
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(595, 842))  # A4 in points
    pdf.save(src)
    pdf.close()

    out = job_preview.generate_thumbnail(src, "JA5-PDF")
    assert out is not None
    assert out.exists()
    with Image.open(out) as img:
        assert img.format == "JPEG"
        assert max(img.size) <= 512


# ─── composite of a turned job: the content the two print paths generate ──────
#
# The thumbnail is compared with what each engine really produces for the job: the image
# inside the PDF/X-4 that the PDF path builds, and the rows decoded from the PCL3GUI PRN
# (not with another intermediate representation).

import numpy as np                                                      # noqa: E402

PPI = 300
SRC_W, SRC_H = 1200, 720                       # landscape, 101.6 x 61 mm at 300 ppi
RED, BLUE = (220, 20, 20), (20, 40, 220)


def _asymmetric_source(path: Path) -> np.ndarray:
    """White, a red square near the top-left corner and a blue one near the top-right:
    every turn and every mirror tells apart, and a square must stay square."""
    import tifffile
    from PIL import ImageCms
    a = np.full((SRC_H, SRC_W, 3), 255, np.uint8)
    a[60:300, 60:300] = RED
    a[60:300, 900:1140] = BLUE
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()  # the PDF path needs one
    tifffile.imwrite(path, a, photometric="rgb", resolution=(PPI, PPI), resolutionunit="INCH",
                     metadata=None, extratags=[(34675, "B", len(icc), icc, False)])
    return a


def _markers(img: np.ndarray) -> dict:
    """Centroid (x, y as fractions of the image) and box ratio of each marker."""
    out = {}
    for name, (r, g, b) in (("red", RED), ("blue", BLUE)):
        mask = ((np.abs(img[..., 0].astype(int) - r) < 60) & (np.abs(img[..., 1].astype(int) - g) < 60)
                & (np.abs(img[..., 2].astype(int) - b) < 60))
        ys, xs = np.nonzero(mask)
        assert len(xs), name
        h, w = img.shape[:2]
        out[name] = (xs.mean() / w, ys.mean() / h,
                     (xs.max() - xs.min() + 1) / (ys.max() - ys.min() + 1))
    return out


def _job(tif: Path, orientation: int, **kw):
    from lib.z9_client.printing import PrintJob
    wo, ho = (SRC_H, SRC_W) if orientation in (90, 270) else (SRC_W, SRC_H)
    fields = dict(tiff_path=tif, paper_id="0123456789ABCDEF0123456789ABCDEF",
                  paper_name="test", media_source="MANUALFEED", sheet_w_mm=210.0,
                  sheet_h_mm=297.0, image_w_mm=wo / PPI * 25.4, image_h_mm=ho / PPI * 25.4,
                  offset_x_mm=20.0, offset_y_mm=30.0, gloss="OFF", quality="HIGH",
                  rendermode="COLOR", max_detail="OFF", drytime="NORMAL", cutter="ON",
                  copies=1, orientation=orientation, username="t")
    fields.update(kw)
    return PrintJob(**fields)


def _pdf_path_content(job, tmp_path: Path) -> np.ndarray:
    """The image of the PDF/X-4 the PDF path builds for this job, as 8-bit RGB."""
    import pikepdf
    from lib.z9_client.client import Z9Client
    from lib.z9_client.printing import PrintOps
    client = Z9Client.__new__(Z9Client)
    client.host, client.admin_pwd = "127.0.0.1", None
    pdf = tmp_path / f"o{job.orientation}.pdf"
    PrintOps(client).build_pdfx4(job, pdf)
    with pikepdf.open(pdf) as doc:
        (name, raw), = list(doc.pages[0].images.items())
        w, h = int(raw.Width), int(raw.Height)
        assert int(raw.BitsPerComponent) == 16
        px = np.frombuffer(raw.read_bytes(), ">u2").reshape(h, w, 3)
    return (px >> 8).astype(np.uint8)


def _pcl3gui_content(job, tmp_path: Path) -> np.ndarray:
    """The rows of the PCL3GUI PRN built for this job, decoded."""
    from lib.z9_client import pcl3gui
    from lib.z9_client.printing import pjl_geometry
    job.pdl = "PCL3GUI"
    prn = tmp_path / f"o{job.orientation}.prn"
    pcl3gui.build_prn(job, prn, pjl_geometry(job), username="t", timestamp="20261202000000",
                      job_uuid="00000000-0000-4000-8000-000000000001", job_name="t")
    rows = []
    info = pcl3gui.decode_prn(prn, rows.append)
    return np.frombuffer(b"".join(rows), np.uint8).reshape(info["rows"], info["width"], 3)


def _composite_image_region(out: Path, job, orientation) -> np.ndarray:
    scale = job_preview.COMPOSITE_MAX_PAPER_DIM_PX / max(job.sheet_w_mm, job.sheet_h_mm)
    m = job_preview.COMPOSITE_PAPER_MARGIN_PX
    x0, y0 = m + round(job.offset_x_mm * scale), m + round(job.offset_y_mm * scale)
    w, h = round(job.image_w_mm * scale), round(job.image_h_mm * scale)
    with Image.open(out) as im:
        return np.asarray(im.convert("RGB"))[y0:y0 + h, x0:x0 + w]


@pytest.mark.parametrize("orientation", [0, 90, 180, 270])
def test_composite_shows_the_content_both_paths_print(tmp_path, orientation):
    src = tmp_path / "src.tif"
    a = _asymmetric_source(src)
    job = _job(src, orientation)
    pdf = _pdf_path_content(job, tmp_path)
    prn = _pcl3gui_content(_job(src, orientation), tmp_path)
    # the two engines turn the same way: np.rot90, counter-clockwise
    assert np.array_equal(pdf, prn) and np.array_equal(prn, np.rot90(a, orientation // 90))
    out = job_preview.render_page_composite(
        src, f"JA5-o{orientation}", sheet_w_mm=job.sheet_w_mm, sheet_h_mm=job.sheet_h_mm,
        image_w_mm=job.image_w_mm, image_h_mm=job.image_h_mm, image_x_mm=job.offset_x_mm,
        image_y_mm=job.offset_y_mm, media_source="MANUAL_FEED", orientation=orientation)
    thumb = _composite_image_region(out, job, orientation)
    printed, shown = _markers(prn), _markers(thumb)
    for name in ("red", "blue"):
        px, py, _ = printed[name]
        sx, sy, ratio = shown[name]
        assert abs(sx - px) < 0.04 and abs(sy - py) < 0.04, (name, printed, shown)
        assert 0.8 < ratio < 1.25, (name, ratio)            # proportions kept: square stays square
    # placement and margins: white around the pasted image, inside the white sheet
    with Image.open(out) as im:
        c = np.asarray(im.convert("RGB")).astype(int)
    scale = job_preview.COMPOSITE_MAX_PAPER_DIM_PX / 297.0
    m = job_preview.COMPOSITE_PAPER_MARGIN_PX
    assert (c[m + 2, m + 2] > 245).all()                            # sheet corner left white
    assert (c[m + round(30 * scale) - 3, m + round(20 * scale) - 3] > 245).all()  # just outside


@pytest.mark.parametrize("orientation", [0, 90, 180, 270])
def test_composite_gloss_window_follows_the_turned_image(tmp_path, orientation):
    """The gloss enhancer overlay outlines the image as placed, after the turn."""
    src = tmp_path / "src.tif"
    _asymmetric_source(src)
    job = _job(src, orientation)
    kw = dict(sheet_w_mm=job.sheet_w_mm, sheet_h_mm=job.sheet_h_mm, image_w_mm=job.image_w_mm,
              image_h_mm=job.image_h_mm, image_x_mm=job.offset_x_mm, image_y_mm=job.offset_y_mm,
              media_source="MANUAL_FEED", orientation=orientation)
    off = job_preview.render_page_composite(src, "off", gloss_enhancer=False, **kw)
    with Image.open(off) as im:
        a = np.asarray(im.convert("RGB")).astype(int)
    on = job_preview.render_page_composite(src, "on", gloss_enhancer=True, **kw)
    with Image.open(on) as im:
        b = np.asarray(im.convert("RGB")).astype(int)
    ys, xs = np.nonzero(np.abs(a - b).sum(-1) > 45)        # JPEG ringing aside
    scale = job_preview.COMPOSITE_MAX_PAPER_DIM_PX / 297.0
    m = job_preview.COMPOSITE_PAPER_MARGIN_PX
    x0, y0 = m + round(job.offset_x_mm * scale), m + round(job.offset_y_mm * scale)
    x1, y1 = x0 + round(job.image_w_mm * scale) - 1, y0 + round(job.image_h_mm * scale) - 1
    assert abs(xs.min() - x0) <= 3 and abs(xs.max() - x1) <= 3, (xs.min(), x0, xs.max(), x1)
    assert abs(ys.min() - y0) <= 3 and abs(ys.max() - y1) <= 3, (ys.min(), y0, ys.max(), y1)


def test_composite_turns_the_reduced_image_only(tmp_path, monkeypatch):
    """Memory stays bounded: the turn applies to the image the loader already reduced
    (at most _LOAD_MAX_SIDE_PX), never to the full raster."""
    src = tmp_path / "big.tif"
    _make_tiff(src, w=6000, h=2500)
    sizes = []
    real = Image.Image.transpose

    def spy(self, method):
        sizes.append(self.size)
        return real(self, method)

    monkeypatch.setattr(Image.Image, "transpose", spy)
    out = job_preview.render_page_composite(
        src, "big", sheet_w_mm=610.0, sheet_h_mm=520.0, image_w_mm=2500 / 300 * 25.4,
        image_h_mm=6000 / 300 * 25.4, image_x_mm=5.0, image_y_mm=5.0, media_source="ROLL",
        orientation=90)
    assert out is not None and sizes
    assert max(max(s) for s in sizes) <= job_preview._LOAD_MAX_SIDE_PX


def test_composite_orientation_zero_is_unchanged(tmp_path):
    """No orientation given (older callers) and 0 give the same thumbnail."""
    src = tmp_path / "src.tif"
    _asymmetric_source(src)
    kw = dict(sheet_w_mm=210.0, sheet_h_mm=297.0, image_w_mm=SRC_W / PPI * 25.4,
              image_h_mm=SRC_H / PPI * 25.4, image_x_mm=20.0, image_y_mm=30.0,
              media_source="MANUAL_FEED")
    a = job_preview.render_page_composite(src, "a", **kw).read_bytes()
    b = job_preview.render_page_composite(src, "b", orientation=0, **kw).read_bytes()
    assert a == b
