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

"""TIFF/PDF metadata extraction for /api/files/{id}/info."""
import hashlib
import logging
import math
from io import BytesIO
from pathlib import Path
from typing import Optional

import pikepdf
from PIL import ImageCms
from tifffile import TiffFile

from lib.z9_client.exceptions import Z9PrintError
from lib.z9_client.printing import TiffInfo

from webapp.backend.models import FileInfo
from webapp.backend.services import preview_messages as pm
from webapp.backend.services.icc_identity import icc_color_hash

logger = logging.getLogger(__name__)

PT_PER_MM = 72.0 / 25.4

# Below this resolution the inspector warns that pixels may show in the print. It does
# not block: no technical limit depends on it (audit of lot 187, note 194 §9.3). The
# value is the historical one, kept as a qualitative trigger only.
LOW_PPI_WARNING = 72


def _extract_icc_description(icc_bytes: bytes) -> str:
    """Read the ``desc`` tag of an ICC profile via Pillow ImageCms.

    Handles v2 profiles (ASCII ``desc`` tag) AND v4 (``desc`` tag in
    ``mluc`` multi-localized unicode format). The historical custom parser
    ``lib.z9_client.printing._get_icc_profile_description`` parses the mluc
    layout wrongly (reads ``rec_len``/``rec_offset`` at the header offsets
    +12..16 instead of the first record fields +20..28) and returns ``""``
    silently for v4 profiles — typically the custom HP Z9 profiles
    embedded in exports (bug B3, cf.
    ``Docs/freeglaz_Webapp_Roadmap.md``). Pillow relies on lcms which
    covers both formats without a blind spot.

    Returns ``""`` if the extraction fails or if the desc tag is empty.
    """
    try:
        profile = ImageCms.ImageCmsProfile(BytesIO(icc_bytes))
        return ImageCms.getProfileDescription(profile).strip()
    except Exception as e:
        logger.info("ImageCms.getProfileDescription failed: %s", e)
        return ""


def _detect_kind(path: Path) -> Optional[str]:
    ext = path.suffix.lower()
    if ext in (".tif", ".tiff"):
        return "tiff"
    if ext == ".pdf":
        return "pdf"
    return None


def _read_tiff_extras(
    path: Path,
) -> tuple[Optional[int], Optional[str], Optional[str], Optional[str]]:
    """Read bits_per_sample (258) + icc_name + icc_md5 + icc_color_hash (34675)
    without loading the pixels.

    ``icc_md5`` = full-file MD5 (exact identity, kept for debug). ``icc_color_hash``
    = hash of the colour-defining tags only (see icc_identity) — the value used
    for matching, robust to name/copyright/date-only differences between the
    editor's export and the Z9 firmware.
    """
    bits: Optional[int] = None
    icc_name: Optional[str] = None
    icc_md5: Optional[str] = None
    icc_color: Optional[str] = None
    try:
        with TiffFile(path) as tif:
            page = tif.pages[0]
            if 258 in page.tags:
                bps = page.tags[258].value
                bits = int(bps[0]) if isinstance(bps, tuple) else int(bps)
            if 34675 in page.tags:
                icc_raw = page.tags[34675].value
                if isinstance(icc_raw, (bytes, bytearray)) and icc_raw:
                    icc_bytes = bytes(icc_raw)
                    icc_name = _extract_icc_description(icc_bytes)
                    icc_md5 = hashlib.md5(icc_bytes).hexdigest()
                    icc_color = icc_color_hash(icc_bytes)
    except Exception as e:
        logger.info("TIFF extras read failed for %s: %s", path, e)
    return bits, icc_name, icc_md5, icc_color


def _tiff_refused(message) -> dict:
    return {
        "kind": "tiff",
        "width_mm": 0.0, "height_mm": 0.0,
        "dpi": None, "bits_per_sample": None,
        "has_icc": False, "icc_name": None, "icc_md5": None,
        "icc_color_hash": None,
        "messages": [message],
    }


def _valid_ppi(value) -> bool:
    return value is not None and math.isfinite(value) and value > 0


def _resolution_unit(path: Path) -> Optional[int]:
    """TIFF ResolutionUnit (296): 1 none, 2 inch (the default when absent), 3 centimetre."""
    try:
        with TiffFile(path) as tif:
            tags = tif.pages[0].tags
            return int(tags[296].value) if 296 in tags else 2
    except Exception:  # noqa: BLE001 — unreadable tag: treated like the default
        return 2


def _inspect_tiff(path: Path) -> dict:
    try:
        ti = TiffInfo.from_path(path)
    except Z9PrintError as e:
        # Includes a resolution rational with a zero denominator (TiffInfo refuses it).
        return _tiff_refused(pm.msg("tiff_unreadable", str(e), detail=str(e)))
    # The print size is pixels / resolution: it needs a finite, positive resolution on both
    # axes. This check used to happen only by accident, through the 72 ppi rule.
    if not (_valid_ppi(ti.xdpi) and _valid_ppi(ti.ydpi)):
        return _tiff_refused(pm.msg(
            "tiff_resolution_invalid",
            f"Invalid TIFF resolution ({ti.xdpi:g} x {ti.ydpi:g} ppi): the print size is "
            "undefined", x=_finite(ti.xdpi), y=_finite(ti.ydpi)))

    bits, icc_name, icc_md5, icc_color = _read_tiff_extras(path)
    dpi = round((ti.xdpi + ti.ydpi) / 2)
    unit = _resolution_unit(path)

    messages = []
    mean_ppi = (ti.xdpi + ti.ydpi) / 2
    if mean_ppi < LOW_PPI_WARNING:
        if unit == 1:
            # ResolutionUnit 1: the values are not a physical resolution. Read as inches,
            # as the print paths always have, a value this low almost always means "no
            # information" (1/1 is what many writers put by default). Refused as before.
            messages.append(pm.msg(
                "tiff_resolution_no_unit",
                f"The TIFF resolution has no physical unit ({mean_ppi:g} per unit): the print "
                "size is undefined. Save the file with a resolution in pixels per inch or per "
                "centimetre.", value=mean_ppi))
        else:
            messages.append(pm.msg(
                "low_resolution",
                f"Low resolution ({mean_ppi:.3g} ppi): pixels may be visible in the print. "
                "Printing is still possible.", ppi=mean_ppi))
    if bits is not None and bits < 16:
        # The PDF path carries the values in 16 bits, without loss: a fact, not a risk.
        messages.append(pm.msg("pdf_promoted_16bit",
                               f"TIFF {bits}-bit, promoted to 16-bit in the PDF (lossless)",
                               bits=bits))
    if not ti.has_icc:
        messages.append(pm.icc_none())

    return {
        "kind": "tiff",
        "width_mm": ti.width_mm, "height_mm": ti.height_mm,
        "dpi": dpi, "xdpi": ti.xdpi, "ydpi": ti.ydpi, "bits_per_sample": bits,
        "resolution_unit": unit,
        "has_icc": ti.has_icc, "icc_name": icc_name, "icc_md5": icc_md5,
        "icc_color_hash": icc_color,
        "messages": messages,
    }


def _finite(v) -> Optional[float]:
    return v if v is not None and math.isfinite(v) else None


def _read_pdf_string(node) -> Optional[str]:
    """Get a str from a pikepdf node (String, bytes, or unicode)."""
    if node is None:
        return None
    try:
        s = str(node).strip()
        return s or None
    except Exception:
        return None


def _inspect_pdf(path: Path) -> dict:
    try:
        with pikepdf.open(str(path)) as pdf:
            page = pdf.pages[0]
            media = page.mediabox
            width_pt = float(media[2]) - float(media[0])
            height_pt = float(media[3]) - float(media[1])
            width_mm = width_pt / PT_PER_MM
            height_mm = height_pt / PT_PER_MM

            has_icc = False
            icc_name: Optional[str] = None
            icc_md5: Optional[str] = None
            icc_color: Optional[str] = None
            try:
                oi = pdf.Root.get("/OutputIntents")
            except Exception:
                oi = None

            if oi is not None and len(oi) > 0:
                oi_entry = oi[0]

                # The profile name can live in three places depending on the
                # PDF producer (Acrobat, editor, in-house build_pdfx4...):
                #   1. /Info: human-readable string, prioritized when present
                #   2. /OutputConditionIdentifier: fallback (often identical)
                #   3. `desc` tag of the binary ICC file in /DestOutputProfile
                #      — used as a last resort because some custom HP profiles
                #      have an empty desc tag (the name lives in /Info instead)
                icc_name = _read_pdf_string(oi_entry.get("/Info"))
                if not icc_name:
                    icc_name = _read_pdf_string(oi_entry.get("/OutputConditionIdentifier"))

                dest = oi_entry.get("/DestOutputProfile")
                if dest is not None:
                    has_icc = True
                    try:
                        icc_bytes = bytes(dest.read_bytes())
                        icc_md5 = hashlib.md5(icc_bytes).hexdigest()
                        icc_color = icc_color_hash(icc_bytes)
                        if not icc_name:
                            name_from_bytes = _extract_icc_description(icc_bytes)
                            if name_from_bytes and name_from_bytes != "Unknown ICC Profile":
                                icc_name = name_from_bytes
                    except Exception as e:
                        logger.info("PDF ICC bytes read failed: %s", e)
                elif icc_name is not None:
                    # OutputIntent present with a textual identifier but no
                    # embedded binary profile: we consider that we know
                    # the target profile even without the ICC file itself.
                    has_icc = True
    except Exception as e:
        return {
            "kind": "pdf",
            "width_mm": 0.0, "height_mm": 0.0,
            "dpi": None, "bits_per_sample": None,
            "has_icc": False, "icc_name": None, "icc_md5": None,
            "icc_color_hash": None,
            "messages": [pm.msg("pdf_unreadable", f"Unreadable PDF: {e}", detail=str(e))],
        }

    messages = []
    if width_mm <= 0 or height_mm <= 0:
        messages.append(pm.msg("pdf_mediabox_invalid", "Invalid PDF MediaBox"))
    if not has_icc:
        messages.append(pm.icc_none())

    return {
        "kind": "pdf",
        "width_mm": width_mm, "height_mm": height_mm,
        "dpi": None, "bits_per_sample": None,
        "has_icc": has_icc, "icc_name": icc_name, "icc_md5": icc_md5,
        "icc_color_hash": icc_color,
        "messages": messages,
    }


def to_file_info(file_id: str, filename: str, path: Path) -> FileInfo:
    """Build FileInfo. `is_printable` = no blocking_issues."""
    kind = _detect_kind(path)
    if kind == "tiff":
        data = _inspect_tiff(path)
    elif kind == "pdf":
        data = _inspect_pdf(path)
    else:
        return FileInfo(
            file_id=file_id, filename=filename, kind="tiff",
            width_mm=0.0, height_mm=0.0,
            has_icc=False, icc_md5=None,
            is_printable=False,
            **_with_texts([pm.msg("file_unsupported_format",
                                  f"Unsupported format: {path.suffix or '(none)'}",
                                  ext=path.suffix or None)]),
        )
    data.update(_with_texts(data.pop("messages")))
    is_printable = not data["blocking_issues"]
    from webapp.backend.services import file_storage
    return FileInfo(file_id=file_id, filename=filename, is_printable=is_printable,
                    provenance=file_storage.get_provenance(file_id), **data)


def _with_texts(messages: list) -> dict:
    """``messages`` and the English texts of its errors and warnings."""
    return {"messages": messages, "blocking_issues": pm.texts(messages, "error"),
            "warnings": pm.texts(messages, "warning")}
