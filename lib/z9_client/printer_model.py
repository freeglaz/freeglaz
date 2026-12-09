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

"""Printer model family, from the identification a DesignJet reports.

freeglaz is validated on the DesignJet Z9. The Z9 Pro answers the same web
services but behaves differently where freeglaz cares (roll dimensions, two
rolls, embedded spectrophotometer), so it must never pass for a Z9 — and its
``ModelName`` ("HP DesignJet Z9 Pro 64in PS") does contain "DesignJet Z9".

Families:

- ``z9``        DesignJet Z9 / Z9+ (24in, 44in, dr): ``validated``;
- ``z9pro``     DesignJet Z9 Pro / Z9+ Pro: ``partial`` (known limits);
- ``designjet`` any other DesignJet: accepted, ``untested``;
- ``None``      not a DesignJet.

Matching is on the casefolded ``ModelName``, never a strict equality (widths
and the PS suffix vary). ``ModelNumber`` ("Z9 Pro 64in PS") is a second
witness for the Pro only: a Pro must not fall back to ``z9`` because one
field is short.

Built-in spectrophotometer scan: freeglaz sends the scan request alone, on a
chart the printer printed as an ordinary job. The Z9 accepts it; the Z9 Pro
firmware crashes on it. The scan is therefore allowed on the Z9 family only
(``scan_supported``): an allow-list, so an untested model is refused too.

Coupled measurement: the chart printed and measured in one session
(``sol_native.print_and_measure``). Both the Z9 and the Z9 Pro read it correctly,
so it is allowed on these two families (``coupled_measure_supported``); it is the
Z9 Pro's only way to use its built-in spectrophotometer.

Paper mechanical properties (the HP Utility ``setMediumProperties`` block:
star wheels, pen-to-rib, drying time, cutter): proven on the Z9 only. The Z9
Pro reports different paper properties and its reaction to that block is
unknown, so reading them as Z9 properties and writing them back is allowed on
the Z9 family only (``mechanical_edit_supported``), with the same allow-list
logic.
"""
from __future__ import annotations

import re
from typing import Mapping, Optional

FAMILY_Z9 = "z9"
FAMILY_Z9_PRO = "z9pro"
FAMILY_OTHER = "designjet"

SUPPORT_VALIDATED = "validated"
SUPPORT_PARTIAL = "partial"
SUPPORT_UNTESTED = "untested"

_SUPPORT = {
    FAMILY_Z9: SUPPORT_VALIDATED,
    FAMILY_Z9_PRO: SUPPORT_PARTIAL,
    FAMILY_OTHER: SUPPORT_UNTESTED,
}

# "z9 pro", "z9+ pro", "z9pro" — in ModelName or ModelNumber.
_PRO = re.compile(r"\bz9\+?\s*pro\b")
# "designjet z9", "designjet z9+", "designjet z9dr", "designjet z9+ dr";
# not "designjet z90…".
_Z9 = re.compile(r"\bdesignjet\s+z9\+?(?:\s*dr)?(?![\w+])")


def _norm(value) -> str:
    return " ".join(str(value or "").split()).casefold()


def classify(ident: Optional[Mapping]) -> Optional[str]:
    """Family of the printer described by ``ident`` (the ``Fields`` of the
    identification), or ``None`` when it is not a DesignJet."""
    ident = ident or {}
    name = _norm(ident.get("ModelName"))
    if "designjet" not in name:
        return None
    if _PRO.search(name) or _PRO.search(_norm(ident.get("ModelNumber"))):
        return FAMILY_Z9_PRO
    if _Z9.search(name):
        return FAMILY_Z9
    return FAMILY_OTHER


def support_level(family: Optional[str]) -> Optional[str]:
    """``validated`` / ``partial`` / ``untested`` for a family, ``None`` for
    a non-DesignJet."""
    return _SUPPORT.get(family) if family else None


def scan_supported(family: Optional[str]) -> bool:
    """True when freeglaz may drive the built-in spectrophotometer scan on this
    family: the Z9 only (see the module docstring)."""
    return family == FAMILY_Z9


def coupled_measure_supported(family: Optional[str]) -> bool:
    """True when freeglaz may print and measure a chart in one session on this family:
    the Z9 and the Z9 Pro (see the module docstring)."""
    return family in (FAMILY_Z9, FAMILY_Z9_PRO)


# Families on which freeglaz may write a paper's mechanical properties
# (``setMediumProperties`` with the HP Utility block, ``setDefaultPaperPresets``).
# That block was captured from HP Utility driving a Z9 and is only proven there.
# The Z9 Pro reports other paper properties (vacuum, ready position offset...)
# and no star wheels; nothing it does with the Z9 block has been observed. An
# allow-list, so the Z9 Pro, any other DesignJet, a non-DesignJet and an
# unidentified printer are all refused.
_MECHANICAL_EDIT_FAMILIES = frozenset({FAMILY_Z9})


def mechanical_edit_supported(family: Optional[str]) -> bool:
    """True when freeglaz may read the Z9 mechanical properties of a paper and
    write them back on this family: the Z9 only."""
    return family in _MECHANICAL_EDIT_FAMILIES


def printer_family(client) -> Optional[str]:
    """Family of the printer behind ``client``, from its live identification.

    Memoized on the client like the serial number (one client = one printer;
    a printer change rebuilds the client). ``None`` is not memoized. Raises
    what ``client.identification()`` raises (``Z9Error`` when unreachable)."""
    cached = getattr(client, "_freeglaz_family_cache", None)
    if cached:
        return cached
    family = classify(client.identification())
    if family is not None:
        try:
            client._freeglaz_family_cache = family
        except AttributeError:
            pass
    return family
