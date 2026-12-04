# freeglaz - open toolkit for the HP DesignJet Z9
# Copyright (C) 2026 The freeglaz contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""The PDF path reports its transmission like the PCL3GUI path (freeglaz note 199).

``PrintOps._transmit`` is shared: "send", then "sending" with the bytes sent of the PRN
(``done`` / ``total``), at most every half second and at the end; an interrupted transmission
says how much left the machine, and nothing is ever resent. The PDF preparation steps carry no
amount: nothing simulated while the PDF is built.
"""
from __future__ import annotations

import io
from contextlib import redirect_stdout
from pathlib import Path

import numpy as np
import pytest

from lib.z9_client.exceptions import Z9SendError
from lib.z9_client.printing import PrintJob
from webapp.backend.tests.test_cli_print_gloss import cli  # noqa: F401 — fixture
from webapp.backend.tests.test_pcl3gui import PAPER, _ops_to, _Sink, write_tiff


ICC = (Path(__file__).resolve().parents[3] / "lib" / "z9_client" / "assets"
       / "sRGB_IEC61966-2.1.icc").read_bytes()


def _pdf_job(tif, w_px, h_px) -> PrintJob:
    job = PrintJob(tiff_path=tif, paper_id=PAPER, media_source="MANUALFEED", sheet_w_mm=210.0,
                   sheet_h_mm=297.0, image_w_mm=w_px / 600 * 25.4, image_h_mm=h_px / 600 * 25.4,
                   offset_x_mm=12.5, offset_y_mm=20.0, gloss="OFF", pdl="PDF")
    job.icc_override = ICC                       # the resident, as the print worker embeds it
    return job


def _noise(tmp_path, h=600, w=500):
    arr = np.random.default_rng(7).integers(0, 65536, (h, w, 3), dtype=np.uint16)
    return write_tiff(tmp_path / "noise.tif", arr), w, h            # ≈ 1.8 MB PDF, incompressible


def test_the_pdf_path_reports_the_bytes_sent(tmp_path):
    tif, w, h = _noise(tmp_path)
    sink, events = _Sink(), []
    res = _ops_to(sink).send(_pdf_job(tif, w, h), work_dir=tmp_path / "spool",
                             on_progress=lambda s, d: events.append((s, dict(d))))
    sink.thread.join(5)
    assert res.sent and bytes(sink.data) == res.prn_path.read_bytes()
    stages = [s for s, _ in events]
    order = [s for i, s in enumerate(stages) if i == 0 or stages[i - 1] != s]
    assert order == ["validate", "pdf", "preflight", "prn", "send", "sending", "done"]
    sending = [d for s, d in events if s == "sending"]
    assert all(d["total"] == res.prn_size_bytes for d in sending)
    assert [d["done"] for d in sending] == sorted(d["done"] for d in sending)
    assert sending[-1]["done"] == res.prn_size_bytes == len(sink.data)
    # nothing measured, nothing simulated, before the transmission
    before = events[:stages.index("send")]
    assert not any("done" in d or "total" in d for _s, d in before)


def test_an_interrupted_pdf_transmission_says_how_much_left(tmp_path):
    tif, w, h = _noise(tmp_path)
    sink = _Sink(cut_after=200_000)
    with pytest.raises(Z9SendError) as e:
        _ops_to(sink).send(_pdf_job(tif, w, h), work_dir=tmp_path / "spool")
    msg = str(e.value)
    assert "Transmission interrupted after" in msg and "never resends" in msg
    assert sink.connections == 1


def test_bytes_sent_within_the_first_mib_are_counted(tmp_path, monkeypatch):
    """A connection lost inside the first MiB: what left the machine is said, to the byte,
    never "no byte" (the count used to move only after each whole MiB)."""
    import socket

    class Flaky:                                  # accepts ten writes of 4 KiB, then resets
        writes = 0

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def setsockopt(self, *args):
            pass

        def settimeout(self, *args):
            pass

        def send(self, data, flags=0):
            Flaky.writes += 1
            if Flaky.writes > 10:
                raise ConnectionResetError("connection reset by peer")
            return min(4096, len(data))

    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: Flaky())
    tif, w, h = _noise(tmp_path)
    sink = _Sink()
    with pytest.raises(Z9SendError) as e:
        _ops_to(sink).send(_pdf_job(tif, w, h), work_dir=tmp_path / "spool")
    sink.srv.close()
    assert "Transmission interrupted after 40960 of" in str(e.value)
    assert "No byte" not in str(e.value)


def test_a_refused_pdf_transmission_says_nothing_was_sent(tmp_path):
    import functools
    import socket
    from lib.z9_client import Z9Client
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    ops = Z9Client("127.0.0.1").print
    ops.send_raw = functools.partial(ops.send_raw, port=port)
    tif, w, h = _noise(tmp_path, 250, 300)            # 12.7 × 10.6 mm: above the 10 mm minimum
    with pytest.raises(Z9SendError, match="No byte of the job was sent"):
        ops.send(_pdf_job(tif, w, h), work_dir=tmp_path / "spool")


def test_the_cli_shows_the_bytes_sent_on_a_terminal_only(cli, monkeypatch):
    out = io.StringIO()
    with redirect_stdout(out):
        cli._print_progress("sending", {"done": 5_000_000, "total": 10_000_000})
    assert out.getvalue() == ""                                     # redirected: silent
    monkeypatch.setattr(out, "isatty", lambda: True)
    with redirect_stdout(out):
        cli._print_progress("sending", {"done": 5_000_000, "total": 10_000_000})
        cli._print_progress("sending", {"done": 10_000_000, "total": 10_000_000})
    assert out.getvalue() == ("\r   5.0 / 10.0 MB sent (50 %)"
                              "\r   10.0 / 10.0 MB sent (100 %)\n")
