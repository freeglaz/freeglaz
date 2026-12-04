"""printtarg pages side by side across the roll (lib/z9_client/printtarg_chart.py).

printtarg lays one block of strips per page and never two blocks side by side; with the same
random start its .ti2 data rows are the same at any page width. freeglaz therefore asks it for
narrower pages (its own pagination) and lays the turned pages next to each other across the
roll instead of one after the other. Nothing of a page changes: patches, spacers, margins,
lead-in and run-off, strip labels, the page label; each column can be cut out and read alone.

What is proven here:
- the column count is pure geometry (printable width, strip length), for any roll and layout;
- which combinations offer it (the i1Pro family on the 24" roll), and refusals;
- the page plan and the grid composition (pixels copied, white elsewhere), offline;
- with the real printtarg (when installed): the same .ti2 data rows with and without columns,
  the same patch geometry, each column the native page, the strips' places, the estimate."""
import json
import math
from pathlib import Path

import numpy as np
import pytest
import tifffile

from lib.z9_client import printtarg_chart as P
from webapp.backend.services.external_measure import strip_map
from webapp.backend.tests.test_printtarg_chart import (  # noqa: F401  (fixtures)
    NOW, RESIDENT, _check_common, _check_transverse, _drop_tiffs_after_test, _write_page, argyll)
from webapp.backend.tests.test_printtarg_layout_options import _patches_follow_the_ti2, _targen

PRINTABLE = {"24in": 610 - 10, "44in": 1118 - 10, "64in": 1626 - 10}


# ─── the column count: geometry only ────────────────────────────────────────
@pytest.mark.parametrize("strip_mm, expected", [
    (265.0, {"24in": 2, "44in": 4, "64in": 6}),      # i1Pro layout
    (580.0, {"24in": 1, "44in": 1, "64in": 2}),      # ColorMunki layout
    (500.0, {"24in": 1, "44in": 2, "64in": 3}),      # i1Pro 3 Plus layout
])
def test_how_many_turned_pages_fit_across_a_roll(strip_mm, expected):
    assert {k: P.column_count(w, strip_mm) for k, w in PRINTABLE.items()} == expected


def test_the_column_count_never_falls_below_one_and_counts_gaps():
    assert P.column_count(100, 265) == 1
    assert P.column_count(530, 265) == 2 and P.column_count(529.9, 265) == 1
    assert P.column_count(1616, 265, gap_mm=5) == 6 and P.column_count(1616, 265, gap_mm=6) == 5
    with pytest.raises(ValueError):
        P.column_count(600, 0)


def test_which_combinations_lay_pages_side_by_side():
    offered = {k for k, p in P.PRESETS.items() if p.side_by_side}
    assert offered == {("i1pro3", "roll24"), ("i1pro2", "roll24"), ("i1pro", "roll24")}
    for inst, media in P.PRESETS:
        cols = P.layout_columns(inst, media)
        assert cols == (2 if (inst, media) in offered else 1)
        assert P.layout_columns(inst, media, False) == 1
    with pytest.raises(P.PrinttargChartError) as e:
        P.layout_columns("colormunki", "roll24", True)
    assert e.value.code == "side_by_side_unsupported"
    assert P.layout_columns("i1pro2", "roll24", True) == 2
    # the standard strip lengths are kept: only the arrangement changes
    assert {P.PRESETS[(k, "roll24")].page_h_mm for k in ("i1pro3", "i1pro2", "i1pro")} == {265.0}


def test_the_interface_learns_the_columns_from_the_backend():
    presets = {(i["key"], p["media_key"]): (p["side_by_side"], p["columns"])
               for i in P.supported_options()["instruments"] for p in i["presets"]}
    assert presets[("i1pro2", "roll24")] == (True, 2) and presets[("i1pro2", "a4")] == (False, 1)
    assert presets[("colormunki", "roll24")] == (False, 1)


# ─── the page plan (fake printtarg probe) ──────────────────────────────────
class _Prober:
    """printtarg's answer for a page width: strips of an 8 mm pitch inside 6 mm margins."""

    def __init__(self, total, pitch=8.0):
        self.total_strips, self.pitch, self.calls, self.last_error = total, pitch, [], ""

    def rows(self, w):
        self.calls.append(w)
        return max(0, int((w - 12) // self.pitch))

    smallest_width = P._LayoutProber.smallest_width


@pytest.mark.parametrize("total, columns, pages, per_page, cols", [
    (26, 2, 2, 13, 2),        # 536 i1Pro patches: 13 + 13
    (25, 2, 2, 13, 2),        # 13 + 12
    (1, 2, 1, 1, 1),          # a single strip: one column, never an empty one
    (5, 6, 5, 1, 5),          # fewer strips than columns
    (300, 2, 4, 75, 2),       # above the page-length guard: two rows of two columns
])
def test_the_strips_are_spread_evenly_over_the_columns(total, columns, pages, per_page, cols):
    plan = P.plan_transverse_pages(_Prober(total), 610, max_page_mm=1000, columns=columns)
    assert (plan["pages"], plan["strips_per_page"], plan["columns"]) == (pages, per_page, cols)
    assert _Prober(total).rows(plan["page_w_mm"]) >= per_page > _Prober(total).rows(plan["page_w_mm"] - 1)


def test_one_column_keeps_the_previous_plan():
    for total in (5, 26, 120, 300):
        a = P.plan_transverse_pages(_Prober(total), 610, max_page_mm=1000)
        b = P.plan_transverse_pages(_Prober(total), 610, max_page_mm=1000, columns=1)
        assert a == b and "columns" not in a


# ─── the grid composition (synthetic pages) ────────────────────────────────
def test_pages_are_laid_side_by_side_and_the_rest_is_white(tmp_path):
    rng = np.random.default_rng(3)
    pages, arrs = [], []
    for i in range(3):
        arrs.append(rng.integers(0, 65000, size=(40, 23, 3), dtype=np.uint16))
        pages.append(tmp_path / f"p_{i + 1:02d}.tif")
        _write_page(pages[-1], arrs[-1])
    out = tmp_path / "chart.tif"
    res = P.stack_pages(pages, out, dpi=100, gap_px=0, icc_bytes=b"icc", rotation="cw", columns=2,
                        chunk_bytes=5 * 80 * 6)
    turned = [np.rot90(a, k=-1) for a in arrs]                 # 23 x 40 once turned
    assert (res["width_px"], res["height_px"], res["columns"]) == (80, 46, 2)
    assert list(zip(res["x_offsets_px"], res["offsets_px"])) == [(0, 0), (40, 0), (0, 23)]
    chart = tifffile.imread(out)
    assert np.array_equal(chart[0:23, 0:40], turned[0]) and np.array_equal(chart[0:23, 40:80], turned[1])
    assert np.array_equal(chart[23:46, 0:40], turned[2])
    assert (chart[23:46, 40:80] == P.WHITE16).all()            # the empty cell


def test_one_column_composition_is_unchanged(tmp_path):
    rng = np.random.default_rng(4)
    pages = []
    for i in range(2):
        pages.append(tmp_path / f"p_{i + 1:02d}.tif")
        _write_page(pages[-1], rng.integers(0, 65000, size=(30, 17, 3), dtype=np.uint16))
    a = P.stack_pages(pages, tmp_path / "a.tif", dpi=100, gap_px=5, icc_bytes=b"icc")
    b = P.stack_pages(pages, tmp_path / "b.tif", dpi=100, gap_px=5, icc_bytes=b"icc", columns=1)
    assert a == b and a["x_offsets_px"] == [0, 0] and a["offsets_px"] == [0, 35]
    assert (tmp_path / "a.tif").read_bytes() == (tmp_path / "b.tif").read_bytes()


# ─── with the real printtarg ────────────────────────────────────────────────
def _chart(ti1, root, instrument="i1pro2", media_key="roll24", **kw):
    return P.orchestrate_printtarg_chart(ti1, media_key=media_key, reference_icc_path=RESIDENT,
                                         gloss_enhancer="OFF", charts_root=root, instrument=instrument,
                                         dpi=100, now=NOW, **kw)


def _data_rows(res):
    text = (Path(res.chart_dir) / "printtarg" / f"{res.chart_id}.ti2").read_text()
    return text[text.index("BEGIN_DATA\n"):]


@argyll
def test_real_columns_change_the_arrangement_only(tmp_path):
    ti1 = _targen(tmp_path, 536)
    two = _chart(ti1, tmp_path / "two", random_start=4242)
    one = _chart(ti1, tmp_path / "one", random_start=4242, side_by_side=False)
    d2, d1 = _check_common(two, ti1), _check_common(one, ti1)
    _check_transverse(d2)
    _check_transverse(d1)
    # printtarg's own pagination: the very same .ti2 rows, two pages of 13 strips instead of one of 26
    assert _data_rows(two) == _data_rows(one)
    assert d2["printtarg"]["ti2_keywords"]["PASSES_IN_STRIPS2"] == "13,13"
    assert d1["printtarg"]["ti2_keywords"]["PASSES_IN_STRIPS2"] == "26"
    for k in ("STEPS_IN_PASS", "RANDOM_START", "TARGET_INSTRUMENT", "STRIP_INDEX_PATTERN", "PATCH_INDEX_PATTERN"):
        assert d2["printtarg"]["ti2_keywords"][k] == d1["printtarg"]["ti2_keywords"][k]
    # the same patches, spacers and strip length: printtarg's options and measured geometry
    a2, a1 = d2["printtarg"]["argv"], d1["printtarg"]["argv"]
    assert [x for x in a2 if not x.startswith("-p")] == [x for x in a1 if not x.startswith("-p")]
    assert d2["printtarg"]["page_h_mm"] == d1["printtarg"]["page_h_mm"] == 265.0
    assert d2["patch_geometry"]["measured"] == d1["patch_geometry"]["measured"]
    # two columns of 265 mm across the roll, half the roll length
    c = d2["composition"]
    assert (two.columns, c["columns"], c["grid_rows"], one.columns) == (2, 2, 1, 1)
    assert [(b["column"], b["strip_labels"]) for b in c["blocks"]] == [(1, ["A", "M"]), (2, ["N", "Z"])]
    assert abs(d2["geometry"]["tiff_w_mm"] - 530) < 0.6 and d2["geometry"]["tiff_w_mm"] <= d2["media"]["printable_width_mm"]
    assert d2["geometry"]["roll_length_mm"] < 0.6 * d1["geometry"]["roll_length_mm"]
    # every strip at its place, column by column (independent of the generator's own checks)
    assert [s["column"] for s in d2["strips"]] == [1] * 13 + [2] * 13
    n = _patches_follow_the_ti2(d2, two.chart_dir)
    assert n == _patches_follow_the_ti2(d1, one.chart_dir) and n > 0.9 * 536


@argyll
def test_real_each_column_is_the_native_page(tmp_path):
    """Cut out, a column is printtarg's page as printtarg wrote it (margins, label, lead-in,
    run-off): the pixels of the block, turned back, are the page file's."""
    res = _chart(_targen(tmp_path, 300), tmp_path / "c")
    desc = json.loads(Path(res.descriptor_path).read_text())
    chart = tifffile.memmap(Path(res.chart_dir) / "chart.tif", mode="r")
    for b in desc["composition"]["blocks"]:
        page = tifffile.memmap(Path(res.chart_dir) / b["file"], mode="r")
        block = chart[b["y_px"]:b["y_px"] + b["h_px"], b["x_px"]:b["x_px"] + b["w_px"]]
        assert np.array_equal(np.rot90(block, k=1), page)
        assert abs(b["w_mm"] - desc["printtarg"]["page_h_mm"]) < 0.3


@argyll
def test_real_estimate_matches_the_chart(tmp_path):
    ti1 = _targen(tmp_path, 536)
    for side in (None, False):
        est = P.estimate_printtarg_layout(instrument="i1pro2", media_key="roll24", ti1_path=ti1, side_by_side=side)
        res = _chart(ti1, tmp_path / f"c{side}", side_by_side=side)
        desc = json.loads(Path(res.descriptor_path).read_text())
        assert est["columns"] == res.columns == (1 if side is False else 2)
        assert (est["total_strips"], est["n_pages"]) == (res.total_strips, res.n_pages)
        assert abs(est["chart_w_mm"] - res.tiff_w_mm) < 0.6
        assert abs(est["roll_length_mm"] - desc["geometry"]["roll_length_mm"]) < 1.0


@argyll
def test_real_the_measurement_view_gets_the_strips_columns(tmp_path):
    res = _chart(_targen(tmp_path, 300), tmp_path / "c")
    m = strip_map(json.loads(Path(res.descriptor_path).read_text()))
    assert m["columns"] == 2 and [c["column"] for c in m["column_list"]] == [1, 2]
    labels = P.strip_labels(res.total_strips)
    assert [s["label"] for s in m["strips"]] == labels
    split = math.ceil(len(labels) / 2)
    assert {s["column"] for s in m["strips"][:split]} == {1} and {s["column"] for s in m["strips"][split:]} == {2}
    assert all(s["x_mm"][0] >= m["column_list"][1]["x_mm"] for s in m["strips"][split:])


def test_the_measurement_view_without_positions():
    assert strip_map({}) is None and strip_map({"strips": [], "geometry": {}}) is None


# ─── the loaded paper is still checked: a wider chart, the same print path ─────
@pytest.fixture
def print_client(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from webapp.backend.main import app
    monkeypatch.setenv("FREEGLAZ_STORE_ROOT", str(tmp_path))
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.mark.parametrize("roll_w, status", [(609.6, 200), (431.8, 422)])
def test_a_two_column_chart_prints_only_on_a_roll_that_takes_it(print_client, monkeypatch, roll_w, status):
    """Columns make the chart wider (530 mm on a 24" roll): the print pipeline places it like
    any other chart and refuses a narrower roll (printable-area check)."""
    from types import SimpleNamespace
    from webapp.backend.routes import charts as charts_routes
    from webapp.backend.main import app
    from webapp.backend.tests.test_printtarg_a4 import _install_a4_chart, CID
    from webapp.backend.tests.test_charts_routes import _fake_z9
    _install_a4_chart(w_mm=530.0, h_mm=121.0, dpi=100,
                      media={"format_key": "roll24", "source": "roll", "width_mm": 610.0, "height_mm": None})

    def z9():
        z = _fake_z9(source="ROLL")
        st = dict(z.device.status.return_value)
        st.update(loaded_paper_width_mm=roll_w, loaded_paper_length_mm=None)
        z.device.status.return_value = st
        return z
    app.dependency_overrides[charts_routes.get_chart_z9] = z9
    sent = []
    monkeypatch.setattr("lib.z9_client.printing.PrintOps.send",
                        lambda self, job, **kw: sent.append(job) or SimpleNamespace(duration_seconds=1.0, prn_size_bytes=1))
    r = print_client.post(f"/api/charts/{CID}/print", json={"quality": "HIGH"})
    assert r.status_code == status, r.text
    if status == 200:
        assert len(sent) == 1 and sent[0].image_w_mm == pytest.approx(530.0, abs=0.3)
    else:
        assert sent == [] and "printable area" in r.json()["detail"]
