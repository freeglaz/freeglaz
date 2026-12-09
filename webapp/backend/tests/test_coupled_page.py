"""Page of a coupled measurement (lib/z9_client/coupled_page.py).

Non-regression: the 72-patch chart on a 24" roll gives, to the pixel, the page and the
scan request that printed and were read correctly on the Z9 and the Z9 Pro, and that
page gives the accepted RasterStream. Then charts of the library on 17", 24" and 44"
rolls, and the checks that refuse a page.
"""
import hashlib
import io
import json
import os
import struct
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from lib.z9_client import chart_geometry_refonte as G
from lib.z9_client import coupled_page as cp
from lib.z9_client import rasterstream as rs
from lib.z9_client.chart_render_refonte import render_refonte, save_tiff_refonte

_FIX = Path(__file__).resolve().parent / "fixtures"
_RESIDENT = _FIX / "synthetic_test_resident_A.icc"

# The 72 colours of the chart that printed and measured correctly without its header.
_COLOURS_72 = [
    (255, 128, 0), (255, 255, 255), (235, 235, 235), (232, 232, 232), (229, 229, 229),
    (226, 226, 226), (223, 223, 223), (220, 220, 220), (217, 217, 217), (213, 213, 213),
    (210, 210, 210), (207, 207, 207), (204, 204, 204), (201, 201, 201), (198, 198, 198),
    (195, 195, 195), (192, 192, 192), (189, 189, 189), (186, 186, 186), (183, 183, 183),
    (180, 180, 180), (177, 177, 177), (173, 173, 173), (170, 170, 170), (167, 167, 167),
    (164, 164, 164), (161, 161, 161), (158, 158, 158), (155, 155, 155), (152, 152, 152),
    (149, 149, 149), (146, 146, 146), (143, 143, 143), (140, 140, 140), (137, 137, 137),
    (133, 133, 133), (130, 130, 130), (127, 127, 127), (124, 124, 124), (0, 150, 150),
    (128, 0, 200), (121, 121, 121), (118, 118, 118), (115, 115, 115), (112, 112, 112),
    (109, 109, 109), (106, 106, 106), (103, 103, 103), (100, 100, 100), (97, 97, 97),
    (93, 93, 93), (90, 90, 90), (87, 87, 87), (84, 84, 84), (81, 81, 81), (78, 78, 78),
    (75, 75, 75), (72, 72, 72), (69, 69, 69), (66, 66, 66), (63, 63, 63), (60, 60, 60),
    (57, 57, 57), (53, 53, 53), (50, 50, 50), (47, 47, 47), (44, 44, 44), (41, 41, 41),
    (38, 38, 38), (35, 35, 35), (0, 0, 0), (150, 150, 0),
]

# The scan request sent with that page.
_REQUEST_72 = [
    ("DistanceUnits", "Inches"), ("SkewMarksType", "Both"), ("ZeroReference", "PrintEdges"),
    ("ColorStabTime", "0"), ("ScanMeasures", "Spectral"), ("NumPatches", "72"),
    ("PatchesPerRow", "40"), ("NumScansPerPatch", "1"), ("GridType", "HexagonalShiftFirst"),
    ("SkewMarksToPatch_X", "0.625606"), ("FirstPatch_X", "1.17047"),
    ("FirstPatch_Y", "0.598924"), ("ToNextPatch_X", "0.552756"), ("ToNextPatch_Y", "0.511811"),
]


def _rendered_chart(tmp_path: Path, colours, media_key: str, columns: int):
    """A chart as the library holds it (chart.tif 16 bits + descriptor), without footer."""
    patches = [(f"S{i + 1}", *c) for i, c in enumerate(colours)]
    layout = G.compute_layout(G.MEDIA[media_key], patch_count=len(patches), columns=columns)
    save_tiff_refonte(render_refonte(patches, layout), tmp_path / "chart.tif", _RESIDENT)
    desc = {
        "media": {"format_key": media_key},
        "geometry": {"cols": layout.cols, "nrows": layout.nrows,
                     "pitch_x_mm": layout.pitch_x_mm, "pitch_y_mm": layout.pitch_y_mm,
                     "first_patch_mm": list(layout.first_patch_mm)},
        "patches_in_layout_order": [
            {"row": i // layout.cols, "col": i % layout.cols, "index": i,
             "sample_id": p[0], "rgb": list(p[1:])} for i, p in enumerate(patches)],
        "files": {"tiff": "chart.tif"},
    }
    return desc


def _page(page: cp.CoupledPage, rows: int = 256) -> np.ndarray:
    return np.concatenate(list(page.bands(rows)))


def test_72_patches_page_and_request_identical_to_the_measured_ones(tmp_path):
    desc = _rendered_chart(tmp_path, _COLOURS_72, "roll24", 40)
    page = cp.build(tmp_path, desc, bottom_mm=5.0)
    assert page.scan_fields == _REQUEST_72
    measured = np.asarray(Image.open(_FIX / "rasterstream_page_headerless.png").convert("RGB"))
    for rows in (37, 256):
        assert np.array_equal(_page(page, rows), measured)
    assert (page.width, page.height) == (7087, 488)

    # …and the stream of that page carries the image records the printers accepted.
    buf = io.BytesIO()
    ticket = rs.new_ticket("1100", {"Quality": "NORMAL"}, job_name="t")
    rs.write_rasterstream(buf, page.width, page.height, page.bands(), ticket)
    data, i, image = buf.getvalue(), len(rs.SIGNATURE), b""
    while i < len(data):
        n = struct.unpack(">I", data[i + 2:i + 6])[0]
        if data[i:i + 2] not in (b"BJ", b"ST"):
            image += data[i:i + 6 + n]
        i += 6 + n
    assert hashlib.sha256(image).hexdigest() == \
        "32ebfe18ec3d8c0379089576621553baf47708434803c023627f0029767c5e52"


def test_colour_stabilisation_is_sent_in_seconds(tmp_path):
    desc = _rendered_chart(tmp_path, _COLOURS_72, "roll24", 40)
    fields = dict(cp.build(tmp_path, desc, color_stab_time_s=600).scan_fields)
    assert fields["ColorStabTime"] == "600"
    with pytest.raises(ValueError):
        cp.build(tmp_path, desc, color_stab_time_s=-1)


def _library_chart(tmp_path, media_key, n, columns):
    """A chart made by the library itself (serpentine order, identification footer)."""
    from lib.z9_client.sol_chart import orchestrate_free_chart
    ti1 = tmp_path / "c.ti1"
    lines = ["CGATS.17", 'KEYWORD "SAMPLE_ID"', 'COLOR_REP "RGB"', "BEGIN_DATA_FORMAT",
             "SAMPLE_ID RGB_R RGB_G RGB_B", "END_DATA_FORMAT", f"NUMBER_OF_SETS {n}",
             "BEGIN_DATA"]
    rng = np.random.default_rng(n)
    for i in range(n):
        r, g, b = (rng.integers(0, 101, 3)).tolist()
        lines.append(f"{i + 1} {r} {g} {b}")
    ti1.write_text("\n".join(lines + ["END_DATA", ""]), encoding="utf-8")
    res = orchestrate_free_chart(ti1, media_key, columns, reference_icc_path=_RESIDENT,
                                 charts_root=tmp_path / "charts")
    chart_dir = Path(res.chart_dir)
    return chart_dir, json.loads((chart_dir / "chart.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("media_key,n", [("roll24", 464), ("roll17", 300), ("roll44", 600)])
def test_library_charts_on_each_roll(tmp_path, media_key, n):
    columns = {"roll24": 40, "roll17": 28, "roll44": 73}[media_key]
    chart_dir, desc = _library_chart(tmp_path, media_key, n, columns)
    page = cp.build(chart_dir, desc)
    media = G.MEDIA[media_key]
    assert page.width == round((media.width_mm - 2 * G.PRINT_MARGIN_MM) / 25.4 * 300)
    img = _page(page)
    assert img.shape == (page.height, page.width, 3)
    # 7 mm of white at the top, at least 20 mm at the bottom, the chart's footer kept.
    assert (img[:cp._px(cp.TOP_MM)] == 255).all()
    assert (img[page.height - cp._px(cp.BOTTOM_MM):] == 255).all()
    assert page.patch_count == n and page.cols == desc["geometry"]["cols"]
    fields = dict(page.scan_fields)
    assert fields["ZeroReference"] == "PrintEdges" and fields["NumPatches"] == str(n)


def _page_and_stream_peak_mib(chart_dir, desc, out: Path) -> float:
    """Peak of the memory allocated while the page is checked and its stream written
    (the chart's TIFF is mapped, not allocated)."""
    import tracemalloc
    tracemalloc.start()
    try:
        page = cp.build(chart_dir, desc)
        with open(out, "wb") as f:
            rs.write_rasterstream(f, page.width, page.height, page.bands(),
                                  rs.new_ticket("1100", {"Quality": "NORMAL"}, job_name="t"))
        return tracemalloc.get_traced_memory()[1] / 2 ** 20
    finally:
        tracemalloc.stop()


_PEAK_LIMIT_MIB = 256


def test_2000_patches_on_24_inches_in_bounded_memory(tmp_path):
    chart_dir, desc = _library_chart(tmp_path, "roll24", 2000, 40)
    assert cp.build(chart_dir, desc).rows == 50
    assert _page_and_stream_peak_mib(chart_dir, desc, tmp_path / "s.bin") < _PEAK_LIMIT_MIB


# ── refusals ─────────────────────────────────────────────────────────────────────────────
def test_sheet_chart_refused(tmp_path):
    desc = _rendered_chart(tmp_path, _COLOURS_72[:20], "a3", 12)
    with pytest.raises(cp.CoupledPageError, match="roll"):
        cp.build(tmp_path, desc)


def test_descriptor_differing_from_the_layout_refused(tmp_path):
    desc = _rendered_chart(tmp_path, _COLOURS_72, "roll24", 40)
    desc["geometry"]["pitch_y_mm"] += 0.1
    with pytest.raises(cp.CoupledPageError, match="production layout"):
        cp.build(tmp_path, desc)


def test_wrong_patch_colour_refused(tmp_path):
    desc = _rendered_chart(tmp_path, _COLOURS_72, "roll24", 40)
    desc["patches_in_layout_order"][5]["rgb"] = [10, 200, 10]
    with pytest.raises(cp.CoupledPageError, match="not of their colour"):
        cp.build(tmp_path, desc)


def test_something_in_the_header_zone_refused(tmp_path):
    import tifffile
    desc = _rendered_chart(tmp_path, _COLOURS_72, "roll24", 40)
    arr = tifffile.imread(tmp_path / "chart.tif")
    arr[30:40, 160:170] = 0                       # between the left mark and the band
    tifffile.imwrite(tmp_path / "chart.tif", arr, photometric="rgb", compression="none")
    with pytest.raises(cp.CoupledPageError, match="header zone"):
        cp.build(tmp_path, desc)


def test_ink_across_the_cut_refused(tmp_path):
    import tifffile
    desc = _rendered_chart(tmp_path, _COLOURS_72, "roll24", 40)
    arr = tifffile.imread(tmp_path / "chart.tif")
    arr[cp.HEADER_ROWS, 3000] = 0
    tifffile.imwrite(tmp_path / "chart.tif", arr, photometric="rgb", compression="none")
    with pytest.raises(cp.CoupledPageError, match="cut is not white"):
        cp.build(tmp_path, desc)


def test_inexact_16_bit_values_refused(tmp_path):
    import tifffile
    desc = _rendered_chart(tmp_path, _COLOURS_72, "roll24", 40)
    arr = tifffile.imread(tmp_path / "chart.tif")
    arr[200, 3000] = 1000
    tifffile.imwrite(tmp_path / "chart.tif", arr, photometric="rgb", compression="none")
    with pytest.raises(cp.CoupledPageError, match="exact 8-bit"):
        list(cp.build(tmp_path, desc).bands())


def test_compressed_tiff_refused(tmp_path):
    import tifffile
    desc = _rendered_chart(tmp_path, _COLOURS_72, "roll24", 40)
    arr = tifffile.imread(tmp_path / "chart.tif")
    tifffile.imwrite(tmp_path / "chart.tif", arr, photometric="rgb", compression="zlib")
    with pytest.raises(cp.CoupledPageError, match="uncompressed"):
        cp.build(tmp_path, desc)


def test_missing_tiff_refused(tmp_path):
    desc = _rendered_chart(tmp_path, _COLOURS_72, "roll24", 40)
    (tmp_path / "chart.tif").unlink()
    with pytest.raises(cp.CoupledPageError, match="not found"):
        cp.build(tmp_path, desc)


@pytest.mark.skipif(os.environ.get("FREEGLAZ_TEST_COUPLED_10000") != "1",
                    reason="heavy (a 3.3 m chart): FREEGLAZ_TEST_COUPLED_10000=1, under lourd.sh")
def test_10000_patches_in_the_same_bounded_memory(tmp_path):
    chart_dir, desc = _library_chart(tmp_path, "roll24", 10000, 40)
    peak = _page_and_stream_peak_mib(chart_dir, desc, tmp_path / "s.bin")
    print(f"10000 patches: peak {peak:.0f} MiB, stream {(tmp_path / 's.bin').stat().st_size} bytes")
    assert peak < _PEAK_LIMIT_MIB
