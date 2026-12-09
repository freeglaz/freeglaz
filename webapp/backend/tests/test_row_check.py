"""Row check of a coupled measurement (lib/z9_client/row_check.py), on synthetic charts:
an imperfect resident profile (systematic shift and noise of the size seen between a
resident profile and a real measurement), rows read one place off, rows of close colours."""
from pathlib import Path

import numpy as np
import pytest

from lib.z9_client import row_check as rc

_ASSETS = Path(__file__).resolve().parents[3] / "lib" / "z9_client" / "assets"


def _profile_lab(rgb):
    """A plausible printer-like RGB → Lab (the 'resident profile' of these tests)."""
    v = (np.asarray(rgb, float) / 255.0) ** 1.8
    L = 92.0 * (0.25 * v[..., 0] + 0.6 * v[..., 1] + 0.15 * v[..., 2]) ** 0.5 + 6.0
    a = 70.0 * (v[..., 0] - v[..., 1])
    b = 60.0 * (0.5 * (v[..., 0] + v[..., 1]) - v[..., 2])
    return np.stack([L, a, b], axis=-1)


def _chart(rows, cols, rng, kind="random"):
    """RGB by (row, col)."""
    if kind == "random":
        rgb = rng.integers(0, 256, (rows, cols, 3))
    elif kind == "close":            # every row nearly the same pale ramp
        base = np.linspace(200, 250, cols)
        rgb = np.stack([np.clip(base[None, :] + rng.integers(-2, 3, (rows, cols)), 0, 255)] * 3, -1)
    else:
        raise ValueError(kind)
    return {(r, c): rgb[r, c] for r in range(rows) for c in range(cols)}


def _imperfect(lab, rng, shift=(3.0, -4.0, 5.0), noise=5.5):
    """What the printer measures, compared with what the resident profile expects."""
    return lab + np.asarray(shift) + rng.normal(0.0, noise, 3)


def _measure(rgb, rng, read_offset=0, **kw):
    """Measured Lab by (row, col) when the printer reads row r at row r + read_offset."""
    exp = {k: _profile_lab(v) for k, v in rgb.items()}
    rows = 1 + max(r for r, _ in rgb)
    meas = {}
    for (r, c) in rgb:
        src = (r + read_offset, c)
        if 0 <= src[0] < rows and src in rgb:
            meas[(r, c)] = _imperfect(exp[src], rng, **kw)
    return meas, exp


def test_imperfect_profile_is_of_the_size_seen_in_practice():
    rng = np.random.default_rng(1)
    meas, exp = _measure(_chart(50, 40, rng), rng)
    res = rc.check_rows(meas, exp)
    assert 6.0 < res.median_de < 11.0 and 13.0 < res.p95_de < 22.0


def test_correct_read_with_an_imperfect_profile():
    rng = np.random.default_rng(2)
    meas, exp = _measure(_chart(50, 40, rng), rng)
    res = rc.check_rows(meas, exp)
    assert res.status == rc.OK and res.doubtful == []
    assert min(v.margin for v in res.rows) > rc.MARGIN_DE


@pytest.mark.parametrize("offset", [1, -1, 2])
def test_read_one_or_two_rows_off_is_doubtful(offset):
    rng = np.random.default_rng(3)
    meas, exp = _measure(_chart(12, 40, rng), rng, read_offset=offset)
    res = rc.check_rows(meas, exp)
    assert res.status == rc.DOUBTFUL
    off = [v for v in res.rows if v.status == rc.DOUBTFUL]
    assert off and all(v.best_offset == offset for v in off)
    assert len(off) == len(res.rows)         # every row measured was read off


def test_rows_of_close_colours_are_never_doubtful():
    rng = np.random.default_rng(4)
    rgb = _chart(10, 40, rng, kind="close")
    for offset in (0, 1):
        meas, exp = _measure(rgb, rng, read_offset=offset)
        res = rc.check_rows(meas, exp)
        assert res.doubtful == []
        assert res.status == rc.NOT_ASSESSABLE


def test_close_rows_with_a_strong_profile_bias_are_not_doubtful():
    rng = np.random.default_rng(5)
    meas, exp = _measure(_chart(10, 40, rng, kind="close"), rng, shift=(9.0, 6.0, -7.0),
                         noise=8.0)
    assert rc.check_rows(meas, exp).doubtful == []


def test_one_row_chart_is_not_assessable():
    rng = np.random.default_rng(6)
    meas, exp = _measure(_chart(1, 40, rng), rng)
    res = rc.check_rows(meas, exp)
    assert res.status == rc.NOT_ASSESSABLE and res.rows[0].status == rc.NOT_ASSESSABLE


def test_partial_last_row():
    rng = np.random.default_rng(7)
    rgb = {k: v for k, v in _chart(5, 40, rng).items() if not (k[0] == 4 and k[1] >= 7)}
    meas, exp = _measure(rgb, rng)
    res = rc.check_rows(meas, exp)
    assert res.status == rc.OK and len(res.rows) == 5


def test_report_is_1_based():
    rng = np.random.default_rng(8)
    meas, exp = _measure(_chart(6, 20, rng), rng, read_offset=1)
    d = rc.check_rows(meas, exp).to_dict()
    assert d["status"] == rc.DOUBTFUL and d["doubtful_rows"][0] == 1
    assert d["rows"][0]["row"] == 1 and d["margin_de"] == rc.MARGIN_DE


def test_measured_lab_from_the_cgats_and_its_ti3():
    cgats = ("CGATS.17\nNUMBER_OF_FIELDS 3\nBEGIN_DATA_FORMAT\nPATCH_ROW PATCH_COL SPECTRAL_380\n"
             "END_DATA_FORMAT\nNUMBER_OF_SETS 2\nBEGIN_DATA\n1 1 0.5\n2 1 0.1\nEND_DATA\n")
    ti3 = ("CTI3\nNUMBER_OF_FIELDS 6\nBEGIN_DATA_FORMAT\nRGB_R RGB_G RGB_B XYZ_X XYZ_Y XYZ_Z\n"
           "END_DATA_FORMAT\nNUMBER_OF_SETS 2\nBEGIN_DATA\n255 255 255 96.42 100.0 82.49\n"
           "0 0 0 0.0 0.0 0.0\nEND_DATA\n")
    lab = rc.measured_lab(cgats, ti3)
    assert set(lab) == {(0, 0), (1, 0)}
    assert lab[(0, 0)] == pytest.approx([100.0, 0.0, 0.0], abs=1e-6)
    assert lab[(1, 0)][0] == pytest.approx(0.0, abs=1e-6)


def test_measured_lab_refuses_mismatched_files():
    cgats = ("CGATS.17\nBEGIN_DATA_FORMAT\nPATCH_ROW PATCH_COL\nEND_DATA_FORMAT\n"
             "NUMBER_OF_SETS 1\nBEGIN_DATA\n1 1\nEND_DATA\n")
    ti3 = ("CTI3\nBEGIN_DATA_FORMAT\nXYZ_X XYZ_Y XYZ_Z\nEND_DATA_FORMAT\nNUMBER_OF_SETS 2\n"
           "BEGIN_DATA\n1 1 1\n2 2 2\nEND_DATA\n")
    with pytest.raises(ValueError):
        rc.measured_lab(cgats, ti3)


def _xicclu_available() -> bool:
    from lib.z9_client.argyll import find_argyll_binary
    return bool(find_argyll_binary("xicclu"))


@pytest.mark.skipif(not _xicclu_available(), reason="xicclu not installed")
def test_expected_lab_through_a_real_profile():
    patches = [{"row": 0, "col": 0, "rgb": [255, 255, 255]},
               {"row": 0, "col": 1, "rgb": [0, 0, 0]},
               {"row": 1, "col": 0, "rgb": [255, 0, 0]}]
    icc = (_ASSETS / "sRGB_IEC61966-2.1.icc").read_bytes()
    exp = rc.expected_lab(icc, patches)
    assert set(exp) == {(0, 0), (0, 1), (1, 0)}
    assert exp[(0, 0)][0] > 90 and exp[(0, 1)][0] < 10 and exp[(1, 0)][1] > 40
