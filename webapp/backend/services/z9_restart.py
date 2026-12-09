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

"""Restart advised on a DesignJet Z9 after a SOL print, and the remote restart
(``lib.z9_client.z9_restart_workaround`` holds the defect and the printer requests).

The advice is kept per printer on disk (``z9_restart/<serial>.json`` in the store):
``{"boot_ref", "since", "last_sol_at"}``, ``boot_ref`` being the power-up number read
just before the last SOL print (None when it could not be read).

- ``before_sol_raster`` records it, once, before the first raster byte of a SOL session
  leaves: it holds even if the print or the measurement then fails. A failed read never
  prevents the record; a failed write prevents the session (nothing is sent).
- ``pending`` returns it. It is cleared only by a power-up number read and different
  from ``boot_ref``, by the end of a restart freeglaz launched, or by the user; never
  by a failed read.
- ``start_restart`` restarts the printer in the background, only when it is at rest and
  freeglaz is not using it, and follows it until it is back at rest.

Nothing is ever blocked by the advice: the user stays free to print without restarting.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from lib.z9_client import cache, printer_rest
from lib.z9_client import z9_restart_workaround as wk
from lib.z9_client.exceptions import Z9AuthError, Z9ConnectionError, Z9Error

logger = logging.getLogger(__name__)

RESTART_LIMIT_S = 900.0       # observed: ready about 3 min 30 after the command
RESTART_POLL_S = 10.0

_state_lock = threading.Lock()
_records = 0                  # advice records made by this process (see ``pending``)
_job_lock = threading.Lock()
_job: Optional[dict] = None


class RestartRefused(RuntimeError):
    """The restart was not started; ``code`` says why."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _path(serial: str) -> Path:
    return cache.root_dir() / "z9_restart" / f"{cache.safe_fs_name(serial)}.json"


def _read(serial: str) -> Optional[dict]:
    p = _path(serial)
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        # Unreadable: still advised (never cleared by a failure).
        logger.warning("restart advice of %s unreadable (%s): kept as advised", serial, e)
        return {"boot_ref": None, "since": None, "last_sol_at": None}


def _write(serial: str, data: dict) -> None:
    p = _path(serial)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(p)


def _clear(serial: str, by: str) -> None:
    try:
        _path(serial).unlink()
        logger.info("restart advice of %s cleared (%s)", serial, by)
    except FileNotFoundError:
        pass


# ── advice ───────────────────────────────────────────────────────────────────────────────
def before_sol_raster(client, serial: str, family: Optional[str]) -> Optional[dict]:
    """Record the advice before a SOL raster is sent (Z9 only; elsewhere does nothing).

    :raises OSError: the advice could not be written (the session must not start)
    """
    if not wk.applies(family):
        return None
    global _records
    n = wk.read_boot_number(client)
    now = _now()
    with _state_lock:
        _records += 1
        cur = _read(serial)
        unresolved = cur is not None and (n is None or cur.get("boot_ref") in (None, n))
        data = {"boot_ref": n,
                "since": (cur.get("since") if unresolved else None) or now,
                "last_sol_at": now}
        _write(serial, data)
    logger.info("restart advised on %s (power-up %s) before a SOL print", serial, n)
    return data


def pending(client, serial: str) -> Optional[dict]:
    """The advice, or None. ``client`` (optional) reads the current power-up number: a
    number read and different from ``boot_ref`` clears it."""
    with _state_lock:
        cur, records = _read(serial), _records
    if cur is None or client is None or cur.get("boot_ref") is None:
        return cur
    n = wk.read_boot_number(client)
    with _state_lock:
        cur = _read(serial)
        if cur is None:
            return None
        # A SOL session recorded while the number was being read: that number may
        # predate the record, so it does not clear it.
        recorded_meanwhile = _records != records
        if n is not None and cur.get("boot_ref") is not None and n != cur["boot_ref"] \
                and not recorded_meanwhile:
            _clear(serial, f"power-up {cur['boot_ref']} → {n}")
            return None
    return cur


def clear_by_user(serial: str) -> None:
    """The user says the printer has been restarted."""
    with _state_lock:
        _clear(serial, "user")


# ── remote restart ───────────────────────────────────────────────────────────────────────
def restart_status() -> Optional[dict]:
    with _job_lock:
        return dict(_job) if _job else None


def is_busy() -> bool:
    with _job_lock:
        return _job is not None and _job["state"] in ("sending", "restarting")


def reset() -> None:
    """TESTS only."""
    global _job
    with _job_lock:
        _job = None


def start_restart(client, serial: str, family: Optional[str], *,
                  busy: Callable[[], Optional[dict]],
                  pause: Callable[[float], object] = time.sleep,
                  clock: Callable[[], float] = time.monotonic,
                  limit: float = RESTART_LIMIT_S, interval: float = RESTART_POLL_S,
                  background: bool = True) -> dict:
    """Restart the printer remotely and follow it until it is back at rest.

    :param busy: what freeglaz is doing with the printer, ``{"code", "message"}`` (None:
        nothing); ``printer_activity.conflict``
    :raises RestartRefused: not a Z9, no administrator password, freeglaz busy with the
        printer, a restart already running, the printer unreachable or not at rest
    """
    global _job
    if not wk.applies(family):
        raise RestartRefused("not_z9", "Only the DesignJet Z9 needs this restart.")
    if not getattr(client, "admin_pwd", None):
        raise RestartRefused("no_admin_password",
                             "No administrator password is set for this printer.")
    in_the_way = busy()
    if in_the_way:
        raise RestartRefused(in_the_way["code"], in_the_way["message"])
    try:
        act, severity = printer_rest.read_activity(client)
    except Z9Error as e:
        raise RestartRefused("unreachable", f"The printer cannot be reached: {e}")
    if act != "NoActivity" or severity in printer_rest.SERIOUS:
        raise RestartRefused("not_at_rest", "The printer is not at rest.")
    baseline = wk.read_boot_number(client)
    with _job_lock:
        if _job is not None and _job["state"] in ("sending", "restarting"):
            raise RestartRefused("restart_running", "A restart is already in progress.")
        _job = {"id": uuid.uuid4().hex, "serial": serial, "state": "sending",
                "boot_before": baseline, "boot_after": None, "started_at": _now(),
                "finished_at": None, "error_code": None, "message": None}
        job = dict(_job)
    run = lambda: _run(client, serial, baseline, pause, clock, limit, interval)  # noqa: E731
    if background:
        _spawn(run)
    else:
        run()
    return job


def _spawn(fn) -> None:
    threading.Thread(target=fn, name="z9-restart", daemon=True).start()


def _set(**kw) -> None:
    with _job_lock:
        if _job is not None:
            _job.update(kw)


def _run(client, serial, baseline, pause, clock, limit, interval) -> None:
    try:
        wk.power_cycle(client)
    except Z9AuthError as e:
        _set(state="error", error_code="auth_refused", message=str(e), finished_at=_now())
        return
    except Z9ConnectionError as e:
        _set(state="error", error_code="unreachable", message=str(e), finished_at=_now())
        return
    except Exception as e:  # noqa: BLE001 — anything else: not restarted, say why
        _set(state="error", error_code="refused", message=str(e), finished_at=_now())
        return
    _set(state="restarting")
    logger.info("remote restart of %s accepted (power-up %s)", serial, baseline)
    seen_down = False
    start = clock()
    while clock() - start < limit:
        pause(interval)
        try:
            act, _ = printer_rest.read_activity(client)
        except Exception:  # noqa: BLE001 — down while restarting
            seen_down = True
            continue
        n = wk.read_boot_number(client)
        back = (n is not None and n != baseline) if baseline is not None else seen_down
        if back and act == "NoActivity":
            with _state_lock:
                _clear(serial, "restarted by freeglaz")
            _set(state="done", boot_after=n, finished_at=_now())
            logger.info("%s back at rest after its restart (power-up %s)", serial, n)
            return
    _set(state="unconfirmed", finished_at=_now(),
         message="The printer did not come back at rest in the time allowed.")
