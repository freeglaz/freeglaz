# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Convert routes — DeviceLink conversion (JALON 1 socle).

Upstream, separate, bypassable stage: converts a dropped image (source space,
read from its embedded ICC) toward the loaded paper's device via an Argyll
DeviceLink (``collink -G`` + ``cctiff``), and writes a device TIFF to disk.

- SOURCE profile = the image's EMBEDDED ICC (detection, not a frozen working
  space). Absent → the conversion is refused (never assume a default space).
- DEST profile = the LOADED paper's resident characterization, resolved by the
  SAME primitive the print path uses (``fetch_resident_icc(paper, GE)``). No
  selector, no user-chosen dest.
- The PRINT module is untouched: this only produces a device file on disk.
"""
import logging
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from lib.z9_client import devicelink
from lib.z9_client.exceptions import Z9Error
from lib.z9_client.inspect import HpProprietaryDecoder, analyze_trc
from lib.z9_client.printing import fetch_resident_icc
from webapp.backend.routes.status import build_loaded_paper, get_z9
from webapp.backend.services import convert_jobs, file_storage, luminance_priority
from webapp.backend.services.convert_jobs import ConvertFailure

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/convert", tags=["convert"])

# collink GAMUT INTENTS (characterised on the Canson témoin; see the campaign
# reports). Vocabulary: "gamut intent" / "intent", NOT "strategy" (that word is
# lib.z9_client.strategies = colprof profiling presets, an unrelated notion). The
# four NATIVE intents are collink gamut-mapping intents (collink -G -i<intent>);
# "luminance_priority" is the freeglaz custom radial-chroma abstract (collink -s
# -ir -p, τ-controlled — NOT a -G intent). DEFAULT = "relative" == the previous
# Convert behaviour (-G -ir) → strictly non-regressive.
_NATIVE_INTENT = convert_jobs.NATIVE_INTENT
# r  : -G -ir  white-point matched (current default)
# la : -G -ila deep-shadow separation; lightens saturates
# p  : -G -ip  3-D perceptual compression
# lp : -G -ilp lightness-preserving perceptual
_CUSTOM_INTENT = convert_jobs.CUSTOM_INTENT   # -s -ir -p <abstract τ> : preserves saturated luminance
_BPC_INTENT = convert_jobs.BPC_INTENT         # -s -ir -p <abstract_bpc> : Relative + black point
                                              # compensation (freeglaz abstract; NO -G; no parameter)
_ABSTRACT_INTENTS = convert_jobs.ABSTRACT_INTENTS   # both insert an abstract via -s -ir -p


class ConvertBody(BaseModel):
    file_id: str = Field(..., min_length=1)
    gamut_intent: str = "relative"     # relative | luminance_matched | perceptual |
                                       # luminance_preserving | luminance_priority | relative_bpc
    tau: float = Field(1.0, ge=luminance_priority.TAU_MIN, le=luminance_priority.TAU_MAX)
                                       # luminance_priority only: 0.5 (protect luminance) → 2.0 (keep chroma)
    quality: str = "h"                 # l | m | h | u
    gloss_enhancer: str                # GE state selecting the paper's resident (same vocab as print)
    image_aware: bool = False          # image-aware axis (native -G strategies only): map the image's
                                       # OWN occupied gamut (tiffgamut) instead of the full source gamut
    dest_viewcond: str = "default"     # destination CIECAM02 viewing conditions (collink -d, native only):
                                       # default | pp | pc | pe | pm (print presets only)


# Convert v1 contract (documented, not accidental): the Argyll engine supports
# mft1/mft2 LUTs (incl. under a v4 header — Z9-native and freeglaz-built) and
# does NOT support mAB/mBA (true v4 lutAToBType, i1Profiler output). We refuse
# mAB/mBA CLEANLY here, BEFORE any Argyll call, so no cryptic Argyll error leaks.
# This gate is Convert-scoped only — it never touches the Print path.
def _reject_unsupported_lut(icc: bytes, which: str) -> None:
    status = devicelink.convert_lut_support(icc)
    if status in ("UNSUPPORTED_MAB_MBA", "NO_USABLE_TRANSFORM"):
        raise ConvertFailure(
            "unsupported_lut",
            "Profile not supported by the Convert module. This profile uses ICC mAB/mBA "
            "tables, which the Argyll conversion engine currently used by freeglaz does not "
            "support. Convert accepts profiles using mft1/mft2 tables.",
            status=422, which=which, lut_status=status)


def _check_request(body: "ConvertBody"):
    """The checks that need no printer, before anything runs: the intent, the file, its
    embedded profile and its tables. Returns (source TIFF, source profile)."""
    if body.gamut_intent not in _NATIVE_INTENT and body.gamut_intent not in _ABSTRACT_INTENTS:
        raise ConvertFailure(
            "unknown_gamut_intent",
            f"unknown gamut intent {body.gamut_intent!r}; "
            f"expected {sorted([*_NATIVE_INTENT, *_ABSTRACT_INTENTS])}",
            status=422, gamut_intent=body.gamut_intent)
    src_tiff = file_storage.get_source(body.file_id)
    if src_tiff is None:
        raise ConvertFailure("file_not_found", "file not found", status=404)
    src_icc = devicelink.extract_embedded_icc(src_tiff)
    if src_icc is None:
        raise ConvertFailure("no_source_profile",
                             "The image carries no embedded ICC profile — cannot convert "
                             "(no source space to read).", status=400)
    _reject_unsupported_lut(src_icc, "source")   # clean refusal BEFORE any Argyll call
    return src_tiff, src_icc


def _resolve_destination(body: "ConvertBody", request: Request, z9):
    """DEST = the loaded paper's resident, via the SAME primitive as print. Returns
    (loaded paper, resident profile bytes)."""
    if z9 is None:
        raise ConvertFailure("z9_not_configured", "Z9 not configured", status=409)
    try:
        dashboard = z9.device.status()
        loaded = build_loaded_paper(z9, dashboard, request.app.state.capabilities_cache)
    except Z9Error as e:
        logger.warning("Convert: Z9 unreachable: %s", e)
        raise ConvertFailure("z9_unreachable", f"Z9 unreachable: {e}", status=502) from e
    if loaded is None:
        raise ConvertFailure("no_paper", "No paper loaded in the Z9", status=409)
    if body.gloss_enhancer == "FULLPAGE" and loaded.gloss_enhancer_capability != "supported":
        # The print rule (printing.gloss_refusal): GE ON is printed only on a paper the
        # printer confirms capable, so on another paper only its OFF resident can be
        # matched by a print. Refused rather than converted toward another slot. A capability
        # that could not be read is said as such, never as an incompatibility.
        if loaded.gloss_enhancer_capability == "unsupported":
            raise ConvertFailure("gloss_not_supported",
                                 "This paper does not support the Gloss Enhancer", status=409)
        raise ConvertFailure("gloss_unverified",
                             "The Gloss Enhancer could not be verified for this paper (the "
                             "printer did not answer)", status=409)
    try:
        dest_icc = fetch_resident_icc(z9, loaded.id, body.gloss_enhancer)
    except Z9Error as e:
        logger.warning("Convert: cannot read the loaded paper resident: %s", e)
        raise ConvertFailure("resident_unreadable",
                             f"cannot read the loaded paper resident: {e}", status=502) from e
    _reject_unsupported_lut(dest_icc, "destination")   # clean refusal BEFORE any Argyll call
    return loaded, dest_icc


def _http_error(e: ConvertFailure) -> HTTPException:
    return HTTPException(e.status, detail={"code": e.code, "message": str(e), **e.params})


def _source_profile_summary(icc_bytes: bytes) -> dict:
    """Space + TRC summary of an embedded profile (assembles existing bricks)."""
    header = HpProprietaryDecoder.extract_header(icc_bytes)
    tags = HpProprietaryDecoder.parse_icc_tags(icc_bytes)
    trc = analyze_trc(icc_bytes, tags)
    return {
        "has_profile": True,
        "color_space": header.get("color_space"),
        "pcs": header.get("pcs"),
        "trc": trc,
    }


@router.get("/source-info")
def convert_source_info(file_id: str = Query(..., min_length=1)) -> dict:
    """Detected space + TRC of the dropped image's embedded ICC (Étape 2).

    ``has_profile=false`` if the image carries no embedded profile → the UI must
    tell the user the source cannot be converted (detection, not figeage).
    """
    src = file_storage.get_source(file_id)
    if src is None:
        raise HTTPException(404, detail="file not found")
    icc = devicelink.extract_embedded_icc(src)
    if icc is None:
        return {"has_profile": False}
    return _source_profile_summary(icc)


@router.post("")
def convert(body: ConvertBody, request: Request,
            z9=Depends(get_z9)) -> FileResponse:
    """Convert the dropped image to the loaded paper's device via a DeviceLink,
    write the device TIFF to disk, and return it as a download. Synchronous; the
    interface runs the same conversion as a job (``POST /api/convert/jobs``).

    Errors (``detail.code``): 404 (file), 400 (no source profile), 422 (intent, tables),
    409 (no printer, no paper loaded), 502 (printer unreachable, resident unreadable),
    503 (collink/cctiff not installed), 507 (disk), 500 (conversion failed).
    """
    try:
        src_tiff, src_icc = _check_request(body)
        loaded, dest_icc = _resolve_destination(body, request, z9)
        stored, download = convert_jobs.output_name(body.gamut_intent, body.tau, body.quality,
                                                    body.image_aware, body.dest_viewcond)
        dev_tiff = file_storage.get_storage(body.file_id) / stored
        facts = convert_jobs.convert(
            gamut_intent=body.gamut_intent, tau=body.tau, quality=body.quality,
            image_aware=body.image_aware, dest_viewcond=body.dest_viewcond,
            src_tiff=src_tiff, src_icc=src_icc, dest_icc=dest_icc, out_tiff=dev_tiff)
    except ConvertFailure as e:
        raise _http_error(e) from e
    # Full command in the job trace (doctrine: total traceability). Profile args
    # are the ephemeral normalized copies (shown as source/dest/link.icc); the paper
    # id + GE identify the live resident that was fetched.
    logger.info("Convert: %s → device | gamut_intent=%s | %s | cctiff -e paper.icc "
                "(GE=%s, paper=%s, out=%s)",
                body.file_id, body.gamut_intent, facts["command"],
                body.gloss_enhancer, loaded.id, dev_tiff.name)
    return FileResponse(str(dev_tiff), media_type="image/tiff", filename=download)


# ═════════════════════════════════════════════════════════════════════════
# The same conversion as a job: steps, measured progress where there is one,
# cancellation (services/convert_jobs.py).
# ═════════════════════════════════════════════════════════════════════════

@router.post("/jobs", status_code=202)
def start_convert_job(body: ConvertBody, request: Request, z9=Depends(get_z9)) -> dict:
    """Start a conversion. The checks that need no printer answer at once (same codes
    as ``POST /api/convert``); the rest is the job's (``GET /api/convert/jobs/{id}``)."""
    try:
        src_tiff, src_icc = _check_request(body)
    except ConvertFailure as e:
        raise _http_error(e) from e
    stored, download = convert_jobs.output_name(body.gamut_intent, body.tau, body.quality,
                                                body.image_aware, body.dest_viewcond)
    # The converted TIFF becomes a stored file of its own (note 198, P8), next to nothing
    # else: its folder is created now and removed if the conversion does not complete.
    original = file_storage.get_original_name(body.file_id) or src_tiff.name
    new_id, new_dir = file_storage.new_storage()
    dev_tiff = new_dir / "source.tif"

    def work(control: convert_jobs.Control) -> dict:
        try:
            control.step_to("profiles")
            loaded, dest_icc = _resolve_destination(body, request, z9)
            facts = convert_jobs.convert(
                gamut_intent=body.gamut_intent, tau=body.tau, quality=body.quality,
                image_aware=body.image_aware, dest_viewcond=body.dest_viewcond,
                src_tiff=src_tiff, src_icc=src_icc, dest_icc=dest_icc, out_tiff=dev_tiff,
                control=control)
            control.step_to("register")
            provenance = _provenance(body, original, loaded, dest_icc, stored)
            file_storage.save_original_name(new_dir, original)
            file_storage.save_provenance(new_dir, provenance)
        except BaseException:
            file_storage.discard(new_id)     # nothing half-made stays behind
            raise
        logger.info("Convert job: %s → %s | gamut_intent=%s | %s | cctiff -e paper.icc "
                    "(GE=%s, paper=%s, technical name %s)", body.file_id, new_id,
                    body.gamut_intent, facts["command"], body.gloss_enhancer, loaded.id, stored)
        # The original document's name goes on: Print shows it and the PJL JOB NAME is
        # built from it, in its usual format. No server path is returned.
        return {"file_id": new_id, "name": original,
                "download_name": _download_name(original, download),
                "provenance": provenance}

    job = convert_jobs.store().start(
        convert_jobs.steps_for(body.gamut_intent, body.image_aware, register=True), work)
    _JOB_FILES[job.id] = dev_tiff
    return job.snapshot()


def _download_name(original: str, technical: str) -> str:
    """Name offered to save a converted file: the document's name with the conversion's
    tags (``Portrait_relative_ia.tif``) instead of the technical ``converted_…``."""
    stem = re.sub(r"[\\/\x00-\x1f]", "_", Path(original).stem).strip() or "image"
    return stem + technical[len("converted"):]


def _provenance(body: "ConvertBody", original: str, loaded, dest_icc: bytes,
                technical_name: str) -> dict:
    """Where a converted file comes from: the source document, the intent and its
    parameters, the paper and the profile it was converted to."""
    from datetime import datetime, timezone
    from webapp.backend.services.file_inspector import _extract_icc_description
    abstract = body.gamut_intent in _ABSTRACT_INTENTS
    out = {
        "kind": "icc_conversion",
        "source": {"file_id": body.file_id, "name": original},
        "gamut_intent": body.gamut_intent,
        "quality": body.quality,
        "gloss_enhancer": body.gloss_enhancer,
        "paper": {"id": loaded.id, "name": loaded.name},
        "destination_profile": _extract_icc_description(dest_icc) or None,
        "technical_name": technical_name,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if body.gamut_intent == _CUSTOM_INTENT:
        out["tau"] = body.tau
    if not abstract:
        out["image_aware"] = body.image_aware
        out["dest_viewcond"] = body.dest_viewcond
    return out


# job id -> its device TIFF (never sent to the interface: no server path leaves here)
_JOB_FILES: dict = {}


def _job_or_404(job_id: str):
    job = convert_jobs.store().get(job_id)
    if job is None:
        raise HTTPException(404, detail={"code": "unknown_job", "message": "unknown job"})
    return job


@router.get("/jobs/{job_id}")
def get_convert_job(job_id: str) -> dict:
    return _job_or_404(job_id).snapshot()


@router.post("/jobs/{job_id}/cancel", status_code=202)
def cancel_convert_job(job_id: str) -> dict:
    """Ask the job to stop; it reads ``cancelled`` once its process has exited and its
    partial files are removed."""
    _job_or_404(job_id)
    return convert_jobs.store().cancel(job_id).snapshot()


@router.get("/jobs/{job_id}/file")
def get_convert_job_file(job_id: str) -> FileResponse:
    """The device TIFF of a finished job, as a download."""
    job = _job_or_404(job_id)
    path = _JOB_FILES.get(job_id)
    if job.status != "done" or path is None or not path.exists():
        raise HTTPException(409, detail={"code": "not_ready", "message": "no converted file"})
    return FileResponse(str(path), media_type="image/tiff",
                        filename=job.result["download_name"])
