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

"""Print and measure a roll chart in one SOL session (the coupled measurement): what
``chart_scan_job`` runs for "Print and measure".

In order: the stream of the coupled page written to a work file; the computer kept awake until
the session ends; ``sol_native.print_and_measure``, with the Z9 restart advice recorded just
before anything is sent (``z9_restart.before_sol_raster``, the only contact with the
workaround); the chart marked printed as soon as its print has ended; the raw CGATS written as
soon as it arrives; the ti3; the row check; then the wait for the printer's rest (the mechanical
end of the job, distinct from the measurement being saved), after which the computer may sleep.

What the printer said during the session (``sol_native``'s trace: commands, replies, each state,
footer) goes to the log as it comes, to the chart's print record once it is printed
(``sol_trace``), and to a session file in the chart's folder whatever happened
(``sol_sessions/<start>.json``: conditions, trace, outcome), since a chart that did not print has
no print record. Diagnosis only: none of it changes the session or its outcome, and a failure to
keep it is logged, never reported in place of the session's own error.

Outcomes (``result``): ``not_sent`` (nothing reached the printer), ``print_failed``,
``measure_failed`` (the chart printed, no measurement), ``indeterminate`` (nothing more was
sent; the printer's panel tells what happened) and ``measured``.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

SOL_PORT = 9100                      # JetDirect: the SOL session's port
POLL_S = 15.0                        # status read interval during the session
OP_TIMEOUT_S = 1800.0                # guard of one network operation (sol_native)
REST_INTERVAL_S = 10.0               # rest wait (printer_rest): one read every 10 s…
REST_LIMIT_S = 1200.0                # …for 20 min at most
SESSIONS_DIR = "sol_sessions"        # in the chart's folder: one file per session


@dataclass
class CoupledSession:
    client: object
    serial: str
    family: Optional[str]
    chart_id: str
    desc: dict                       # chart.json (patches_in_layout_order)
    page: object                     # coupled_page.CoupledPage
    ticket: object                   # rasterstream.Ticket
    color_stab_time_s: int
    print_params: dict               # conditions of the print (as print_chart records them)
    resident_icc: bytes
    meas_dir: Path
    work_dir: Path
    mark_printed: Callable[[dict], None]     # chart printed with these parameters
    update_printed: Callable[[dict], None]   # same print, parameters completed
    exclude_scan: Callable[[str], None]      # measurement role "excluded"
    power_up: Optional[int] = None
    keep_awake: Optional[Callable] = None    # host_awake.keep_awake when None


class _Abandoned(Exception):
    pass


class _HashingFile:
    def __init__(self, f):
        self._f, self.sha = f, hashlib.sha256()

    def write(self, b):
        self.sha.update(b)
        return self._f.write(b)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _session_file(chart_dir: Path) -> Optional[str]:
    """``sol_sessions/YYYYmmdd_HHMMSS.json`` (``_n`` added when taken); None when the folder
    cannot even be looked at (the session goes on, its file is not written)."""
    try:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        name, n = ts, 1
        while (chart_dir / SESSIONS_DIR / f"{name}.json").exists():
            name, n = f"{ts}_{n}", n + 1
        return f"{SESSIONS_DIR}/{name}.json"
    except Exception:  # noqa: BLE001 — diagnosis only
        logger.exception("no session file in %s", chart_dir)
        return None


def _save_session(chart_dir: Path, p: dict, outcome: dict) -> None:
    """The session as freeglaz saw it (conditions, what the printer said, outcome) in the
    chart's folder, whatever happened. Diagnosis only: never raises."""
    if not p.get("session_file"):
        return
    try:
        path = chart_dir / p["session_file"]
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({**outcome, **p}, indent=2, ensure_ascii=False, default=str)
                       + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001
        logger.exception("session file of %s not written (the session is not affected)",
                         outcome.get("chart_id"))


def run(s: CoupledSession, progress, abandon) -> dict:
    from lib.z9_client import rasterstream
    from webapp.backend.services import host_awake

    p = s.print_params = dict(s.print_params)
    p.update({
        "mode": "coupled", "pdl": "RasterStream", "selectors": dict(s.ticket.selectors),
        "ticket": {k: v for k, v in asdict(s.ticket).items() if k != "selectors"},
        "color_stab": {"minutes": s.color_stab_time_s // 60, "seconds": s.color_stab_time_s},
        "scan_request": [[k, v] for k, v in s.page.scan_fields],
        "page_mm": list(s.page.page_mm), "power_up": s.power_up, "started_at": _now(),
    })

    # 1. the stream, from the page, band by band
    progress(phase="preparing", percent=1)
    s.work_dir.mkdir(parents=True, exist_ok=True)
    stream = s.work_dir / f"freeglaz-coupled-{s.chart_id}-{s.ticket.job_uuid}.rs"
    try:
        with open(stream, "wb") as f:
            h = _HashingFile(f)
            n = rasterstream.write_rasterstream(h, s.page.width, s.page.height, s.page.bands(),
                                                s.ticket)
    except Exception as e:  # noqa: BLE001 — e.g. the disk is full: nothing was sent
        logger.exception("stream of the coupled page of %s", s.chart_id)
        stream.unlink(missing_ok=True)
        return {"result": "not_sent", "printed": False, "z9_restart_advised": False,
                "kept_awake": False, "mode": "coupled", "state": "error",
                "error": f"the page could not be prepared: {e}"}
    p.update(stream_sha256=h.sha.hexdigest(), stream_bytes=n)

    # The computer kept awake from the session's start to the printer's rest, and released when
    # the session ends, however it ends (abandon and errors included), before the job's final
    # state is published; in this thread, as Windows requires.
    keep_awake = s.keep_awake or host_awake.keep_awake
    try:
        with keep_awake(f"freeglaz: printing and measuring chart {s.chart_id}") as awake:
            p["kept_awake"] = bool(awake)
            return _session(s, p, stream, progress, abandon)
    finally:
        stream.unlink(missing_ok=True)    # removed after the session already, unless it raised


def _session(s: CoupledSession, p: dict, stream: Path, progress, abandon) -> dict:
    """From the first byte sent to the printer's rest, the computer kept awake."""
    from lib.z9_client import printer_rest, row_check, sol_native
    from lib.z9_client.sol_ti3 import build_ti3_from_native_cgats
    from webapp.backend.services import chart_scan_job, z9_restart

    chart_dir = s.meas_dir.parent
    trace: list = []                     # what the printer said, filled by sol_native
    p.update(sol_trace=trace, session_file=_session_file(chart_dir))
    try:
        logger.info("coupled session of %s: %d patches, page %s mm, stream %d bytes "
                    "(sha256 %s), selectors %s, colour stabilisation %d s, power-up %s, "
                    "session file %s", s.chart_id,
                    len((s.desc or {}).get("patches_in_layout_order") or ()), p["page_mm"],
                    p["stream_bytes"], p["stream_sha256"], p["selectors"], s.color_stab_time_s,
                    s.power_up, p["session_file"])
    except Exception:  # noqa: BLE001 — diagnosis only
        logger.exception("coupled session of %s: start not logged", s.chart_id)

    state = {"printed_recorded": False, "print_ended": False, "cgats": None, "advised": False}

    def before_raster():
        # Z9 only (None elsewhere); raises when it cannot be recorded: then nothing is sent
        state["advised"] = z9_restart.before_sol_raster(s.client, s.serial, s.family) is not None
        p["sent_at"] = _now()

    def record_printed():
        if not state["printed_recorded"]:
            s.mark_printed(dict(p))
            state["printed_recorded"] = True

    def print_has_ended():
        # During the session: a failure to mark the chart printed never stops the
        # measurement (tried again after the session, and reported then).
        state["print_ended"] = True
        try:
            record_printed()
        except Exception:  # noqa: BLE001
            logger.exception("marking chart %s printed failed (retried later)", s.chart_id)

    def on_sent(done, total):
        progress(phase="sending", percent=min(30, 2 + int(28 * done / max(total, 1))))

    def on_status(phase, op, fields):
        if phase == "measure":
            print_has_ended()
        progress(phase=f"{phase}:{op}", percent=35 if phase == "print" else 60)

    def on_cgats(body: bytes):
        # printed before measured: a measurement belongs to the last print before it
        print_has_ended()
        s.meas_dir.mkdir(parents=True, exist_ok=True)
        base = chart_scan_job.unique_measurement_base(s.meas_dir)
        (s.meas_dir / f"{base}.cgats").write_bytes(body)
        state["cgats"] = (base, body)
        p["measured_at"] = _now()

    printed, error, result = False, None, "measured"
    try:
        sol_native.print_and_measure(
            s.client.host, stream, s.page.scan_fields, port=SOL_PORT,
            before_raster=before_raster, on_sent=on_sent, on_status=on_status,
            on_cgats=on_cgats, abandon=abandon, poll_interval=POLL_S,
            op_timeout=OP_TIMEOUT_S, trace=trace)
        printed = True
    except sol_native.SolNotSent as e:
        result, error = "not_sent", str(e)
    except sol_native.SolSessionError as e:
        printed, error = e.printed, str(e)
        result = {sol_native.PrintFailed: "print_failed",
                  sol_native.MeasureFailed: "measure_failed"}.get(type(e), "indeterminate")
    except Exception as e:  # noqa: BLE001 — e.g. the raw CGATS could not be written
        logger.exception("coupled session of %s", s.chart_id)
        printed, error = state["print_ended"], str(e)
        result = "measure_failed" if printed else "indeterminate"
    finally:
        stream.unlink(missing_ok=True)
    p["result"] = result
    if error:
        p["error"] = error
    out = {"result": result, "printed": printed, "z9_restart_advised": state["advised"],
           "kept_awake": p.get("kept_awake", False), "mode": "coupled"}

    def outcome():
        return {"chart_id": s.chart_id, "printed": printed, "z9_restart_advised": state["advised"]}

    # 2. the chart is printed (recorded at the start of the measurement, else now)
    if printed:
        try:
            record_printed()
        except Exception as e:  # noqa: BLE001 — the measurement is still saved below
            logger.exception("marking chart %s printed failed", s.chart_id)
            error = p["error"] = error or f"the chart could not be marked printed: {e}"

    # 3. the measurement: raw CGATS already on disk, then the ti3 and the row check
    if state["cgats"] is not None:
        base, body = state["cgats"]
        p["measurement"] = f"{base}.ti3"
        progress(phase="saving", percent=90)
        try:
            text = body.decode("ascii", "replace")
            ti3_path = s.meas_dir / f"{base}.ti3"
            res = build_ti3_from_native_cgats(text, s.desc, ti3_path)
            out.update(ti3=ti3_path.name, n_patches=res.n_patches, bands=res.n_spectral_bands)
            try:
                rc = row_check.check_rows(
                    row_check.measured_lab(text, ti3_path.read_text(encoding="utf-8")),
                    row_check.expected_lab(s.resident_icc, s.desc["patches_in_layout_order"])
                ).to_dict()
            except Exception as e:  # noqa: BLE001 — no check is not a doubtful reading
                logger.warning("row check of %s not possible: %s", s.chart_id, e)
                rc = {"status": row_check.NOT_ASSESSABLE, "error": str(e)}
            out["row_check"] = rc
            p["row_check"] = {k: rc.get(k) for k in ("status", "doubtful_rows", "median_de",
                                                     "p95_de", "error") if k in rc}
            if rc.get("status") == row_check.DOUBTFUL:
                s.exclude_scan(ti3_path.name)
        except Exception as e:  # noqa: BLE001 — the raw CGATS stays on disk
            logger.exception("coupled measurement of %s not attached", s.chart_id)
            error = p["error"] = (f"the measurement arrived but could not be attached to the "
                                  f"chart: {e}")
            result = p["result"] = out["result"] = "measure_failed"
        if printed:
            try:
                s.update_printed(dict(p))
            except Exception:  # noqa: BLE001
                logger.exception("completing the print record of %s failed", s.chart_id)
    progress(**{k: out[k] for k in ("ti3", "n_patches", "bands", "row_check") if k in out},
             measurement_saved="ti3" in out, result=result, printed=printed)
    _save_session(chart_dir, p, outcome())

    # 4. the mechanical end: the printer at rest (nothing to wait for if nothing was sent)
    if result != "not_sent":
        progress(phase="finishing", percent=95)

        def pause(seconds):
            if abandon.wait(seconds):
                raise _Abandoned()
        try:
            out["rest"] = printer_rest.wait_for_rest(
                lambda: printer_rest.read_activity(s.client), pause,
                interval=REST_INTERVAL_S, limit=REST_LIMIT_S)
        except _Abandoned:
            out["rest"] = "abandoned"
        p["rest"], p["finished_at"] = out["rest"], _now()
        if printed:
            try:
                s.update_printed(dict(p))
            except Exception:  # noqa: BLE001
                logger.exception("completing the print record of %s failed", s.chart_id)

    _save_session(chart_dir, p, outcome())
    try:
        if result == "measured":
            logger.info("coupled session of %s: measured (%s), rest %s", s.chart_id,
                        p.get("measurement"), out.get("rest"))
        else:
            logger.warning("coupled session of %s: %s, printed %s, rest %s: %s", s.chart_id,
                           result, printed, out.get("rest"), error)
    except Exception:  # noqa: BLE001 — diagnosis only
        logger.exception("coupled session of %s: end not logged", s.chart_id)

    if "ti3" in out and result == "measured":
        # measured, but the chart's print record could not be written: said, not hidden
        return {**out, "print_record_error": error} if error else out
    return {**out, "state": "error", "error": error or result}
