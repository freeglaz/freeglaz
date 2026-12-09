"""TEST ONLY: a SOL printer on 127.0.0.1 (ephemeral port), for the coupled session of
``sol_native.print_and_measure``.

It reads one connection the way the dialect frames it (the PJL preamble, requests ended by
a newline, bodies by ``Content-Length``, the RasterStream by its records up to ``EJ``),
keeps every byte received in ``received``, the requests in ``events``, and replies as its
scenario says. The replies follow the format of the Z9's; they prove nothing about the
firmware.
"""
from __future__ import annotations

import socket
import struct
import threading
import time

PJL_ENTER_SOL = b"\x1b%-12345X@PJL ENTER LANGUAGE = SOL\n"
UEL = b"\x1b%-12345X"
ACCEPTED = b"HTTP/1.1 202 ACCEPTED\n\n"
REFUSED = b"HTTP/1.1 400 BAD REQUEST\n\n"
DONE = ("OP_FINISHED_OK", "READY")
NOMINAL_PRINT = [("PREPARING_PROCESS",), ("PRINTING", "COLORIMETRY", "PERCENTAGE", 40), DONE]
NOMINAL_SCAN = [("PREPARING_PROCESS",), ("SCANNING", "COLORIMETRY", "PERCENTAGE", 50), DONE]
CGATS = (b"CGATS.17\nNUMBER_OF_FIELDS 3\nBEGIN_DATA_FORMAT\nPATCH_ROW PATCH_COL L\n"
         b"END_DATA_FORMAT\nNUMBER_OF_SETS 1\nBEGIN_DATA\n1 1 50.0\nEND_DATA\n")


def status(op, printer="COLORIMETRY", ptype="N/A", progress=0) -> bytes:
    body = (f"PrinterStatus = {printer}\nOperationStatus = {op}\nProgressType = {ptype}\n"
            f"Progress = {progress}\n")
    return (f"HTTP/1.1 200 OK\nContent-Type: text/plain\nContent-Length: {len(body)}\n\n{body}"
            .encode())


def result(body: bytes) -> bytes:
    return b"HTTP/1.1 200 OK\nContent-Type: text/plain\nContent-Length: %d\n\n" % len(body) + body


class _Closed(Exception):
    pass


class FakeSolPrinter:
    """One session. Scenario:

    - ``print_reply`` / ``scan_reply``: reply to the print and scan requests;
    - ``print_reply_delay``: seconds before the print reply (a late ``202``);
    - ``print_phase`` / ``scan_phase``: successive status replies after each command,
      as ``status()`` arguments, the last one repeated;
    - ``result_reply``: reply to ``GET /Colorimetry/Result``;
    - ``silent_at_status``: from that status read on (1 = the first), no reply at all;
    - ``cut_after_stream_bytes``: close the connection once that much of the stream came;
    - ``keep_stream``: False to keep only the stream's length (``stream_bytes``), for memory
      measurements of the sending side.
    """

    def __init__(self, *, print_reply=ACCEPTED, print_reply_delay=0.0, print_phase=NOMINAL_PRINT,
                 scan_reply=ACCEPTED, scan_phase=NOMINAL_SCAN, result_reply=result(CGATS),
                 silent_at_status=None, cut_after_stream_bytes=None, keep_stream=True):
        self.print_reply, self.print_reply_delay = print_reply, print_reply_delay
        self.print_phase, self.scan_phase = list(print_phase), list(scan_phase)
        self.scan_reply, self.result_reply = scan_reply, result_reply
        self.silent_at_status, self.cut_after = silent_at_status, cut_after_stream_bytes
        self.received = bytearray()
        self.events: list = []
        self.stream = b""
        self.stream_bytes = 0
        self.keep_stream, self._discard = keep_stream, False
        self.scan_body = b""
        self.connections = 0
        self._srv = socket.create_server(("127.0.0.1", 0))
        self._srv.settimeout(0.1)
        self._stop = threading.Event()
        self.port = self._srv.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    # ── reading ──
    def _recv(self, n: int) -> bytes:
        data = self._conn.recv(n)
        if not data:
            raise _Closed()
        if not self._discard:
            self.received += data
        return data

    def _exact(self, n: int) -> bytes:
        out = bytearray()
        while len(out) < n:
            out += self._recv(min(n - len(out), 1 << 16))
        return bytes(out)

    def _line(self) -> bytes:
        out = bytearray()
        while not out.endswith(b"\n"):
            out += self._recv(1)
        return bytes(out)

    def _headers(self) -> dict:
        h = {}
        while True:
            line = self._line()
            if line == b"\n":
                return h
            k, v = line.decode().split(":", 1)
            h[k.strip().lower()] = v.strip()

    # ── session ──
    def _serve(self) -> None:
        while True:
            if self._stop.is_set():
                return
            try:
                self._conn, _ = self._srv.accept()
                break
            except socket.timeout:
                continue
            except OSError:
                return
        self.connections += 1
        self._conn.settimeout(30.0)
        try:
            self._session()
        except (_Closed, OSError):
            pass
        finally:
            self.events.append(("closed",))
            self._conn.close()

    def _session(self) -> None:
        assert self._exact(len(PJL_ENTER_SOL)) == PJL_ENTER_SOL
        phase, step, n_status = None, 0, 0
        while True:
            line = self._line()
            if line == b"POST /Colorimetry/Print\n":
                self.events.append(("print", self._headers()))
                self._read_stream()
                time.sleep(self.print_reply_delay)
                self._conn.sendall(self.print_reply)
                phase, step = self.print_phase, 0
            elif line == b"GET /Colorimetry/Status\n":
                n_status += 1
                self.events.append(("status",))
                if self.silent_at_status is not None and n_status >= self.silent_at_status:
                    continue
                self._conn.sendall(status(*phase[min(step, len(phase) - 1)]))
                step += 1
            elif line == b"POST /Colorimetry/Scan\n":
                h = self._headers()
                self.scan_body = self._exact(int(h["content-length"]))
                self.events.append(("scan", h))
                self._conn.sendall(self.scan_reply)
                phase, step = self.scan_phase, 0
            elif line == b"GET /Colorimetry/Result\n":
                self.events.append(("result",))
                self._conn.sendall(self.result_reply)
            elif line == UEL + b"@PJL EOJ\n":
                assert self._exact(len(UEL)) == UEL
                self.events.append(("footer",))
            else:
                self.events.append(("unknown", line))

    def _read_stream(self) -> None:
        start = len(self.received)
        sig = self._exact(13)
        assert sig == b"RSTRSTRM01.04", sig
        n = len(sig)
        self._discard = not self.keep_stream
        try:
            while True:
                if self.cut_after is not None and n >= self.cut_after:
                    raise _Closed()
                head = self._exact(6)
                size = struct.unpack(">I", head[2:])[0]
                body = self._exact(size)
                n += 6 + size
                if head[:2] == b"EJ":
                    break
                del body
        finally:
            self._discard = False
        self.stream_bytes = n
        self.stream = bytes(self.received[start:]) if self.keep_stream else b""

    # ── control ──
    def count(self, kind: str) -> int:
        return sum(1 for e in self.events if e[0] == kind)

    def close(self) -> None:
        self._stop.set()
        self._thread.join(10.0)
        self._srv.close()
