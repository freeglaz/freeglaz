# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""ICC conversion of the Convert tab, as a job followed by the interface (note 198, P7).

The conversion itself is unchanged: the same ArgyllCMS commands with the same arguments
as before (``tiffgamut``, ``collink``, ``cctiff``; pinned by test_convert_jobs against
the lib functions), the same intents, the same normalised profiles. What changes is how
it runs:

- each tool runs in its own process group, read as it writes; a cancellation stops the
  group (SIGTERM, then SIGKILL) and is reported only once the process has exited and the
  partial files are gone;
- the device TIFF is written under a temporary name and renamed only when complete, so
  an incomplete TIFF is never published; the source file is never written to;
- every job has its own temporary folder in the working storage, removed at the end;
- the steps are named; the only measured progress is the filling of the link table,
  which ``collink -v`` prints as a percentage (it covers that phase only, not the
  gamut mapping before it, which measures nothing). Read through a pipe, collink's text
  is block-buffered while each percentage is flushed as it is reached: the measured step
  begins with the first percentage, never with the buffered "Filling in Lut table" line.
  ``tiffgamut`` and ``cctiff`` print no progress: their steps are indeterminate, and the
  size of the TIFF being written is not taken for the progress of the computation;
- failures have a code the interface translates; the tools' raw output goes to the log.

The synchronous ``POST /api/convert`` runs the same pipeline without a job.
"""
from __future__ import annotations

import logging
import os
import re
import selectors
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from lib.z9_client import devicelink
from lib.z9_client.argyll import ArgyllNotFound, resolve_argyll_binary

logger = logging.getLogger(__name__)

# collink gamut intents (routes/convert.py keeps the descriptions).
NATIVE_INTENT = {
    "relative": "r",
    "luminance_matched": "la",
    "perceptual": "p",
    "luminance_preserving": "lp",
}
CUSTOM_INTENT = "luminance_priority"
BPC_INTENT = "relative_bpc"
ABSTRACT_INTENTS = (CUSTOM_INTENT, BPC_INTENT)

TOOL_TIMEOUT_S = 600          # as the lib functions
KILL_GRACE_S = 3.0
# Free space kept beyond the device TIFF when writing it.
OUTPUT_MARGIN_BYTES = 64 * 1024 * 1024
FINISHED_KEEP_S = 3600        # finished jobs kept for the interface, then forgotten

# The steps, in order; a job goes through those its intent needs.
STEPS = ("profiles", "image_gamut", "abstract", "link_prepare", "link_table", "apply", "register")


class ConvertCancelled(Exception):
    """The job was cancelled and has stopped."""


class ConvertFailure(Exception):
    """A conversion that cannot be done or failed: ``code`` and ``params`` for the
    interface, ``status`` for the synchronous route, the message for the log."""

    def __init__(self, code: str, message: str, status: int = 500, **params):
        super().__init__(message)
        self.code = code
        self.status = status
        self.params = {k: v for k, v in params.items() if v is not None}


# --------------------------------------------------------------------------- control

class Control:
    """Where a running conversion is and whether it must stop. The no-job control of the
    synchronous route never stops and reports nothing."""

    def __init__(self, on_change: Optional[Callable[[], None]] = None):
        self.cancel_event = threading.Event()
        self.step: Optional[str] = None
        self.fraction: Optional[float] = None
        self._on_change = on_change

    def step_to(self, step: str, fraction: Optional[float] = None) -> None:
        self.check()
        self.step, self.fraction = step, fraction
        if self._on_change:
            self._on_change()

    def measured(self, fraction: float) -> None:
        self.fraction = max(0.0, min(1.0, fraction))
        if self._on_change:
            self._on_change()

    def check(self) -> None:
        if self.cancel_event.is_set():
            raise ConvertCancelled()


def _kill_group(proc: subprocess.Popen) -> None:
    """Stop a tool and its descendants (its own process group), and wait for it."""
    for sig, wait in ((signal.SIGTERM, KILL_GRACE_S), (signal.SIGKILL, KILL_GRACE_S)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            break
        try:
            proc.wait(timeout=wait)
            break
        except subprocess.TimeoutExpired:
            continue
    try:
        proc.wait(timeout=KILL_GRACE_S)
    except subprocess.TimeoutExpired:      # pragma: no cover — SIGKILL always ends it
        logger.error("Convert: process %s did not stop", proc.pid)


_PIECE = re.compile(r"[\r\n]")


def run_tool(argv: list, control: Control, *, on_text: Optional[Callable[[str], None]] = None,
             timeout: float = TOOL_TIMEOUT_S) -> tuple[int, str, str]:
    """Run one ArgyllCMS tool in its own process group, reading its output as it comes
    (pieces split on CR and LF: ``collink -v`` rewrites its percentage with CR). Stops it
    on cancellation or timeout. Returns (code, stdout, stderr)."""
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=True)
    out, err = bytearray(), bytearray()
    pending = ""
    deadline = time.monotonic() + timeout
    sel = selectors.DefaultSelector()
    sel.register(proc.stdout, selectors.EVENT_READ, out)
    sel.register(proc.stderr, selectors.EVENT_READ, err)
    try:
        open_streams = 2
        while open_streams:
            if control.cancel_event.is_set():
                _kill_group(proc)
                raise ConvertCancelled()
            if time.monotonic() > deadline:
                _kill_group(proc)
                raise RuntimeError(f"{Path(argv[0]).name} timed out after {timeout:.0f}s")
            for key, _ in sel.select(timeout=0.2):
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    sel.unregister(key.fileobj)
                    open_streams -= 1
                    continue
                key.data.extend(chunk)
                if key.data is out and on_text is not None:
                    pending += chunk.decode("utf-8", "replace")
                    *pieces, pending = _PIECE.split(pending)
                    for piece in pieces:
                        on_text(piece)
        if on_text is not None and pending:
            on_text(pending)
        while True:
            if control.cancel_event.is_set():
                _kill_group(proc)
                raise ConvertCancelled()
            try:
                code = proc.wait(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                if time.monotonic() > deadline:
                    _kill_group(proc)
                    raise RuntimeError(f"{Path(argv[0]).name} timed out after {timeout:.0f}s")
    finally:
        sel.close()
        if proc.poll() is None:
            _kill_group(proc)
        proc.stdout.close()
        proc.stderr.close()
    return code, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _tool(argv: list, control: Control, failure: str, produced: Path, *,
          on_text=None) -> None:
    """Run a tool; a non-zero code or a missing output is a ``failure`` (its output to
    the log, never to the interface)."""
    name = Path(argv[0]).name
    try:
        code, out, err = run_tool(argv, control, on_text=on_text)
    except RuntimeError as e:                 # timed out: stopped, said as this tool's failure
        logger.warning("Convert: %s", e)
        raise ConvertFailure(failure, str(e), tool=name, timed_out=True) from e
    if code != 0:
        logger.warning("Convert: %s failed (code %s): %s", name, code,
                       (err or out).strip()[-2000:])
        raise ConvertFailure(failure, f"{name} failed (code {code}): "
                                      f"{(err or out).strip()[:500]}", tool=name, exit_code=code)
    if not produced.exists():
        raise ConvertFailure(failure, f"{name} returned 0 but produced no {produced.name}",
                             tool=name)


# --------------------------------------------------------------------------- argv

def tiffgamut_argv(binary: str, source_icc: Path, tiff: Path, out_gam: Path) -> list:
    """As ``lib.z9_client.tiffgamut.run_tiffgamut``."""
    return [binary, "-pj", "-O", str(out_gam), str(source_icc), str(tiff)]


def collink_abstract_argv(binary: str, source_icc: Path, dest_icc: Path, abstract: Path,
                          out_link: Path) -> list:
    """As ``services.luminance_priority.build_link``."""
    return [binary, "-v", "-qh", "-s", "-ir", "-p", str(abstract),
            str(source_icc), str(dest_icc), str(out_link)]


def cctiff_argv(binary: str, link: Path, in_tiff: Path, out_tiff: Path, embed: Path) -> list:
    """As ``lib.z9_client.devicelink.apply_cctiff(..., embed_icc=embed, uncompressed=True)``."""
    return [binary, "-N", "-e", str(embed), str(link), str(in_tiff), str(out_tiff)]


def output_name(gamut_intent: str, tau: float, quality: str, image_aware: bool,
                dest_viewcond: str) -> tuple[str, str]:
    """(stored name, suggested download name) of the device TIFF, as before: the intent,
    τ for the luminance-priority one, the quality, image-aware and viewing conditions."""
    if gamut_intent in ABSTRACT_INTENTS:
        tag = f"_tau{tau}" if gamut_intent == CUSTOM_INTENT else ""
        ia_tag = vc_tag = ""
    else:
        tag = ""
        ia_tag = "_ia" if image_aware else ""
        vc_tag = f"_{dest_viewcond}" if dest_viewcond not in ("default", "", None) else ""
    return (f"converted_{gamut_intent}{tag}_{quality}{ia_tag}{vc_tag}.tif",
            f"converted_{gamut_intent}{tag}{ia_tag}{vc_tag}.tif")


def full_command(gamut_intent: str, tau: float, quality: str, image_aware: bool,
                 dest_viewcond: str, bpc_lmin=None) -> str:
    """The collink command for the job trace (profiles shown by role)."""
    if gamut_intent == BPC_INTENT:
        return (f"collink -v -qh -s -ir -p <abstract_bpc Lmin={bpc_lmin}> "
                "source.icc dest.icc link.icc")
    if gamut_intent == CUSTOM_INTENT:
        return f"collink -v -qh -s -ir -p <abstract τ={tau}> source.icc dest.icc link.icc"
    gam = " <image.gam>" if image_aware else ""
    vc = f" -d {dest_viewcond}" if dest_viewcond not in ("default", "", None) else ""
    return (f"collink -v -q{quality} -G{gam} -i{NATIVE_INTENT[gamut_intent]}{vc} "
            "source.icc dest.icc link.icc")


# --------------------------------------------------------------------------- pipeline

def steps_for(gamut_intent: str, image_aware: bool, register: bool = False) -> list:
    """The steps a conversion goes through."""
    out = ["profiles"]
    if gamut_intent in ABSTRACT_INTENTS:
        out.append("abstract")
    elif image_aware:
        out.append("image_gamut")
    out += ["link_prepare", "link_table", "apply"]
    if register:
        out.append("register")
    return out


def _tmp_parent() -> Optional[str]:
    from webapp.backend.services import work_storage
    d = work_storage.tmp_dir()
    return str(d) if d.is_dir() else None


def estimated_output_bytes(tiff: Path) -> int:
    """Size of the uncompressed device TIFF: as many pixels, channels and bits as the
    source (cctiff keeps them), plus the embedded profile and headers."""
    from lib.z9_client.pcl3gui import TiffRaster
    with TiffRaster(tiff) as raster:
        ri = raster.info
    return ri.width * ri.height * ri.samples * max(ri.bits, 8) // 8 + 4 * 1024 * 1024


def check_space(directory: Path, need: int) -> None:
    free = shutil.disk_usage(directory).free
    if free < need + OUTPUT_MARGIN_BYTES:
        raise ConvertFailure("disk_insufficient",
                             f"Not enough disk space to write the converted file: about "
                             f"{need / 1e9:.2f} GB needed, {free / 1e9:.2f} GB free",
                             status=507, need_bytes=need, free_bytes=free)


def convert(*, gamut_intent: str, tau: float, quality: str, image_aware: bool,
            dest_viewcond: str, src_tiff: Path, src_icc: bytes, dest_icc: bytes,
            out_tiff: Path, control: Optional[Control] = None) -> dict:
    """Convert ``src_tiff`` to the device of ``dest_icc`` into ``out_tiff``, written under
    a temporary name and renamed when complete. Returns facts for the job trace."""
    from webapp.backend.services import luminance_priority
    from lib.z9_client import tiffgamut  # noqa: F401 — documents where the argv comes from
    c = control or Control()
    partial = out_tiff.with_name(f".converting_{uuid.uuid4().hex}.tif")
    facts: dict = {}
    try:
        collink = resolve_argyll_binary("collink")
        cctiff = resolve_argyll_binary("cctiff")
        with tempfile.TemporaryDirectory(prefix="freeglaz_convert_", dir=_tmp_parent()) as tmp:
            tmp = Path(tmp)
            # Normalize both profiles before collink: strip the v4 mluc TEXT tags (collink
            # crashes copying them) + relabel the header v2.4. Colorimetry untouched.
            (tmp / "source.icc").write_bytes(devicelink.normalize_icc_for_argyll(src_icc))
            (tmp / "dest.icc").write_bytes(devicelink.normalize_icc_for_argyll(dest_icc))
            # The device output is tagged with the ORIGINAL resident (cctiff -e: pixels intact).
            (tmp / "paper.icc").write_bytes(dest_icc)
            link = tmp / "link.icc"

            seen = {"filling": False}

            def on_collink(text: str) -> None:
                # Through a pipe, collink's text is block-buffered: "Filling in Lut table" can
                # arrive while the gamut mapping still runs. Its percentages are flushed one by
                # one, as the table fills: the measured step starts with the first of them.
                if "Filling in Lut table" in text:
                    seen["filling"] = True
                    return
                m = re.fullmatch(r"\s*(\d{1,3})%\s*", text)
                if m and seen["filling"]:
                    if c.step != "link_table":
                        c.step_to("link_table", int(m.group(1)) / 100)
                    else:
                        c.measured(int(m.group(1)) / 100)

            if gamut_intent in ABSTRACT_INTENTS:
                c.step_to("abstract")
                try:
                    if gamut_intent == BPC_INTENT:
                        built = luminance_priority.build_bpc_abstract(tmp / "source.icc",
                                                                      tmp / "dest.icc")
                        facts["bpc_lmin"] = built["l_dst"]
                        luminance_priority.assert_neutral_chroma_clean(built["abstract"])
                        abstract = built["abstract"]
                    else:
                        abstract = luminance_priority.build_luminance_priority_abstract(
                            tmp / "dest.icc", tau)
                        luminance_priority.assert_neutral_abstract(abstract)
                except ArgyllNotFound:
                    raise
                except (ValueError, RuntimeError) as e:
                    logger.warning("Convert: abstract failed: %s", e)
                    raise ConvertFailure("abstract_failed", str(e)) from e
                (tmp / "abstract.icc").write_bytes(abstract)
                c.step_to("link_prepare")
                _tool(collink_abstract_argv(collink, tmp / "source.icc", tmp / "dest.icc",
                                            tmp / "abstract.icc", link),
                      c, "collink_failed", link, on_text=on_collink)
            else:
                image_gam = None
                if image_aware:
                    c.step_to("image_gamut")
                    image_gam = tmp / "image.gam"
                    _tool(tiffgamut_argv(resolve_argyll_binary("tiffgamut"), tmp / "source.icc",
                                         src_tiff, image_gam), c, "tiffgamut_failed", image_gam)
                c.step_to("link_prepare")
                argv = devicelink.build_collink_argv(
                    collink, tmp / "source.icc", tmp / "dest.icc", link,
                    intent=NATIVE_INTENT[gamut_intent], quality=quality,
                    image_gam=image_gam, dest_viewcond=dest_viewcond)
                _tool(argv, c, "collink_failed", link, on_text=on_collink)
            c.step_to("apply")
            check_space(out_tiff.parent, estimated_output_bytes(src_tiff))
            _tool(cctiff_argv(cctiff, link, src_tiff, partial, tmp / "paper.icc"),
                  c, "cctiff_failed", partial)
            c.check()
        os.replace(partial, out_tiff)          # complete: published under its name
    except ArgyllNotFound as e:
        raise ConvertFailure("argyll_conversion_missing",
                             f"DeviceLink conversion needs collink/cctiff: {e}",
                             status=503) from e
    finally:
        partial.unlink(missing_ok=True)
    facts["command"] = full_command(gamut_intent, tau, quality, image_aware, dest_viewcond,
                                    facts.get("bpc_lmin"))
    return facts


# --------------------------------------------------------------------------- jobs

@dataclass
class ConvertJob:
    id: str
    steps: list
    control: Control
    status: str = "running"          # running | cancelling | done | error | cancelled
    started_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    error: Optional[dict] = None
    result: Optional[dict] = None
    thread: Optional[threading.Thread] = None

    def snapshot(self) -> dict:
        now = self.finished_at or time.time()
        c = self.control
        return {
            "job_id": self.id, "status": self.status, "steps": list(self.steps),
            "step": c.step,
            # a fraction only for the step that measures something
            "fraction": c.fraction if c.step == "link_table" else None,
            "elapsed_s": round(now - self.started_at, 1),
            "error": self.error, "result": self.result,
        }


class ConvertJobStore:
    """Running and recently finished conversions, isolated from each other."""

    def __init__(self):
        self._jobs: dict[str, ConvertJob] = {}
        self._lock = threading.Lock()

    def start(self, steps: list, work: Callable[[Control], dict]) -> ConvertJob:
        self._forget_old()
        job = ConvertJob(id=str(uuid.uuid4()), steps=steps, control=Control())

        def runner() -> None:
            try:
                job.result = work(job.control)
                job.status = "done"
            except ConvertCancelled:
                job.status = "cancelled"
            except ConvertFailure as e:
                job.error = {"code": e.code, "params": e.params}
                job.status = "error"
                logger.warning("Convert job %s: %s (%s)", job.id, e.code, e)
            except Exception as e:  # noqa: BLE001 — every failure ends the job, with a code
                logger.exception("Convert job %s failed", job.id)
                job.error = {"code": "internal", "params": {}}
                job.status = "error"
            finally:
                job.finished_at = time.time()

        job.thread = threading.Thread(target=runner, name=f"convert-{job.id[:8]}", daemon=True)
        with self._lock:
            self._jobs[job.id] = job
        job.thread.start()
        return job

    def get(self, job_id: str) -> Optional[ConvertJob]:
        with self._lock:
            return self._jobs.get(job_id)

    def cancel(self, job_id: str) -> Optional[ConvertJob]:
        """Ask a running job to stop. It becomes ``cancelled`` only once its process has
        exited and its partial files are removed (``cancelling`` until then)."""
        job = self.get(job_id)
        if job is not None and job.status == "running":
            job.control.cancel_event.set()
            job.status = "cancelling"
        return job

    def cancel_all(self, wait_s: float = 5.0) -> None:
        """Backend shutdown: stop every conversion, then wait for them."""
        with self._lock:
            jobs = list(self._jobs.values())
        for job in jobs:
            if job.status == "running":
                job.control.cancel_event.set()
                job.status = "cancelling"
        deadline = time.monotonic() + wait_s
        for job in jobs:
            if job.thread is not None:
                job.thread.join(timeout=max(0.0, deadline - time.monotonic()))

    def _forget_old(self) -> None:
        cutoff = time.time() - FINISHED_KEEP_S
        with self._lock:
            for k in [k for k, j in self._jobs.items()
                      if j.finished_at is not None and j.finished_at < cutoff]:
                del self._jobs[k]


_STORE = ConvertJobStore()


def store() -> ConvertJobStore:
    return _STORE
