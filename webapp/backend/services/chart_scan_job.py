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

"""NON-BLOCKING background job for the SOL scan of a chart (backend PHASE 1).

Rework of the old BLOCKING `scan_chart`: `sol_native.measure` (~10-25 min) NEVER
holds an HTTP handler (cause of the "gray screen" freeze). Background thread + pollable status,
like `refine_scan_job`. GLOBAL singleton: only one SOL scan at a time (the Z9 spectro =
single resource).

HARD guards on the server side (not just cosmetic UI — design ref §1/§3):
- **anti-concurrent**: refuse a 2nd scan if one is running (ScanBusyError);
- **cooldown ≥30 s** between two SOL ops (success OR failure/OP_CANCELLED) → anti-ASSERT
  firmware `8143-DFD2` (a close re-scan already triggered it) — ScanCooldownError;
- **ti3 written ONLY at OP_FINISHED_OK** (no half-written ti3 → no corruption
  if the app closes during the scan);
- **NO duration timeout, zero kill**: we poll until the Z9 concludes
  (OP_FINISHED_OK / error status / disconnection). A scan of any size runs to its
  end — the Z9 concludes, never a client clock (cf. sol_native.measure). On
  failure/error we CLOSE the session (no orphan lock left behind).

The same job runs the coupled measurement (``services.coupled_measure``: the chart printed
and measured in one session), given as ``runner``: one SOL job at a time, whatever it is, and
its lock is what keeps freeglaz's other printer operations away (``printer_activity``).

The terminal state (done/error) is published LAST, in the same critical section that arms the
cooldown: until then the job reads "running", so a new scan is refused while the session is
still being updated or closed, and once it reads done/error the cooldown is already armed. An
ending scan therefore never closes the session of a scan started after it.
"""
from __future__ import annotations

import functools
import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

SOL_COOLDOWN_S = 30.0
# NO scan duration timeout: the Z9 concludes the scan (cf. sol_native.measure).
# A fixed cap would arbitrarily kill long scans (2000+ patches). The only time
# bound is the per-poll socket timeout inside measure() = disconnection detection.

_lock = threading.Lock()
_current: Optional[dict] = None              # current/last job (GLOBAL singleton)
_last_end_monotonic: Optional[float] = None  # end of the last scan → cooldown
_abandon: Optional[threading.Event] = None    # set to stop following the printer


class ScanBusyError(RuntimeError):
    """A SOL scan is already in progress (anti-concurrent)."""


class ScanCooldownError(RuntimeError):
    """SOL cooldown not elapsed (< 30 s since the last SOL op)."""

    def __init__(self, remaining: float):
        self.remaining = remaining
        super().__init__(f"SOL cooldown: retry in {remaining:.0f} s")


def reset() -> None:
    """Reset the singleton state (TESTS only: the module globals
    persist between tests → cooldown/anti-concurrent would pollute otherwise)."""
    global _current, _last_end_monotonic, _abandon
    with _lock:
        _current = None
        _last_end_monotonic = None
        _abandon = None


def status() -> Optional[dict]:
    with _lock:
        return dict(_current) if _current else None


def is_busy() -> bool:
    with _lock:
        return _current is not None and _current.get("state") == "running"


def cooldown_remaining() -> float:
    with _lock:
        if _last_end_monotonic is None:
            return 0.0
        return max(0.0, SOL_COOLDOWN_S - (time.monotonic() - _last_end_monotonic))


def start(*, host: str, chart_id: str, fields: list, desc: dict,
          meas_dir: Path, session_id: Optional[str] = None,
          runner: Optional[Callable] = None, mode: str = "scan") -> dict:
    """Start the job in the background; returns a snapshot IMMEDIATELY.

    ``runner(progress, abandon)`` is what the job runs (default: the scan of a printed chart,
    ``_scan``). ``progress(**fields)`` updates the pollable state; ``abandon`` is set by
    :func:`abandon`. It returns the fields of the terminal state (``ti3``, ``n_patches``...;
    ``state: "error"`` with ``error`` for a failure it reports itself) or raises.

    :raises ScanBusyError: a SOL job is already running.
    :raises ScanCooldownError: < 30 s since the last SOL op.
    """
    global _current, _abandon
    with _lock:
        if _current is not None and _current.get("state") == "running":
            raise ScanBusyError("A SOL scan is already in progress")
        if _last_end_monotonic is not None:
            rem = SOL_COOLDOWN_S - (time.monotonic() - _last_end_monotonic)
            if rem > 0:
                raise ScanCooldownError(rem)
        _current = {
            "chart_id": chart_id, "session_id": session_id, "mode": mode,
            "state": "running", "phase": "starting", "percent": 0,
            "ti3": None, "n_patches": None, "bands": None, "error": None,
        }
        _abandon = threading.Event()
        abandon_event = _abandon
        snapshot = dict(_current)
    if runner is None:
        runner = functools.partial(_scan, host, fields, desc, meas_dir)
    t = threading.Thread(target=_run, args=(runner, chart_id, session_id, abandon_event),
                         daemon=True)
    t.start()
    return snapshot


def abandon() -> bool:
    """Ask the running job to stop following the printer (nothing more is sent to it).
    False when no job is running."""
    with _lock:
        if _current is None or _current.get("state") != "running" or _abandon is None:
            return False
        _abandon.set()
        return True


def _progress(**fields) -> None:
    """Update the pollable state of the running job (percent never goes back)."""
    with _lock:
        if _current is None:
            return
        pct = fields.pop("percent", None)
        _current.update(fields)
        if pct is not None and pct > _current.get("percent", 0):
            _current["percent"] = pct


def unique_measurement_base(meas_dir: Path) -> str:
    """``YYYYmmdd_HHMMSS`` (``_n`` added when taken): two measurements never overwrite
    each other (in production the 30 s cooldown already separates them)."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    base, n = ts, 1
    while (meas_dir / f"{base}.ti3").exists() or (meas_dir / f"{base}.cgats").exists():
        base, n = f"{ts}_{n}", n + 1
    return base


def _scan(host: str, fields: list, desc: dict, meas_dir: Path, progress, abandon) -> dict:
    """The scan of a chart already printed (``sol_native.measure``)."""
    from lib.z9_client import sol_native
    from lib.z9_client.sol_ti3 import build_ti3_from_native_cgats

    def on_status(op: str, _f: dict) -> None:
        # honest progress: we surface the raw firmware phase (IDLE/SCANNING/…)
        progress(phase=op, **({"percent": 10} if op == "SCANNING" else {}))

    # ⚠️ HARDWARE ACT: NO duration timeout, zero kill — we wait for the Z9 to
    # conclude (OP_FINISHED_OK / error / disconnection). cf. sol_native.measure.
    cgats = sol_native.measure(host, fields=fields, on_status=on_status)
    # SUCCESS (OP_FINISHED_OK) ONLY → we write cgats + ti3.
    meas_dir.mkdir(parents=True, exist_ok=True)
    base = unique_measurement_base(meas_dir)
    (meas_dir / f"{base}.cgats").write_bytes(cgats)
    ti3_path = meas_dir / f"{base}.ti3"
    res = build_ti3_from_native_cgats(cgats.decode("ascii", "replace"), desc, ti3_path)
    return dict(ti3=ti3_path.name, n_patches=res.n_patches, bands=res.n_spectral_bands)


def _run(runner: Callable, chart_id: str, session_id: Optional[str], abandon_event) -> None:
    global _last_end_monotonic
    # Terminal state, published only in `finally` (see the module docstring). The default covers
    # an exception that is not an Exception, so the job never stays "running" forever.
    outcome: dict = {"state": "error", "error": "scan ended unexpectedly"}
    try:
        res = dict(runner(_progress, abandon_event) or {})
        state = res.pop("state", "done")
        if state == "done" and res.get("ti3") and session_id:
            try:
                from webapp.backend.services import scan_session
                scan_session.add_scan(session_id, ti3=res["ti3"], n_patches=res.get("n_patches"))
            except Exception:  # noqa: BLE001
                logger.exception("scan_session.add_scan failed (%s)", session_id)
        if state == "done":
            outcome = dict(state="done", phase="done", percent=100, **res)
        else:
            outcome = {"state": "error", "error": res.get("error") or "measurement failed", **res}
    except Exception as e:  # noqa: BLE001 — failure/OP_CANCELLED/disconnection: NO ti3 written
        logger.exception("chart scan failed (%s)", chart_id)
        outcome = {"state": "error", "error": str(e)}
    finally:
        # Anti-orphan: a failed job must NOT leave its session active (else the "only one
        # active" lock blocks every future scan). The ti3 of any prior successful scan stays
        # on disk (measurements/ = durable truth).
        if outcome.get("state") != "done" and session_id:
            try:
                from webapp.backend.services import scan_session
                scan_session.close_session(session_id)
            except Exception:  # noqa: BLE001
                logger.exception("scan_session.close_session on error failed (%s)", session_id)
        # ONE critical section: arm the cooldown (success OR failure), THEN publish done/error.
        with _lock:
            _last_end_monotonic = time.monotonic()
            if _current is not None:
                _current.update(outcome)
