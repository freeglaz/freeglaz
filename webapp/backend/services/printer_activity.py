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
or sent, a colour calibration, a remote restart. Each keeps its own state; this only reads
them and says which one is in the way."""
from __future__ import annotations

from typing import Iterable, Optional

MEASUREMENT, PRINT, CALIBRATION, RESTART = "measurement", "print", "calibration", "restart"
_REFUSALS = {
    MEASUREMENT: ("sol_session_in_progress",
                  "A measurement is in progress on the printer: wait until it ends."),
    PRINT: ("print_in_progress", "freeglaz is sending a print to the printer: wait until it ends."),
    CALIBRATION: ("calibration_in_progress",
                  "A colour calibration is in progress on the printer: wait until it ends."),
    RESTART: ("restart_in_progress", "The printer is restarting: wait until it is ready."),
}


def busy_reason() -> Optional[str]:
    """``measurement``, ``print``, ``calibration`` or ``restart``; None when idle."""
    from lib.z9_client import printing
    from . import calibration_jobs, chart_scan_job, z9_restart
    if chart_scan_job.is_busy():
        return MEASUREMENT
    if printing.sends_in_progress():
        return PRINT
    if calibration_jobs.is_busy():
        return CALIBRATION
    if z9_restart.is_busy():
        return RESTART
    return None


def conflict(kinds: Optional[Iterable[str]] = None) -> Optional[dict]:
    """``{"code", "message"}`` when freeglaz is doing one of ``kinds`` (any, when None)."""
    reason = busy_reason()
    if reason is None or (kinds is not None and reason not in tuple(kinds)):
        return None
    code, message = _REFUSALS[reason]
    return {"code": code, "message": message, "reason": reason}
