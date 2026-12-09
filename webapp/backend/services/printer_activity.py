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

"""What freeglaz is doing with the printer right now, for the operations that must not
overlap one another: a SOL session (measurement, coupled or not), a print being prepared
or sent, a colour calibration, a remote restart. Each keeps its own state; this reads them
and says which one is in the way.

A request that reads the printer before anything is sent (resident profile, print modes...)
takes a claim (:func:`claimed`) for that time: it is in the way from its start, not only from
its first byte."""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterable, List, Optional

MEASUREMENT, PRINT, CALIBRATION, RESTART = "measurement", "print", "calibration", "restart"
_REFUSALS = {
    MEASUREMENT: ("sol_session_in_progress",
                  "A measurement is in progress on the printer: wait until it ends."),
    PRINT: ("print_in_progress", "freeglaz is sending a print to the printer: wait until it ends."),
    CALIBRATION: ("calibration_in_progress",
                  "A colour calibration is in progress on the printer: wait until it ends."),
    RESTART: ("restart_in_progress", "The printer is restarting: wait until it is ready."),
}


_claims_lock = threading.Lock()
_claims: dict = {}                    # kind -> requests preparing it


@contextmanager
def claimed(kind: str):
    """``kind`` is in progress for the whole block."""
    with _claims_lock:
        _claims[kind] = _claims.get(kind, 0) + 1
    try:
        yield
    finally:
        with _claims_lock:
            _claims[kind] -= 1


def _claimed(kind: str) -> bool:
    with _claims_lock:
        return _claims.get(kind, 0) > 0


def busy_kinds() -> List[str]:
    """What freeglaz is doing with the printer, in this order: ``measurement``, ``print``,
    ``calibration``, ``restart``; empty when idle."""
    from lib.z9_client import printing
    from . import calibration_jobs, chart_scan_job, z9_restart
    busy = {
        MEASUREMENT: chart_scan_job.is_busy() or _claimed(MEASUREMENT),
        PRINT: printing.sends_in_progress() > 0 or _claimed(PRINT),
        CALIBRATION: calibration_jobs.is_busy() or _claimed(CALIBRATION),
        RESTART: z9_restart.is_busy() or _claimed(RESTART),
    }
    return [k for k in (MEASUREMENT, PRINT, CALIBRATION, RESTART) if busy[k]]


def busy_reason() -> Optional[str]:
    """The first of :func:`busy_kinds`; None when idle."""
    kinds = busy_kinds()
    return kinds[0] if kinds else None


def conflict(kinds: Optional[Iterable[str]] = None) -> Optional[dict]:
    """``{"code", "message"}`` when freeglaz is doing one of ``kinds`` (any, when None)."""
    wanted = None if kinds is None else tuple(kinds)
    reason = next((k for k in busy_kinds() if wanted is None or k in wanted), None)
    if reason is None:
        return None
    code, message = _REFUSALS[reason]
    return {"code": code, "message": message, "reason": reason}
