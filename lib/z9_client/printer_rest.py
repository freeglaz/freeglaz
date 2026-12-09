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

"""Waiting for the printer to come to rest after a coupled measurement.

The measurement is saved as soon as its result arrives; the printer then still finishes
the job (drying, advancing the paper). Its mechanical end is reached when the printer's
most relevant activity reads ``NoActivity`` twice in a row. The wait reads the device
status only (never the job queue), one read every 10 s, for 20 min at most:

- ``rest``: two ``NoActivity`` in a row;
- ``silent``: three reads in a row failed (the printer stopped answering);
- ``error``: the printer reports a status of severity Error, Critical or Fatal;
- ``timeout``: none of these within the time allowed.
"""
from __future__ import annotations

import time
from typing import Callable, Optional, Tuple

REST, SILENT, ERROR, TIMEOUT = "rest", "silent", "error", "timeout"
SERIOUS = ("Error", "Critical", "Fatal")
INTERVAL_S = 10.0
LIMIT_S = 1200.0


def read_activity(client) -> Tuple[Optional[str], Optional[str]]:
    """(most relevant activity, status severity) from the device status (LEDM, read only)."""
    ds = client.device.device_status() or {}
    act = ((ds.get("ActivitiesOverview") or {}).get("MostRelevantActivity") or {}).get("Name")
    return act, (ds.get("StatusOverview") or {}).get("StatusSeverity")


def wait_for_rest(read: Callable[[], Tuple[Optional[str], Optional[str]]],
                  pause: Callable[[float], object] = time.sleep, *,
                  interval: float = INTERVAL_S, limit: float = LIMIT_S,
                  clock: Callable[[], float] = time.monotonic,
                  on_read: Optional[Callable[[Optional[str], Optional[str], Optional[Exception]], None]] = None
                  ) -> str:
    """Read until the printer is at rest, silent or in error, or the time is up.

    :param read: one reading, ``(activity, severity)``; any exception is a failed read
    :param pause: waits between two reads (``time.sleep``, or an event's ``wait``)
    :param on_read: ``(activity, severity, error)`` after each read
    :return: ``rest``, ``silent``, ``error`` or ``timeout``
    """
    calm = failed = 0
    start = clock()
    while clock() - start < limit:
        try:
            act, severity = read()
            failed, error = 0, None
        except Exception as e:                    # noqa: BLE001 — any failed read counts
            failed, act, severity, error = failed + 1, None, None, e
        if on_read is not None:
            on_read(act, severity, error)
        if failed >= 3:
            return SILENT
        if severity in SERIOUS:
            return ERROR
        calm = calm + 1 if act == "NoActivity" else 0
        if calm >= 2:
            return REST
        pause(interval)
    return TIMEOUT
