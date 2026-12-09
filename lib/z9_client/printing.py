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

"""
freeglaz printing pipeline - pure logic, no console I/O or prompts.

Native port of 02_freeglaz.py + tiff16_to_pdfx4_icc_v3.py + inject_pdf_vFinal.py.

Architecture:
    PrintJob       : dataclass describing a job (immutable, validable)
    PrintResult    : return of send() with metrics
    PrintOps       : attached to Z9Client.print, exposes the pipeline

Typical usage (CLI or GUI):
    job = PrintJob(
        tiff_path=Path("photo.tif"),
        paper_id="83A59964BD0B...",
        sheet_w_mm=297, sheet_h_mm=420,
        image_w_mm=200, image_h_mm=140,
        offset_x_mm=48.5, offset_y_mm=20.0,
        gloss="FULLPAGE", quality="HIGH",
    )
    job.validate()                  # raises Z9GeometryError if invalid
    result = client.print.send(job, on_progress=callback)

Individual steps available for fine-grained control:
    pdf_path = client.print.build_pdfx4(job, Path("output.pdf"))
    report = client.print.preflight(pdf_path)
    prn_path = client.print.build_prn(job, pdf_path, Path("job.prn"))
    client.print.send_raw(prn_path)

The pipeline runs locally (build PDF/PRN) then sends a single file over a
plain TCP socket on port 9100. The PDF/X-4 embeds the same ICC as image
colorspace AND OutputIntent, so the Z9's APPE performs no conversion between
two embedded profiles (APPE stays transparent). Device passthrough — the RGB
reaching the inks untouched — additionally requires that this embedded profile
IS the loaded slot's *resident* profile: the firmware decodes device→ink via
the OutputIntent profile, so source == resident is what makes the values raw.
"""

import hashlib
import logging
import os
import re
import socket
import subprocess
import threading
import uuid
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, Union

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream, String
from tifffile import TiffFile

from .exceptions import (
    Z9Error, Z9GeometryError, Z9GlossEnhancerError, Z9PaperError, Z9PreflightError,
    Z9PrintCancelled, Z9PrintError, Z9ResourceError, Z9SendError,
)
from . import tiff_codecs
from .preflight import PreflightReport, preflight_pdfx4

logger = logging.getLogger(__name__)

# Print jobs being prepared or sent by this process (``PrintOps.send``), so that an
# operation that must not overlap a print (a SOL session, a remote restart) can wait.
_sends_lock = threading.Lock()
_sends = 0


def sends_in_progress() -> int:
    """Number of ``PrintOps.send`` calls running in this process."""
    with _sends_lock:
        return _sends


# UUID of the application instance - generated only once at module load,
# stable for the whole process lifetime (1 webapp launch = 1 UUID; 1 CLI
# invocation = 1 UUID). Emitted in JobAcct16 to allow grouping all jobs of
# the same freeglaz session on the Z9 firmware side / future queue.
# PJL UUID format: "{<lowercase-uuid4>}".
_APP_INSTANCE_UUID = "{" + str(uuid.uuid4()) + "}"


def _freeglaz_version() -> str:
    """Package version, read from the installed metadata.

    Fallback "dev" if running in source mode (not pip installed).
    Emitted in JobAcct7 (application version field).
    """
    try:
        from importlib.metadata import version, PackageNotFoundError
        try:
            return version("freeglazcli")
        except PackageNotFoundError:
            return "dev"
    except ImportError:
        return "dev"


_FREEGLAZ_VERSION = _freeglaz_version()


def sanitize_for_pjl(text: str, max_len: int = 60) -> str:
    """Clean a string to make it safe as a PJL value (JOB NAME, etc.).

    Strict whitelist ``[a-zA-Z0-9_.- ]`` (alphanumeric, underscore,
    dot, dash, space). Everything else becomes ``_``. Conservative
    approach motivated by known Z9 firmware bugs with
    non-ASCII characters (cf. ``ü`` bug observed in ICC
    profile names). Truncates to ``max_len`` characters. Returns
    ``"untitled"`` if the cleaned string is empty.
    """
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-zA-Z0-9_.\- ]", "_", text)
    text = re.sub(r"\s+", " ", text).strip()[:max_len]
    return text or "untitled"


# =======================================================================
# Constants
# =======================================================================

# Unit conversions
PT_PER_MM = 72.0 / 25.4              # PDF points per mm = 2.8346
PJL_PER_MM = PT_PER_MM * 10          # PJL units per mm = 28.346

# Minimum mechanical margins per media_source (mm).
# - MANUALFEED bottom = 17.4mm because the feed rollers release the sheet
#   about 17mm before the edge and the printer then loses precision.
# - ROLL bottom = 5mm because the paper stays held by the entry rollers
#   throughout the print. No mechanical "forbidden zone" at the bottom.
# - The other margins (top, left, right) = 5mm in both modes.
MECHANICAL_MARGINS_MM = {
    "MANUALFEED": {"top": 5.0, "left": 5.0, "right": 5.0, "bottom": 17.4},
    "ROLL":       {"top": 5.0, "left": 5.0, "right": 5.0, "bottom": 5.0},
}

# PJL bottom margins = encoding in PJL units (1/720 inch) of the values above.
BOTTOMMARGIN_PJL_BY_SOURCE = {
    "MANUALFEED": 493,   # 17.4mm * 28.346 ~ 493
    "ROLL":       142,   # 5.0mm  * 28.346 ~ 142
}

# Right margin PJL = 142 (5mm) in both modes (constant)
RIGHTMARGIN_PJL = 142

# How the PDF page is laid out relative to the PJL page (PrintJob.page_layout).
# - "paperwidth" (default, every printer but the case below): MediaBox width =
#   PAPERWIDTH, image at x = offset_x. The Z9 places the MediaBox and the PJL
#   window (PAPERWIDTH reduced by the margins, which also carries the Gloss
#   Enhancer) on the same edge, so they coincide.
# - "z9pro_roll" (Z9 Pro, roll only): the Z9 Pro was observed placing a MediaBox
#   narrower than the roll against the other edge than the PJL window, which it
#   centres on the roll (image cut on one side, GE off the image). The MediaBox is
#   then the measured roll width, so its placement no longer depends on the
#   firmware's alignment rule, and the image is drawn where the centred window
#   falls: x = (roll width - PAPERWIDTH) / 2 + LEFTMARGIN. The PJL is unchanged.
#   Model built from two observed prints (August, 2026-11-23). Refuted on a 24-inch
#   roll (freeglaz note 200): with this page wider than the PJL page, the Pro set
#   its window against one edge and clipped the image by (roll - PAPERWIDTH) / 2,
#   measured at 49.7 mm. The webapp no longer chooses it (every printer, the Z9 Pro
#   included, prints with "paperwidth"); it stays available to a Python API caller
#   that sets it explicitly. A ready-made PDF (pdf_path) is sent with its own
#   MediaBox and is never re-laid out; it is refused with "z9pro_roll" (see
#   PrintJob.validate).
PAGE_LAYOUT_PAPERWIDTH = "paperwidth"
PAGE_LAYOUT_Z9PRO_ROLL = "z9pro_roll"

# Page description language sent to the Z9. PDF (PDF/X-4 through APPE) is the default
# and only validated path for every printer; PCL3GUI (8-bit raster, see pcl3gui.py) is an
# experimental path for the Z9 base model: printed on sheets, generated on the roll.
PDL_PDF = "PDF"
PDL_PCL3GUI = "PCL3GUI"
ALLOWED_PDL = (PDL_PDF, PDL_PCL3GUI)
ALLOWED_PAGE_LAYOUT = (PAGE_LAYOUT_PAPERWIDTH, PAGE_LAYOUT_Z9PRO_ROLL)

# Default rendering intent (ignored when COLORSPACE=DEVICECALIBRATED)
RENDERINTENT_DEFAULT = "PERCEPTUAL"

# Allowed values (validated on the job side, not by the firmware)
ALLOWED_GLOSS = ("FULLPAGE", "OFF")
ALLOWED_QUALITY = ("HIGH", "NORMAL", "FAST")
ALLOWED_RENDERMODE = ("COLOR", "GRAYSCALE")
ALLOWED_ORIENTATION = (0, 90, 180, 270)
ALLOWED_MEDIASOURCE = ("MANUALFEED", "ROLL")
ALLOWED_DRYTIME = ("NORMAL", "EXTENDED")
ALLOWED_MAXDETAIL = ("ON", "OFF")
ALLOWED_CUTTER = ("ON", "OFF")

# UEL - PJL Universal Exit Language escape sequence
UEL = b"\x1b%-12345X"

# TCP connect() timeout for send_raw (the Z9 answers on :9100 or it doesn't).
# Distinct from the per-I/O timeout used for the (possibly multi-minute) transfer.
_SEND_CONNECT_TIMEOUT_S = 10.0

# Suppress SIGPIPE on a broken send (Linux). macOS/BSD use SO_NOSIGPIPE instead.
# The freeglaz CLI sets SIGPIPE to SIG_DFL (shell-pipe behaviour), so a Z9 that
# closes mid-send would otherwise kill the process instead of raising an error.
_MSG_NOSIGNAL = getattr(socket, "MSG_NOSIGNAL", 0)


# =======================================================================
# Utilities
# =======================================================================

def disable_sigpipe(sock: socket.socket) -> None:
    """A printer that resets the connection mid-send must raise a catchable error, never
    deliver SIGPIPE and kill the process (the CLI sets SIGPIPE to SIG_DFL). macOS/BSD use
    this socket option; Linux uses ``MSG_NOSIGNAL`` on each send (``stream_file``)."""
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_NOSIGPIPE, 1)
    except (AttributeError, OSError):
        pass


def stream_file(sock: socket.socket, path: Union[str, Path],
                on_sent: Optional[Callable[[int, int], None]] = None) -> int:
    """Send a whole file over an open, connected socket, in 1 MiB chunks (memory-safe on
    multi-GB files). Every chunk is written in full, partial writes and backpressure
    included, so every byte is delivered; the socket's own timeout is the stall guard.

    :param on_sent: optional ``callback(bytes_sent, total)`` after every write the socket
                    accepts, so that an interruption says, to the byte, how much left
    :return: the number of bytes sent (= the file's size)
    :raises Z9SendError: fewer bytes sent than the file holds
    :raises OSError: any socket error, left to the caller
    """
    path = Path(path)
    total = path.stat().st_size
    sent = 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            view = memoryview(chunk)
            while view:
                n = sock.send(view, _MSG_NOSIGNAL)
                view = view[n:]
                sent += n
                if on_sent is not None:
                    on_sent(sent, total)
    if sent != total:
        raise Z9SendError(f"Incomplete transfer: {sent}/{total} bytes sent to the Z9")
    return sent


def mm_to_pt(mm: float) -> float:
    return mm * PT_PER_MM


def mm_to_pjl(mm: float) -> int:
    return round(mm * PJL_PER_MM)


def pjl_geometry(job: "PrintJob") -> dict:
    """PJL page geometry of a job, shared by the PDF and PCL3GUI paths.

    Margins come from the job offsets (LEFT/TOPMARGIN), the page is the image plus
    margins (the GE window), and EFFECTIVE* follow the firmware's conventions. The keys
    are the keyword arguments of ``PrintOps._build_pjl_header``, plus ``rightmargin``.
    """
    bottommargin_pjl = BOTTOMMARGIN_PJL_BY_SOURCE[job.media_source]
    topmargin = mm_to_pjl(job.offset_y_mm)
    leftmargin = mm_to_pjl(job.offset_x_mm)
    return {
        "paperwidth": leftmargin + mm_to_pjl(job.image_w_mm) + RIGHTMARGIN_PJL,
        "paperlength": topmargin + mm_to_pjl(job.image_h_mm) + bottommargin_pjl,
        "topmargin": topmargin,
        "leftmargin": leftmargin,
        "bottommargin_pjl": bottommargin_pjl,
        "rightmargin": RIGHTMARGIN_PJL,
        # Effective* = internal values for the firmware (slightly shifted)
        "etm": topmargin - 1,
        "elm": leftmargin - 1,
        "erm": RIGHTMARGIN_PJL - 1,
        "ebm": bottommargin_pjl,
        "ew": mm_to_pjl(job.image_w_mm),
        "el": mm_to_pjl(job.image_h_mm),
    }


def pjl_job_identity(job: "PrintJob") -> dict:
    """User, timestamp, fresh JobAcct5 and sanitised file name of a new print."""
    username = job.username or os.environ.get("USER") or "freeglaz"
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    # JobAcct5 - fresh UUID4 per print. Without it, the Z9 treats 2
    # consecutive PRNs with the same JOB NAME as the same job and
    # silently overwrites the previous one in the queue (verified
    # empirically). UUID format: uppercase, with dashes, without braces.
    job_uuid = str(uuid.uuid4()).upper()
    # Source filename for the PJL JOB NAME. We prefer
    # ``job.source_filename`` (original uploaded name) if provided,
    # otherwise we fall back to ``path.name`` (which is "source.tif" for
    # webapp uploads - not very useful to distinguish 2 jobs in the Z9
    # queue). Sanitize ASCII to stay firmware-safe.
    if job.source_filename:
        source_name = job.source_filename
    else:
        source_path = job.tiff_path or job.pdf_path
        source_name = Path(source_path).name if source_path else "untitled"
    return {"username": username, "timestamp": timestamp, "job_uuid": job_uuid,
            "job_filename": sanitize_for_pjl(source_name)}


def paperwidth_pjl(offset_x_mm: float, image_w_mm: float) -> int:
    """PAPERWIDTH as ``build_prn`` emits it, in PJL units (LEFTMARGIN + image +
    RIGHTMARGIN, each rounded the way build_prn rounds them)."""
    return mm_to_pjl(offset_x_mm) + mm_to_pjl(image_w_mm) + RIGHTMARGIN_PJL


def z9pro_roll_image_x_mm(roll_w_mm: float, offset_x_mm: float, image_w_mm: float) -> float:
    """Where the image lands on a Z9 Pro roll with ``PAGE_LAYOUT_Z9PRO_ROLL``, in mm
    from the left edge of the roll (image read upright): inside the PJL window,
    which the firmware centres on the roll. PAPERWIDTH is taken from its rounded
    PJL value, and so is LEFTMARGIN, so the PDF and the PJL agree to the PJL unit.
    With LEFTMARGIN = 5 mm this is the centre of the roll, to a few hundredths of
    a mm."""
    page_mm = paperwidth_pjl(offset_x_mm, image_w_mm) / PJL_PER_MM
    left_mm = mm_to_pjl(offset_x_mm) / PJL_PER_MM
    return (roll_w_mm - page_mm) / 2 + left_mm


def pdf_page_mm(job: "PrintJob") -> tuple:
    """(width, height) in mm of the PDF page (MediaBox) ``_build_pdf`` makes for ``job``: the
    same arithmetic (tested against the built PDFs). Not the image, not the PJL page."""
    if job.page_layout == PAGE_LAYOUT_Z9PRO_ROLL:
        return job.sheet_w_mm, job.sheet_h_mm
    right_margin_mm = MECHANICAL_MARGINS_MM[job.media_source]["right"]
    return job.offset_x_mm + job.image_w_mm + right_margin_mm, job.sheet_h_mm


def _file_bytes(path: Path) -> int:
    """Size of an existing file, 0 when there is none."""
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


def _require_space(folder: Path, need: int, what: str, *, replaced: int = 0,
                   written: str = "Nothing was written") -> None:
    """``Z9ResourceError`` (``disk_insufficient``) when ``folder``'s file system cannot hold
    ``need`` more bytes: checked before writing. ``replaced``: bytes of existing files that the
    writes free before they need the space (a previous print's files, the CLI writing beside
    the TIFF). ``written``: what is on disk already when it is refused. An unknown free space
    lets the write go on (the system then reports a full disk itself)."""
    from . import host_resources
    free = host_resources.free_space(folder)
    if free is not None and need > free + replaced:
        also = (f", {replaced / 1e9:.2f} GB more once the previous files are replaced"
                if replaced else "")
        raise Z9ResourceError(
            "disk_insufficient",
            f"Not enough disk space to write {what}: {need / 1e9:.2f} GB needed, "
            f"{free / 1e9:.2f} GB free in {folder}{also}. {written}, nothing sent.",
            need_bytes=need, free_bytes=free, folder=str(folder))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _get_icc_profile_description(icc_bytes: bytes) -> str:
    """
    Read the profile name from the 'desc' tag of the ICC bytes.

    Handles both formats:
      - mluc (UTF-16BE, ICC v4 format) - used by HP ICCs
      - desc (ASCII, ICC v2 format) - used by older tools

    Returns "Unknown ICC Profile" if the tag is not found.
    """
    try:
        tag_count = int.from_bytes(icc_bytes[128:132], "big")
        for i in range(tag_count):
            offset = 132 + i * 12
            tag_sig = icc_bytes[offset:offset + 4]
            if tag_sig != b"desc":
                continue
            tag_offset = int.from_bytes(icc_bytes[offset + 4:offset + 8], "big")
            tag_size = int.from_bytes(icc_bytes[offset + 8:offset + 12], "big")
            type_sig = icc_bytes[tag_offset:tag_offset + 4]
            if type_sig == b"mluc":
                # mluc structure (ICC v4): at tag_offset -> 'mluc'(4) reserved(4)
                # count(4) recsize(4=12), then records of 12 bytes:
                # lang(2) country(2) LENGTH(4) OFFSET(4). We read the 1st record
                # (length at +20, offset at +24; offset relative to the tag start).
                rec_len = int.from_bytes(icc_bytes[tag_offset + 20:tag_offset + 24], "big")
                rec_offset = int.from_bytes(icc_bytes[tag_offset + 24:tag_offset + 28], "big")
                name_bytes = icc_bytes[tag_offset + rec_offset:tag_offset + rec_offset + rec_len]
                return name_bytes.decode("utf-16-be").strip("\x00")
            elif type_sig == b"desc":
                str_len = int.from_bytes(icc_bytes[tag_offset + 8:tag_offset + 12], "big")
                return icc_bytes[tag_offset + 12:tag_offset + 12 + str_len].decode("ascii").strip("\x00")
    except Exception:
        pass
    return "Unknown ICC Profile"


# =======================================================================
# Dataclasses: PrintJob, PrintResult, TiffInfo
# =======================================================================

@dataclass
class TiffInfo:
    """Metadata of a source TIFF (read once, reused)."""
    path: Path
    width_px: int
    height_px: int
    xdpi: float
    ydpi: float
    width_mm: float
    height_mm: float
    has_icc: bool

    @classmethod
    def from_path(cls, path: Union[str, Path]) -> "TiffInfo":
        """Read the metadata without loading the pixels (fast)."""
        path = Path(path)
        if not path.exists():
            raise Z9PrintError(f"TIFF not found: {path}")

        with TiffFile(path) as tif:
            page = tif.pages[0]

            # Dimensions
            w = page.tags[256].value if 256 in page.tags else None
            h = page.tags[257].value if 257 in page.tags else None
            if w is None or h is None:
                raise Z9PrintError(
                    f"Dimensions absentes du TIFF : {path}"
                )

            # DPI (rational XResolution/YResolution)
            xdpi = ydpi = None
            if 282 in page.tags and 283 in page.tags:
                xres = page.tags[282].value
                yres = page.tags[283].value
                for res in (xres, yres):
                    # A rational with a zero denominator is no resolution at all (it used to
                    # raise ZeroDivisionError): refused with the reason, as the web app does.
                    if isinstance(res, tuple) and not float(res[1]):
                        raise Z9PrintError(
                            "Invalid TIFF resolution (zero denominator): the print size is "
                            f"undefined ({path.name})"
                        )
                xdpi = float(xres[0]) / float(xres[1]) if isinstance(xres, tuple) else float(xres)
                ydpi = float(yres[0]) / float(yres[1]) if isinstance(yres, tuple) else float(yres)
                # ResolutionUnit (296): 3 = pixels per centimetre. Without this, a
                # TIFF saved in centimetres was read as pixels per inch and printed
                # 2.54 times too large. 2 (inch, the TIFF default) and 1 (no unit,
                # historically read as inches) are left as they were.
                if 296 in page.tags and int(page.tags[296].value) == 3:
                    xdpi *= 2.54
                    ydpi *= 2.54

            if not xdpi or not ydpi:
                raise Z9PrintError(
                    f"DPI absents du TIFF : {path} — "
                    "fournis explicitement image_w_mm/image_h_mm"
                )

            # Embedded ICC?
            has_icc = 34675 in page.tags

        return cls(
            path=path,
            width_px=w,
            height_px=h,
            xdpi=xdpi,
            ydpi=ydpi,
            width_mm=w / xdpi * 25.4,
            height_mm=h / ydpi * 25.4,
            has_icc=has_icc,
        )


@dataclass
class PrintJob:
    """
    Specification of a freeglaz print job.

    All dimensions in mm. Offsets are margins from the top-left edge of the
    sheet (user reading orientation).

    The default values were chosen to reproduce the reference placement
    behavior that has been validated.
    """

    # Source input - either TIFF, or an already-built PDF
    tiff_path: Optional[Path] = None
    pdf_path: Optional[Path] = None      # already-built PDF/X-4 (Affinity)

    # ICC override (bytes of a full profile). If set, these bytes are embedded
    # as BOTH the image /ICCBased colorspace AND the OutputIntent
    # /DestOutputProfile, IN PLACE OF the ICC embedded in the source TIFF. This
    # is the single source used by build_pdfx4 to embed the live *resident*
    # profile (device passthrough): source == resident is what the Z9 firmware
    # decodes with. Pixels are NEVER touched — only which ICC bytes get embedded.
    # None = fall back to the source TIFF's own embedded ICC.
    icc_override: Optional[bytes] = None

    # Gloss Enhancer ON confirmed by the printer for this paper id (PrintOps.
    # confirm_gloss_enhancer, called before the resident is read): the context
    # (paper, GE, resident, PJL) is resolved once and kept to the send.
    gloss_confirmed_for: Optional[str] = None

    # Paper target
    paper_id: str = ""                   # MediaID hex (32 chars)
    paper_name: str = ""                 # display only
    media_source: str = "MANUALFEED"     # MANUALFEED | ROLL

    # Sheet geometry (mm)
    sheet_w_mm: float = 297.0
    sheet_h_mm: float = 420.0

    # Image geometry (mm)
    image_w_mm: float = 0.0
    image_h_mm: float = 0.0

    # Placement (mm from top-left edge)
    offset_x_mm: float = 0.0
    offset_y_mm: float = 0.0

    # Rendering options (HP defaults)
    gloss: str = "FULLPAGE"              # FULLPAGE | OFF
    quality: str = "HIGH"                # HIGH | NORMAL | FAST
    rendermode: str = "COLOR"            # COLOR | GRAYSCALE
    max_detail: str = "OFF"              # OFF | ON
    drytime: str = "NORMAL"              # NORMAL | EXTENDED
    cutter: str = "ON"                   # ON | OFF - automatic cut at end of job (roll)
    # Rotation of the image CONTENT, applied TO THE BUFFER (np.rot90, CCW) in
    # _load_tiff_for_pdf. 0|90|180|270. The geometry (image_w/h_mm, sheet_h)
    # must already reflect the TRANSPOSED dims for 90/270 (done upstream by
    # the caller) -> standard upright PDF, firmware placement unchanged (no
    # /Rotate, GE FULLPAGE undisturbed). 0 = no rotation (default, charts).
    orientation: int = 0

    # PDF page layout relative to the PJL page (see PAGE_LAYOUT_* above).
    # "paperwidth" = historical behaviour, used by the webapp on every printer;
    # "z9pro_roll" is no longer chosen by the webapp (refuted on a Z9 Pro 24-inch
    # roll, see PAGE_LAYOUT_* above). The PJL header is the same in both cases.
    page_layout: str = PAGE_LAYOUT_PAPERWIDTH

    # Job
    copies: int = 1
    username: str = ""                   # PJL JobAttribute JobAcct1
    pdl: str = PDL_PDF                   # PDF | PCL3GUI (experimental, see pcl3gui.py)
    # 16 -> 8-bit reduction of the PCL3GUI path (quantize.METHODS): "round" (default,
    # historical behaviour), "bluenoise", "ostromoukhov", "bluenoise_tri". No effect on the
    # PDF path, which sends 16 bits.
    quantization: str = "round"
    # PJL EXTRAPASSES of the PCL3GUI path ("ON" writes the variable, "OFF" leaves it out, as
    # before). Offered only where the paper declares it; no effect on the PDF path.
    extra_passes: str = "OFF"
    # Original filename (uploaded by the user, before internal renaming to
    # /tmp/.../source.<ext>). Optional: if provided, it is used as-is as the
    # base of the PJL JOB NAME; otherwise build_prn falls back to
    # ``tiff_path.name`` or ``pdf_path.name`` (which is "source.tif" for
    # webapp uploads - not usable to distinguish jobs on the Z9 queue side,
    # cf. UUID-per-print follow-up).
    source_filename: Optional[str] = None

    # -- Construction from partial values -------------------------

    @classmethod
    def for_tiff(cls, tiff_path: Union[str, Path], **kwargs) -> "PrintJob":
        """
        Build a pre-filled job from a source TIFF.

        Reads the image dimensions from the embedded DPI (raises Z9PrintError
        if absent). The other fields take defaults or the kwargs.
        """
        tiff_path = Path(tiff_path)
        info = TiffInfo.from_path(tiff_path)

        defaults = {
            "tiff_path": tiff_path,
            "image_w_mm": info.width_mm,
            "image_h_mm": info.height_mm,
        }
        defaults.update(kwargs)
        return cls(**defaults)

    # -- Geometry helpers -----------------------------------------

    def centered(self) -> "PrintJob":
        """Return a copy of the job with the image centered on the sheet."""
        from dataclasses import replace
        return replace(
            self,
            offset_x_mm=(self.sheet_w_mm - self.image_w_mm) / 2,
            offset_y_mm=(self.sheet_h_mm - self.image_h_mm) / 2,
        )

    # -- Validation -----------------------------------------------

    def validate(self) -> None:
        """
        Validate all the job parameters.

        Raises Z9GeometryError or Z9PrintError depending on the problem type.
        The report (`details` attribute of the exception) lists all the issues,
        not just the first one.
        """
        errors = []

        # Source mandatory and exclusive
        if not self.tiff_path and not self.pdf_path:
            errors.append("No source: tiff_path or pdf_path required")
        if self.tiff_path and self.pdf_path:
            errors.append("Mutually exclusive sources: tiff_path OR pdf_path")
        if self.tiff_path and not Path(self.tiff_path).exists():
            errors.append(f"TIFF not found: {self.tiff_path}")
        if self.pdf_path and not Path(self.pdf_path).exists():
            errors.append(f"PDF not found: {self.pdf_path}")

        # Paper
        if not self.paper_id:
            errors.append("paper_id required (target paper MediaID)")

        # Enums
        if self.gloss not in ALLOWED_GLOSS:
            errors.append(f"invalid gloss '{self.gloss}' (expected: {ALLOWED_GLOSS})")
        if self.quality not in ALLOWED_QUALITY:
            errors.append(f"invalid quality '{self.quality}' (expected: {ALLOWED_QUALITY})")
        if self.rendermode not in ALLOWED_RENDERMODE:
            errors.append(f"invalid rendermode '{self.rendermode}' (expected: {ALLOWED_RENDERMODE})")
        if self.media_source not in ALLOWED_MEDIASOURCE:
            errors.append(f"invalid media_source '{self.media_source}' (expected: {ALLOWED_MEDIASOURCE})")
        if self.max_detail not in ALLOWED_MAXDETAIL:
            errors.append(f"invalid max_detail '{self.max_detail}' (expected: {ALLOWED_MAXDETAIL})")
        if self.drytime not in ALLOWED_DRYTIME:
            errors.append(f"invalid drytime '{self.drytime}' (expected: {ALLOWED_DRYTIME})")
        if self.cutter not in ALLOWED_CUTTER:
            errors.append(f"invalid cutter '{self.cutter}' (expected: {ALLOWED_CUTTER})")
        if self.orientation not in ALLOWED_ORIENTATION:
            errors.append(f"invalid orientation '{self.orientation}' (expected: {ALLOWED_ORIENTATION})")
        if self.page_layout not in ALLOWED_PAGE_LAYOUT:
            errors.append(f"invalid page_layout '{self.page_layout}' (expected: {ALLOWED_PAGE_LAYOUT})")
        elif self.page_layout == PAGE_LAYOUT_Z9PRO_ROLL:
            # The MediaBox is the roll: it must be the real roll and hold the PJL page.
            if self.media_source != "ROLL":
                errors.append(f"page_layout '{self.page_layout}' is for a roll (media_source={self.media_source})")
            if self.pdf_path:
                # Only a TIFF gets its page built here; a ready-made PDF is sent
                # with its own MediaBox, which this layout would not change.
                errors.append(f"page_layout '{self.page_layout}' lays out a TIFF; a ready-made PDF "
                              "keeps its own page")
            page_mm = paperwidth_pjl(self.offset_x_mm, self.image_w_mm) / PJL_PER_MM
            if self.sheet_w_mm < page_mm - 0.01:
                errors.append(f"Roll narrower than the page: roll {self.sheet_w_mm:.1f} mm "
                              f"< PAPERWIDTH {page_mm:.1f} mm")

        # Dimensions
        if self.sheet_w_mm <= 0 or self.sheet_h_mm <= 0:
            errors.append(f"Dimensions feuille invalides : {self.sheet_w_mm}×{self.sheet_h_mm} mm")
        if self.image_w_mm < 10 or self.image_h_mm < 10:
            errors.append(f"Image too small: {self.image_w_mm:.1f}×{self.image_h_mm:.1f} mm (min 10mm)")
        if self.copies < 1:
            errors.append(f"copies must be >= 1 (current: {self.copies})")
        if self.pdl not in ALLOWED_PDL:
            errors.append(f"invalid pdl '{self.pdl}' (expected: {ALLOWED_PDL})")
        elif self.pdl == PDL_PCL3GUI:
            from . import pcl3gui
            errors.extend(pcl3gui.static_issues(self))
        from .quantize import METHODS as _QUANT_METHODS
        if self.quantization not in _QUANT_METHODS:
            errors.append(f"invalid quantization '{self.quantization}' (expected: {_QUANT_METHODS})")

        # Geometry: offsets and overflows per the mechanical margins
        # specific to the media_source (MANUALFEED/ROLL)
        margins = MECHANICAL_MARGINS_MM.get(self.media_source)
        if margins is None:
            # invalid media_source already reported above, we stop here
            if errors:
                raise Z9GeometryError(
                    f"Invalid job ({len(errors)} issue(s))",
                    details=errors,
                )
            return

        if self.offset_x_mm < margins["left"]:
            errors.append(
                f"offset_x={self.offset_x_mm:.1f}mm < min margin "
                f"({margins['left']} mm for {self.media_source})"
            )
        if self.offset_y_mm < margins["top"]:
            errors.append(
                f"offset_y={self.offset_y_mm:.1f}mm < min margin "
                f"({margins['top']} mm for {self.media_source})"
            )
        if self.offset_x_mm + self.image_w_mm > self.sheet_w_mm - margins["right"]:
            overflow = (self.offset_x_mm + self.image_w_mm) - (self.sheet_w_mm - margins["right"])
            errors.append(f"Image overflows on the right by {overflow:.1f} mm")
        if self.offset_y_mm + self.image_h_mm > self.sheet_h_mm - margins["bottom"]:
            overflow = (self.offset_y_mm + self.image_h_mm) - (self.sheet_h_mm - margins["bottom"])
            errors.append(
                f"Image overflows at the bottom by {overflow:.1f} mm "
                f"(bottom margin {self.media_source}={margins['bottom']} mm)"
            )

        if errors:
            raise Z9GeometryError(
                f"Invalid job ({len(errors)} issue(s))",
                details=errors,
            )


CANCELLED_BEFORE_SEND = "Print cancelled before sending: nothing was sent to the printer"


class PrintControl:
    """Cooperative cancellation of one print, shared by the worker and the cancel request.

    Until ``begin_transmission()``, ``cancel()`` is accepted: the pipeline stops at its
    next check and no byte reaches the printer. ``begin_transmission()`` is the point of
    no return, taken under the same lock as ``cancel()``: once it has succeeded,
    ``cancel()`` is refused, so a cancellation is never reported as successful while the
    job is being sent. A job is never resent automatically.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancelled = False
        self._transmitting = False

    def cancel(self) -> bool:
        """Request cancellation. False when the transmission has already begun."""
        with self._lock:
            if self._transmitting:
                return False
            self._cancelled = True
            return True

    def is_set(self) -> bool:
        """True once a cancellation has been accepted."""
        return self._cancelled

    @property
    def transmitting(self) -> bool:
        return self._transmitting

    def check(self) -> None:
        if self._cancelled:
            raise Z9PrintCancelled(CANCELLED_BEFORE_SEND)

    def begin_transmission(self) -> None:
        """Atomically pass the point of no return, or raise if cancelled before it."""
        with self._lock:
            if self._cancelled:
                raise Z9PrintCancelled(CANCELLED_BEFORE_SEND)
            self._transmitting = True


@dataclass
class PrintResult:
    """Result of a send to the Z9."""
    pdf_path: Optional[Path] = None
    prn_path: Optional[Path] = None
    prn_size_bytes: int = 0
    sent: bool = False
    nc_returncode: Optional[int] = None
    duration_seconds: float = 0.0
    preflight: Optional[PreflightReport] = None
    warnings: list = field(default_factory=list)  # non-blocking notices
    # PCL3GUI only: source depth, requested and applied quantisation, algorithm and mask or
    # kernel identity, quantisation time and PRN size (pcl3gui.BuildInfo.quantization).
    quantization: Optional[dict] = None


GLOSS_UNSUPPORTED = ("The printer reports that this paper does not support the Gloss Enhancer. "
                     "The print was not sent, to keep the colour conditions chosen; to print "
                     "without it, choose Off (the paper's matching profile is then used).")
GLOSS_UNVERIFIED = ("The Gloss Enhancer could not be verified for this paper (the printer did "
                    "not answer). The print was not sent, to keep the colour conditions chosen; "
                    "print again once the printer answers.")


def gloss_refusal(requested_gloss: str, capable: Optional[bool]):
    """Whether a job may keep the Gloss Enhancer it asks for, given the paper's capability.

    The Gloss Enhancer also chooses the resident profile the values are read with, so it is
    never changed behind the user's back: ``None`` (the job goes on as asked) or
    ``(code, message)`` (the job is refused before anything is built or sent). GE ON is sent
    only to a paper the printer confirms capable (``capable is True``); ``False`` is a
    confirmed incompatibility, ``None`` an unknown capability or a failed read, which is no
    proof of incompatibility. GE OFF needs no capability. Pure (unit-tested directly).
    """
    if requested_gloss != "FULLPAGE" or capable is True:
        return None
    if capable is False:
        return "gloss_unsupported", GLOSS_UNSUPPORTED
    return "gloss_unverified", GLOSS_UNVERIFIED


def fetch_resident_icc(z9, paper_id: str, gloss_enhancer: str,
                       rendermode: str = "COLOR") -> bytes:
    """Live SOAP read of the RESIDENT profile bytes for (paper_id, GE, colorspace).

    The single fetch primitive used at print time by every path (photo/chart,
    webapp/CLI): the resident is read FRESH at the print go and embedded via
    ``job.icc_override`` → source == what the firmware decodes with (device
    passthrough). No cache, no temp file: bytes straight from ``getProfile``.

    Raises ``Z9PrintError`` (a ``Z9Error`` subclass, so a plain ``except
    Z9Error`` also catches it) on ANY failure — network unreachable OR empty
    bytes — always with a clear "resident" message. Callers turn it into a hard
    block (never embed a stale or absent resident, never fall back to the file's
    own ICC).
    """
    color_space = "PRINTER_GRAYSCALE" if rendermode == "GRAYSCALE" else "PRINTER_RGB"
    try:
        result = z9.soap.get_profile(
            medium_id=paper_id, gloss_enhancer=gloss_enhancer,
            color_space=color_space,
        )
    except Z9Error as e:
        raise Z9PrintError(
            f"cannot read the live resident profile for paper={paper_id} "
            f"GE={gloss_enhancer}: {e}"
        ) from e
    icc = (result or {}).get("icc_bytes")
    if not icc:
        raise Z9PrintError(
            f"the Z9 returned no resident ICC bytes for paper={paper_id} "
            f"GE={gloss_enhancer} — cannot embed the resident profile."
        )
    return bytes(icc)


# =======================================================================
# PrintOps - attached to Z9Client.print
# =======================================================================

class PrintOps:
    """
    Printing operations on the Z9.

    Pipeline: TIFF/PDF -> PDF/X-4 -> preflight -> PRN (PJL header) -> port 9100.

    All methods are pure (no print/input) and raise structured
    exceptions on error. The caller (CLI/GUI) handles the
    display and confirmations.
    """

    def __init__(self, client):
        self._client = client

    # -- Gloss Enhancer capability guard (all paths, incl. CLI) ----

    def _gloss_enhancer_capable(self, paper_id: str) -> Optional[bool]:
        """True/False/None — whether the firmware reports the paper as
        gloss-enhancer-capable. None when the lookup fails or the printer does not
        say (unknown: never taken as an incompatibility); the raw error is logged."""
        try:
            caps = self._client.paper.capabilities(paper_id) or {}
            return caps.get("supports_gloss_enhancer")
        except Exception as e:  # noqa: BLE001 — the caller decides, from None
            logger.warning("GE capability lookup failed for %s: %s", paper_id, e)
            return None

    def confirm_gloss_enhancer(self, job: "PrintJob") -> None:
        """Resolve the job's Gloss Enhancer once, before its resident profile is read.

        GE OFF: nothing to check. GE ON: the printer must confirm the paper capable;
        otherwise ``Z9GlossEnhancerError`` (``gloss_unsupported`` / ``gloss_unverified``)
        and nothing is built or sent. ``job.gloss`` is never changed: the paper, the
        Gloss Enhancer, the resident read for them and the PJL value stay one context.
        A confirmed job (``job.gloss_confirmed_for``) is not asked again.
        """
        if job.gloss != "FULLPAGE" or job.gloss_confirmed_for == job.paper_id:
            return
        refusal = gloss_refusal(job.gloss, self._gloss_enhancer_capable(job.paper_id))
        if refusal:
            code, message = refusal
            logger.warning("Print refused, %s: %s (paper=%s)", code, message,
                           job.paper_name or job.paper_id)
            raise Z9GlossEnhancerError(code, message, job.paper_id)
        job.gloss_confirmed_for = job.paper_id

    def _apply_gloss_guard(self, job: "PrintJob", result: "PrintResult") -> None:
        """Gloss Enhancer guard of every send (photo, chart, CLI; PDF and PCL3GUI): never
        send ``GLOSSENHANCER = FULLPAGE`` to a paper the printer does not confirm capable,
        and never replace it silently by OFF (the resident read for GE ON would no longer
        match): the job is refused before anything is built. A job its caller already
        confirmed (before reading the resident) is not asked again."""
        self.confirm_gloss_enhancer(job)

    # -- Step 1: PDF/X-4 construction ----------------------------

    def build_pdfx4(self, job: PrintJob, output_pdf: Union[str, Path], *,
                    prn_follows: bool = False, report: Optional[dict] = None) -> Path:
        """
        Generate a freeglaz-compliant 16-bit PDF/X-4 from the source TIFF.

        The produced PDF has:
          - 16-bit RGB image placed according to the freeglaz formula
          - Embedded ICC profile (identical to the image's and the OutputIntent's)
          - MediaBox = TrimBox = PAPERWIDTH x sheet height (width = content +
            margins, matching the PJL PAPERWIDTH; height = sheet dimension),
            or roll width x sheet height for ``page_layout == "z9pro_roll"``
            (see _build_pdf)
          - XMP with GTS_PDFXVersion = PDF/X-4

        :param job: PrintJob (must be validated beforehand via job.validate())
        :param output_pdf: output path
        :param prn_follows: the PRN will be written beside it (``send``): once the stream is
            compressed, and before anything is written, the free space must hold both;
            otherwise the PDF alone. ``Z9ResourceError`` (``disk_insufficient``) if not.
        :param report: filled with ``stream_bytes`` and ``raw_bytes`` (the image stream once
            compressed, and the pixels it holds), when given.
        :return: Path of the created PDF
        """
        if not job.tiff_path:
            raise Z9PrintError(
                "build_pdfx4 requires a source TIFF (job.tiff_path). "
                "For an already-made PDF, pass it directly to build_prn()."
            )

        output_pdf = Path(output_pdf)

        # Full TIFF read (pixels + ICC)
        raw, px_w, px_h, icc_data = self._load_tiff_for_pdf(job.tiff_path, job.orientation)

        # Single ICC source for BOTH PDF/X-4 roles (image /ICCBased +
        # OutputIntent /DestOutputProfile): job.icc_override wins if set (the
        # resident profile bytes, fetched live by the caller), otherwise the ICC
        # embedded in the source TIFF. Pixels (raw) are untouched — only the ICC
        # bytes change. Charts and photos converge on this exact line.
        if job.icc_override is not None:
            icc_data = job.icc_override

        if icc_data is None:
            raise Z9PrintError(
                f"No embedded ICC profile in {job.tiff_path}. "
                "freeglaz requires a TIFF with a profile to build the PDF/X-4."
            )

        icc_name = _get_icc_profile_description(icc_data)

        # PDF geometry (freeglaz formula - see _build_pdf docstring). The pixels are handed
        # over in a list that _build_pdf empties: no reference to them stays here, so they are
        # freed as soon as they are compressed, before the PDF objects are made (note 199
        # §12.5).
        pixels = [raw]
        del raw
        self._build_pdf(
            pixels=pixels,
            px_w=px_w, px_h=px_h,
            icc_data=icc_data, icc_name=icc_name,
            output_pdf=output_pdf,
            job=job,
            prn_follows=prn_follows,
            report=report,
        )

        return output_pdf

    # -- Step 2: preflight ---------------------------------------

    def preflight(self, pdf_path: Union[str, Path]) -> PreflightReport:
        """
        Check that a PDF respects the freeglaz PDF/X-4 convention.

        Does NOT raise - returns a PreflightReport. The caller
        decides what to do with it (see Z9PreflightError for the conversion).

        :param pdf_path: PDF to check
        :return: PreflightReport
        """
        return preflight_pdfx4(pdf_path)

    def preflight_or_raise(self, pdf_path: Union[str, Path]) -> PreflightReport:
        """
        Strict variant: raises Z9PreflightError if the PDF is not compliant.

        :raises Z9PreflightError: if blocking checks failed
        """
        report = self.preflight(pdf_path)
        if not report.ok:
            failed = len(report.failures())
            raise Z9PreflightError(
                f"PDF not compliant with freeglaz ({failed} check(s) failed)",
                report=report,
            )
        return report

    # -- Step 3: PRN construction with PJL header ----------------

    def build_prn(self, job: PrintJob, pdf_path: Union[str, Path],
                  output_prn: Union[str, Path]) -> Path:
        """
        Build the final PRN file (PJL header + PDF + PJL footer).

        The produced file is ready to be sent as-is to port 9100.

        :param job: PrintJob (validated)
        :param pdf_path: PDF/X-4 generated by build_pdfx4() or provided by the user
        :param output_prn: output path of the PRN
        :return: Path of the created PRN
        """
        pdf_path = Path(pdf_path)
        output_prn = Path(output_prn)

        if not pdf_path.exists():
            raise Z9PrintError(f"PDF not found: {pdf_path}")

        # PJL computations - mechanical margins per media_source (shared with
        # the PCL3GUI path: same page values by construction)
        g = pjl_geometry(job)
        ident = pjl_job_identity(job)

        header_lines = self._build_pjl_header(
            job=job, username=ident["username"], timestamp=ident["timestamp"],
            job_uuid=ident["job_uuid"], job_filename=ident["job_filename"],
            paperwidth=g["paperwidth"], paperlength=g["paperlength"],
            topmargin=g["topmargin"], leftmargin=g["leftmargin"],
            bottommargin_pjl=g["bottommargin_pjl"],
            etm=g["etm"], elm=g["elm"], erm=g["erm"], ebm=g["ebm"], ew=g["ew"], el=g["el"],
        )

        # Writing the PRN
        header_bytes = UEL
        for line in header_lines:
            header_bytes += (line + "\n").encode("utf-8")

        footer = b"\r\n" + UEL + b"@PJL EOJ\r\n" + UEL

        from . import pdf_resources
        # Opened "wb" below: a previous PRN is truncated before the new one is written.
        _require_space(output_prn.parent,
                       pdf_path.stat().st_size + pdf_resources.PRN_HEADER_BYTES, "the PRN",
                       replaced=_file_bytes(output_prn),
                       written="The PDF was written, not the PRN")

        with open(pdf_path, "rb") as f:
            pdf_data = f.read()

        with open(output_prn, "wb") as f:
            f.write(header_bytes)
            f.write(pdf_data)
            f.write(footer)

        return output_prn

    # -- Step 4: send to port 9100 -------------------------------

    def send_raw(self, prn_path: Union[str, Path], timeout: int = 600,
                 port: int = 9100,
                 on_sent: Optional[Callable[[int, int], None]] = None) -> int:
        """
        Send a raw PRN to port 9100 (JetDirect) over a plain Python socket,
        guaranteeing that EVERY byte is delivered even under Z9 backpressure.

        History / why not `nc`: the previous implementation shelled out to
        ``nc -w 5`` under a 120s subprocess timeout. On a large job (e.g. a
        60x90cm @ 600dpi PRN ~1.55GB, ~225s to transfer while the Z9 ingests
        slowly) the transfer was TRUNCATED — the 120s timeout killed nc before
        the end (and ``nc -w 5`` could also drop on a >5s write stall). The Z9
        then received an INCOMPLETE PDF and rejected it with
        ``0090-0007-0096 EH-PDL parse error`` ("format error" = malformed/
        incomplete, NOT "too big"). Sending over a socket with ``sendall``
        blocks through backpressure and delivers all bytes; it also removes the
        netcat dependency (works on Windows).

        Close semantics (behaviour observed to be consistent across senders):
        the CLIENT closes first
        (``shutdown(SHUT_WR)``); the Z9 acknowledges, sends a few opaque bytes,
        then closes (FIN). We drain until EOF as an ingestion confirmation — the
        content of those bytes is treated as optional and opaque.

        :param prn_path: PRN to send
        :param timeout: socket I/O timeout in seconds — deliberately generous
                        (a 1.5GB job can take minutes under backpressure). This
                        is a per-operation stall guard, NOT a global cap that
                        would cut a legitimate in-progress transfer.
        :param on_sent: optional ``callback(bytes_sent, total)`` after every write the
                        socket accepts (bytes handed to the system, to the byte)
        :return: 0 on success (historical contract: callers test ``rc == 0``)
        :raises Z9SendError: connection refused, incomplete transfer, or I/O error
        """
        prn_path = Path(prn_path)
        if not prn_path.exists():
            raise Z9SendError(f"PRN not found: {prn_path}")

        host = self._client.host
        try:
            with socket.create_connection((host, port),
                                          timeout=_SEND_CONNECT_TIMEOUT_S) as s:
                disable_sigpipe(s)
                s.settimeout(float(timeout))
                stream_file(s, prn_path, on_sent)
                # Explicit close (client closes first) + drain the Z9 reply until
                # EOF = ingestion confirmed. Short timeout: the reply comes fast.
                s.shutdown(socket.SHUT_WR)
                s.settimeout(15.0)
                while True:
                    try:
                        if not s.recv(4096):
                            break
                    except socket.timeout:
                        break
        except Z9SendError:
            raise
        except OSError as e:
            raise Z9SendError(f"Send to Z9 ({host}:{port}) failed: {e}") from e

        return 0

    # -- Full pipeline -------------------------------------------

    def send(self, job: PrintJob,
             work_dir: Optional[Union[str, Path]] = None,
             on_progress: Optional[Callable[[str, dict], None]] = None,
             skip_preflight: bool = False,
             control: Optional[PrintControl] = None) -> PrintResult:
        """
        Full pipeline: validate -> PDF/X-4 -> preflight -> PRN -> 9100.

        With ``job.pdl == "PCL3GUI"`` (experimental): validate -> raster PRN (streamed
        to disk) -> decoding check -> 9100, stages "validate", "raster", "raster_check",
        "send", "sending", "done". Both paths report the transmission the same way:
        "send", then "sending" with ``done`` / ``total`` bytes of the PRN.

        ``control`` (a ``PrintControl``) makes the job cancellable until transmission,
        on both paths: a cancelled job raises ``Z9PrintCancelled`` at the next stage
        boundary (inside the raster loops for PCL3GUI), sends nothing and removes the
        files this run wrote. Transmission starts with ``control.begin_transmission()``;
        from then on the job is neither interrupted nor ever resent automatically.

        :param job: PrintJob (validated automatically at the start)
        :param work_dir: directory for intermediate PDF/PRN. If None, uses
                         the directory of the source TIFF.
        :param on_progress: callback(stage, data) called before each step.
                            stages: "validate", "pdf", "preflight", "prn", "send",
                            "sending" (bytes sent: ``done`` / ``total``), "done"
        :param skip_preflight: if True, skips the preflight (not recommended)
        :return: PrintResult with paths and metrics
        :raises Z9PrintError: any error in the chain
        """
        global _sends
        with _sends_lock:
            _sends += 1
        try:
            return self._send_job(job, work_dir, on_progress, skip_preflight, control)
        finally:
            with _sends_lock:
                _sends -= 1

    def _send_job(self, job: PrintJob, work_dir, on_progress, skip_preflight,
                  control) -> PrintResult:
        """Body of ``send``, counted by ``sends_in_progress``."""
        import time
        start = time.time()
        result = PrintResult()

        def progress(stage, **data):
            if on_progress is not None:
                on_progress(stage, data)

        # 0. Validation
        progress("validate")
        job.validate()

        # 0.5 Gloss Enhancer guard (all paths, incl. CLI): GE ON only on a paper the
        # printer confirms capable; otherwise refused here, before anything is built.
        self._apply_gloss_guard(job, result)

        # Determine the paths
        if work_dir is not None:
            work_dir = Path(work_dir)
            work_dir.mkdir(parents=True, exist_ok=True)
        else:
            source = job.tiff_path or job.pdf_path
            work_dir = Path(source).parent

        base = Path(job.tiff_path or job.pdf_path).stem
        pdf_path = work_dir / f"{base}.pdf"
        prn_path = work_dir / f"{base}.prn"

        if job.pdl == PDL_PCL3GUI:
            return self._send_pcl3gui(job, prn_path, progress, result, start, control)

        def checkpoint():
            if control is not None:
                control.check()

        try:
            checkpoint()
            # 1. PDF/X-4 (unless the user provided an already-built PDF). The resources are
            # assessed before the TIFF is read: refused only when established (pdf_resources).
            if job.tiff_path:
                self._assess_pdf_resources(job, work_dir, result)
                progress("pdf", output=pdf_path)
                built: dict = {}
                self.build_pdfx4(job, pdf_path, prn_follows=True, report=built)
                self._note_large_pdf(job, built, result)
            else:
                pdf_path = Path(job.pdf_path)

            result.pdf_path = pdf_path

            # 2. Preflight (unless explicitly skipped)
            checkpoint()
            if not skip_preflight:
                progress("preflight", pdf=pdf_path)
                report = self.preflight_or_raise(pdf_path)
                result.preflight = report

            # 3. PRN
            checkpoint()
            progress("prn", pdf=pdf_path, output=prn_path)
            self.build_prn(job, pdf_path, prn_path)
            result.prn_path = prn_path
            result.prn_size_bytes = prn_path.stat().st_size

            # Point of no return: after this, a cancel request is refused.
            if control is not None:
                control.begin_transmission()
        except Z9PrintCancelled:
            # Remove what this run wrote, never a PDF the user provided.
            if job.tiff_path:
                Path(pdf_path).unlink(missing_ok=True)
            prn_path.unlink(missing_ok=True)
            raise

        # 4. Send: bytes sent of the PRN, as on the PCL3GUI path (``_transmit``)
        progress("send", prn=prn_path, host=self._client.host)
        rc = self._transmit(prn_path, result.prn_size_bytes, progress)
        result.nc_returncode = rc
        result.sent = (rc == 0)

        result.duration_seconds = time.time() - start
        progress("done", result=result)
        return result

    def _assess_pdf_resources(self, job: PrintJob, work_dir: Path, result: PrintResult) -> None:
        """Memory and disk for the PDF of ``job``, before its TIFF is read (``pdf_resources``):
        ``Z9ResourceError`` when the insufficiency is established, the risks in
        ``result.warnings`` and the log. An estimate that cannot be made (unreadable header)
        is logged and skipped: building the PDF then says what is wrong with the file."""
        from . import pdf_resources
        try:
            icc = len(job.icc_override) if job.icc_override is not None else 0
            cost = pdf_resources.estimate(job.tiff_path, icc_bytes=icc)
            findings = pdf_resources.assess(cost, work_dir)
        except Exception as e:  # noqa: BLE001 — never block a print on the estimate itself
            logger.info("PDF resources not estimated (%s: %s)", type(e).__name__, e)
            return
        logger.info("PDF job estimate: %d x %d px, %s %d-bit (%s), memory about %.2f GB "
                    "(at least %.2f GB), PDF about %.2f GB, temporary disk about %.2f GB",
                    cost.width, cost.height, cost.compression, cost.bits, cost.reader,
                    cost.memory_estimate_bytes / 1e9, cost.memory_min_bytes / 1e9,
                    cost.pdf_estimate_bytes / 1e9, cost.temp_disk_estimate_bytes / 1e9)
        for f in findings:
            if f.kind == "refusal":
                logger.warning("Print refused, %s: %s", f.code, f.text)
                raise Z9ResourceError(f.code, f.text, **f.params)
            if f.kind == "risk":
                logger.warning("Resources, %s: %s", f.code, f.text)
                result.warnings.append(f.text)

    def _note_large_pdf(self, job: PrintJob, built: dict, result: PrintResult) -> None:
        """The built PDF against what is not verified on the Z9 (``pdf_resources``): the page
        beyond 200 inches, the image stream's real length beyond 2^31 − 1. Logged and in
        ``result.warnings``; the job goes on unchanged."""
        from . import pdf_resources
        logger.info("PDF image stream: %d bytes for %d bytes of pixels",
                    built.get("stream_bytes", 0), built.get("raw_bytes", 0))
        found = [pdf_resources.page_finding(*pdf_page_mm(job),
                                            pjl_length_mm=pjl_geometry(job)["paperlength"]
                                            / PJL_PER_MM),
                 pdf_resources.stream_finding(built.get("stream_bytes", 0),
                                              built.get("raw_bytes", 0), measured=True)]
        for f in filter(None, found):
            logger.warning("Not verified on the Z9, %s: %s", f.code, f.text)
            result.warnings.append(f.text)

    def _transmit(self, prn_path: Path, total: int, progress) -> int:
        """Send a built PRN, both print paths: ``sending`` progress in bytes sent of ``total``
        (at most every ``pcl3gui.PROGRESS_INTERVAL_S``, and at the end), and an interrupted
        transmission says how much left the machine. Never resent automatically."""
        from . import pcl3gui
        sent = {"n": 0}
        tick = pcl3gui._Throttle(
            lambda d, t: progress("sending", prn=prn_path, done=d, total=t), total)

        def on_sent(n: int, _total: int) -> None:
            sent["n"] = n
            tick(n)

        try:
            return self.send_raw(prn_path, on_sent=on_sent)
        except Z9SendError as e:
            if sent["n"] == 0:
                raise Z9SendError(f"{e}. No byte of the job was sent.") from e
            raise Z9SendError(
                f"Transmission interrupted after {sent['n']} of {total} bytes ({e}). The Z9 "
                "may have received part of the job: check its front panel before printing "
                "again. freeglaz never resends a job automatically.") from e

    def _send_pcl3gui(self, job: PrintJob, prn_path: Path, progress, result: PrintResult,
                      start: float, control: Optional[PrintControl]) -> PrintResult:
        """PCL3GUI branch of ``send``: streamed raster PRN, decoding check, transmission."""
        import time
        from . import pcl3gui

        g = pjl_geometry(job)
        ident = pjl_job_identity(job)
        progress("raster", output=prn_path)
        build = pcl3gui.build_prn(
            job, prn_path, g,
            username=ident["username"], timestamp=ident["timestamp"],
            job_uuid=ident["job_uuid"],
            job_name=f"{ident['job_filename']} PCL3GUI (1 page) - freeglaz",
            on_progress=lambda d, t: progress("raster", output=prn_path, done=d, total=t),
            cancel=control,
        )
        result.prn_path = prn_path
        result.prn_size_bytes = build.size
        result.quantization = dict(build.quantization)
        q = build.quantization
        logger.info(
            "PCL3GUI quantisation: source %s-bit, requested %s, applied %s (%s%s), %.3f s; "
            "PRN %d bytes, raster built in %.1f s",
            q.get("source_bits"), q.get("requested"), q.get("applied"),
            q.get("algorithm") or q.get("note", ""),
            (", mask sha256 " + q["mask_sha256"]) if q.get("mask_sha256")
            else (", kernel sha256 " + q["native_sha256"]) if q.get("native_sha256") else "",
            q.get("seconds", 0.0), build.size, build.seconds)
        # Measured here, after encoding (the preview only had row_bytes_estimate); compared
        # with what the Z9 has received from freeglaz, width and length apart.
        logger.info(
            "PCL3GUI raster %d x %d px at %d ppi; longest row measured: %d bytes "
            "(estimated before encoding: at most about %d)%s%s", build.width,
            build.height, build.ppi, build.max_row_bytes,
            pcl3gui.row_bytes_estimate(build.width),
            "; longer than any row the Z9 has received from freeglaz (%d bytes)"
            % pcl3gui.LONGEST_ROW_RECEIVED_BYTES
            if build.max_row_bytes > pcl3gui.LONGEST_ROW_RECEIVED_BYTES else "",
            "; wider than any raster freeglaz has printed (%d px)"
            % pcl3gui.WIDEST_RASTER_PRINTED_PX
            if build.width > pcl3gui.WIDEST_RASTER_PRINTED_PX else "")

        # Safety check in place of the PDF preflight: the PRN must decode back to
        # exactly the rows that were encoded, under the expected header.
        progress("raster_check", prn=prn_path)
        try:
            pcl3gui.verify_prn(
                build, cancel=control,
                on_progress=lambda d, t: progress("raster_check", prn=prn_path, done=d, total=t),
            )
            # Point of no return: after this, a cancel request is refused.
            if control is not None:
                control.begin_transmission()
        except Z9PrintCancelled:
            prn_path.unlink(missing_ok=True)
            raise

        # From here on the job leaves the machine: no cancellation, no automatic resend.
        progress("send", prn=prn_path, host=self._client.host)
        rc = self._transmit(prn_path, build.size, progress)
        result.nc_returncode = rc
        result.sent = (rc == 0)
        result.duration_seconds = time.time() - start
        progress("done", result=result, quant_requested=build.quantization.get("requested"),
                 quant_applied=build.quantization.get("applied"),
                 quant_seconds=build.quantization.get("seconds"))
        return result

    # -----------------------------------------------------------
    # Internals - PDF/X-4 construction
    # -----------------------------------------------------------

    def _load_tiff_for_pdf(self, tiff_path, orientation: int = 0):
        """
        Load an RGB TIFF and return (raw_be, w, h, icc_bytes).

        16-bit pixels pass through as-is; 8-bit pixels are promoted to
        full-range 16-bit. Returns the pixels in big-endian (native PDF
        16-bit format), row by row: ``raw_be`` is a flat byte view
        (``memoryview``) of the one array that holds them, not a copy.
        Raises Z9PrintError if the format is incompatible.
        """
        tiff_path = Path(tiff_path)
        with TiffFile(tiff_path) as tif:
            page = tif.pages[0]
            # tifffile decodes none/Deflate/PackBits/LZMA itself; LZW, JPEG, ZSTD...
            # need imagecodecs (not shipped): libvips decodes those (same samples).
            arr = tif.asarray() if tiff_codecs.tifffile_decodes(page.compression) else None

            icc_data = None
            if 34675 in page.tags:
                icc_data = bytes(page.tags[34675].value)
        if arr is None:
            try:
                arr = tiff_codecs.read_all(tiff_path)
            except Exception as e:  # noqa: BLE001 — pyvips.Error, unsupported format
                raise Z9PrintError(f"TIFF pixels cannot be decoded ({page.compression.name}): {e}") from e

        # Shape normalization
        if arr.ndim == 2:
            arr = np.stack([arr, arr, arr], axis=-1)
        if arr.ndim != 3:
            raise Z9PrintError(f"Unsupported TIFF shape: {arr.shape}")
        if arr.shape[2] < 3:
            raise Z9PrintError(f"TIFF must have >=3 RGB channels: {arr.shape}")

        arr = arr[..., :3]

        # Bit depth: the print path is natively 16-bit. A genuine 16-bit TIFF
        # passes through unchanged; an 8-bit TIFF is promoted to full-range
        # 16-bit. ×257 maps 0..255 onto 0..65535 exactly (255*257 == 65535),
        # unlike a bare <<8 which caps at 65280 and would skew the white point.
        # Same idiom as the calibration-chart path (chart.py). Any other dtype
        # (float, 32-bit…) is still rejected.
        if arr.dtype == np.uint8:
            arr = arr.astype(np.uint16) * 257
        elif arr.dtype != np.uint16:
            raise Z9PrintError(f"TIFF not 8/16-bit: dtype={arr.dtype}")

        # Rotation of the CONTENT (landscape/portrait orientation) TO THE BUFFER:
        # np.rot90 CCW, k = orientation//90. The buffer is really rotated -> the
        # PDF contains a standard upright image (no firmware /Rotate). For
        # 90/270, the px shape is transposed (H,W)->(W,H), consistent with the
        # transposed mm dims that the caller already passed to
        # compute_geometry / job.
        if orientation:
            arr = np.rot90(arr, k=orientation // 90)

        # Big-endian conversion (native PDF), one copy in C order (rotation included): its
        # memory is handed to zlib as it is, through the buffer protocol, as a flat byte view.
        # The same bytes as tobytes(), without that second copy of the image (note 199 §12.5).
        arr_be = arr.astype(">u2", order="C")
        h, w, _ = arr_be.shape
        raw = memoryview(arr_be.reshape(-1).view(np.uint8))

        return raw, w, h, icc_data

    def _build_pdf(self, pixels: list, px_w, px_h, icc_data, icc_name,
                   output_pdf: Path, job: PrintJob, prn_follows: bool = False,
                   report: Optional[dict] = None):
        """
        Build the PDF/X-4 according to the freeglaz formula.

        ``pixels``: a one-item list holding the big-endian pixels (``_load_tiff_for_pdf``),
        emptied here: the caller keeps no reference, and the pixels are freed once their
        Flate stream exists. The stream is then held only until pikepdf has its own copy.

        Geometric formula (empirically validated):
          - The image is ALWAYS placed at y = margins["bottom"] from the bottom
            of the PDF, regardless of the desired offset_y on the sheet. This
            value is 17.4mm in MANUALFEED and 5mm in ROLL.
          - The offset_y is encoded in TOPMARGIN PJL only (the firmware
            applies this translation to position the image in the page).
          - The offset_x IS encoded directly in the X position of the PDF
            (no horizontal flip), except for ``page_layout == "z9pro_roll"``
            where the image goes under the PJL window the Z9 Pro centres on the
            roll (see PAGE_LAYOUT_Z9PRO_ROLL).

        Consequence: the firmware does a vertical translation of the PDF, so
        the bottom of the PDF (y=margin_bottom) corresponds to the TOP edge of
        the image on the sheet. The same mechanics apply in MANUALFEED and ROLL,
        only the mechanical margin constants change.
        """
        margin_bottom_mm = MECHANICAL_MARGINS_MM[job.media_source]["bottom"]

        if job.page_layout == PAGE_LAYOUT_Z9PRO_ROLL:
            # Z9 Pro on a roll: MediaBox = the measured roll width, so where the
            # firmware puts it no longer depends on its alignment rule; the image
            # is drawn inside the PJL window, which the Pro centres on the roll.
            # The PJL (PAPERWIDTH, margins, GE) is exactly the "paperwidth" one.
            page_w_mm = job.sheet_w_mm
            x_mm = z9pro_roll_image_x_mm(job.sheet_w_mm, job.offset_x_mm, job.image_w_mm)
        else:
            # MediaBox width = PAPERWIDTH (content + margins), NOT the media width.
            # This mirrors build_prn's PAPERWIDTH (offset_x + image_w + right
            # margin), so the PDF page box and the PJL PAPERWIDTH describe the same
            # width; the Z9 places both on the same edge. (On a Z9 Pro roll the
            # two are placed differently, the window being centred: equal widths
            # did not make them coincide there, hence the "z9pro_roll" layout.)
            right_margin_mm = MECHANICAL_MARGINS_MM[job.media_source]["right"]
            page_w_mm = job.offset_x_mm + job.image_w_mm + right_margin_mm
            x_mm = job.offset_x_mm

        page_w_pt = mm_to_pt(page_w_mm)
        page_h_pt = mm_to_pt(job.sheet_h_mm)
        img_w_pt = mm_to_pt(job.image_w_mm)
        img_h_pt = mm_to_pt(job.image_h_mm)

        x_pt = mm_to_pt(x_mm)
        y_pt = mm_to_pt(margin_bottom_mm)         # per media_source

        # 16-bit Flate image stream, the pixels freed as soon as it exists (their only
        # reference). Its length is the size of the PDF, known only now: the free space is
        # checked before anything is written (with the PRN beside it, in send).
        raw = pixels.pop()
        raw_bytes = len(raw)
        compressed = zlib.compress(raw, level=6)
        del raw
        from . import pdf_resources
        if report is not None:
            report.update(stream_bytes=len(compressed), raw_bytes=raw_bytes)
        pdf_need = len(compressed) + len(icc_data) + pdf_resources.PDF_OVERHEAD_BYTES
        # pikepdf writes over an existing PDF through a temporary file renamed at the end: the
        # new PDF needs its whole size while the old one is still there. The PRN that send()
        # writes next, beside it under the same name, is written in place: by then the old PDF
        # and the old PRN are both gone.
        folder = Path(output_pdf).parent
        _require_space(folder, pdf_need, "the PDF")
        if prn_follows:
            _require_space(folder, 2 * pdf_need + pdf_resources.PRN_HEADER_BYTES,
                           "the PDF and the PRN",
                           replaced=_file_bytes(Path(output_pdf))
                           + _file_bytes(Path(output_pdf).with_suffix(".prn")))

        pdf = pikepdf.Pdf.new()

        # ICC profile shared between image and OutputIntent
        icc_stream = pdf.make_indirect(Stream(pdf, icc_data))
        icc_stream["/N"] = 3   # RGB

        image_stream = pdf.make_indirect(Stream(pdf, compressed))
        del compressed      # pikepdf holds its own copy, now the only one
        image_stream["/Type"] = Name("/XObject")
        image_stream["/Subtype"] = Name("/Image")
        image_stream["/Width"] = px_w
        image_stream["/Height"] = px_h
        image_stream["/BitsPerComponent"] = 16
        image_stream["/ColorSpace"] = Array([Name("/ICCBased"), icc_stream])
        image_stream["/Filter"] = Name("/FlateDecode")
        image_stream["/Intent"] = Name("/RelativeColorimetric")

        resources = pdf.make_indirect(Dictionary({
            "/ProcSet": Array([Name("/PDF"), Name("/ImageC")]),
            "/XObject": Dictionary({"/Im0": image_stream}),
        }))

        # Content stream - placement
        content_bytes = (
            "q\n"
            f"{img_w_pt:.6f} 0 0 {img_h_pt:.6f} {x_pt:.6f} {y_pt:.6f} cm\n"
            "/Im0 Do\n"
            "Q\n"
        ).encode("ascii")
        content_stream = pdf.make_indirect(Stream(pdf, content_bytes))

        # Page (CropBox/BleedBox deliberately omitted - Affinity behavior)
        page = pdf.make_indirect(Dictionary({
            "/Type": Name("/Page"),
            "/MediaBox": Array([0, 0, page_w_pt, page_h_pt]),
            "/TrimBox": Array([0, 0, page_w_pt, page_h_pt]),
            "/Resources": resources,
            "/Contents": content_stream,
        }))
        pages = pdf.make_indirect(Dictionary({
            "/Type": Name("/Pages"),
            "/Kids": Array([page]),
            "/Count": 1,
        }))
        page["/Parent"] = pages

        # OutputIntent - same ICC as the image -> APPE transparent (no APPE-side
        # conversion). NB device passthrough itself needs this embedded profile
        # to BE the resident (the firmware decodes device->ink via it).
        output_intent = pdf.make_indirect(Dictionary({
            "/Type": Name("/OutputIntent"),
            "/S": Name("/GTS_PDFX"),
            "/OutputConditionIdentifier": String(icc_name),
            "/OutputCondition": String(icc_name),
            "/Info": String(icc_name),
            "/DestOutputProfile": icc_stream,
        }))

        # XMP Metadata (GTS_PDFXVersion like Affinity)
        xmp = (
            "<?xpacket begin='﻿' id='W5M0MpCehiHzreSzNTczkc9d'?>\n"
            "<x:xmpmeta xmlns:x='adobe:ns:meta/'>\n"
            " <rdf:RDF xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#'>\n"
            "  <rdf:Description rdf:about=''\n"
            "    xmlns:pdfxid='http://www.npes.org/pdfx/ns/id/'>\n"
            "   <pdfxid:GTS_PDFXVersion>PDF/X-4</pdfxid:GTS_PDFXVersion>\n"
            "  </rdf:Description>\n"
            " </rdf:RDF>\n"
            "</x:xmpmeta>\n"
            "<?xpacket end='w'?>"
        ).encode("utf-8")
        metadata = pdf.make_indirect(Stream(pdf, xmp))
        metadata["/Type"] = Name("/Metadata")
        metadata["/Subtype"] = Name("/XML")

        pdf.Root["/Type"] = Name("/Catalog")
        pdf.Root["/Pages"] = pages
        pdf.Root["/OutputIntents"] = Array([output_intent])
        pdf.Root["/Metadata"] = metadata

        pdf.save(output_pdf, min_version="1.6", compress_streams=True)

    # -----------------------------------------------------------
    # Internals - PJL construction
    # -----------------------------------------------------------

    def _build_pjl_header(self, job, username, timestamp,
                          job_uuid, job_filename,
                          paperwidth, paperlength,
                          topmargin, leftmargin,
                          bottommargin_pjl,
                          etm, elm, erm, ebm, ew, el):
        """
        Build the list of PJL header lines.

        The line order reproduces the PJL format expected for an
        APPE PDF/X-4 job.

        Job identifiers:
        - ``JOB NAME`` : ``"<sanitized_filename> (1 page) - freeglaz"`` -
          unique per source file, readable on the EWS / front panel side.
        - ``JobAcct5`` : fresh UUID4 per print. Without it, 2 consecutive PRNs
          with the same JOB NAME were considered identical by the Z9 queue and
          silently overwrote the previous one.
        - ``JobAcct6`` / ``JobAcct7`` : application name + version
          (freeglaz + ``_FREEGLAZ_VERSION``), in the expected PJL JobAcct format.
        - ``JobAcct16`` : UUID4 of the application instance, stable for
          the whole process lifetime (cf. ``_APP_INSTANCE_UUID``). Allows
          grouping all jobs of the same freeglaz session.
        """
        # JOB NAME in PJL format: "<filename> (1 page) - App".
        # We keep "(1 page)" literal because all our PDF/X-4 are
        # single-page (1 image per sheet - no step & repeat in freeglaz).
        job_name = f"{job_filename} (1 page) - freeglaz"
        return [
            "@PJL RESET",
            f'@PJL JOB NAME="{job_name}"',
            "@PJL SET GLVERSION = 1.0",
            f"@PJL SET COPIES = {job.copies}",
            f"@PJL SET CUTTER = {job.cutter}",
            f'@PJL SET JOBATTR = "JobAcct1={username}"',
            f'@PJL SET JOBATTR = "JobAcct4={timestamp}"',
            f'@PJL SET JOBATTR = "JobAcct5={job_uuid}"',
            '@PJL SET JOBATTR = "JobAcct6=freeglaz"',
            f'@PJL SET JOBATTR = "JobAcct7={_FREEGLAZ_VERSION}"',
            '@PJL SET JOBATTR = "JobAcct11=osx"',
            '@PJL SET JOBATTR = "JobAcct15=freeglaz"',
            f'@PJL SET JOBATTR = "JobAcct16={_APP_INSTANCE_UUID}"',
            "@PJL SET JOBSOURCE = APPLICATION",
            "@PJL SET MATCHEXACTMEDIA = OFF",
            "@PJL SET MISMATCHACTION = HOLD",
            "@PJL SET PRINTINGORDER = DIRECT",
            f'@PJL SET TIMESTAMP = "{timestamp}"',
            f'@PJL SET USERNAME = "{username}"',
            f"@PJL SET PAPERWIDTH = {paperwidth}",
            f"@PJL SET PAPERLENGTH = {paperlength}",
            f"@PJL SET TOPMARGIN = {topmargin}",
            f"@PJL SET LEFTMARGIN = {leftmargin}",
            f"@PJL SET BOTTOMMARGIN = {bottommargin_pjl}",
            f"@PJL SET RIGHTMARGIN = {RIGHTMARGIN_PJL}",
            "@PJL SET COLORSPACE = DEVICECALIBRATED",
            f"@PJL SET RENDERINTENT = {RENDERINTENT_DEFAULT}",
            f"@PJL SET RENDERMODE = {job.rendermode}",
            "@PJL SET CROPMARKS = OFF",
            f"@PJL SET DRYTIME = {job.drytime}",
            "@PJL SET ECONOMODE = OFF",
            f"@PJL SET EFFECTIVEBOTTOMMARGIN = {ebm}",
            f"@PJL SET EFFECTIVELEFTMARGIN = {elm}",
            f"@PJL SET EFFECTIVELENGTH = {el}",
            f"@PJL SET EFFECTIVERIGHTMARGIN = {erm}",
            f"@PJL SET EFFECTIVETOPMARGIN = {etm}",
            f"@PJL SET EFFECTIVEWIDTH = {ew}",
            "@PJL SET EMULATEDPRINTER = NONE",
            f"@PJL SET GLOSSENHANCER = {job.gloss}",
            "@PJL SET MARGINLAYOUT = STANDARD",
            "@PJL SET MARGINS = NORMAL",
            f"@PJL SET MAXDETAIL = {job.max_detail}",
            f'@PJL SET MEDIAID = "{job.paper_id}"',
            f"@PJL SET MEDIASOURCE = {job.media_source}",
            "@PJL SET NESTMODE = OFF",
            # The copies are the job's (COPIES above); the page itself is printed once.
            # HP's SDK documents job copies as "multiplicative with the surface copies":
            # N in both variables could print N x N sheets. Never observed on the Z9,
            # but one copy per page can never print more than the N copies asked for.
            "@PJL SET PAGECOPIES = 1",
            "@PJL SET PRINTAREA = FULLSIZE",
            f"@PJL SET PRINTQUALITY = {job.quality}",
            "@PJL SET RET = ON",
            "@PJL SET STARTPRINTING = IMMEDIATELY",
            "@PJL SET UNIDIRECTIONAL = OFF",
            "@PJL SET YCUTTER = OFF",
            "@PJL ENTER LANGUAGE=PDF",
        ]

    # -----------------------------------------------------------
    # PRN inspection (utility for debugging)
    # -----------------------------------------------------------

    @staticmethod
    def inspect_prn(prn_path: Union[str, Path]) -> dict:
        """
        Extract the PJL header of a .prn and return the parsed parameters.

        :param prn_path: path of the .prn
        :return: dict of PJL parameters and PDF payload size
        """
        prn_path = Path(prn_path)
        with open(prn_path, "rb") as f:
            data = f.read()

        # Find the end of the PJL header (= just before @PJL ENTER LANGUAGE=PDF + newline)
        marker = b"@PJL ENTER LANGUAGE="
        idx = data.find(marker)
        if idx < 0:
            raise Z9PrintError(f"PJL header not found in {prn_path}")

        # Include the full ENTER LANGUAGE line
        end_of_header = data.find(b"\n", idx) + 1
        header_text = data[:end_of_header].decode("utf-8", errors="replace")

        params = {}
        for line in header_text.splitlines():
            line = line.strip()
            if line.startswith("@PJL SET "):
                rest = line[len("@PJL SET "):]
                if " = " in rest:
                    k, v = rest.split(" = ", 1)
                    params[k.strip()] = v.strip().strip('"')

        # Find the end of the PDF (before the final UEL)
        uel_pos = data.rfind(UEL)
        payload_start = end_of_header
        payload_end = uel_pos if uel_pos > payload_start else len(data)

        return {
            "prn_path": str(prn_path),
            "total_size": len(data),
            "header_size": end_of_header,
            "payload_size": payload_end - payload_start,
            "language": header_text.split("LANGUAGE=")[-1].strip(),
            "params": params,
        }
