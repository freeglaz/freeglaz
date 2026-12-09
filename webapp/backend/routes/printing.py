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

"""Endpoints /api/print: geometric preview, job start, state + SSE."""
import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from sse_starlette.sse import EventSourceResponse

from lib.z9_client import Z9Client, Z9Error, printer_model
from lib.z9_client.exceptions import Z9ConnectionError

from webapp.backend.models import (
    GeometryResult, JobEvent, JobStage, PreviewRequest, PrintJobState,
    PrintPreview, StartPrintRequest, StartPrintResponse,
)
from webapp.backend.routes.status import build_loaded_paper, get_z9
from webapp.backend.services import file_storage, print_geometry
from webapp.backend.services import preview_messages as pm
from webapp.backend.services.file_inspector import to_file_info
from webapp.backend.services.print_jobs import JobStore
from webapp.backend.services.print_worker import run_mock_job, run_real_job

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/print", tags=["print"])

# Strict UUID4 regex on ``{job_id}`` — prevents any collision with ``/preview``.
_UUID4_REGEX = (
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)

# JobStage → SSE event-name mapping (intermediate → "stage").
_EVENT_NAME_BY_STAGE = {
    JobStage.DONE:      "done",
    JobStage.ERROR:     "error",
    JobStage.CANCELLED: "cancelled",
}


def get_job_store(request: Request) -> JobStore:
    return request.app.state.job_store


def _empty_geometry(file_w_mm: float, file_h_mm: float) -> GeometryResult:
    """Inert geometry returned when nothing can be computed (no paper, Z9 down)."""
    return GeometryResult(
        sheet_width_mm=0.0, sheet_height_mm=0.0,
        image_width_mm=file_w_mm, image_height_mm=file_h_mm,
        image_x_mm=0.0, image_y_mm=0.0,
        auto_x_mm=0.0, auto_y_mm=0.0,
        margin_left_mm=0.0, margin_top_mm=0.0,
        margin_right_mm=0.0, margin_bottom_mm=0.0,
        media_source="MANUAL_FEED",
        centered_x=False, centered_y=False,
        pjl_left_margin_mm=0.0, pjl_top_margin_mm=0.0,
    )


@router.post("/preview", response_model=PrintPreview)
def print_preview(
    body: PreviewRequest,
    request: Request,
    z9: Optional[Z9Client] = Depends(get_z9),
) -> PrintPreview:
    """Compute the print geometry. Never contacts the printer to print."""
    params = body.params
    src = file_storage.get_source(body.file_id)
    if src is None:
        raise HTTPException(404, detail="unknown file_id")
    file_info = to_file_info(body.file_id, src.name, src)

    # Every message of the preview, both print paths (services/preview_messages): the
    # file's blockers come last, as before (they hold even when the Z9 is down).
    messages: list = []
    file_messages = list(file_info.messages)

    # Z9 + loaded paper
    loaded = None
    if z9 is None:
        messages.append(pm.msg("z9_not_configured", "Z9 not configured"))
    else:
        dashboard = None
        try:
            dashboard = z9.device.status()
        except (Z9ConnectionError, Z9Error) as e:
            logger.warning("Z9 unreachable during preview: %s", e)
            messages.append(pm.msg("z9_unreachable", f"Z9 unreachable ({e})"))
        if dashboard is not None:
            loaded = build_loaded_paper(
                z9, dashboard, request.app.state.capabilities_cache,
            )
            if loaded is None:
                messages.append(pm.msg("no_paper", "No paper loaded in the Z9"))

    # Geometry — dims transposed upstream if the image is oriented 90/270
    # (compute_geometry stays orientation-agnostic).
    eff_w_mm, eff_h_mm = print_geometry.oriented_dims(
        params.orientation, file_info.width_mm, file_info.height_mm,
    )
    geometry = None
    family = None
    if loaded is not None:
        other = print_geometry.other_sources_warning(loaded)
        if other:
            messages.append(pm.msg(
                "other_sources_loaded", other, source=loaded.media_source,
                sources=", ".join(s for s in loaded.other_loaded_sources
                                  if (s or "").upper() not in
                                  print_geometry.PRINTABLE_MEDIA_SOURCES)))
        # Same identification the status bar classifies (device.status()).
        family = printer_model.classify((dashboard or {}).get("identification"))
        try:
            geometry = print_geometry.compute_geometry(
                loaded, params, eff_w_mm, eff_h_mm, family=family,
            )
        except print_geometry.GeometryRefusal as e:
            messages.append(pm.msg(e.code, str(e), **e.params))
        else:
            messages += print_geometry.geometry_messages(geometry)
            # A known, unresolved risk of the PDF path on a Z9 Pro roll (freeglaz note 200):
            # the page laid out as on every other printer lost about 14 mm on one side on a
            # 50-inch roll. Said, never refused; PCL3GUI says its own (never printed there).
            if (family == printer_model.FAMILY_Z9_PRO and geometry.media_source == "ROLL"
                    and params.pdl != "PCL3GUI"):
                messages.append(pm.msg(
                    "z9pro_pdf_crop_risk",
                    "Z9 Pro: the image may be clipped horizontally when printing PDF on a "
                    "roll"))
    copies_info = print_geometry.copies_paper_estimate(geometry, params.copies)
    pcl3gui_info = None
    if params.pdl == "PCL3GUI":
        from webapp.backend.services import printer_modes
        from webapp.backend.services.print_worker import pcl3gui_preview_issues
        modes = None
        if loaded is not None and family == printer_model.FAMILY_Z9:
            cache = getattr(request.app.state, "printmodes_cache", None)
            if cache is None:
                cache = request.app.state.printmodes_cache = {}
            modes = printer_modes.get_modes(z9, loaded.id, cache)
        p_messages, pcl3gui_info = pcl3gui_preview_issues(
            src, params, geometry, family, paper_name=loaded.name if loaded is not None else None,
            modes=modes)
        messages += p_messages
        # The 8 -> 16-bit promotion is a fact of the PDF path: PCL3GUI sends 8 bits.
        file_messages = [m for m in file_messages if m.code != "pdf_promoted_16bit"]
    pdf_info = None
    if params.pdl != "PCL3GUI" and file_info.kind == "tiff" and not pm.has_errors(file_messages):
        lib_job = None
        if loaded is not None and geometry is not None:
            from webapp.backend.services.print_worker import _build_lib_job
            lib_job = _build_lib_job(src, params, loaded, geometry)
        p_messages, pdf_info = pdf_resources_preview(src, lib_job)
        messages += p_messages
    if geometry is None:
        geometry = _empty_geometry(eff_w_mm, eff_h_mm)

    # ICC actif (firmware-authoritative via SOAP get_profile, cached)
    paper_icc = print_geometry.PaperIccInfo()
    if loaded is not None and z9 is not None:
        paper_icc = print_geometry.resolve_active_paper_icc_info(
            z9,
            paper_id=loaded.id,
            gloss_enhancer=params.gloss_enhancer,
            rendermode=params.rendermode,
            cache=request.app.state.paper_icc_cache,
        )

    icc_match, icc_reason = print_geometry.icc_match_status(
        file_icc_name=file_info.icc_name,
        file_icc_color_hash=file_info.icc_color_hash,
        paper_icc_name=paper_icc.name,
        paper_icc_color_hash=paper_icc.color_hash,
    )
    if icc_match == "mismatch":
        # The same message whatever the print path: both embed the paper's profile and
        # send the file's values unconverted. The exact names are also on the paper card.
        messages.append(pm.icc_mismatch(file_info.icc_name, paper_icc.name))

    # Inherit file blockers last (they can be independent
    # of the paper — e.g. missing DPI — and stay true even if the Z9 is down)
    messages += file_messages

    return PrintPreview(
        geometry=geometry,
        can_print=not pm.has_errors(messages),
        blocking_issues=pm.texts(messages, "error"),
        warnings=pm.texts(messages, "warning"),
        messages=messages,
        source={"bits": file_info.bits_per_sample, "xppi": file_info.xdpi,
                "yppi": file_info.ydpi, "unit": file_info.resolution_unit,
                "kind": file_info.kind},
        file_icc_name=file_info.icc_name,
        file_icc_md5=file_info.icc_md5,
        paper_icc_name=paper_icc.name,
        paper_icc_md5=paper_icc.md5,
        icc_match=icc_match,
        icc_match_reason=icc_reason,
        icc_match_reason_code=pm.icc_reason_code(icc_reason),
        pcl3gui=pcl3gui_info,
        pdf=pdf_info,
        copies=copies_info,
    )


def pdf_resources_preview(source, job=None) -> tuple[list, Optional[dict]]:
    """Messages and facts of the PDF path's resources for a TIFF, before any print: the
    estimate from the header (lib ``pdf_resources``) against what this computer has now, for
    a job built in the working storage. The print does the same assessment again, at the go.
    With the lib ``job`` (printer and geometry known), the PDF page beyond 200 inches; and the
    image stream's estimate beyond 2^31 − 1: unverified on the Z9, technical details only."""
    from lib.z9_client import host_resources, pdf_resources
    from lib.z9_client.printing import PJL_PER_MM, pdf_page_mm, pjl_geometry
    from webapp.backend.services import work_storage
    try:
        cost = pdf_resources.estimate(source)
        folder = work_storage.jobs_dir()
        mem, free = host_resources.memory(), host_resources.free_space(folder)
        in_memory = host_resources.ram_backed(folder)
        found = pdf_resources.assess(cost, folder, memory=mem, free=free, in_memory=in_memory)
        facts = pdf_resources.resources_facts(cost, folder, memory=mem, free=free,
                                              in_memory=in_memory)
        if job is not None:
            found.append(pdf_resources.page_finding(
                *pdf_page_mm(job), pjl_length_mm=pjl_geometry(job)["paperlength"] / PJL_PER_MM))
        found.append(pdf_resources.stream_finding(cost.stream_estimate_bytes,
                                                  cost.pdf_pixel_bytes, measured=False))
        found = [f for f in found if f is not None]
    except Exception as e:  # noqa: BLE001 — an estimate never breaks the preview
        logger.info("PDF resources not estimated for %s (%s: %s)", source, type(e).__name__, e)
        return [], None
    return [pm.msg(f.code, f.text, **f.params) for f in found], facts


# ═════════════════════════════════════════════════════════════════════════
# POST /api/print          — starts a job, returns a job_id
# GET  /api/print/{job_id} — full state (for polling as an SSE alternative)
# GET  /api/print/{job_id}/events — SSE stream of events
# ═════════════════════════════════════════════════════════════════════════


@router.get("/quantization")
def quantization_methods(full: bool = False) -> dict:
    """PCL3GUI 16 -> 8-bit methods: availability in this installation and self-test.

    Read-only (about a millisecond). Declared before ``/{job_id}`` so it is not taken for a
    job id. Used by the packaging checks to prove the native kernel is bundled and gives the
    recorded bytes on the platform.
    """
    from lib.z9_client import quantize
    out = {"default": quantize.DEFAULT_METHOD, "methods": quantize.selftest(full=full)}
    if full:
        out["installation"] = quantize.installation()
    return out


@router.get("/raster-selftest")
def raster_selftest() -> dict:
    """PCL3GUI raster path self-test: one small PRN per combination a Z9 printed besides
    600 ppi (300 ppi; 600 and 1200 ppi with Max Detail), and one roll job of the Z9 base
    model (600 ppi with Max Detail, generated, not qualified), built, decoded and checked
    against the recorded bytes and page (``pcl3gui.selftest``). Read-only, offline, a few
    milliseconds; declared before ``/{job_id}``. Used by the packaging checks.
    """
    from lib.z9_client import pcl3gui
    from webapp.backend.services import work_storage
    work = work_storage.tmp_dir()
    return pcl3gui.selftest(work_dir=work if work.is_dir() else None)


@router.post("", response_model=StartPrintResponse, status_code=202)
async def start_print(
    body: StartPrintRequest,
    request: Request,
    store: JobStore = Depends(get_job_store),
    z9: Optional[Z9Client] = Depends(get_z9),
) -> StartPrintResponse:
    """Start a print job. Returns immediately (worker in background)."""
    from webapp.backend.services import printer_activity
    # Never during a SOL session (measurement) or a restart of the printer by freeglaz.
    in_the_way = printer_activity.conflict([printer_activity.MEASUREMENT, printer_activity.RESTART])
    if in_the_way:
        raise HTTPException(409, detail=in_the_way)
    if file_storage.get_source(body.file_id) is None:
        raise HTTPException(404, detail="unknown file_id")

    job_id = str(uuid.uuid4())
    state = store.create(job_id, body.file_id, body.params)
    timing = getattr(request.app.state, "mock_timing", None)
    use_mock = getattr(request.app.state, "use_mock_print", False) or z9 is None
    control = None
    if not use_mock:
        from lib.z9_client.printing import PrintControl
        control = PrintControl()
        store.attach_control(job_id, control)

    async def _runner() -> None:
        with printer_activity.claimed(printer_activity.PRINT):
            await _job()

    async def _job() -> None:
        try:
            if use_mock:
                await run_mock_job(
                    body.file_id, body.params,
                    sink=lambda e: store.publish(job_id, e),
                    timing=timing,
                )
            else:
                await run_real_job(
                    body.file_id, body.params,
                    sink=lambda e: store.publish(job_id, e),
                    z9=z9,
                    capabilities_cache=request.app.state.capabilities_cache,
                    control=control,
                )
        except asyncio.CancelledError:
            current = store.get(job_id)
            store.publish(job_id, JobEvent(
                timestamp=datetime.now(timezone.utc),
                stage=JobStage.CANCELLED,
                progress=current.progress if current else 0,
                message="Job cancelled",
            ))
            raise
        except Exception as e:  # noqa: BLE001 — safety net, run_real_job already catches
            logger.exception("Job %s failed", job_id)
            store.set_error(job_id, "INTERNAL", str(e))
            current = store.get(job_id)
            store.publish(job_id, JobEvent(
                timestamp=datetime.now(timezone.utc),
                stage=JobStage.ERROR,
                progress=current.progress if current else 0,
                message=str(e),
                data={"code": "INTERNAL"},
            ))

    store.attach_task(job_id, asyncio.create_task(_runner()))
    return StartPrintResponse(job_id=job_id, status=state.status)


@router.get("/{job_id}", response_model=PrintJobState)
def get_print_job(
    job_id: str = Path(..., pattern=_UUID4_REGEX),
    store: JobStore = Depends(get_job_store),
) -> PrintJobState:
    state = store.get(job_id)
    if state is None:
        raise HTTPException(404, detail="unknown job_id")
    return state


@router.post("/{job_id}/cancel", status_code=202)
def cancel_print_job(
    request: Request,
    job_id: str = Path(..., pattern=_UUID4_REGEX),
    store: JobStore = Depends(get_job_store),
) -> dict:
    """Cancel a running job on the webapp worker side.

    Branches depending on the worker state and the Z9 activity:

    1. **Non-terminal real worker, before transmission**: the job's
       ``PrintControl`` accepts the cancellation; the worker thread stops at its
       next check, nothing reaches the printer, and the worker publishes
       ``CANCELLED`` once it has actually stopped. 202 ``cancelling``.

    1b. **Non-terminal real worker, transmission begun**: ``PrintControl``
       refuses (the check and the start of transmission share one lock, so there is
       no race). 409 ``transmission_in_progress``: the job is not interrupted, it
       is never resent, and once the Z9 has it, it is cancelled from the job queue
       or the front panel. Never reported as cancelled while it is being sent.

    1c. **Mock worker** (no control): ``Task.cancel()`` as before.

    2. **Worker finished DONE** (PRN sent) **but Z9 active** (Processing
       / Drying / etc.): 409 ``post_send_no_remote_cancel``, inviting the user to
       cancel it from the job queue (``/api/jobs/{uuid}/cancel``) or the front
       panel.

    3. **Everything terminal and Z9 idle** (already cancelled / failed /
       done idle): silent 200, the UI can clean up its jobId.
    """
    state = store.get(job_id)
    if state is None:
        raise HTTPException(404, detail="unknown job_id")

    z9_sub = getattr(request.app.state, "z9_status_subscriber", None)
    activity = "NoActivity"
    if z9_sub is not None:
        try:
            activity = z9_sub.current_snapshot().get("activity_name", "NoActivity")
        except Exception:  # noqa: BLE001 — defensive, we fall back to assumed Idle
            activity = "NoActivity"
    z9_busy = activity != "NoActivity"

    terminal = state.status in (JobStage.DONE, JobStage.ERROR, JobStage.CANCELLED)
    if terminal:
        if state.status == JobStage.DONE and z9_busy:
            # Case 2 — worker finished, Z9 still printing. No LEDM cancel available.
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "post_send_no_remote_cancel",
                    "message": (
                        "The Z9 has received the print and is working on it. "
                        "Cancel it from the job queue or from the printer "
                        "front panel."
                    ),
                    "z9_activity": activity,
                },
            )
        # Case 3 — everything is already quiet, silent OK
        return {"ok": True, "already_terminal": True, "status": state.status.value}

    control = store.get_control(job_id)
    if control is not None:
        if control.cancel():
            # Case 1 — accepted before transmission: the worker publishes
            # CANCELLED when its thread has stopped. Nothing is sent.
            return {"ok": True, "status": "cancelling"}
        # Case 1b — transmission has begun: refuse, never claim a cancellation.
        raise HTTPException(
            status_code=409,
            detail={
                "code": "transmission_in_progress",
                "message": (
                    "The job is being sent to the Z9 and can no longer be cancelled "
                    "from here. It will not be resent. Once the Z9 has received it, "
                    "cancel it from the job queue or from the printer front panel."
                ),
            },
        )
    # Case 1c — mock worker: cancel the task. The CANCELLED event is published
    # asynchronously by the _runner handler.
    cancelled = store.cancel_job(job_id)
    return {"ok": cancelled, "status": "cancelling"}


@router.get("/{job_id}/events")
async def stream_print_events(
    job_id: str = Path(..., pattern=_UUID4_REGEX),
    store: JobStore = Depends(get_job_store),
) -> EventSourceResponse:
    """SSE stream of a job's events. Replays the history then switches to live."""
    if store.get(job_id) is None:
        raise HTTPException(404, detail="unknown job_id")

    async def _gen():
        async for evt in store.stream_events(job_id):
            yield {
                "event": _EVENT_NAME_BY_STAGE.get(evt.stage, "stage"),
                "data": evt.model_dump_json(),
            }

    return EventSourceResponse(_gen())
