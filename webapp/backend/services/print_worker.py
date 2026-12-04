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

"""Print workers.

- ``run_mock_job`` (5a): simulates a complete job by publishing spaced
  events, without touching the Z9. Used in pytest and in demos via
  ``FREEGLAZ_MOCK_PRINT=1``.
- ``run_real_job`` (5b): calls ``z9.print.send`` (lib PrintOps) via
  ``asyncio.to_thread``, maps its ``on_progress`` callback onto the
  webapp ``sink``. The two functions are interchangeable on the route
  side.

Thread-safety
─────────────
``PrintOps.send`` is synchronous. Launched via ``to_thread``, its
``on_progress`` callback is invoked from the worker thread. The
``asyncio.Queue`` of the SSE subscribers are NOT thread-safe → we
dispatch each event to the event loop via
``loop.call_soon_threadsafe(sink, event)``. The ``sink`` (ultimately
``JobStore.publish``) only touches the queues from the event loop,
returning to the single-thread guarantee.

Timing override for the tests
─────────────────────────────
The route ``POST /api/print`` reads ``request.app.state.mock_timing``
(None by default). In production: default timing (~5 s total). In the
pytest tests: we assign ``app.state.mock_timing = MockTiming(0.01, ...)``
before ``TestClient(app)`` so that the SSE tests stay sub-second.
"""
import asyncio
import errno
import logging
import os
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from lib.z9_client import Z9Client, Z9Error
from lib.z9_client.exceptions import Z9PrintCancelled, Z9PrintError
from lib.z9_client.printing import PrintJob as LibPrintJob
from lib.z9_client.printing import PrintControl, PrintOps, fetch_resident_icc

from webapp.backend.models import JobEvent, JobStage, PrintParams

logger = logging.getLogger(__name__)

# Signature of the event publication callback.
EventSink = Callable[[JobEvent], None]


@dataclass
class MockTiming:
    """Delays between stages, in seconds. Default values = production."""
    preparing_s: float = 0.2
    preflight_s: float = 0.5
    rendering_s: float = 1.5
    sending_half_s: float = 1.5
    sending_quarter_s: float = 1.0


def _evt(stage: JobStage, progress: int, message: str,
         data: Optional[dict] = None) -> JobEvent:
    return JobEvent(
        timestamp=datetime.now(timezone.utc),
        stage=stage, progress=progress, message=message, data=data,
    )


async def run_mock_job(
    file_id: str,
    params: PrintParams,
    sink: EventSink,
    *,
    timing: Optional[MockTiming] = None,
    fail_at: Optional[JobStage] = None,
    fail_code: str = "MOCK-FAILURE",
    fail_message: str = "Error simulated by the mock worker",
) -> None:
    """Simulate a complete print job by publishing events on ``sink``.

    If ``fail_at`` is provided, publishes an ERROR event instead of
    continuing after reaching that stage (used in pytest to test the
    error path — not exposed via HTTP).
    """
    t = timing or MockTiming()
    # The steps of a PDF job, as the real worker names them (``data.step``); no measured
    # amount: a simulation has nothing to measure, so the interface shows no percentage.
    stages = [
        (JobStage.PREPARING, 5,  "Preparing the job",       "validate",  t.preparing_s),
        (JobStage.PREFLIGHT, 15, "Validating the file",     "preflight", t.preflight_s),
        (JobStage.RENDERING, 35, "Generating the PRN",      "prn",       t.rendering_s),
        (JobStage.SENDING,   50, "Sending to the Z9...",    "send",      t.sending_half_s),
        (JobStage.SENDING,   75, "Sending to the Z9...",    "send",      t.sending_quarter_s),
        (JobStage.SENDING,   95, "Sending to the Z9...",    "send",      0.2),
    ]
    for stage, progress, message, step, delay in stages:
        sink(_evt(stage, progress, message, data={"step": step}))
        await asyncio.sleep(delay)
        if fail_at == stage:
            sink(_evt(JobStage.ERROR, progress, fail_message,
                      data={"code": fail_code}))
            return
    sink(_evt(JobStage.DONE, 100, "Print sent"))


# ═════════════════════════════════════════════════════════════════════════
# run_real_job — wiring onto PrintOps.send
# ═════════════════════════════════════════════════════════════════════════

# Mapping of PrintOps stage callback → (webapp JobStage, progress %, message).
_LIB_STAGE_MAP: dict[str, tuple[JobStage, int, str]] = {
    "validate":  (JobStage.PREPARING, 5,   "Validating parameters"),
    "pdf":       (JobStage.RENDERING, 20,  "Generating the PDF/X-4"),
    "preflight": (JobStage.PREFLIGHT, 35,  "Checking PDF/X-4"),
    "prn":       (JobStage.RENDERING, 60,  "Generating the PRN"),
    "send":      (JobStage.SENDING,   85,  "Sending to the Z9"),
    "done":      (JobStage.DONE,      100, "Print sent"),
    # Experimental PCL3GUI path (raster streamed to disk, then decoded back).
    "raster":       (JobStage.RENDERING, 20, "Encoding the PCL3GUI raster"),
    "raster_check": (JobStage.PREFLIGHT, 70, "Checking the PCL3GUI raster"),
    "sending":      (JobStage.SENDING,   85, "Sending to the Z9"),
}

# Stages that report ``done`` / ``total``: progress moves inside [start, end]. Every event
# also carries the lib stage as ``data.step`` (and ``done`` / ``total`` when measured): the
# interface names the step, and shows a percentage only where the work is measured; the
# fixed numbers of the other stages are never shown as an amount of work done.
_LIB_STAGE_SPAN: dict[str, tuple[int, int]] = {
    "raster":       (20, 69),
    "raster_check": (70, 84),
    "sending":      (85, 99),
}

def pcl3gui_model_issues(family: Optional[str], params: PrintParams,
                         media_source: Optional[str]) -> list:
    """``(code, text)`` refusals of the PCL3GUI path for this printer, the same in the
    preview and at print time.

    The Z9 (base model) takes it. A printer identified as a Z9 Pro takes it only when the
    experimental opt-in ``pcl3gui_z9pro`` is set, on the roll and with the Gloss Enhancer
    OFF (freeglaz note 200); every other printer is refused. ``media_source`` is the
    geometry's source, None when unknown (the print computes it, then checks again).
    """
    from lib.z9_client import printer_model
    if family == printer_model.FAMILY_Z9:
        return []
    if family != printer_model.FAMILY_Z9_PRO or not params.pcl3gui_z9pro:
        return [("pcl3gui_model_unsupported",
                 "PCL3GUI is validated on the Z9 (base model) only")]
    out = []
    if media_source is not None and media_source != "ROLL":
        out.append(("pcl3gui_z9pro_roll_only",
                    "PCL3GUI on the Z9 Pro (experimental): roll only"))
    if params.gloss_enhancer != "OFF":
        out.append(("pcl3gui_z9pro_gloss_off",
                    "PCL3GUI on the Z9 Pro (experimental): Gloss Enhancer OFF only"))
    return out


def engine_issues(family: Optional[str], params: PrintParams, media_source: Optional[str],
                  job) -> list:
    """``(code, text)`` refusals of the print engine asked for ``job``, before anything is
    read from the printer or built: the same for every entry that prints (Print tab, charts).

    PDF: none here. PCL3GUI: the printer model (``pcl3gui_model_issues``, Z9 Pro opt-in
    included) and the job's parameters (``pcl3gui.static_issues``). The raster's own checks
    run when its PRN is built (``pcl3gui.build_prn``). The engine asked is never replaced.
    """
    if job.pdl != "PCL3GUI":
        return []
    from lib.z9_client import pcl3gui
    from webapp.backend.services import preview_messages as pm
    out = list(pcl3gui_model_issues(family, params, media_source))
    out += [(pm.pcl3gui_issue(t).code, t) for t in pcl3gui.static_issues(job)]
    return out


def pcl3gui_preview_issues(source: Path, params: PrintParams, geometry,
                           family: Optional[str], *, paper_name: Optional[str] = None,
                           modes: Optional[dict] = None) -> tuple[list, dict]:
    """Messages and facts of the PCL3GUI path, for the print preview.

    Same checks as at print time (``pcl3gui.static_issues`` / ``raster_issues``), so the
    Print button is disabled with the reason instead of failing at launch; each becomes an
    error message with its code (``preview_messages``). Whether the combination was
    printed on a Z9 (qualified) or not, the reserves and the declared mode are technical
    messages: the technical details show them, the preview does not warn about them. The
    second value describes the raster for the interface (``PrintPreview.pcl3gui``).
    ``modes`` are the modes the printer declares for the loaded paper
    (``printer_modes.get_modes``), None when they could not be read.
    """
    from types import SimpleNamespace
    from lib.z9_client import pcl3gui, printer_model
    from webapp.backend.services import preview_messages as pm

    messages: list = []
    info: dict = {"status": None, "raster_ppi": None, "source_ppi": None, "source_unit": None,
                  "source_bits": None,
                  "requested": {"quality": params.quality, "max_detail": params.max_detail,
                                "extra_passes": getattr(params, "extra_passes", "OFF")},
                  "qualification": None, "same_media": None,
                  "declared_rendering_ppi": None, "cost": None, "declared_mode": None,
                  "printer_modes": {"read": modes is not None,
                                    "choices": pcl3gui.declared_choices(modes,
                                                                        params.rendermode)},
                  "raster_px": None, "row_bytes_estimate": None, "page_length_mm": None,
                  "reserves": [], "qualified_on_sheet": None}
    model_issues = pcl3gui_model_issues(family, params,
                                        geometry.media_source if geometry else None)
    messages += [pm.msg(code, text) for code, text in model_issues]
    if family == printer_model.FAMILY_Z9_PRO and geometry is not None and not model_issues:
        messages.append(pm.msg(
            "pcl3gui_z9pro_experimental",
            "PCL3GUI on the Z9 Pro is experimental: never printed on a Z9 Pro, the printer "
            "may refuse the job or print it wrongly, and it sets the horizontal position"))
    if geometry is None:
        return messages, info
    is_tiff = source.suffix.lower() in (".tif", ".tiff")
    job = SimpleNamespace(
        tiff_path=source if is_tiff else None,
        media_source=("MANUALFEED" if geometry.media_source == "MANUAL_FEED"
                      else geometry.media_source),
        page_layout=geometry.page_layout, max_detail=params.max_detail,
        quality=params.quality, rendermode=params.rendermode, copies=params.copies,
        orientation=params.orientation, quantization=params.quantization,
        extra_passes=getattr(params, "extra_passes", "OFF"),
        image_w_mm=geometry.image_width_mm, image_h_mm=geometry.image_height_mm,
        offset_x_mm=geometry.pjl_left_margin_mm, offset_y_mm=geometry.pjl_top_margin_mm,
    )
    messages += [pm.pcl3gui_issue(t) for t in pcl3gui.static_issues(job)]
    try:
        from lib.z9_client.printing import pjl_geometry
        page_length = pjl_geometry(job)["paperlength"]
        info["page_length_mm"] = round(page_length / 720 * 25.4, 1)
    except KeyError:                  # a source without PJL margins: refused above
        page_length = None
    if is_tiff:
        try:
            with pcl3gui.TiffRaster(source) as raster:
                ri = raster.info
                info.update(source_ppi=[ri.xppi, ri.yppi], source_unit=ri.unit,
                            source_bits=ri.bits)
                r_issues = pcl3gui.raster_issues(job, ri)
                messages += [pm.pcl3gui_issue(t) for t in r_issues]
                messages += [pm.quantizer_issue(t, pcl3gui.job_quantization(job))
                             for t in pcl3gui.quantization_issues(job, ri)]
                ppi, _ = pcl3gui.raster_resolution(ri)
                if ppi is not None and not r_issues:
                    declared = pcl3gui.declared_mode(modes, params.quality, params.max_detail,
                                                     job.extra_passes, params.rendermode,
                                                     params.gloss_enhancer)
                    info["declared_mode"] = declared
                    cost = pcl3gui.job_cost(ri, params.orientation, params.quantization)
                    disk_messages, free = _disk_check(cost["temp_disk_bytes"])
                    messages += disk_messages
                    notes = pcl3gui.cost_notes(cost)
                    info["cost"] = {**cost, "disk_free_bytes": free, "notes": notes}
                    if "long_preparation" in notes:
                        messages.append(pm.msg(
                            "long_preparation",
                            f"Long preparation: about {cost['prepare_s']:.0f} s before sending",
                            seconds=cost["prepare_s"]))
                    if "long_transmission" in notes:
                        messages.append(pm.msg(
                            "long_transmission",
                            f"Long transmission: up to about {cost['send_max_s']:.0f} s",
                            seconds=cost["send_max_s"]))
                    W, H = pcl3gui.oriented_size(ri.width, ri.height, params.orientation)
                    runs = pcl3gui.qualifications(family, ppi, params.quality,
                                                  params.max_detail, job.extra_passes,
                                                  media_source=job.media_source,
                                                  rendermode=params.rendermode)
                    reserves = pcl3gui.raster_reserves(job, runs, W, H, page_length=page_length)
                    run, notice = pcl3gui.qualification_notice(job, family, ppi, modes=modes,
                                                               reserves=reserves)
                    info.update(raster_px=[W, H], row_bytes_estimate=pcl3gui.row_bytes_estimate(W),
                                reserves=reserves)
                    if run is None and job.media_source != "MANUALFEED":
                        # The same selectors printed on the manual feed, if any: said as
                        # such, never taken for a print on this source.
                        sheet = pcl3gui.qualification(family, ppi, params.quality,
                                                      params.max_detail, job.extra_passes,
                                                      media_source="MANUALFEED",
                                                      rendermode=params.rendermode)
                        info["qualified_on_sheet"] = sheet.as_dict() if sheet else None
                    rendering = (declared["horiz_ppi"] if declared else
                                 pcl3gui.declared_rendering_ppi(params.quality,
                                                                params.max_detail))
                    info.update(
                        status="qualified" if run is not None else "not_qualified",
                        raster_ppi=ppi,
                        qualification=run.as_dict() if run is not None else None,
                        same_media=(pcl3gui.same_paper(run, paper_name) if run is not None
                                    else None),
                        declared_rendering_ppi=rendering,
                    )
                    messages += _qualification_messages(
                        notice, run, info, ppi, rendering,
                        undeclared=bool(modes) and declared is None,
                        grayscale=params.rendermode == "GRAYSCALE", reserves=reserves)
                else:
                    info["status"] = "incompatible"
        except Z9PrintError as e:
            messages.append(pm.msg("pcl3gui_raster_unreadable", str(e), detail=str(e)))
            info["status"] = "incompatible"
    return messages, info


def _qualification_messages(notice: str, run, info: dict, ppi: int, rendering: int, *,
                            undeclared: bool, grayscale: bool, reserves) -> list:
    """The qualification of a PCL3GUI job as technical messages: printed on a Z9 or not,
    the requested mode against what the paper declares, the greyscale rendering, and how
    far the prints so far reach (reserves). The notice keeps its laboratory references for
    the logs; the parameters carry none."""
    from webapp.backend.services import preview_messages as pm
    out = []
    if run is not None:
        r = run.as_dict()
        out.append(pm.msg("pcl3gui_qualified", notice, printer=r.get("printer"),
                          media=r.get("media"), date=r.get("date"),
                          firmware=r.get("firmware"), recorded_mode=r.get("recorded_mode"),
                          passes=r.get("passes"), media_source=r.get("media_source"),
                          same_media=info.get("same_media")))
    else:
        out.append(pm.msg("pcl3gui_not_qualified", notice,
                          on_sheet=info.get("qualified_on_sheet") is not None))
    if undeclared:
        out.append(pm.msg("pcl3gui_mode_not_declared",
                          "The printer declares no such mode for this paper"))
    elif ppi > rendering:
        out.append(pm.msg("pcl3gui_finer_than_rendering",
                          "The raster is finer than the rendering the printer declares for "
                          "this mode: the result is unknown", ppi=ppi, rendering_ppi=rendering))
    if grayscale:
        out.append(pm.msg("pcl3gui_grayscale_rendering",
                          "Greyscale is the printer's rendering (RENDERMODE GRAYSCALE): the RGB "
                          "values are sent unchanged"))
    for r in reserves:
        code = f"pcl3gui_reserve_{r['code']}"
        if code in pm.CODES:
            out.append(pm.msg(code, r["text"],
                              **{k: v for k, v in r.items() if k not in ("code", "text")}))
    return out


def _free_bytes(path: Path) -> Optional[int]:
    """Free space of the file system holding ``path`` (or its nearest existing parent)."""
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None


def _disk_check(need: int) -> tuple[list, Optional[int]]:
    """A job needing more than the free space of the working storage is refused (it could
    not be written); more than half of it gets a warning; a large job alone gets neither."""
    from lib.z9_client import pcl3gui
    from webapp.backend.services import preview_messages as pm
    from webapp.backend.services import work_storage
    root = work_storage.root()
    free = _free_bytes(root)
    if free is None:
        return [], None
    if need > free:
        return [pm.msg("disk_insufficient",
                       f"Not enough free space in {root}: {free / 1e9:.2f} GB free, about "
                       f"{need / 1e9:.2f} GB needed for this PCL3GUI job",
                       need_bytes=need, free_bytes=free, folder=str(root))], free
    if need > pcl3gui.WARN_DISK_FRACTION * free:
        return [pm.msg("disk_over_half",
                       f"This PCL3GUI job needs about {need / 1e9:.2f} GB of temporary disk "
                       f"space, more than half of the {free / 1e9:.2f} GB free in {root}",
                       need_bytes=need, free_bytes=free)], free
    return [], free


def _stage_progress(stage: str, data: dict, default: int) -> int:
    span = _LIB_STAGE_SPAN.get(stage)
    total = data.get("total") if span else None
    if not total:
        return default
    lo, hi = span
    return lo + int((hi - lo) * min(1.0, max(0.0, data.get("done", 0) / total)))


def _serialize_progress_data(data: dict[str, Any]) -> dict[str, Any]:
    """Serialize for JSON: ``Path`` → ``str``, omit the rich objects.

    The lib callback sometimes passes non-encodable objects (PrintResult
    for ``done``, Path for the intermediate paths). We filter them to
    propagate only JSON scalars to the frontend.
    """
    out: dict[str, Any] = {}
    for k, v in (data or {}).items():
        if isinstance(v, Path):
            out[k] = str(v)
        elif isinstance(v, (str, int, float, bool)) or v is None:
            out[k] = v
        # PrintResult, etc.: deliberately omitted
    return out


def _build_lib_job(
    source: Path,
    params: PrintParams,
    loaded,      # LoadedPaper — typing avoided so as not to create an import cycle
    geometry,    # GeometryResult
    original_filename: Optional[str] = None,
) -> LibPrintJob:
    """Convert (webapp PrintParams + geometry) → lib ``LibPrintJob``.

    - ``offset_x/y_mm``: the PJL LEFTMARGIN / TOPMARGIN computed by
      ``print_geometry.compute_geometry`` (``geometry.pjl_left/top_margin_mm``,
      absolute values, not the user deltas). They equal the displayed position
      ``image_x/y_mm`` except on a Z9 Pro roll, where LEFTMARGIN stays 5 mm while
      the position shown is the centre of the roll (an indication only).
    - ``media_source`` API "MANUAL_FEED" → lib "MANUALFEED" (drop underscore).
    - ``gloss_enhancer`` webapp → ``gloss`` lib (rename only).
    - ``original_filename``: file name uploaded as-is by the user, read
      from ``file_storage.get_original_name(file_id)``. Propagated to
      ``LibPrintJob.source_filename`` so that the PJL JOB NAME shows
      "that name (1 page) - freeglaz" and not "source.tif (1 page) - freeglaz"
      in the Z9 queue (B17 follow-up P1).
    """
    is_tiff = source.suffix.lower() in (".tif", ".tiff")
    lib_media_source = (
        "MANUALFEED" if geometry.media_source == "MANUAL_FEED" else geometry.media_source
    )
    return LibPrintJob(
        tiff_path=source if is_tiff else None,
        pdf_path=None if is_tiff else source,
        paper_id=loaded.id,
        paper_name=loaded.name,
        media_source=lib_media_source,
        sheet_w_mm=geometry.sheet_width_mm,
        sheet_h_mm=geometry.sheet_height_mm,
        image_w_mm=geometry.image_width_mm,
        image_h_mm=geometry.image_height_mm,
        offset_x_mm=geometry.pjl_left_margin_mm,
        offset_y_mm=geometry.pjl_top_margin_mm,
        page_layout=geometry.page_layout,
        gloss=params.gloss_enhancer,
        quality=params.quality,
        rendermode=params.rendermode,
        max_detail=params.max_detail,
        drytime=params.drytime,
        cutter="ON",
        copies=params.copies,
        pdl=params.pdl,
        quantization=params.quantization,
        extra_passes=params.extra_passes,
        # Orientation: the geometry (image_w/h_mm, sheet_h) already
        # reflects the transposed dims; the lib rotates the pixel buffer
        # accordingly.
        orientation=params.orientation,
        username=os.getenv("USER") or "freeglaz-webapp",
        source_filename=original_filename,
    )


async def run_real_job(
    file_id: str,
    params: PrintParams,
    sink: EventSink,
    *,
    z9: Z9Client,
    capabilities_cache: dict,
    control: Optional[PrintControl] = None,
) -> None:
    """Real print pipeline via ``PrintOps.send``.

    All Z9 exceptions (``Z9PrintError`` and family) are caught and turned
    into a ``JobStage.ERROR`` event rather than propagated: we never crash
    the server, we let the UI show the error via SSE.

    ``control`` is the job's ``PrintControl``, held by the job store so that the
    cancel route can stop the job before transmission (both print paths). A job
    stopped that way ends with a ``CANCELLED`` event once the worker thread has
    actually stopped, and nothing was sent.
    """
    if control is None:
        control = PrintControl()
    # Lazy import to avoid a services↔routes cycle at initial load.
    from webapp.backend.routes.status import build_loaded_paper
    from lib.z9_client import printer_model
    from webapp.backend.services import file_storage, print_geometry
    from webapp.backend.services.file_inspector import to_file_info

    # Initial event: the UI shows something as soon as the 202
    sink(_evt(JobStage.PREPARING, 2, "Initializing", data={"step": "init"}))

    try:
        # ─── Setup (event loop, fast sync) ──────────────────────────
        source = file_storage.get_source(file_id)
        if source is None:
            raise Z9PrintError("Source file not found on the server")
        # Original uploaded name for the PJL JOB NAME. Fallback
        # silently to source.name (= "source.tif") if the metadata
        # was not persisted — should be rare in practice but does not
        # break the pipeline.
        original_name = file_storage.get_original_name(file_id) or source.name

        try:
            dashboard = z9.device.status()
        except Z9Error as e:
            raise Z9PrintError(f"Z9 unreachable: {e}") from e

        loaded = build_loaded_paper(z9, dashboard, capabilities_cache)
        if loaded is None:
            raise Z9PrintError("No paper loaded in the Z9")

        file_info = to_file_info(file_id, source.name, source)
        if file_info.blocking_issues:
            raise Z9PrintError("; ".join(file_info.blocking_issues))

        # Dims transposed upstream if orientation is 90/270 (compute_geometry
        # stays agnostic; the lib rotates the pixels via np.rot90).
        eff_w_mm, eff_h_mm = print_geometry.oriented_dims(
            params.orientation, file_info.width_mm, file_info.height_mm,
        )
        family = printer_model.classify(dashboard.get("identification"))
        try:
            geometry = print_geometry.compute_geometry(
                loaded, params, eff_w_mm, eff_h_mm, family=family,
            )
        except print_geometry.GeometryRefusal as e:
            raise Z9PrintError(str(e)) from e
        g_blocking, _ = print_geometry.detect_geometry_issues(
            geometry, geometry.media_source,
        )
        if g_blocking:
            raise Z9PrintError("; ".join(g_blocking))

        job = _build_lib_job(source, params, loaded, geometry, original_filename=original_name)

        if job.pdl == "PCL3GUI":
            # Experimental path: Z9 base model, manual feed and roll (notes 181-184, 196);
            # Z9 Pro on the roll, GE OFF, only when opted in (note 200). Refused with the
            # reasons spelled out, before anything is built.
            issues = [text for _, text in engine_issues(family, params,
                                                        geometry.media_source, job)]
            if issues:
                raise Z9PrintError("PCL3GUI: " + "; ".join(issues))

        # ─── Gloss Enhancer, resolved once BEFORE the resident is read ────
        # GE ON only on a paper the printer confirms capable, asked fresh at the print go;
        # otherwise the job is refused here (Z9GlossEnhancerError), nothing built or sent.
        # Never replaced by OFF: the paper, the GE, the resident read below and the PJL
        # value stay one context (the lib's guard in send does not ask again).
        PrintOps(z9).confirm_gloss_enhancer(job)

        # ─── Embed the live RESIDENT profile, read FRESH at the print go ──
        # freeglaz never converts values: it embeds the resident of the loaded
        # (paper, GE) so source == what the firmware decodes with → the user's
        # already-converted RGB reach the inks untouched. Read FRESH here (not
        # from the preview cache) so the embedded profile == the resident loaded
        # AT THIS INSTANT (L == F). No silent fallback to the file's ICC — a
        # failure blocks loudly (surfaces as an ERROR event via Z9PrintError).
        job.icc_override = fetch_resident_icc(
            z9, loaded.id, params.gloss_enhancer, params.rendermode,
        )

        # ─── PrintOps.send in a thread, callback dispatched to the loop ──
        loop = asyncio.get_running_loop()
        # Capture the PRN path at the "send" stage (the PRN was just written
        # by build_prn right before this stage). Used post-submit to
        # extract the JobAcct5 and generate the freeglaz thumbnail.
        captured_prn_path: dict[str, Optional[Path]] = {"path": None}

        def on_progress(stage: str, data: dict) -> None:
            if stage == "send" and "prn" in data:
                captured_prn_path["path"] = Path(data["prn"])
            mapping = _LIB_STAGE_MAP.get(stage)
            if not mapping:
                logger.debug("Unknown PrintOps stage, ignored: %s", stage)
                return
            target_stage, progress, message = mapping
            progress = _stage_progress(stage, data, progress)
            payload = {**_serialize_progress_data(data), "step": stage}
            evt = _evt(target_stage, progress, message, data=payload)
            # Thread-safe dispatch to the event loop (sink touches the asyncio queues)
            loop.call_soon_threadsafe(sink, evt)

        # Snapshot of the firmware_uuid BEFORE submit for the helper
        # ``detect_new_firmware_uuid`` post-submit (cf. job_lifecycle).
        from webapp.backend.services import job_lifecycle
        before_uuids = await asyncio.to_thread(
            job_lifecycle.snapshot_current_uuids, z9,
        )

        # One folder per job in the disk-backed working storage (never /tmp, never the
        # upload folder): PDF, PRN and temporary rasters, removed when the job ends.
        from webapp.backend.services import work_storage
        work_storage.purge_older_than(work_storage.jobs_dir())
        spool_dir = work_storage.new_job_dir()
        send_kwargs: dict[str, Any] = {"control": control, "work_dir": spool_dir}

        try:
            await asyncio.to_thread(
                z9.print.send, job, on_progress=on_progress, **send_kwargs,
            )
        except asyncio.CancelledError:
            # Task cancelled (server shutdown): the worker thread keeps running, so tell
            # it to stop. Refused once transmission has begun: it then completes.
            control.cancel()
            raise
        except BaseException:
            # Nothing sent: no trace kept. Once transmission has begun, the PRN stays for
            # diagnosis (purged after a day).
            if captured_prn_path["path"] is None:
                shutil.rmtree(spool_dir, ignore_errors=True)
            raise

        # ─── Post-submit: thumb + mapping (best-effort, non-blocking) ──
        # If any step fails (PRN not found, polling timeout, etc.),
        # we log but do not crash the job — the user already received
        # the DONE via on_progress, the print goes to the Z9 no matter
        # what.
        prn = captured_prn_path["path"]
        if prn is not None:
            try:
                # we pass the real geometry (before the placement hack)
                # + the GE flag to generate a page-realistic composite rather
                # than a simple thumb of the source image. The dimensions
                # come from ``compute_geometry`` computed above, the GE flag
                # comes from the UI params (``'image'`` = enabled on the
                # image zone, other values = disabled on the freeglaz side).
                composite_kwargs = {
                    "sheet_w_mm":   geometry.sheet_width_mm,
                    "sheet_h_mm":   geometry.sheet_height_mm,
                    "image_w_mm":   geometry.image_width_mm,
                    "image_h_mm":   geometry.image_height_mm,
                    "image_x_mm":   geometry.image_x_mm,
                    "image_y_mm":   geometry.image_y_mm,
                    "media_source": geometry.media_source,
                    # GE of the job as sent: the guard never changes it, it refuses
                    # (FULLPAGE / OFF; the API never sends "image").
                    "gloss_enhancer": job.gloss == "FULLPAGE",
                    # the dimensions above are oriented: the source is turned likewise
                    "orientation": params.orientation,
                }
                await job_lifecycle.finalize_submitted_job_async(
                    z9, source, prn, before_uuids,
                    composite_kwargs=composite_kwargs,
                )
            except Exception:  # noqa: BLE001
                logger.exception(
                    "Post-submit thumb+mapping failed — job already sent OK"
                )
        # The PRN was only needed for JobAcct5 (read above).
        shutil.rmtree(spool_dir, ignore_errors=True)

    except Z9PrintCancelled as e:
        sink(_evt(JobStage.CANCELLED, 0, str(e), data={"code": "Z9PrintCancelled"}))
    except Z9PrintError as e:
        # A coded refusal (Gloss Enhancer, resources: Z9GlossEnhancerError, Z9ResourceError)
        # is translated by the interface with its preview message code and its figures;
        # nothing was sent.
        data = {"code": type(e).__name__}
        if getattr(e, "code", None):
            data["message_code"] = e.code
        if getattr(e, "params", None):
            data["message_params"] = e.params
        sink(_evt(JobStage.ERROR, 0, str(e), data=data))
    except Z9Error as e:
        sink(_evt(JobStage.ERROR, 0, str(e),
                  data={"code": type(e).__name__}))
    except OSError as e:
        if e.errno != errno.ENOSPC:
            logger.exception("run_real_job : erreur inattendue")
            sink(_evt(JobStage.ERROR, 0, str(e), data={"code": "INTERNAL"}))
        else:
            from webapp.backend.services import work_storage
            sink(_evt(JobStage.ERROR, 0,
                      f"Not enough disk space in {work_storage.root()} to prepare the job: "
                      "nothing was sent, its files were removed.",
                      data={"code": "ENOSPC"}))
    except Exception as e:  # noqa: BLE001 — we turn EVERYTHING into an ERROR event
        logger.exception("run_real_job : erreur inattendue")
        sink(_evt(JobStage.ERROR, 0, str(e),
                  data={"code": "INTERNAL"}))
