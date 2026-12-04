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

"""Messages of the print preview: a code, a category, a level and parameters.

One classification for both print paths. The category says what a message is; the level,
derived from it, says where the interface puts it:

=================  =============  =====================================================
category           level          meaning
=================  =============  =====================================================
incompatible       error          the job cannot be done as asked: printing is refused
risk               warning        a concrete risk for the print: said once, translated
info               info           a fact useful to the photographer, said discreetly
not_qualified      technical      never printed on a printer: technical details only
experience_limit   technical      beyond what was printed so far, never a hardware limit
developer          technical      protocol facts, provenance: technical details, logs
=================  =============  =====================================================

The interface translates by code, with the parameters; ``text`` is the English sentence,
kept for the logs and for API clients (``PrintPreview.blocking_issues`` and ``warnings``
are the texts of the errors and of the warnings). An unknown code is shown with a
generic translated sentence, never dropped.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Optional

from webapp.backend.models import PreviewMessage

CATEGORY_LEVEL = {
    "incompatible": "error",
    "risk": "warning",
    "info": "info",
    "not_qualified": "technical",
    "experience_limit": "technical",
    "developer": "technical",
}

# Every code the backend emits, with its category: the one classification table.
CODES: dict[str, str] = {
    # printer and paper
    "z9_not_configured": "incompatible",
    "z9_unreachable": "incompatible",
    "no_paper": "incompatible",
    "paper_source_unsupported": "incompatible",
    # Gloss Enhancer not confirmed at the print go: the job is refused, nothing sent (§14)
    "gloss_unsupported": "incompatible",
    "gloss_unverified": "incompatible",
    "other_sources_loaded": "info",
    # file
    "file_unsupported_format": "incompatible",
    "tiff_unreadable": "incompatible",
    "tiff_resolution_invalid": "incompatible",
    "tiff_resolution_no_unit": "incompatible",
    "pdf_unreadable": "incompatible",
    "pdf_mediabox_invalid": "incompatible",
    "low_resolution": "risk",
    "pdf_promoted_16bit": "developer",
    # colour: the file's profile against the loaded paper's
    "icc_mismatch": "risk",
    "icc_none": "risk",
    # geometry
    "image_too_wide": "incompatible",
    "image_too_tall": "incompatible",
    "position_x_below_margin": "incompatible",
    "position_y_below_margin": "incompatible",
    "overflow_right": "incompatible",
    "overflow_bottom": "incompatible",
    "geometry_refused": "incompatible",
    "z9pro_roll_width_unknown": "incompatible",
    "z9pro_roll_no_width_override": "incompatible",
    "z9pro_roll_no_virtual_document": "incompatible",
    "z9pro_roll_position_fixed": "incompatible",
    # PCL3GUI path: what it cannot do
    "pcl3gui_model_unsupported": "incompatible",
    "pcl3gui_z9pro_roll_only": "incompatible",
    "pcl3gui_z9pro_gloss_off": "incompatible",
    "pcl3gui_z9pro_experimental": "risk",
    "pcl3gui_tiff_only": "incompatible",
    "pcl3gui_media_source": "incompatible",
    "pcl3gui_page_layout": "incompatible",
    "pcl3gui_quality_unavailable": "incompatible",
    "pcl3gui_extra_passes_invalid": "incompatible",
    "pcl3gui_rendermode": "incompatible",
    "pcl3gui_copies": "incompatible",
    "pcl3gui_no_unit": "incompatible",
    "pcl3gui_no_resolution": "incompatible",
    "pcl3gui_resolution_invalid": "incompatible",
    "pcl3gui_anisotropic": "incompatible",
    "pcl3gui_resolution_range": "incompatible",
    "pcl3gui_resolution_not_whole": "incompatible",
    "pcl3gui_size_mismatch": "incompatible",
    "pcl3gui_raster_unreadable": "incompatible",
    "pcl3gui_refused": "incompatible",
    "quantizer_unknown": "incompatible",
    "quantizer_unavailable": "incompatible",
    # working storage (where the cost of a job is known)
    "disk_insufficient": "incompatible",
    "disk_over_half": "risk",
    # PDF path: memory and disk estimated before building (lib pdf_resources)
    "memory_insufficient": "incompatible",
    "memory_risk": "risk",
    "disk_short": "risk",
    "workdir_in_memory": "info",
    # PDF path: beyond what ISO 32000 advises, not verified on the Z9 (never refused)
    "pdf_page_over_200in": "experience_limit",
    "pdf_stream_over_2gib": "experience_limit",
    # PCL3GUI path: facts and qualification
    "long_preparation": "info",
    "long_transmission": "info",
    "pcl3gui_qualified": "developer",
    "pcl3gui_not_qualified": "not_qualified",
    "pcl3gui_mode_not_declared": "not_qualified",
    "pcl3gui_finer_than_rendering": "not_qualified",
    "pcl3gui_grayscale_rendering": "developer",
    "pcl3gui_reserve_size": "experience_limit",
    "pcl3gui_reserve_rows": "experience_limit",
    "pcl3gui_reserve_page_length": "experience_limit",
    "pcl3gui_reserve_copies": "not_qualified",
}

LEVEL_ORDER = ("error", "warning", "info", "technical")


def msg(code: str, text: str, **params: Any) -> PreviewMessage:
    """A message of a known code; its category and level come from ``CODES``."""
    category = CODES[code]
    return PreviewMessage(code=code, category=category, level=CATEGORY_LEVEL[category],
                          params={k: v for k, v in params.items() if v is not None},
                          text=text)


def texts(messages: Iterable[PreviewMessage], level: str) -> list[str]:
    return [m.text for m in messages if m.level == level]


def has_errors(messages: Iterable[PreviewMessage]) -> bool:
    return any(m.level == "error" for m in messages)


# --------------------------------------------------------------------------- PCL3GUI checks

def _num(s: str) -> Any:
    try:
        v = float(s)
    except ValueError:
        return s
    return int(v) if v.is_integer() else v


# The sentences of ``pcl3gui.static_issues`` / ``raster_resolution`` / ``raster_issues`` /
# ``quantization_issues`` (lib, frozen), with the parameters they carry. Pinned by
# test_preview_messages: every sentence those checks can produce has its code here.
_PCL3GUI_PATTERNS: tuple[tuple[str, re.Pattern], ...] = tuple(
    (code, re.compile(rx)) for code, rx in (
        ("pcl3gui_tiff_only", r"^PCL3GUI prints TIFF files only$"),
        ("pcl3gui_media_source",
         r"^PCL3GUI prints on the manual feed or the roll, not on (?P<source>.+)$"),
        ("pcl3gui_page_layout", r"^PCL3GUI does not support page layout '(?P<layout>.*)'$"),
        ("pcl3gui_quality_unavailable", r"^PCL3GUI has no PJL value for quality (?P<quality>\S+)$"),
        ("pcl3gui_extra_passes_invalid", r"^invalid extra_passes '(?P<value>[^']*)'"),
        ("pcl3gui_rendermode",
         r"^PCL3GUI prints in colour or greyscale only \(requested (?P<mode>.*)\)$"),
        ("pcl3gui_copies", r"^PCL3GUI prints 1 to (?P<max>\d+) copies \(requested (?P<n>.*)\)$"),
        ("pcl3gui_no_unit", r"^the TIFF has no physical resolution unit"),
        ("pcl3gui_no_resolution", r"^the TIFF has no (?P<axis>horizontal|vertical) resolution$"),
        ("pcl3gui_resolution_invalid",
         r"^the TIFF (?P<axis>horizontal|vertical) resolution is invalid \((?P<value>[^)]*)\)"),
        ("pcl3gui_anisotropic",
         r"^horizontal and vertical resolutions differ \((?P<x>[\d.]+) x (?P<y>[\d.]+) ppi\)"),
        ("pcl3gui_resolution_range",
         r"^resolution (?P<ppi>\S+) ppi cannot be declared in the raster configuration "
         r"\(whole values from 1 to (?P<max>\d+)\)$"),
        ("pcl3gui_resolution_not_whole",
         r"^resolution (?P<x>[\d.]+) x (?P<y>[\d.]+) ppi is not a whole number: at (?P<ppi>\d+) "
         r"ppi the print would measure (?P<w>[\d.]+) x (?P<h>[\d.]+) mm instead of "
         r"(?P<rw>[\d.]+) x (?P<rh>[\d.]+) mm"),
        ("pcl3gui_size_mismatch",
         r"^requested image size (?P<rw>[\d.]+) x (?P<rh>[\d.]+) mm differs from the raster at "
         r"(?P<ppi>\d+) ppi \((?P<w>[\d.]+) x (?P<h>[\d.]+) mm\)$"),
        ("quantizer_unknown", r"^unknown quantisation method '(?P<method>.*)'$"),
    ))


def pcl3gui_issue(text: str) -> PreviewMessage:
    """The message of one sentence of the PCL3GUI checks; ``pcl3gui_refused`` with the
    sentence as its detail when none matches (said, never dropped)."""
    for code, rx in _PCL3GUI_PATTERNS:
        m = rx.match(text)
        if m:
            return msg(code, text, **{k: _num(v) for k, v in m.groupdict().items()})
    return msg("pcl3gui_refused", text, detail=text)


def quantizer_issue(text: str, method: str) -> PreviewMessage:
    """A sentence of ``pcl3gui.quantization_issues``: unknown method, or a method this
    installation cannot run (its reason goes as the detail)."""
    m = pcl3gui_issue(text)
    if m.code == "quantizer_unknown":
        return m
    return msg("quantizer_unavailable", text, method=method, detail=text)


# --------------------------------------------------------------------------- ICC

# icc_match_status reasons (fixed sentences) -> a code the interface translates.
ICC_REASON_CODES = {
    "Same colour tables (metadata-independent hash)": "same_tables",
    "Different colour tables": "different_tables",
    "Identical ICC names (colour hash unavailable on one side)": "same_names",
    "Different ICC names (colour hash unavailable on one side)": "different_names",
    "File without embedded ICC profile": "file_without_profile",
    "Paper ICC profile not resolved (Z9 unavailable?)": "paper_not_resolved",
    "Insufficient data to compare the ICC profiles": "insufficient_data",
}


def icc_reason_code(reason: Optional[str]) -> Optional[str]:
    return ICC_REASON_CODES.get(reason or "")


def icc_mismatch(file_name: Optional[str], paper_name: Optional[str]) -> PreviewMessage:
    return msg(
        "icc_mismatch",
        f"File ICC profile ({file_name or '—'}) differs from the paper ({paper_name or '—'}). "
        "freeglaz does not convert colours: the RGB values are sent as they are and read with "
        "the paper's profile, so colours may be wrong unless the file was prepared for this "
        "paper. Convert it first, or re-export it with the paper profile.",
        file_profile=file_name, paper_profile=paper_name)


def icc_none() -> PreviewMessage:
    return msg("icc_none",
               "No embedded ICC profile: the RGB values are sent as they are and read with the "
               "paper's profile (this may be intended, for a chart or a file already prepared "
               "for this paper)")
