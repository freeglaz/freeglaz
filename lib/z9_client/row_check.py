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

"""Was each row of a coupled measurement read where it was printed?

The printer finds each row of a coupled page from its own mark; a row read one place too
high or too low would attach other colours to the chart's patches. The check compares
each measured row with what the paper's resident profile expects (absolute colorimetric
A2B: Lab of each patch's RGB) for the requested row and for its neighbours (±1, ±2),
by the median ΔE76 over the row's columns:

- ``ok``: the requested row explains the measurement better than any neighbour, by at
  least ``MARGIN_DE``;
- ``doubtful``: a neighbour explains it better than the requested row, by at least
  ``MARGIN_DE``: the measurement arrives excluded (a role the user can change);
- ``not_assessable``: the difference is too small to tell rows apart (rows of close
  colours, or a chart of one row). Never reported as doubtful.

A resident profile is not a measurement of this print: ΔE of several units between it
and the measurement are expected (median 8.5, P95 17.5 observed on a 2,000-patch chart);
only the comparison between rows matters.
"""
from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Mapping, Sequence, Tuple

import numpy as np

from .colorimetry import xyz_to_lab

OK, DOUBTFUL, NOT_ASSESSABLE = "ok", "doubtful", "not_assessable"
MARGIN_DE = 5.0            # median ΔE76 between two rows needed to tell them apart
NEIGHBOURS = (-2, -1, 1, 2)
_MIN_COLUMNS = 3           # columns compared, at least, for a row to be judged against another

Key = Tuple[int, int]      # (row, col), 0-based


@dataclass(frozen=True)
class RowVerdict:
    row: int               # 0-based
    status: str
    requested_de: float    # median ΔE76 to the requested row
    best_offset: int       # 0, or the neighbour (−2…2) that explains the row best
    margin: float          # median ΔE of the best other candidate − that of the best one


@dataclass(frozen=True)
class RowCheck:
    rows: tuple
    median_de: float       # ΔE76 of every patch to its requested place
    p95_de: float

    @property
    def doubtful(self) -> list:
        return [v.row for v in self.rows if v.status == DOUBTFUL]

    @property
    def status(self) -> str:
        """``doubtful`` if any row is; ``ok`` if every row is; else ``not_assessable``."""
        if self.doubtful:
            return DOUBTFUL
        if all(v.status == OK for v in self.rows):
            return OK
        return NOT_ASSESSABLE

    def to_dict(self) -> dict:
        return {"status": self.status, "doubtful_rows": [r + 1 for r in self.doubtful],
                "median_de": round(self.median_de, 2), "p95_de": round(self.p95_de, 2),
                "margin_de": MARGIN_DE,
                "rows": [{"row": v.row + 1, "status": v.status,
                          "requested_de": round(v.requested_de, 2),
                          "best_offset": v.best_offset, "margin": round(v.margin, 2)}
                         for v in self.rows]}


def check_rows(measured: Mapping[Key, Sequence[float]], expected: Mapping[Key, Sequence[float]],
               *, margin: float = MARGIN_DE) -> RowCheck:
    """Judge each measured row against the expected Lab of its row and its neighbours.

    :param measured: measured Lab by (row, col) as read by the printer
    :param expected: expected Lab by (row, col) of the chart's patches
    """
    def de(a, b) -> float:
        return float(np.sqrt(((np.asarray(a, float) - np.asarray(b, float)) ** 2).sum()))

    rows = sorted({r for r, _ in measured})
    at_place = [de(measured[k], expected[k]) for k in measured if k in expected]
    verdicts = []
    for r in rows:
        cols = [c for rr, c in measured if rr == r]
        medians = {}
        for k in (0, *NEIGHBOURS):
            d = [de(measured[(r, c)], expected[(r + k, c)]) for c in cols if (r + k, c) in expected]
            if len(d) >= min(_MIN_COLUMNS, len(cols)) and d:
                medians[k] = float(np.median(d))
        if 0 not in medians:
            verdicts.append(RowVerdict(r, NOT_ASSESSABLE, float("nan"), 0, 0.0))
            continue
        others = {k: v for k, v in medians.items() if k != 0}
        if not others:
            verdicts.append(RowVerdict(r, NOT_ASSESSABLE, medians[0], 0, 0.0))
            continue
        best_other = min(others, key=others.get)
        if others[best_other] + margin <= medians[0]:
            status, best, gap = DOUBTFUL, best_other, medians[0] - others[best_other]
        elif medians[0] + margin <= others[best_other]:
            status, best, gap = OK, 0, others[best_other] - medians[0]
        else:
            status = NOT_ASSESSABLE
            best = 0 if medians[0] <= others[best_other] else best_other
            gap = abs(others[best_other] - medians[0])
        verdicts.append(RowVerdict(r, status, medians[0], best, gap))
    return RowCheck(tuple(verdicts),
                    float(np.median(at_place)) if at_place else float("nan"),
                    float(np.percentile(at_place, 95)) if at_place else float("nan"))


# ── inputs ───────────────────────────────────────────────────────────────────────────────
def measured_lab(cgats_text: str, ti3_text: str) -> Dict[Key, np.ndarray]:
    """Measured Lab (D50) by (row, col) as the printer read them: positions from the
    native CGATS (``PATCH_ROW``, ``PATCH_COL``, 1-based), XYZ from the ti3 made from it
    (``sol_ti3``: same order, one sample per CGATS line)."""
    from .profiling import parse_cgats_data
    cg, ti = parse_cgats_data(cgats_text), parse_cgats_data(ti3_text)
    ir, ic = cg["format"].index("PATCH_ROW"), cg["format"].index("PATCH_COL")
    ix = [ti["format"].index(n) for n in ("XYZ_X", "XYZ_Y", "XYZ_Z")]
    if len(cg["data"]) != len(ti["data"]):
        raise ValueError(f"{len(cg['data'])} CGATS lines but {len(ti['data'])} ti3 samples")
    xyz = np.array([[float(line[i]) for i in ix] for line in ti["data"]])
    lab = xyz_to_lab(xyz)
    return {(int(line[ir]) - 1, int(line[ic]) - 1): lab[n] for n, line in enumerate(cg["data"])}


def expected_lab(profile: bytes | str | Path, patches: Sequence[Mapping]) -> Dict[Key, np.ndarray]:
    """Lab the profile expects for each patch (absolute colorimetric A2B, by ``xicclu``):
    ``patches`` are the descriptor's ``patches_in_layout_order`` (row, col, rgb)."""
    from .xicclu import run_xicclu
    with tempfile.TemporaryDirectory(prefix="freeglaz_rowcheck_") as d:
        if isinstance(profile, (bytes, bytearray)):
            path = Path(d) / "resident.icc"
            path.write_bytes(bytes(profile))
        else:
            path = Path(profile)
        out = run_xicclu(path, [tuple(v / 255.0 for v in p["rgb"]) for p in patches],
                         direction="f", intent="a", pcs="lab")
    if len(out) != len(patches):
        raise RuntimeError(f"xicclu gave {len(out)} values for {len(patches)} patches")
    return {(int(p["row"]), int(p["col"])): np.asarray(v[:3], float)
            for p, v in zip(patches, out)}
