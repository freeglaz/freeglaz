# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""The page of a coupled measurement, built from a roll chart of the library.

A coupled measurement prints the chart and measures it in one SOL session. The page is
the chart as freeglaz renders it (``chart.tif``: production geometry, patches in the
descriptor's order, identification footer), with two changes:

* the **header is removed**: the band of primaries and the pair of header marks above
  the first row. Their height is a production constant (``PRIMARY_BAND_MM``, 124 rows at
  300 ppi), as are the position of the first row, the row pitch and the mark height, so
  the same cut applies to every format. The printer finds each row from its own mark;
  a coupled page without header is what it read correctly on the Z9 and the Z9 Pro;
* the page is laid out as measured: the chart centred on the width of its format minus
  the print margins (600 mm on a 24" roll), 7 mm of white at the top, and white at the
  bottom (20 mm by default: at BEST quality the Z9 leaves the last ~9 mm unprinted).

The scan request positions are relative to the printed page (``PrintEdges``), computed
from the same layout as the render. The page is produced band by band from a memory map
of ``chart.tif`` (production charts are uncompressed 16-bit TIFFs whose values are exact
8-bit values × 257), so memory stays bounded whatever the chart's length.

Before anything is sent, :func:`build` checks the page by its geometry: descriptor equal
to the recomputed layout, nothing of the first row above the cut and nothing but the band
and the header marks in what it removes, every patch of its colour at its declared
centre, every row mark centred on its row, chart inside the page. A failure raises
:class:`CoupledPageError`: nothing may be sent. The 8-bit exactness of the values is
checked again on every band produced.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import numpy as np

from . import chart_geometry_refonte as G
from .chart_render_refonte import PRIMARY_BAND_MM, mark_delta_mm, mark_width_mm
from .sol_scanlayout import EMU_PER_MM, _assemble_fields

PPI = 300.0
EMU_PER_PX = 3048                             # 25.4 / 300 mm × 36000 EMU/mm
PRINT_MARGIN_MM = G.PRINT_MARGIN_MM           # each side of the roll
TOP_MM = 7.0
BOTTOM_MM = 20.0
HEADER_ROWS = int(round(PRIMARY_BAND_MM / 25.4 * PPI))   # 124
_BAND_ROWS = 256
_WHITE_MIN = 250                              # a pixel below this on any channel is ink


class CoupledPageError(ValueError):
    """The coupled page does not match the chart's geometry: nothing may be sent."""


def _px(mm: float) -> int:
    return int(round(mm / 25.4 * PPI))


@dataclass(frozen=True)
class CoupledPage:
    """A checked coupled page: its size, where the chart sits, the scan request."""
    chart_tiff: Path
    width: int                     # page, pixels at 300 ppi
    height: int
    chart_x: int                   # chart's top-left corner on the page (after the cut)
    chart_y: int
    chart_w: int                   # chart.tif size
    chart_h: int
    page_mm: tuple                 # (width, height)
    scan_fields: list              # [(key, value)] of POST /Colorimetry/Scan
    patch_count: int
    cols: int
    rows: int

    def bands(self, rows: int = _BAND_ROWS) -> Iterator[np.ndarray]:
        """The page, top to bottom, as RGB uint8 bands of at most ``rows`` rows."""
        chart = _open_chart(self.chart_tiff)
        y_end = self.chart_y + self.chart_h - HEADER_ROWS
        for y in range(0, self.height, rows):
            h = min(rows, self.height - y)
            band = np.full((h, self.width, 3), 255, np.uint8)
            a, b = max(y, self.chart_y), min(y + h, y_end)
            if a < b:
                src = chart[a - self.chart_y + HEADER_ROWS:b - self.chart_y + HEADER_ROWS]
                band[a - y:b - y, self.chart_x:self.chart_x + self.chart_w] = _to8(src)
            yield band


def _open_chart(path: Path) -> np.ndarray:
    import tifffile
    if not path.is_file():
        raise CoupledPageError(f"{path.name}: chart TIFF not found")
    try:
        arr = tifffile.memmap(str(path), mode="r")
    except (ValueError, OSError) as e:
        raise CoupledPageError(f"{path.name}: not an uncompressed production chart TIFF ({e})")
    if arr.ndim != 3 or arr.shape[2] != 3 or arr.dtype.kind != "u" or arr.dtype.itemsize != 2:
        raise CoupledPageError(f"{path.name}: expected 16-bit RGB, got {arr.dtype} {arr.shape}")
    return arr


def _to8(block16: np.ndarray) -> np.ndarray:
    b = np.asarray(block16, dtype=np.uint16)
    q, r = np.divmod(b, 257)
    if r.any():
        raise CoupledPageError("chart.tif holds values that are not exact 8-bit values")
    return q.astype(np.uint8)


def build(chart_dir: Path, desc: dict, *, color_stab_time_s: int = 0,
          bottom_mm: float = BOTTOM_MM) -> CoupledPage:
    """Lay out and check the coupled page of the roll chart in ``chart_dir``.

    :param desc: the chart's descriptor (``chart.json``)
    :param color_stab_time_s: colour stabilisation before the scan, in seconds
    :raises CoupledPageError: not a roll chart, or a check fails (nothing may be sent)
    """
    if isinstance(color_stab_time_s, bool) or not isinstance(color_stab_time_s, int) \
            or color_stab_time_s < 0:
        raise ValueError(f"colour stabilisation: whole seconds ≥ 0, not {color_stab_time_s!r}")
    if bottom_mm < 0:
        raise ValueError(f"white at the bottom: ≥ 0 mm, not {bottom_mm!r}")
    media_key = (desc.get("media") or {}).get("format_key")
    media = G.MEDIA.get(media_key)
    if media is None or media.source != "roll":
        raise CoupledPageError(f"coupled measurement is for roll charts (format {media_key!r})")
    geo = desc["geometry"]
    patches = sorted(desc["patches_in_layout_order"], key=lambda p: p["index"])
    n, cols = len(patches), geo["cols"]
    layout = G.compute_layout(media, patch_count=n, columns=cols)

    _check(layout.cols == cols and layout.nrows == geo["nrows"]
           and math.isclose(layout.pitch_x_mm, geo["pitch_x_mm"], abs_tol=1e-9)
           and math.isclose(layout.pitch_y_mm, geo["pitch_y_mm"], abs_tol=1e-9)
           and all(math.isclose(a, b, abs_tol=1e-9)
                   for a, b in zip(layout.first_patch_mm, geo["first_patch_mm"])),
           "the descriptor's geometry differs from the production layout")
    _check([p["index"] for p in patches] == list(range(n))
           and all((p["row"], p["col"]) == divmod(p["index"], cols) for p in patches),
           "patches are not in reading order")

    # Header cut: the header marks end above it, the first row starts below it.
    fp_x, fp_y = layout.first_patch_mm
    delta = mark_delta_mm(cols, layout.patch_w_mm)
    cut_mm = HEADER_ROWS * 25.4 / PPI
    _check(fp_y - layout.pitch_y_mm + delta / 2 < cut_mm < fp_y - layout.patch_h_mm / 2,
           "the header cut would touch the header marks or the first row")

    tiff = chart_dir / desc["files"]["tiff"]
    chart = _open_chart(tiff)
    ch, cw = chart.shape[:2]
    _check(cw == _px(layout.chart_w_mm) and ch >= _px(layout.chart_h_mm),
           f"chart.tif ({cw} × {ch} px) does not match the layout")
    _check(not (_to8(chart[HEADER_ROWS:HEADER_ROWS + 1]) < _WHITE_MIN).any(),
           "the first row below the header cut is not white")
    # What the cut removes: the band of primaries (over the span of the rows) and the
    # pair of header marks, nothing else.
    mark_w = mark_width_mm(delta_mm=delta)
    mark_px = _px(mark_w) + 2
    band_l = _px(fp_x - layout.patch_w_mm / 2) - 2
    band_r = _px(fp_x + layout._odd_off_mm + (cols - 1) * layout.pitch_x_mm
                 + layout.patch_w_mm / 2) + 2
    ink_cols = (_to8(chart[:HEADER_ROWS]) < _WHITE_MIN).any(axis=2).any(axis=0)
    allowed = np.zeros(cw, bool)
    allowed[:mark_px] = allowed[cw - mark_px:] = True
    allowed[max(band_l, 0):min(band_r, cw)] = True
    _check(not (ink_cols & ~allowed).any(),
           "the header zone holds something other than the band and the header marks")

    page_w_mm = media.width_mm - 2 * PRINT_MARGIN_MM
    width = _px(page_w_mm)
    x0_mm = (media.width_mm - layout.chart_w_mm) / 2.0 - PRINT_MARGIN_MM
    x0, y0 = _px(x0_mm), _px(TOP_MM)
    height = int(round((TOP_MM + ch * 25.4 / PPI + bottom_mm) / 25.4 * PPI)) - HEADER_ROWS
    _check(x0 >= 0 and x0 + cw <= width and y0 + ch - HEADER_ROWS <= height - _px(bottom_mm) + 1,
           "the chart does not fit in the page")

    # Scan request, relative to the printed page; the cut moves the patches up.
    fx = round((x0_mm + fp_x) * EMU_PER_MM)
    fy = round((TOP_MM + fp_y) * EMU_PER_MM) - HEADER_ROWS * EMU_PER_PX
    dx, dy = round(layout.pitch_x_mm * EMU_PER_MM), round(layout.pitch_y_mm * EMU_PER_MM)
    fields = _assemble_fields(
        num_cols=cols, patch_count=n, spacing_emu=round((fp_x - mark_w / 2.0) * EMU_PER_MM),
        fp_emu=(fx, fy), delta_emu=(dx, dy), scan_measures="Spectral", skew_marks_type="Both",
        color_stab_time=int(color_stab_time_s), num_scans_per_patch=1,
        grid_type="HexagonalShiftFirst", zero_reference="PrintEdges")

    # Every patch of its colour at its declared centre (41 × 41 px around it).
    bad = []
    for p in patches:
        r, c = p["row"] + 1, p["col"] + 1
        X = int(round((fx / EMU_PER_MM + (c - 1) * dx / EMU_PER_MM
                       - (dx / EMU_PER_MM / 2 if r % 2 == 0 else 0)) / 25.4 * PPI)) - x0
        Y = int(round((fy / EMU_PER_MM + (r - 1) * dy / EMU_PER_MM) / 25.4 * PPI)) - y0 + HEADER_ROWS
        if X - 20 < 0 or X + 21 > cw or Y - 20 < 0 or Y + 21 > ch:
            bad.append(p["index"])
            continue
        block = _to8(chart[Y - 20:Y + 21, X - 20:X + 21]).reshape(-1, 3).astype(int)
        if (np.abs(block - np.asarray(p["rgb"])).max(axis=1) <= 2).mean() <= 0.99:
            bad.append(p["index"])
    _check(not bad, f"{len(bad)} patch(es) not of their colour at the declared centre "
                    f"(first: {bad[:5]})")

    # Every row mark centred on its row: left for odd rows, right for even rows.
    worst = 0.0
    for r in range(1, layout.nrows + 1):
        yc = (fy + (r - 1) * dy) / EMU_PER_PX - y0 + HEADER_ROWS     # chart rows, float
        cols_ = slice(0, mark_px) if r % 2 == 1 else slice(cw - mark_px, cw)
        lo, hi = int(yc) - 60, int(yc) + 61
        win = _to8(chart[max(lo, HEADER_ROWS):min(hi, ch), cols_])
        ink = np.nonzero((win < _WHITE_MIN).any(axis=2).any(axis=1))[0] + max(lo, HEADER_ROWS)
        off = abs(ink.mean() - yc) if len(ink) else math.inf
        worst = max(worst, off)
    _check(worst < 1.5, f"a row mark is not centred on its row (off by {worst:.2f} px)")

    return CoupledPage(chart_tiff=tiff, width=width, height=height, chart_x=x0, chart_y=y0,
                       chart_w=cw, chart_h=ch, page_mm=(page_w_mm, round(height * 25.4 / PPI, 2)),
                       scan_fields=fields, patch_count=n, cols=cols, rows=layout.nrows)


def _check(ok: bool, message: str) -> None:
    if not ok:
        raise CoupledPageError(message)


# ── Before sending: the print mode and the preflight ─────────────────────────────────────
# Quality of the coupled print when the user picks none: BEST on the Z9 (as freeglaz prints
# its charts); AUTOSELECT on the Z9 Pro (BEST stopped it with a system error after printing).
DEFAULT_QUALITY = {"z9": "BEST", "z9pro": "AUTOSELECT"}
# Conditions measured correctly so far; anything else is offered with a mention.
PROVEN_FORMATS = {("roll24", 40)}
PROVEN_STABILISATION_S = 1800
# Pace of a coupled session on the Z9 (2 000 patches, 24", BEST): the stream is read as it
# prints, ≈ 2.5 mm of page per second; then ≈ 90 s of preparation and ≈ 11 s per row.
_PRINT_MM_PER_S = 2.5
_SCAN_PREP_S = 90.0
_SCAN_ROW_S = 11.0
_OPTIONS = ("Econofast", "ExtraPasses", "Unidirectional", "ResolutionEnhancement")


def choose_mode(modes: dict | None, quality: str, gloss: str) -> dict | None:
    """The print mode of the coupled ticket, among the contone modes the printer declares
    for the loaded paper (``parsers.parse_supported_printmodes``): ``Color`` COLOR, this
    ``Quality`` and this ``GlossEnhancer`` (OFF or FULLPAGE), the simplest of them (fewest
    passes, then options off, then ``MaximumDetail`` OFF, AUTO, ON). Its selectors go into
    the ticket as declared.

    :return: ``{"selectors": {...}, "passes": int | None}``, or None when none is declared
    """
    if not modes:
        return None
    found = [m for m in modes.get("contone", [])
             if m["selectors"].get("Color") == "COLOR"
             and m["selectors"].get("Quality") == quality
             and m["selectors"].get("GlossEnhancer", "OFF") == gloss]
    if not found:
        return None

    def simplicity(m):
        s, passes = m["selectors"], m["attributes"].get("Passes")
        return (passes if isinstance(passes, int) else 99,
                sum(s.get(o, "OFF") != "OFF" for o in _OPTIONS),
                {"OFF": 0, "AUTO": 1}.get(s.get("MaximumDetail"), 2))
    best = min(found, key=simplicity)
    passes = best["attributes"].get("Passes")
    return {"selectors": dict(best["selectors"]),
            "passes": passes if isinstance(passes, int) else None}


@dataclass(frozen=True)
class Preflight:
    """What the checks before a coupled measurement found. ``refusals``: nothing may be
    sent. ``warnings``: the user may go on. Each item: ``{"code", "text"}``."""
    refusals: list
    warnings: list
    info: dict

    @property
    def ok(self) -> bool:
        return not self.refusals


def estimated_seconds(page_mm_long: float, rows: int, color_stab_time_s: int = 0) -> int:
    """Rough duration of a coupled session, from the pace measured on the Z9."""
    return int(round(page_mm_long / _PRINT_MM_PER_S + _SCAN_PREP_S + rows * _SCAN_ROW_S
                     + color_stab_time_s))


def preflight(*, family: str | None, coupled_supported: bool, chart_paper_id: str | None,
              chart_gloss: str, loaded_paper_id: str | None, loaded_source: str | None,
              roll_width_mm: float | None, media_key: str, cols: int, mode: dict | None,
              page: CoupledPage | None, page_error: str | None, cutter_enabled: bool | None,
              queued_jobs: int | None, z9_restart_advised: bool, keep_awake: bool,
              color_stab_time_s: int, pro_coupled_since_boot: bool) -> Preflight:
    """The checks before a coupled measurement, on readings already made (pure).

    Refusals, only when the measurement would be wrong or could not be attached to the
    chart: a printer outside the allow-list, paper other than the chart's, paper not on the
    roll, no declared mode, a page that fails its checks or is wider than the roll.
    Warnings: cutter on, jobs waiting, a Z9 to restart, a computer that may sleep,
    conditions not yet proven, and the reminder that the chart prints after the last print.
    """
    refusals, warnings = [], []

    def refuse(code, text):
        refusals.append({"code": code, "text": text})

    def warn(code, text, **extra):
        warnings.append({"code": code, "text": text, **extra})

    if not coupled_supported:
        refuse("coupled_unsupported_model",
               "Print and measure is available on the DesignJet Z9 and Z9 Pro only.")
    if not loaded_paper_id:
        refuse("no_paper_loaded", "No paper is loaded.")
    elif chart_paper_id and loaded_paper_id != chart_paper_id:
        refuse("paper_mismatch", "The loaded paper is not the chart's paper.")
    if loaded_paper_id and (loaded_source or "").upper() != "ROLL":
        refuse("not_on_roll", "The chart's paper must be loaded on the roll"
               + (" (the first roll on a Z9 Pro)." if family == "z9pro" else "."))
    if mode is None:
        refuse("no_declared_mode", "The printer declares no print mode for this paper with "
               "this quality and this Gloss Enhancer setting.")
    if page_error:
        refuse("page_not_conform", f"The page to print does not match the chart: {page_error}")
    elif page is not None and roll_width_mm and page.page_mm[0] > roll_width_mm - 2 * PRINT_MARGIN_MM + 0.5:
        refuse("page_too_wide", "The chart is wider than the loaded roll allows.")

    if cutter_enabled:
        warn("cutter_enabled", "The horizontal cutter is on. For measurements, turn it off "
             "on the printer's front panel and leave it off.")
    if queued_jobs:
        warn("jobs_queued", "Jobs are waiting in the printer's queue: the measurement starts "
             "after them.")
    if z9_restart_advised:
        warn("z9_restart_advised", "A coupled measurement already ran since this Z9 last "
             "started: restart it first, otherwise this session may stop with a printer error.")
    if not keep_awake:
        warn("host_may_sleep", "This computer could not be kept awake: keep it from "
             "sleeping until the measurement is saved.")
    unproven = []                     # (code for the interface, text)
    if (media_key, cols) not in PROVEN_FORMATS:
        unproven.append(("chart_format", "this chart format"))
    if chart_gloss != "OFF":
        unproven.append(("gloss_enhancer", "Gloss Enhancer on"))
    if color_stab_time_s > PROVEN_STABILISATION_S:
        unproven.append(("long_stabilisation", "a stabilisation time over 30 minutes"))
    if family == "z9pro" and pro_coupled_since_boot:
        unproven.append(("second_session", "a second session since the printer started"))
    if roll_width_mm and abs(roll_width_mm - G.MEDIA[media_key].width_mm) > 5.0:
        unproven.append(("wider_roll", "a roll wider than the chart's format"))
    if unproven:
        warn("not_yet_proven", "Not yet proven in a coupled measurement: "
             + ", ".join(t for _, t in unproven) + ".", items=[c for c, _ in unproven])
    warn("prints_after_last_print", "The chart prints right after the last print on the roll. "
         "After a restart with a print still attached, it prints over that print: this is how "
         "the printer works.")

    info = {}
    if page is not None:
        info = {"paper_length_mm": page.page_mm[1],
                "estimated_s": estimated_seconds(page.page_mm[1], page.rows, color_stab_time_s)}
    return Preflight(refusals, warnings, info)
