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

"""Print modes the printer declares for the loaded paper, read once per paper.

``getSupportedPrintmodes`` (SOAP 8085, read only) answers, for one paper, which modes
exist and what they render. The PCL3GUI preview uses it to offer only the modes the
printer has, and to show what it declares for the chosen settings. One read per paper
and per printer (``app.state.printmodes_cache``, emptied when the printer changes): no
polling. A failed read is retried at most every RETRY_S, and the preview then falls back
to the qualified combinations alone.
"""
from __future__ import annotations

import logging
import time
import xml.etree.ElementTree as ET
from typing import Optional

from lib.z9_client import Z9Error

logger = logging.getLogger(__name__)

RETRY_S = 60.0


def get_modes(z9, paper_id: Optional[str], cache: dict) -> Optional[dict]:
    """Parsed modes of ``paper_id`` (``parsers.parse_supported_printmodes``), or None."""
    if z9 is None or not paper_id:
        return None
    entry = cache.get(paper_id)
    now = time.monotonic()
    if entry is not None and (entry["modes"] is not None or now - entry["at"] < RETRY_S):
        return entry["modes"]
    read = getattr(getattr(z9, "paper", None), "supported_printmodes", None)
    modes = None
    if read is not None:
        try:
            modes = read(paper_id)
            if not isinstance(modes, dict) or modes.get("outcome", "OK") != "OK":
                modes = None
        except (Z9Error, ET.ParseError, ValueError) as e:
            logger.info("supported_printmodes(%s) failed: %s", paper_id, e)
            modes = None
    cache[paper_id] = {"modes": modes, "at": now}
    return modes
