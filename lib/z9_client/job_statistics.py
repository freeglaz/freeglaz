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

"""What the Z9 recorded for its last jobs: ``/JobStatistics/JobStatistics.xml`` (LEDM).

Read only. For each job the printer keeps, among other things, the print mode it
really used (``PrintResolutionSetting`` such as ``fast600dpi``, passes, resolution,
quality, Max Detail), filled once the job has gone through the engine (freeglaz notes
182, 194). A job is identified by ``Info/Id``: the identifier of the job in the
printer's queue (the ``uuid`` of ``JobQueueOps.get_jobs_snapshot``), in lower case here.

Paper used (lot 186, freeglaz note 196). ``Statistics/Media/MediaSizeDimensions`` is the
paper the printer reports for the job, not the page asked in the PJL: for a sheet, the
whole sheet as the printer measured it (an A4 reads 293 or 294 x 210 mm while the PJL page
is about 102 mm long); for a roll, the length of roll used by the job (on nine archived
PDF jobs on the roll, the page length to the millimetre). Its area matches the job's
``mediaFed`` counter (square inches), as HP's accounting interface defines the paper
"used to print the job". ``Statistics/Processing/ImageSize`` is the image. Both are
integer millimetres reported by the printer, never a physical measurement by freeglaz.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Optional

import requests

from .exceptions import Z9ConnectionError, Z9RESTError
from .rest import make_z9_session

PATH = "/JobStatistics/JobStatistics.xml"


def _ln(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(elem, *names):
    """Descend by local names; None when a step is missing."""
    for name in names:
        if elem is None:
            return None
        elem = next((c for c in elem if _ln(c.tag) == name), None)
    return elem


def _text(elem, *names) -> Optional[str]:
    e = _child(elem, *names)
    return (e.text or "").strip() if e is not None else None


def _int(value: Optional[str]) -> Optional[int]:
    try:
        return int(value) if value not in (None, "") else None
    except ValueError:
        return None


_MM_PER_UNIT = {"millimeters": 1.0, "centimeters": 10.0, "inches": 25.4}


def _size_mm(elem) -> Optional[dict]:
    """``{"length", "width"}`` in mm of a ``Length``/``Width``/``Unit`` element, or None when
    missing, in an unknown unit, or zero (a job cancelled before printing reports 0 x 0)."""
    if elem is None:
        return None
    factor = _MM_PER_UNIT.get((_text(elem, "Unit") or "").lower())
    try:
        length, width = float(_text(elem, "Length")), float(_text(elem, "Width"))
    except (TypeError, ValueError):
        return None
    if factor is None or length <= 0 or width <= 0:
        return None
    return {"length": round(length * factor, 1), "width": round(width * factor, 1)}


def _counter(processing, target: str, unit: str) -> Optional[float]:
    totals = _child(processing, "JobTotals")
    for counter in totals if totals is not None else ():
        if _text(counter, "CounterTarget") == target and (_text(counter, "Unit") or "") == unit:
            try:
                return float(_text(counter, "ValueFloat"))
            except (TypeError, ValueError):
                return None
    return None


def _media_fed(processing) -> Optional[float]:
    return _counter(processing, "mediaFed", "squareInches")


def _count(processing, target: str, unit: str) -> Optional[int]:
    v = _counter(processing, target, unit)
    return None if v is None else int(v)


def parse_job_statistics(xml_text: str) -> dict:
    """``{queue uuid (upper case): record}`` for every job of the answer.

    record = {"state", "print_resolution_setting", "passes", "cross_feed_dpi", "feed_dpi",
    "bits_per_pixel", "print_quality", "maximum_detail" (bool or None), "media_key",
    "media_input", "completed_at", "file_name", "media_size_mm", "image_size_mm",
    "media_fed_sq_in", "copies", "sheets"}; a field absent from the job is None. ``copies``
    and ``sheets`` are what the printer counted (0 for a cancelled job), reported, not
    measured; whether the paper fields cover all the copies is not established.
    """
    root = ET.fromstring(xml_text)
    out = {}
    for job in root.iter():
        if _ln(job.tag) != "Job":
            continue
        jid = _text(job, "Info", "Id")
        if not jid:
            continue
        media = _child(job, "Statistics", "Media")
        pm = _child(media, "PrintMode")
        res = _child(pm, "PrintResolution")
        proc = _child(job, "Statistics", "Processing")
        md = _text(proc, "MaximumDetail")
        out[jid.upper()] = {
            "state": _text(job, "Info", "State"),
            "print_resolution_setting": _text(res, "PrintResolutionSetting") or None,
            "passes": _int(_text(pm, "Passes")),
            "cross_feed_dpi": _int(_text(res, "CrossFeedDir", "ValueInt")),
            "feed_dpi": _int(_text(res, "FeedDir", "ValueInt")),
            "bits_per_pixel": _int(_text(res, "BitsPerPixel")),
            "print_quality": _text(proc, "PrintQuality") or None,
            "maximum_detail": None if md in (None, "") else md.lower() == "true",
            "media_key": _text(media, "MediaKey") or None,
            "media_input": _text(media, "MediaInputID") or None,
            "completed_at": _text(proc, "DateTimeAtCompleted") or None,
            "file_name": _text(job, "Source", "FileName") or None,
            "media_size_mm": _size_mm(_child(media, "MediaSizeDimensions")),
            "image_size_mm": _size_mm(_child(proc, "ImageSize")),
            "media_fed_sq_in": _media_fed(proc),
            "copies": _count(proc, "copies", "items"),
            "sheets": _count(proc, "sheets", "pages"),
        }
    return out


def recorded_mode(record: Optional[dict]) -> Optional[dict]:
    """The mode a completed job was printed in, or None while the printer has not filled
    it (a job retained, cancelled or not yet through the engine keeps 0 passes)."""
    if not record or record.get("state") != "Completed":
        return None
    if not record.get("passes") or not record.get("print_resolution_setting"):
        return None
    keys = ("print_resolution_setting", "passes", "cross_feed_dpi", "feed_dpi",
            "print_quality", "maximum_detail", "media_key", "completed_at",
            "media_input", "media_size_mm", "image_size_mm", "copies", "sheets")
    return {k: record.get(k) for k in keys}


class JobStatisticsReader:
    """HTTPS GET of the job statistics, one request per call, no cache."""

    def __init__(self, host: str, timeout: int = 20):
        self.host = host
        self.timeout = timeout
        self._session = make_z9_session()

    def fetch_xml(self) -> str:
        url = f"https://{self.host}{PATH}"
        try:
            r = self._session.get(url, timeout=self.timeout)
        except requests.exceptions.ConnectTimeout:
            raise Z9ConnectionError(f"Timeout connecting to {self.host}")
        except requests.exceptions.ConnectionError as e:
            raise Z9ConnectionError(f"Cannot reach {self.host}: {e}")
        except requests.exceptions.RequestException as e:
            raise Z9ConnectionError(f"Network error on {url}: {e}")
        if r.status_code >= 400:
            raise Z9RESTError(r.status_code, url, r.text)
        r.encoding = "utf-8"
        return r.text

    def read(self) -> dict:
        return parse_job_statistics(self.fetch_xml())

    def close(self) -> None:
        try:
            self._session.close()
        except Exception:  # noqa: BLE001
            pass
