"""Coupled SOL session: print a chart and measure it on one connection
(sol_native.print_and_measure), against a fake SOL printer on 127.0.0.1."""
import threading

import numpy as np
import pytest

from lib.z9_client import rasterstream as rs
from lib.z9_client import sol_native as sn

from .fakes import fake_sol_printer as fake

_FIELDS = [("DistanceUnits", "Inches"), ("ZeroReference", "PrintEdges"),
           ("ColorStabTime", "0"), ("NumPatches", "72")]


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(sn, "_AFTER_COMMAND_S", 0.0)


@pytest.fixture
def stream(tmp_path):
    rng = np.random.default_rng(3)
    pal = np.array([[255, 255, 255], [0, 0, 0], [200, 30, 40], [90, 90, 90]], np.uint8)
    page = pal[rng.integers(0, 4, (64, 96))]
    path = tmp_path / "chart.rstream"
    with open(path, "wb") as f:
        rs.write_rasterstream(f, 96, 64, [page], rs.new_ticket("1100", {}, job_name="t"))
    return path


@pytest.fixture
def printer():
    made = []

    def make(**scenario):
        made.append(fake.FakeSolPrinter(**scenario))
        return made[-1]
    yield make
    for p in made:
        p.close()


def _run(p, stream, fields=_FIELDS, op_timeout=5.0, **kw):
    return sn.print_and_measure("127.0.0.1", stream, fields, port=p.port, poll_interval=0.01,
                                op_timeout=op_timeout, **kw)


def _close_and_wait(p):
    p.close()
    return p


def test_nominal_session_byte_for_byte(printer, stream):
    p = printer()
    seen, progress, received_before_footer = [], [], []

    def on_cgats(cgats):
        received_before_footer.append(bytes(p.received))
    res = _run(p, stream, on_status=lambda ph, op, f: seen.append((ph, op)),
               on_sent=lambda n, t: progress.append((n, t)), on_cgats=on_cgats)
    _close_and_wait(p)
    assert res.cgats == fake.CGATS and res.footer_sent
    assert seen == [("print", "PREPARING_PROCESS"), ("print", "PRINTING"),
                    ("print", "OP_FINISHED_OK"), ("measure", "PREPARING_PROCESS"),
                    ("measure", "SCANNING"), ("measure", "OP_FINISHED_OK")]
    size = stream.stat().st_size
    assert progress[-1] == (size, size)
    # Everything the printer received, to the byte, in order.
    statuses = [e[0] for e in p.events].index("scan")
    n1 = sum(1 for e in p.events[:statuses] if e[0] == "status")
    n2 = p.count("status") - n1
    expected = (sn.PJL_ENTER_SOL + sn.PRINT_REQUEST_HEAD + stream.read_bytes()
                + sn.REQ_STATUS * n1 + sn.build_scan_request(sn.build_scan_body(_FIELDS))
                + sn.REQ_STATUS * n2 + sn.REQ_RESULT + sn.PJL_CLOSE)
    assert bytes(p.received) == expected
    # The CGATS was handed over before the footer left.
    assert not received_before_footer[0].endswith(sn.PJL_CLOSE)


def test_late_202(printer, stream):
    p = printer(print_reply_delay=0.5)
    assert _run(p, stream, op_timeout=3.0).cgats == fake.CGATS


def test_residual_finish_of_the_previous_step_is_ignored(printer, stream):
    p = printer(print_phase=[fake.DONE, fake.DONE] + fake.NOMINAL_PRINT,
                scan_phase=[fake.DONE, fake.DONE, fake.DONE] + fake.NOMINAL_SCAN)
    assert _run(p, stream).cgats == fake.CGATS
    _close_and_wait(p)
    assert p.count("status") == 5 + 6


def test_colour_stabilisation_is_sent(printer, stream):
    p = printer()
    fields = [(k, "600" if k == "ColorStabTime" else v) for k, v in _FIELDS]
    _run(p, stream, fields=fields)
    _close_and_wait(p)
    assert b"ColorStabTime: 600\n" in p.scan_body


@pytest.mark.parametrize("scenario", [
    {"print_reply": fake.REFUSED},
    {"print_phase": [("PREPARING_PROCESS",), ("PRINTING", "COLORIMETRY", "PERCENTAGE", 5),
                     ("OP_CANCELLED", "READY")]},
])
def test_print_failure_sends_only_the_footer(printer, stream, scenario):
    p = printer(**scenario)
    with pytest.raises(sn.PrintFailed) as e:
        _run(p, stream)
    _close_and_wait(p)
    assert not e.value.printed and e.value.footer_sent
    assert p.count("scan") == 0 and p.count("footer") == 1
    assert bytes(p.received).endswith(sn.PJL_CLOSE)


@pytest.mark.parametrize("scenario", [
    {"scan_reply": fake.REFUSED},
    {"scan_phase": [("PREPARING_PROCESS",), ("SCANNING", "COLORIMETRY", "PERCENTAGE", 5),
                    ("OP_CANCELLED_TOO_MUCH_SKEW", "READY")]},
])
def test_measure_failure_after_a_good_print(printer, stream, scenario):
    p = printer(**scenario)
    with pytest.raises(sn.MeasureFailed) as e:
        _run(p, stream)
    _close_and_wait(p)
    assert e.value.printed and e.value.footer_sent
    assert p.count("result") == 0 and p.count("footer") == 1


def _assert_nothing_after(p, e, printed):
    assert e.printed is printed and not e.footer_sent
    assert p.count("footer") == 0 and not bytes(p.received).endswith(sn.PJL_CLOSE)


def test_failure_without_activity_is_indeterminate(printer, stream):
    p = printer(scan_phase=[("OP_CANCELLED", "READY")])
    with pytest.raises(sn.SolIndeterminate) as e:
        _run(p, stream)
    _close_and_wait(p)
    _assert_nothing_after(p, e.value, printed=True)
    assert p.count("result") == 0


def test_silence_is_indeterminate(printer, stream):
    p = printer(silent_at_status=2)
    with pytest.raises(sn.SolIndeterminate) as e:
        _run(p, stream, op_timeout=0.5)
    _close_and_wait(p)
    _assert_nothing_after(p, e.value, printed=False)
    assert p.count("status") == 2


def test_connection_cut_while_sending_is_indeterminate(printer, tmp_path):
    big = tmp_path / "big.rstream"
    rng = np.random.default_rng(5)
    pal = np.array([[255, 255, 255], [0, 0, 0], [200, 30, 40], [90, 90, 90]], np.uint8)
    page = pal[rng.integers(0, 4, (1024, 2048))]
    with open(big, "wb") as f:
        rs.write_rasterstream(f, 2048, 1024, [page], rs.new_ticket("1100", {}, job_name="t"))
    p = printer(cut_after_stream_bytes=4096)
    with pytest.raises(sn.SolIndeterminate) as e:
        _run(p, big)
    _close_and_wait(p)
    assert not e.value.printed and not e.value.footer_sent and p.count("footer") == 0


def test_unreadable_result_is_indeterminate(printer, stream):
    p = printer(result_reply=fake.result(b"<html>busy</html>"))
    got = []
    with pytest.raises(sn.SolIndeterminate) as e:
        _run(p, stream, on_cgats=got.append)
    _close_and_wait(p)
    _assert_nothing_after(p, e.value, printed=True)
    assert got == []


def test_abandon_stops_without_any_command(printer, stream):
    p = printer(print_phase=[("PRINTING", "COLORIMETRY", "PERCENTAGE", 1)])
    stop = threading.Event()

    def on_status(phase, op, fields):
        stop.set()
    with pytest.raises(sn.SolIndeterminate, match="abandoned") as e:
        _run(p, stream, on_status=on_status, abandon=stop)
    _close_and_wait(p)
    _assert_nothing_after(p, e.value, printed=False)
    assert p.count("status") == 1


def test_footer_sent_even_if_saving_the_cgats_fails(printer, stream):
    p = printer()

    def on_cgats(cgats):
        raise OSError("disk full")
    with pytest.raises(OSError, match="disk full"):
        _run(p, stream, on_cgats=on_cgats)
    _close_and_wait(p)
    assert p.count("footer") == 1


def test_before_raster_failure_sends_nothing(printer, stream):
    p = printer()

    def before():
        raise RuntimeError("state not recorded")
    with pytest.raises(sn.SolNotSent):
        _run(p, stream, before_raster=before)
    _close_and_wait(p)
    assert p.connections == 0 and not p.received


def test_before_raster_runs_before_the_connection(printer, stream):
    p = printer()
    order = []
    _run(p, stream, before_raster=lambda: order.append(p.connections))
    assert order == [0]


def test_no_printer_listening_sends_nothing(stream):
    import socket
    s = socket.create_server(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    with pytest.raises(sn.SolNotSent):
        sn.print_and_measure("127.0.0.1", stream, _FIELDS, port=port)


def test_missing_stream_file_sends_nothing(printer, tmp_path):
    p = printer()
    called = []
    with pytest.raises(sn.SolNotSent, match="missing"):
        _run(p, tmp_path / "absent.rstream", before_raster=lambda: called.append(1))
    _close_and_wait(p)
    assert called == [] and p.connections == 0


def test_failing_progress_callbacks_do_not_break_the_session(printer, stream):
    p = printer()

    def boom(*args):
        raise RuntimeError("display gone")
    res = _run(p, stream, on_sent=boom, on_status=boom)
    _close_and_wait(p)
    assert res.cgats == fake.CGATS and p.count("footer") == 1


# ── what the printer said, kept for diagnosis ────────────────────────────────────────────
_FAILURES = ["OP_FINISHED_ERROR", "OP_CANCELLED", "OP_CANCELLED_SCAN_ERROR",
             "OP_CANCELLED_TOO_MUCH_SKEW", "OP_TIMED_OUT"]
# The first coupled session of P2 (10/12, chart printed over an earlier one): printed, colour
# stabilisation, preparing the scan, then the measurement cancelled by the printer.
_P2_TRIAL_1_SCAN = [("DRYING", "COLORIMETRY", "TIME_LEFT", 900), ("DRYING", "COLORIMETRY", "TIME_LEFT", 885),
                    ("DRYING", "COLORIMETRY", "TIME_LEFT", 870), ("PREPARING_SCAN", "COLORIMETRY"),
                    ("OP_CANCELLED_SCAN_ERROR", "READY")]


def _states(trace):
    return [(e["phase"], e["status"]["OperationStatus"]) for e in trace if "status" in e]


def _expected_bytes(p, stream, fields=_FIELDS, scan=True, result=True):
    kinds = [e[0] for e in p.events]
    n1 = kinds[:kinds.index("scan")].count("status") if "scan" in kinds else kinds.count("status")
    n2 = kinds.count("status") - n1
    out = sn.PJL_ENTER_SOL + sn.PRINT_REQUEST_HEAD + stream.read_bytes() + sn.REQ_STATUS * n1
    if scan:
        out += sn.build_scan_request(sn.build_scan_body(fields)) + sn.REQ_STATUS * n2
    if result:
        out += sn.REQ_RESULT
    return out + sn.PJL_CLOSE


def test_trace_of_a_nominal_session(printer, stream, caplog):
    p = printer(print_phase=[("PREPARING_PROCESS",)]
                + [("PRINTING", "COLORIMETRY", "PERCENTAGE", n) for n in (10, 30, 50, 70, 90)]
                + [fake.DONE])
    trace = []
    with caplog.at_level("INFO", logger="lib.z9_client.sol_native"):
        res = _run(p, stream, trace=trace)
    _close_and_wait(p)
    assert res.cgats == fake.CGATS
    assert [e.get("command") or e.get("reply") or e.get("footer") or e["status"]["OperationStatus"]
            for e in trace] == [
        "POST /Colorimetry/Print", "HTTP/1.1 202 ACCEPTED", "PREPARING_PROCESS", "PRINTING",
        "OP_FINISHED_OK", "POST /Colorimetry/Scan", "HTTP/1.1 202 ACCEPTED", "PREPARING_PROCESS",
        "SCANNING", "OP_FINISHED_OK", "GET /Colorimetry/Result", "HTTP/1.1 200 OK", "sent"]
    # five readings of the print in progress: one entry, its first and last readings
    printing = next(e for e in trace if e.get("status", {}).get("OperationStatus") == "PRINTING")
    assert printing["reads"] == 5 and printing["status"]["Progress"] == "10"
    assert printing["last"]["Progress"] == "90" and printing["until"] >= printing["at"]
    assert next(e for e in trace if e.get("phase") == "result" and "reply" in e)["bytes"] == len(fake.CGATS)
    assert all(e["at"] for e in trace)
    logged = [r.getMessage() for r in caplog.records]
    assert "SOL print: PrinterStatus = COLORIMETRY, OperationStatus = PRINTING, ProgressType = " \
           "PERCENTAGE, Progress = 10" in logged
    assert "SOL measure: reply 'HTTP/1.1 202 ACCEPTED'" in logged
    assert "SOL session closed, footer sent" in logged
    assert sum("OperationStatus = PRINTING" in m for m in logged) == 1   # once per state
    # the trace changes nothing on the wire
    assert bytes(p.received) == _expected_bytes(p, stream)


@pytest.mark.parametrize("state", _FAILURES)
def test_a_print_failure_names_the_printer_state(printer, stream, state):
    p = printer(print_phase=[("PRINTING", "COLORIMETRY", "PERCENTAGE", 5), (state, "READY")])
    trace = []
    with pytest.raises(sn.PrintFailed) as e:
        _run(p, stream, trace=trace)
    _close_and_wait(p)
    assert str(e.value) == (f"print failed: PrinterStatus = READY, OperationStatus = {state}, "
                            f"ProgressType = N/A, Progress = 0")
    assert _states(trace)[-1] == ("print", state) and trace[-1]["footer"] == "sent"
    assert bytes(p.received) == _expected_bytes(p, stream, scan=False, result=False)


@pytest.mark.parametrize("state", _FAILURES)
def test_a_measurement_failure_names_the_printer_state(printer, stream, state):
    p = printer(scan_phase=[("SCANNING", "COLORIMETRY", "PERCENTAGE", 35), (state, "READY")])
    trace = []
    with pytest.raises(sn.MeasureFailed) as e:
        _run(p, stream, trace=trace)
    _close_and_wait(p)
    assert str(e.value).startswith(f"measurement failed: PrinterStatus = READY, "
                                   f"OperationStatus = {state},")
    assert e.value.printed and e.value.footer_sent
    assert _states(trace)[-2:] == [("measure", "SCANNING"), ("measure", state)]
    assert bytes(p.received) == _expected_bytes(p, stream, result=False)


def test_the_first_trial_of_p2_told_by_the_trace(printer, stream, caplog):
    p = printer(scan_phase=_P2_TRIAL_1_SCAN)
    trace = []
    with caplog.at_level("INFO", logger="lib.z9_client.sol_native"):
        with pytest.raises(sn.MeasureFailed, match="OP_CANCELLED_SCAN_ERROR") as e:
            _run(p, stream, trace=trace)
    _close_and_wait(p)
    assert e.value.printed
    assert _states(trace) == [("print", "PREPARING_PROCESS"), ("print", "PRINTING"),
                              ("print", "OP_FINISHED_OK"), ("measure", "DRYING"),
                              ("measure", "PREPARING_SCAN"), ("measure", "OP_CANCELLED_SCAN_ERROR")]
    drying = next(e for e in trace if e.get("status", {}).get("OperationStatus") == "DRYING")
    assert drying["reads"] == 3 and drying["last"]["Progress"] == "870"
    assert any("OP_CANCELLED_SCAN_ERROR" in r.getMessage() for r in caplog.records)


def test_an_indeterminate_outcome_keeps_its_cause_and_adds_the_last_state(printer, stream):
    p = printer(scan_phase=[("DRYING", "COLORIMETRY", "TIME_LEFT", 600)], silent_at_status=5)
    trace = []
    with pytest.raises(sn.SolIndeterminate) as e:
        _run(p, stream, op_timeout=0.5, trace=trace)
    _close_and_wait(p)
    msg = str(e.value)
    assert msg.startswith("measure: status unreadable (")
    assert msg.endswith("; last status: PrinterStatus = COLORIMETRY, OperationStatus = DRYING, "
                        "ProgressType = TIME_LEFT, Progress = 600")
    assert _states(trace)[-1] == ("measure", "DRYING") and "footer" not in trace[-1]


def test_the_trace_never_changes_the_session(printer, stream, monkeypatch):
    """Whatever fails in the trace: the same bytes, the same outcome, the same error."""
    def broken():
        raise RuntimeError("clock gone")
    p = printer()
    ok = _run(p, stream, trace=[])
    _close_and_wait(p)
    reference = bytes(p.received)
    q = printer(scan_phase=[("SCANNING", "COLORIMETRY", "PERCENTAGE", 35), ("OP_CANCELLED", "READY")])
    with pytest.raises(sn.MeasureFailed) as e1:
        _run(q, stream, trace=[])
    _close_and_wait(q)

    monkeypatch.setattr(sn, "_stamp", broken)
    p2 = printer()
    trace = []
    assert _run(p2, stream, trace=trace).cgats == ok.cgats
    _close_and_wait(p2)
    assert bytes(p2.received) == reference and trace == []
    q2 = printer(scan_phase=[("SCANNING", "COLORIMETRY", "PERCENTAGE", 35), ("OP_CANCELLED", "READY")])
    with pytest.raises(sn.MeasureFailed) as e2:
        _run(q2, stream, trace=object())                 # not even a list
    _close_and_wait(q2)
    assert str(e2.value) == str(e1.value) and bytes(q2.received) == bytes(q.received)
