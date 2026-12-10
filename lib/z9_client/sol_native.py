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

"""NATIVE Z9 (SOL) measurement channel — raw socket transport, no DLL or Windows.

The Z9's embedded spectrophotometer is driven in pseudo-HTTP PLAIN TEXT
wrapped in a PJL JetDirect wrapper, over a SINGLE TCP socket on port 9100:
no TLS, no authentication, no handshake (the 1st byte sent is
already the PJL preamble). Framing: lines in ``\\n`` (NO CRLF, NO
``Host:``, NO HTTP version on the request line), body prefixed by
``Content-Length`` -> **raw socket mandatory** (``http.client``/``requests``
would impose Host/CRLF/version, absent from this dialect).

The byte sequences below are the EXACT wire format expected by the
Z9's native colorimetry channel (port 9100).

This native channel is meant to become the PRIMARY measurement channel (chart
with N free patches, standalone, cross-platform); the ``scan_only`` firmware stays
secondary (parity with the firmware measurement channel).

Milestones:
- **Milestone 1** (``probe_status``) — VALIDATED live: open SOL, read status,
  close. Harmless (no measurement).
- **Milestone 2** (``measure``) — full measurement: POST /Colorimetry/Scan + poll
  status + GET /Colorimetry/Result -> CGATS. HARDWARE ACT (the spectro scans the
  loaded chart). Dry-run by default on the CLI side; ``--go`` required to scan.
- **Coupled measurement** (``print_and_measure``) — the chart sent as a RasterStream
  (``POST /Colorimetry/Print``), printed, then measured, on the same connection. The
  Z9 and the Z9 Pro read it correctly; it is the Z9 Pro's only way to measure (the
  scan alone crashes its firmware). HARDWARE ACT.
"""
from __future__ import annotations

import logging
import socket
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

# No hardcoded DEFAULT_HOST: the spectro (port 9100) follows the RESOLVED IP — `host`
# is required. The callers (chart_scan_job, CLI `chart scan`) already pass
# `client.host`; the standalone CLI `_cli` resolves via Z9Client.from_env() (IP config).
DEFAULT_PORT = 9100        # JetDirect

logger = logging.getLogger(__name__)

# ── EXACT bytes of the native Z9 dialect (required wire format) ────────────────
PJL_ENTER_SOL = b"\x1b%-12345X@PJL ENTER LANGUAGE = SOL\n"   # open, 35 b
PJL_CLOSE = b"\x1b%-12345X@PJL EOJ\n\x1b%-12345X"            # EOJ + UEL, end C2S
REQ_STATUS = b"GET /Colorimetry/Status\n"                    # exactly 24 b
REQ_RESULT = b"GET /Colorimetry/Result\n"                    # -> CGATS in the body

# EXACT parameters of the POST /Colorimetry/Scan (A3 multipass chart, 464 patches).
# Field order reproduced as-is (313-byte body). For milestone 2 we
# replay THESE values so the CGATS is comparable to the firmware measurement channel.
REFERENCE_SCAN_FIELDS = [
    ("DistanceUnits", "Inches"),
    ("SkewMarksType", "Both"),
    ("ZeroReference", "MediaEdges"),
    ("ColorStabTime", "0"),
    ("ScanMeasures", "Spectral"),
    ("NumPatches", "464"),
    ("PatchesPerRow", "18"),
    ("NumScansPerPatch", "1"),
    ("GridType", "HexagonalShiftFirst"),
    ("SkewMarksToPatch_X", "0.594443"),
    ("FirstPatch_X", "1.22529"),
    ("FirstPatch_Y", "2.06272"),
    ("ToNextPatch_X", "0.560295"),
    ("ToNextPatch_Y", "0.512666"),
]

# OperationStatus (wire text). Success = OP_FINISHED_OK.
SCAN_SUCCESS = "OP_FINISHED_OK"
# Failure substrings (undocumented failure names — broad guard).
SCAN_ERROR_HINTS = ("ERROR", "FAIL", "CANCEL", "TIMEOUT", "SKEW", "ABORT")


class SolResponse:
    """A pseudo-HTTP response from the SOL channel."""

    def __init__(self, status_line: str, headers: dict, body: bytes):
        self.status_line = status_line   # e.g. "HTTP/1.1 200 OK"
        self.headers = headers           # headers (lowercase keys)
        self.body = body                 # raw body (Content-Length bytes)

    def fields(self) -> dict:
        """Body ``key = value\\n`` -> dict (e.g. ``OperationStatus`` = ``IDLE``)."""
        out = {}
        for line in self.body.decode("ascii", "replace").splitlines():
            if " = " in line:
                key, val = line.split(" = ", 1)
                out[key.strip()] = val.strip()
        return out

    def __repr__(self) -> str:
        return f"<SolResponse {self.status_line!r} body={len(self.body)}o>"


def _read_line(sock: socket.socket) -> bytes:
    """Read up to and including ``\\n``, byte by byte (LF dialect, no CRLF)."""
    buf = bytearray()
    while True:
        c = sock.recv(1)
        if not c:                        # socket closed by the peer
            break
        buf += c
        if c == b"\n":
            break
    return bytes(buf)


def _read_response(sock: socket.socket) -> SolResponse:
    """Read ONE response: status line, headers (terminated by a blank line),
    then ``Content-Length`` bytes of body (0 if the header is absent)."""
    status_line = _read_line(sock).rstrip(b"\n").decode("ascii", "replace")
    if not status_line:
        raise ConnectionError("empty SOL response (socket closed?)")
    headers: dict = {}
    while True:
        line = _read_line(sock)
        if line in (b"\n", b"", b"\r\n"):    # blank line = end of headers
            break
        txt = line.rstrip(b"\n").decode("ascii", "replace")
        if ":" in txt:
            key, val = txt.split(":", 1)
            headers[key.strip().lower()] = val.strip()
    n = int(headers.get("content-length", "0"))
    body = bytearray()
    while len(body) < n:
        chunk = sock.recv(n - len(body))
        if not chunk:
            break
        body += chunk
    return SolResponse(status_line, headers, bytes(body))


def build_scan_body(fields=REFERENCE_SCAN_FIELDS) -> bytes:
    """Serialize the scan fields into a ``key: value\\n`` text body (order preserved)."""
    return "".join(f"{k}: {v}\n" for k, v in fields).encode("ascii")


def build_scan_request(body: bytes) -> bytes:
    """Assemble the POST /Colorimetry/Scan request (LF headers + Content-Length)."""
    head = (b"POST /Colorimetry/Scan\n"
            b"Content-Type: text/plain\n"
            b"Content-Length: %d\n\n" % len(body))
    return head + body


class SolSession:
    """SOL session over a single 9100 socket (all ops go through it).

    Opens the session (PJL ENTER SOL) on entry, closes it cleanly (EOJ + UEL
    + close) on exit — even on exception (never leaves a 9100 socket
    open). Responses are pipelined: we read exactly one per request.
    """

    def __init__(self, host: str, port: int = DEFAULT_PORT,
                 timeout: float = 30.0):
        self.host, self.port, self.timeout = host, port, timeout
        self._sock: Optional[socket.socket] = None

    def __enter__(self) -> "SolSession":
        self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self._sock.settimeout(self.timeout)
        self._sock.sendall(PJL_ENTER_SOL)
        return self

    def __exit__(self, *exc) -> None:
        if self._sock is not None:
            try:
                self._sock.sendall(PJL_CLOSE)
            except OSError:
                pass
            self._sock.close()
            self._sock = None

    def _request(self, raw: bytes) -> SolResponse:
        assert self._sock is not None, "session not open"
        self._sock.sendall(raw)
        return _read_response(self._sock)

    def get_status(self) -> SolResponse:
        return self._request(REQ_STATUS)

    def post_scan(self, body: bytes) -> SolResponse:
        return self._request(build_scan_request(body))

    def get_result(self) -> SolResponse:
        return self._request(REQ_RESULT)


def probe_status(host: str, port: int = DEFAULT_PORT,
                 timeout: float = 10.0) -> SolResponse:
    """MILESTONE 1 — minimal HARMLESS dialogue (open SOL, read status, close).
    NO POST /Scan, NO measurement."""
    with SolSession(host, port, timeout) as s:
        return s.get_status()


def measure(host: str, port: int = DEFAULT_PORT,
            fields=REFERENCE_SCAN_FIELDS, poll_interval: float = 1.5,
            on_status=None) -> bytes:
    """MILESTONE 2 — full measurement of a LOADED chart -> CGATS (bytes).

    ⚠️ HARDWARE ACT: triggers the spectro scan on the physically
    loaded chart. The ``fields`` must describe the real chart (by default = the
    464-patch reference chart). Sequence over a single session:
    POST /Scan (->202) -> poll GET /Status until OP_FINISHED_OK -> GET /Result.

    NO client-side DURATION timeout: a scan of any size (400, 2000, 20000 patches)
    runs to its END — it is the Z9 that concludes (OP_FINISHED_OK / error status),
    never a client clock. A fixed timeout would arbitrarily kill long scans (2000
    patches sat right at the edge of the old 1500 s cap → flaky). The SOL session
    is NEVER torn down on a duration basis (that would risk aborting the spectro
    pass mid-scan); it closes only on genuine completion / error / disconnection.

    The ONLY time bound is per-request: the SolSession socket timeout
    (``max(60, poll_interval*4)`` s). A RUNNING scan keeps answering STATUS polls;
    if the Z9 stops answering a poll within that window, that is a DISCONNECTION
    (distinct from "scan too long") → raised as an explicit "Z9 unreachable"
    error, NOT a duration timeout.

    :param on_status: optional callback(operation_status:str, fields:dict) at each poll.
    :raises RuntimeError: failure status, POST refused, or Z9 unreachable (no STATUS response).
    :return: the raw CGATS (body of GET /Result).
    """
    poll_timeout = max(60.0, poll_interval * 4)
    with SolSession(host, port, timeout=poll_timeout) as s:
        post = s.post_scan(build_scan_body(fields))
        if "202" not in post.status_line and "200" not in post.status_line:
            raise RuntimeError(f"POST /Scan refused: {post.status_line!r}")

        last = None
        while True:
            try:
                st = s.get_status()
            except OSError as e:
                # The Z9 did not answer this STATUS poll within the socket timeout.
                # A running scan keeps answering → this is a DISCONNECTION, not a
                # "scan too long". We do NOT retry on the same session (a timed-out
                # read desyncs the pipelined protocol); we surface a clear error.
                raise RuntimeError(
                    f"Z9 unreachable during scan (no STATUS response within "
                    f"{poll_timeout:.0f}s): {e}") from e
            op = st.fields().get("OperationStatus", "?")
            if op != last:
                if on_status:
                    on_status(op, st.fields())
                last = op
            if op == SCAN_SUCCESS:
                break
            if any(h in op.upper() for h in SCAN_ERROR_HINTS):
                raise RuntimeError(f"measurement failed: OperationStatus = {op}")
            time.sleep(poll_interval)

        res = s.get_result()
        if "200" not in res.status_line or not res.body:
            raise RuntimeError(f"GET /Result invalid: {res.status_line!r}")
        return res.body


# ── Coupled measurement: print and measure in one session ─────────────────────────────
# The printer prints a chart sent as a RasterStream (``rasterstream``), then measures it,
# on the same connection. Status replies carry ``OperationStatus`` and ``PrinterStatus``.
PRINT_REQUEST_HEAD = b"POST /Colorimetry/Print\nContent-Type: application/x-vcd-rstream\n\n"
# Operation states during which the printer works on the session (with
# PrinterStatus = COLORIMETRY), and the final failure states.
ACTIVE_STATES = frozenset({
    "IDLE", "PREPARING_PROCESS", "FINISHING_PROCESS", "PROCESSING", "PRINTING", "DRYING",
    "PREPARING_SCAN", "SCANNING", "CANCELLING", "WAITING_JOB_QUEUE"})
FAILURE_STATES = frozenset({
    "OP_FINISHED_ERROR", "OP_CANCELLED", "OP_CANCELLED_SCAN_ERROR",
    "OP_CANCELLED_TOO_MUCH_SKEW", "OP_TIMED_OUT"})
COUPLED_POLL_S = 15.0           # one status read every 15 s
COUPLED_OP_TIMEOUT_S = 1800.0   # longest wait for one network operation (send, reply)
_CONNECT_TIMEOUT_S = 10.0
_AFTER_COMMAND_S = 1.0          # pause after a command before the first status read
_MSG_NOSIGNAL = getattr(socket, "MSG_NOSIGNAL", 0)   # a reset raises, never SIGPIPE (Linux)


def _quiet(callback):
    """A progress callback whose errors are logged, never allowed to break the session."""
    if callback is None:
        return None

    def call(*args):
        try:
            callback(*args)
        except Exception:                          # noqa: BLE001
            logger.exception("progress callback failed (session goes on)")
    return call


class SolNotSent(RuntimeError):
    """Nothing was sent to the printer: no connection, or refused before the first byte."""


class SolSessionError(RuntimeError):
    """The session did not deliver a measurement. ``printed``: the print phase ended in
    success. ``footer_sent``: the session was closed with its footer."""

    def __init__(self, message: str, *, printed: bool, footer_sent: bool):
        super().__init__(message)
        self.printed, self.footer_sent = printed, footer_sent


class PrintFailed(SolSessionError):
    """Established print failure (refusal or failure state after activity): only the footer
    was sent after it. The stream may have reached the printer."""


class MeasureFailed(SolSessionError):
    """The chart printed; the measurement was refused or failed: only the footer was sent
    after it."""


class SolIndeterminate(SolSessionError):
    """The printer's state is unknown (no reply, connection cut, unreadable reply, failure
    without observed activity, session abandoned): nothing more was sent, not even the
    footer, and the connection was closed."""


@dataclass(frozen=True)
class CoupledResult:
    cgats: bytes
    footer_sent: bool


def _stamp() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _said(fields: dict) -> str:
    """A status reply as the printer wrote it, its fields in their order."""
    return ", ".join(f"{k} = {v}" for k, v in fields.items()) or "empty status"


class _Trace:
    """What the printer said during a coupled session, kept for diagnosis and logged: the
    commands, their replies, one entry per state (its first reading, its last when it differs,
    the number of readings; a change of ``Progress`` alone is the same state), the footer.

    Diagnosis only: nothing here ever raises or changes the session. A failure of the trace is
    logged and the session goes on as without it."""

    def __init__(self, entries: Optional[list]):
        self.entries = entries if entries is not None else []
        self.last: Optional[dict] = None             # the last status read, whatever the phase

    def _add(self, entry: dict) -> None:
        self.entries.append({"at": _stamp(), **entry})

    def command(self, phase: str, request: str) -> None:
        try:
            self._add({"phase": phase, "command": request})
            logger.info("SOL %s: %s", phase, request)
        except Exception:                          # noqa: BLE001
            logger.exception("SOL trace failed (session goes on)")

    def reply(self, phase: str, status_line: str, **extra) -> None:
        try:
            self._add({"phase": phase, "reply": status_line, **extra})
            logger.info("SOL %s: reply %r%s", phase, status_line,
                        "".join(f", {k} {v}" for k, v in extra.items()))
        except Exception:                          # noqa: BLE001
            logger.exception("SOL trace failed (session goes on)")

    def status(self, phase: str, fields: dict) -> None:
        try:
            self.last = dict(fields)
            prev = self.entries[-1] if self.entries else None
            if (prev is not None and prev.get("phase") == phase and "status" in prev
                    and _state(prev["status"]) == _state(fields)):
                prev["until"], prev["reads"] = _stamp(), prev["reads"] + 1
                if fields != prev["status"]:
                    prev["last"] = dict(fields)
                else:
                    prev.pop("last", None)
                return
            self._add({"phase": phase, "status": dict(fields), "reads": 1})
            logger.info("SOL %s: %s", phase, _said(fields))
        except Exception:                          # noqa: BLE001
            logger.exception("SOL trace failed (session goes on)")

    def footer(self, sent: bool) -> None:
        try:
            self._add({"footer": "sent" if sent else "not sent"})
            logger.info("SOL session closed, footer %s", "sent" if sent else "not sent")
        except Exception:                          # noqa: BLE001
            logger.exception("SOL trace failed (session goes on)")

    def last_status(self) -> str:
        """``; last status: …`` to follow a message, or nothing when no status was read."""
        try:
            return f"; last status: {_said(self.last)}" if self.last is not None else ""
        except Exception:                          # noqa: BLE001
            return ""


def _state(fields: dict) -> dict:
    return {k: v for k, v in fields.items() if k != "Progress"}


def _follow(sock: socket.socket, phase: str, *, poll: float, on_status, abandon,
            printed: bool, trace: Optional[_Trace] = None) -> tuple:
    """Read the status until the phase ends. A finish (``OP_FINISHED_OK``) counts only after
    activity was seen since the command; before that it is the end of the previous step and
    reading goes on. ``(True, status)``: finished; ``(False, status)``: failed after activity
    (established); ``status`` is the last status read.
    :raises SolIndeterminate: no reply, unreadable reply, failure without activity, abandon
    """
    trace = trace if trace is not None else _Trace(None)
    active_seen, last = False, None
    while True:
        if abandon is not None and abandon.is_set():
            raise SolIndeterminate(f"{phase}: session abandoned" + trace.last_status(),
                                   printed=printed, footer_sent=False)
        try:
            sock.sendall(REQ_STATUS, _MSG_NOSIGNAL)
            fields = _read_response(sock).fields()
        except (OSError, ConnectionError, ValueError) as e:
            raise SolIndeterminate(f"{phase}: status unreadable ({type(e).__name__}: {e})"
                                   + trace.last_status(),
                                   printed=printed, footer_sent=False) from e
        trace.status(phase, fields)
        op = fields.get("OperationStatus", "?")
        if (op, fields.get("Progress")) != last:
            last = (op, fields.get("Progress"))
            if on_status is not None:
                on_status(phase, op, fields)
        if op in ACTIVE_STATES and fields.get("PrinterStatus") == "COLORIMETRY":
            active_seen = True
        elif op == SCAN_SUCCESS:
            if active_seen:
                return True, fields
        elif op in FAILURE_STATES or (op not in ACTIVE_STATES
                                      and any(h in op.upper() for h in SCAN_ERROR_HINTS)):
            if active_seen:
                return False, fields
            raise SolIndeterminate(f"{phase}: {op} without activity since the command"
                                   f" ({_said(fields)})",
                                   printed=printed, footer_sent=False)
        if abandon is not None:
            abandon.wait(poll)
        else:
            time.sleep(poll)


def print_and_measure(host: str, stream_path, fields, *, port: int = DEFAULT_PORT,
                      before_raster=None, on_sent=None, on_status=None, on_cgats=None,
                      abandon=None, poll_interval: float = COUPLED_POLL_S,
                      op_timeout: float = COUPLED_OP_TIMEOUT_S,
                      trace: Optional[list] = None) -> CoupledResult:
    """Print the chart in ``stream_path`` (a RasterStream file) and measure it, in one SOL
    session: ``POST /Colorimetry/Print`` with the stream, status until the print ends,
    ``POST /Colorimetry/Scan`` with ``fields``, status until the measurement ends,
    ``GET /Colorimetry/Result``, footer.

    No limit on the duration of the print or of the measurement: the printer concludes.
    ``op_timeout`` bounds one network operation (sending the stream, waiting for a reply).
    Never a second attempt.

    :param before_raster: called before anything else, even the connection (a Z9 records
        there that a SOL print may follow); if it raises, nothing is sent
        (:class:`SolNotSent`)
    :param on_sent: ``(bytes sent, total)`` while the stream is sent
    :param on_status: ``(phase, OperationStatus, fields)`` on each change; phase ``print``
        or ``measure``
    :param on_cgats: receives the raw CGATS as soon as it arrives, before the footer; if it
        raises, the footer still leaves and the error is raised afterwards
    Errors in ``on_sent`` and ``on_status`` are logged and never stop the session.
    :param abandon: a ``threading.Event``; once set, the session stops at the next status
        read without sending anything more (:class:`SolIndeterminate`)
    :param trace: a list that receives, as the session goes, what the printer said (commands,
        replies, states, footer: see :class:`_Trace`); the caller keeps it whatever the outcome.
        Diagnosis only: it never changes what is sent, nor when, nor the outcome.
    A failure names the printer's state that ended it; an indeterminate outcome adds the last
    state read to its cause.
    :raises SolNotSent, PrintFailed, MeasureFailed, SolIndeterminate:
    """
    from pathlib import Path

    from .exceptions import Z9SendError
    from .printing import disable_sigpipe, stream_file

    stream_path = Path(stream_path)
    if not stream_path.is_file():
        raise SolNotSent(f"stream file missing: {stream_path}")
    scan_request = build_scan_request(build_scan_body(fields))
    on_sent, on_status = _quiet(on_sent), _quiet(on_status)
    trace = _Trace(trace)
    if before_raster is not None:
        try:
            before_raster()
        except Exception as e:
            raise SolNotSent(f"nothing sent: {e}") from e
    try:
        sock = socket.create_connection((host, port), timeout=_CONNECT_TIMEOUT_S)
    except OSError as e:
        raise SolNotSent(f"cannot connect to {host}:{port}: {e}") from e
    with sock:
        disable_sigpipe(sock)
        sock.settimeout(float(op_timeout))
        printed = False

        def fail(cls, message):
            try:
                sock.sendall(PJL_CLOSE, _MSG_NOSIGNAL)
                sent = True
            except OSError:
                sent = False
            trace.footer(sent)
            return cls(message, printed=printed, footer_sent=sent)

        def indeterminate(message, e=None):
            return SolIndeterminate(message + (f" ({type(e).__name__}: {e})" if e else "")
                                    + trace.last_status(),
                                    printed=printed, footer_sent=False)

        trace.command("print", "POST /Colorimetry/Print")
        try:
            sock.sendall(PJL_ENTER_SOL + PRINT_REQUEST_HEAD, _MSG_NOSIGNAL)
            stream_file(sock, stream_path, on_sent)
            reply = _read_response(sock)
        except (OSError, ConnectionError, ValueError, Z9SendError) as e:
            raise indeterminate("print: sending the chart or reading the reply failed", e) from e
        trace.reply("print", reply.status_line)
        if " 202 " not in f" {reply.status_line} ":
            raise fail(PrintFailed, f"print refused: {reply.status_line!r}")

        time.sleep(_AFTER_COMMAND_S)
        finished, status = _follow(sock, "print", poll=poll_interval, on_status=on_status,
                                   abandon=abandon, printed=False, trace=trace)
        if not finished:
            raise fail(PrintFailed, f"print failed: {_said(status)}")
        printed = True

        trace.command("measure", "POST /Colorimetry/Scan")
        try:
            sock.sendall(scan_request, _MSG_NOSIGNAL)
            reply = _read_response(sock)
        except (OSError, ConnectionError, ValueError) as e:
            raise indeterminate("measure: sending the request or reading the reply failed", e) from e
        trace.reply("measure", reply.status_line)
        if " 202 " not in f" {reply.status_line} ":
            raise fail(MeasureFailed, f"measurement refused: {reply.status_line!r}")

        time.sleep(_AFTER_COMMAND_S)
        finished, status = _follow(sock, "measure", poll=poll_interval, on_status=on_status,
                                   abandon=abandon, printed=True, trace=trace)
        if not finished:
            raise fail(MeasureFailed, f"measurement failed: {_said(status)}")

        trace.command("result", "GET /Colorimetry/Result")
        try:
            sock.sendall(REQ_RESULT, _MSG_NOSIGNAL)
            res = _read_response(sock)
        except (OSError, ConnectionError, ValueError) as e:
            raise indeterminate("result: request or reply failed", e) from e
        trace.reply("result", res.status_line, bytes=len(res.body))
        if "200" not in res.status_line or not res.body.startswith(b"CGATS"):
            raise indeterminate(f"result unreadable: {res.status_line!r}, {len(res.body)} bytes")

        try:
            if on_cgats is not None:
                on_cgats(res.body)
        finally:
            try:
                sock.sendall(PJL_CLOSE, _MSG_NOSIGNAL)
                footer_sent = True
            except OSError:
                footer_sent = False
            trace.footer(footer_sent)
        return CoupledResult(res.body, footer_sent)


# ── Milestone CLI (probe) ────────────────────────────────────────────────────

def _require_z9(host: str) -> None:
    """CLI guard: refuse any SOL dialogue unless the printer at ``host`` is a
    DesignJet Z9. This channel is proven on the Z9 only; the Z9 Pro firmware
    crashes on a scan sent this way (cf. ``printer_model.scan_supported``)."""
    from .client import Z9Client
    from .exceptions import Z9Error
    from .printer_model import classify, scan_supported

    client = Z9Client(host=host, timeout=10.0)
    try:
        ident = client.identification()
    except Z9Error as e:
        raise SystemExit(f"cannot identify the printer at {host}: {e}")
    finally:
        client.close()
    if not scan_supported(classify(ident)):
        model = ident.get("ModelName") or "not a DesignJet"
        raise SystemExit(f"{host} is {model}: the native SOL channel is only "
                         f"supported on the DesignJet Z9")


def _cli() -> None:
    import argparse
    from datetime import datetime
    from pathlib import Path

    ap = argparse.ArgumentParser(description="Probe the native SOL measurement channel (Z9).")
    ap.add_argument("op", nargs="?", default="status", choices=["status", "measure"],
                    help="status = milestone 1 (harmless); measure = milestone 2 (real scan)")
    ap.add_argument("--host", default=None,
                    help="Z9 IP (default: IP configuration resolution — "
                         "Z9_HOST/.env or active printer from store.json)")
    ap.add_argument("--go", action="store_true",
                    help="measure: ACTUALLY triggers the scan (otherwise dry-run)")
    ap.add_argument("--out", default=None, help="measure: output CGATS path")
    args = ap.parse_args()

    # explicit --host (standalone override) otherwise unified resolution (single source
    # = Z9Client.from_env: Z9_HOST > store.json active). No more hardcoded 192.168.1.50.
    if not args.host:
        from .client import Z9Client
        from .exceptions import Z9Error
        try:
            args.host = Z9Client.from_env().host
        except Z9Error as e:
            ap.error(f"no IP resolved ({e}) — pass --host <ip>")

    _require_z9(args.host)   # before ANY SOL connection, status probe included

    if args.op == "status":
        print(f"[milestone 1] SOL status probe → {args.host}:{DEFAULT_PORT} (harmless)")
        r = probe_status(args.host)
        print("  status line :", r.status_line)
        print("  fields      :", r.fields())
        print("  OperationStatus =", r.fields().get("OperationStatus"))
        return

    # op == measure
    body = build_scan_body()
    if not args.go:
        print("[milestone 2 — DRY-RUN] no scan triggered. POST /Colorimetry/Scan that WOULD be sent:")
        print("-" * 60)
        print(build_scan_request(body).decode("ascii"))
        print("-" * 60)
        print(f"Current state of the Z9 ({args.host}):")
        r = probe_status(args.host)
        print("  ", r.status_line, "|", r.fields())
        print("→ re-run with --go (chart loaded!) for the real measurement.")
        return

    out = Path(args.out) if args.out else Path("out") / (
        "sol_measure_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".cgats")
    out.parent.mkdir(parents=True, exist_ok=True)
    print(f"[milestone 2 — REAL MEASUREMENT] {args.host} → {out}")
    cgats = measure(args.host, on_status=lambda op, f: print(f"   OperationStatus = {op}"))
    out.write_bytes(cgats)
    print(f"  CGATS written: {out} ({len(cgats)} B)")


if __name__ == "__main__":
    _cli()
