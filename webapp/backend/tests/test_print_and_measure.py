"""Print and measure a roll chart: route /api/charts/{id}/print-and-measure, services/coupled_measure
and the chart_scan_job runner, against a fake SOL printer on 127.0.0.1 and a simulated printer for
the reads. Each outcome; the Z9 restart advice recorded before anything is sent, even on failure;
the chart marked printed with the real session parameters; the raw CGATS kept; a doubtful reading
arriving excluded; the measurement saved before the wait for rest; exclusivity both ways; no scan
alone of a chart printed coupled, unless printed again by the plain print, each measurement then
staying with its own print."""
import json
import os
import shutil
import threading
import time
import tracemalloc
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
from fastapi.testclient import TestClient

from lib.z9_client import cache, printing, row_check, sol_native
from lib.z9_client.parsers import parse_supported_printmodes
from webapp.backend.main import app
from webapp.backend.routes import charts as charts_routes
from webapp.backend.services import (calibration_jobs, chart_scan_job, coupled_measure,
                                     host_awake, z9_restart)

from .fakes import fake_sol_printer as fake

_FIX = Path(__file__).resolve().parent / "fixtures"
_RESIDENT = _FIX / "synthetic_test_resident_A.icc"
MID = "9E489F02AE027F9DD93191D872728C1D"
SERIAL = "CNTESTCOUPL"
Z9, PRO = "HP DesignJet Z9+ 24in", "HP DesignJet Z9+ Pro 64in"
BANDS = list(range(400, 701, 20))


# ── setting ──────────────────────────────────────────────────────────────────────────────
@pytest.fixture(autouse=True)
def _setting(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEGLAZ_STORE_ROOT", str(tmp_path / "store"))
    monkeypatch.setenv("FREEGLAZ_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setattr(sol_native, "_AFTER_COMMAND_S", 0.0)
    monkeypatch.setattr(coupled_measure, "POLL_S", 0.01)
    monkeypatch.setattr(coupled_measure, "OP_TIMEOUT_S", 2.0)
    monkeypatch.setattr(coupled_measure, "REST_INTERVAL_S", 0.01)
    awake = []
    monkeypatch.setattr(host_awake, "available", lambda: True)
    monkeypatch.setattr(host_awake, "_acquire", lambda reason: (awake.append(reason)
                                                                or (lambda: awake.append("released"))))
    chart_scan_job.reset()
    z9_restart.reset()
    yield awake
    chart_scan_job.reset()
    z9_restart.reset()
    app.dependency_overrides.clear()


@pytest.fixture
def printer(monkeypatch):
    made = []

    def make(**scenario):
        made.append(fake.FakeSolPrinter(**scenario))
        monkeypatch.setattr(coupled_measure, "SOL_PORT", made[-1].port)
        return made[-1]
    yield make
    for p in made:
        p.close()


def _z9(model=Z9, *, cutter="disabled", jobs=(), power_up="383-1", activity="NoActivity",
        source="ROLL"):
    """The reads of the printer (PIWS/LEDM), simulated."""
    def _export(*, ref, output_path, gloss_enhancer, quality, color_space):
        Path(output_path).write_bytes(_RESIDENT.read_bytes())
        return {"output_path": output_path}
    paper = MagicMock()
    paper.export_icc.side_effect = _export
    paper.get.return_value = {"name": "Coated test", "category_id": "custom", "is_factory": False}
    paper.capabilities.return_value = {}
    paper.supported_printmodes.return_value = parse_supported_printmodes(
        (_FIX / "printmodes_2020.xml").read_text(encoding="utf-8"))
    device = MagicMock()
    device.status.return_value = {
        "loaded_paper_id": MID, "loaded_paper_source": source, "loaded_paper_width_mm": 610.0,
        "loaded_paper_length_mm": 30000.0, "loaded_paper_name": "Coated test",
        "identification": {"SerialNumber": SERIAL, "ModelName": model}}
    device.media_system.return_value = {
        "CuttingDeviceCollection": {"CuttingDevice": {"Status": {"StatusFlag": cutter}}}}
    device.device_status.return_value = {
        "ActivitiesOverview": {"MostRelevantActivity": {"Name": activity}},
        "StatusOverview": {"StatusSeverity": "Warning"}}
    soap = MagicMock()
    soap.get_profile.return_value = {"icc_bytes": _RESIDENT.read_bytes()}
    return SimpleNamespace(
        paper=paper, device=device, soap=soap, host="127.0.0.1", admin_pwd="pw",
        events=SimpleNamespace(event_table=lambda: [{"category": "PowerUpEvent",
                                                     "aging_stamp": power_up}]),
        jobs=SimpleNamespace(get_jobs_snapshot=lambda: {"jobs": [{"status": s} for s in jobs]}),
        identification=lambda: {"SerialNumber": SERIAL, "ModelName": model})


def _ti1(n, seed=5):
    rng = np.random.default_rng(seed)
    lines = ['CGATS.17', 'COLOR_REP "RGB"', 'BEGIN_DATA_FORMAT', 'SAMPLE_ID RGB_R RGB_G RGB_B',
             'END_DATA_FORMAT', f'NUMBER_OF_SETS {n}', 'BEGIN_DATA']
    for i in range(n):
        r, g, b = rng.integers(0, 101, 3).tolist()
        lines.append(f"{i + 1} {r} {g} {b}")
    return "\n".join(lines + ["END_DATA", ""])


def _chart(c, n=120):
    r = c.post("/api/charts", json={"media_key": "roll24", "paper_mediaid": MID,
                                    "gloss_enhancer": "OFF", "paper_name": "Coated test",
                                    "ti1_text": _ti1(n)})
    assert r.status_code == 200, r.text
    cid = r.json()["chart_id"]
    return cid, cache.locate_chart_dir(cid)


def _desc(d):
    return json.loads((d / "chart.json").read_text(encoding="utf-8"))


def _cgats(desc, shift=0):
    """A native CGATS for the chart, row r read at row r + shift (white past the chart)."""
    by_rc = {(p["row"], p["col"]): p["rgb"] for p in desc["patches_in_layout_order"]}
    head = ["CGATS.17", "NUMBER_OF_SETS %d" % len(by_rc), "NUMBER_OF_SCANS_PER_PATCH 1",
            "BEGIN_DATA_FORMAT", "PATCH_ROW PATCH_COL " + " ".join(f"SPECTRAL_{w}" for w in BANDS),
            "END_DATA_FORMAT", "BEGIN_DATA"]
    lines = []
    for (r, c) in sorted(by_rc):
        rgb = by_rc.get((r + shift, c), [255, 255, 255])
        refl = [0.03 + 0.9 * rgb[2 if w < 490 else 1 if w < 590 else 0] / 255 for w in BANDS]
        lines.append(f"{r + 1} {c + 1} " + " ".join(f"{v:.5f}" for v in refl))
    return ("\n".join(head + lines + ["END_DATA", ""])).encode("ascii")


def _expected_as_read(monkeypatch, desc, tmp_path):
    """The resident profile of these tests 'expects' exactly what a right reading gives."""
    from lib.z9_client.sol_ti3 import build_ti3_from_native_cgats
    ok = _cgats(desc).decode()
    build_ti3_from_native_cgats(ok, desc, tmp_path / "expected.ti3")
    lab = row_check.measured_lab(ok, (tmp_path / "expected.ti3").read_text())
    monkeypatch.setattr(row_check, "expected_lab", lambda icc, patches: lab)


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _use(z9):
    app.dependency_overrides[charts_routes.get_chart_z9] = lambda: z9


def _wait(timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        j = chart_scan_job.status()
        if j and j["state"] in ("done", "error"):
            return j
        time.sleep(0.02)
    raise AssertionError(f"coupled job unfinished: {chart_scan_job.status()}")


def _go(c, cid, **body):
    return c.post(f"/api/charts/{cid}/print-and-measure", json=body)


# ── preflight ────────────────────────────────────────────────────────────────────────────
def test_preflight_is_read_only_and_lists_warnings(client, printer):
    p = printer()
    _use(_z9(cutter="ok", jobs=["OnHold", "Completed"]))
    cid, _ = _chart(client)
    v = client.get(f"/api/charts/{cid}/print-and-measure/preflight").json()
    assert v["ok"] and v["quality"] == "BEST" and v["selectors"]["Quality"] == "BEST"
    assert {w["code"] for w in v["warnings"]} >= {"cutter_enabled", "jobs_queued"}
    assert v["info"]["paper_length_mm"] > 0 and p.connections == 0


def test_warnings_must_be_accepted(client, printer):
    p = printer()
    _use(_z9(cutter="ok"))
    cid, _ = _chart(client)
    r = _go(client, cid)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "coupled_warnings_unconfirmed"
    assert "cutter_enabled" in r.json()["detail"]["unconfirmed"] and p.connections == 0


@pytest.mark.parametrize("z9,code", [
    (_z9(model="HP DesignJet Z6 24in"), "coupled_unsupported_model"),
    (_z9(source="MANUAL_FEED"), "not_on_roll"),
])
def test_refusals_send_nothing(client, printer, z9, code):
    p = printer()
    _use(_z9())
    cid, _ = _chart(client)
    _use(z9)
    r = _go(client, cid)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "coupled_refused"
    assert code in {x["code"] for x in r.json()["detail"]["refusals"]} and p.connections == 0


# ── the full path ────────────────────────────────────────────────────────────────────────
def _accept_all(client, cid):
    v = client.get(f"/api/charts/{cid}/print-and-measure/preflight").json()
    return [w["code"] for w in v["warnings"]]


def test_measured_on_a_z9(client, printer, monkeypatch, tmp_path, _setting):
    _use(_z9())
    cid, d = _chart(client)
    desc0 = _desc(d)
    _expected_as_read(monkeypatch, desc0, tmp_path)
    p = printer(result_reply=fake.result(_cgats(desc0)))
    r = _go(client, cid, color_stab_minutes=2, confirm_warnings=_accept_all(client, cid))
    assert r.status_code == 200, r.text
    j = _wait()
    assert j["state"] == "done" and j["result"] == "measured" and j["mode"] == "coupled"
    assert j["n_patches"] == 120 and j["row_check"]["status"] == "ok" and j["rest"] == "rest"
    assert j["z9_restart_advised"] is True and j["kept_awake"] is True
    # what reached the printer: the stream of the page, then the scan request of the page
    assert p.count("print") == 1 and p.count("scan") == 1 and p.count("result") == 1
    assert b"ColorStabTime: 120" in p.scan_body and b"ZeroReference: PrintEdges" in p.scan_body
    # the chart: printed, with the real session parameters; raw CGATS and ti3 kept
    desc = _desc(d)
    pp = desc["print_params"]
    assert desc["printed_at"] == pp["printed_at"]
    assert pp["mode"] == "coupled" and pp["pdl"] == "RasterStream" and pp["result"] == "measured"
    assert pp["selectors"]["Quality"] == "BEST" and pp["color_stab"] == {"minutes": 2, "seconds": 120}
    assert pp["ticket"]["media_id"] == MID and pp["ticket"]["media_source"] is None
    assert pp["stream_bytes"] == len(p.stream) and len(pp["stream_sha256"]) == 64
    assert ["ZeroReference", "PrintEdges"] in pp["scan_request"]
    assert pp["measurement"] == j["ti3"] and pp["rest"] == "rest" and pp["power_up"] == 383
    assert pp["row_check"]["status"] == "ok" and pp["paper_media_id"] == MID
    meas = d / "measurements"
    assert (meas / j["ti3"]).is_file()
    assert (meas / j["ti3"].replace(".ti3", ".cgats")).read_bytes() == _cgats(desc0)
    assert not list((tmp_path / "work").glob("*.rs"))           # the stream is not kept
    # the Z9 restart is advised, recorded before the session
    assert z9_restart.pending(None, SERIAL)["boot_ref"] == 383
    assert _setting[-1] == "released"                           # computer kept awake, then not
    # and a scan alone of this chart is refused (server); the library says why
    r = client.post(f"/api/charts/{cid}/scan", json={})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "chart_printed_coupled"
    listed = {c["chart_id"]: c for c in client.get("/api/charts?printed=true").json()["charts"]}
    assert listed[cid]["printed_coupled"] is True
    assert client.get(f"/api/charts/{cid}/print-summary").json()["existing"]["printed_coupled"]
    assert client.get(f"/api/charts/{cid}").json()["identity"]["print_params"]["mode"] == "coupled"


def test_measurement_kept_when_the_chart_cannot_be_marked_printed(client, printer, monkeypatch,
                                                                  tmp_path):
    _use(_z9())
    cid, d = _chart(client)
    desc0 = _desc(d)
    _expected_as_read(monkeypatch, desc0, tmp_path)
    p = printer(result_reply=fake.result(_cgats(desc0)))
    monkeypatch.setattr(charts_routes, "_record_chart_print",
                        MagicMock(side_effect=OSError(13, "Permission denied")))
    assert _go(client, cid, confirm_warnings=_accept_all(client, cid)).status_code == 200
    j = _wait()
    # the session went to its end; the measurement is on disk; the failure is reported
    assert p.count("footer") == 1 and j["printed"] is True and j["ti3"]
    assert (d / "measurements" / j["ti3"]).is_file()
    assert j["state"] == "done" and "could not be marked printed" in j["print_record_error"]
    assert not _desc(d).get("printed_at")


def test_doubtful_reading_arrives_excluded(client, printer, monkeypatch, tmp_path):
    _use(_z9())
    cid, d = _chart(client)
    desc0 = _desc(d)
    _expected_as_read(monkeypatch, desc0, tmp_path)
    printer(result_reply=fake.result(_cgats(desc0, shift=1)))   # one row too high
    assert _go(client, cid, confirm_warnings=_accept_all(client, cid)).status_code == 200
    j = _wait()
    assert j["state"] == "done" and j["row_check"]["status"] == "doubtful"
    roles = json.loads((d / "scan_state.json").read_text())["roles"]
    assert roles == {j["ti3"]: "excluded"}
    assert _desc(d)["print_params"]["row_check"]["status"] == "doubtful"


def test_z9_pro_ticket_and_no_restart_advice(client, printer, monkeypatch, tmp_path):
    _use(_z9(model=PRO, power_up="269-1"))
    cid, d = _chart(client)
    desc0 = _desc(d)
    _expected_as_read(monkeypatch, desc0, tmp_path)
    p = printer(result_reply=fake.result(_cgats(desc0)))
    v = client.get(f"/api/charts/{cid}/print-and-measure/preflight").json()
    assert v["quality"] == "AUTOSELECT"
    assert _go(client, cid, confirm_warnings=[w["code"] for w in v["warnings"]]).status_code == 200
    j = _wait()
    assert j["state"] == "done" and j["z9_restart_advised"] is False
    assert z9_restart.pending(None, SERIAL) is None
    assert b"ROLL1" in p.stream and _desc(d)["print_params"]["ticket"]["media_source"] == "ROLL1"
    # a second coupled session during this power-up: offered as the first, with no restart
    chart_scan_job.reset()
    cid2, _ = _chart(client)
    v = client.get(f"/api/charts/{cid2}/print-and-measure/preflight").json()
    assert v["ok"] and "z9_restart_advised" not in [w["code"] for w in v["warnings"]], v


# ── the other outcomes ───────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("scenario,result,printed", [
    (dict(print_reply=fake.REFUSED), "print_failed", False),
    (dict(scan_reply=fake.REFUSED), "measure_failed", True),
    (dict(silent_at_status=3), "indeterminate", False),
])
def test_outcomes_without_measurement(client, printer, scenario, result, printed):
    _use(_z9())
    cid, d = _chart(client)
    p = printer(**scenario)
    assert _go(client, cid, confirm_warnings=_accept_all(client, cid)).status_code == 200
    j = _wait()
    assert j["state"] == "error" and j["result"] == result and j["printed"] is printed
    assert j["ti3"] is None and not list((d / "measurements").glob("*.ti3"))
    desc = _desc(d)
    assert bool(desc.get("printed_at")) is printed
    if printed:
        assert desc["print_params"]["result"] == result
    # the restart advice was recorded before the first raster byte, whatever happened next
    assert z9_restart.pending(None, SERIAL) is not None and p.connections == 1


def test_nothing_sent_when_the_advice_cannot_be_recorded(client, printer, tmp_path):
    _use(_z9())
    cid, d = _chart(client)
    p = printer()
    (tmp_path / "store" / "z9_restart").write_text("not a folder")
    assert _go(client, cid, confirm_warnings=_accept_all(client, cid)).status_code == 200
    j = _wait()
    assert j["state"] == "error" and j["result"] == "not_sent" and j["printed"] is False
    assert p.connections == 0 and not _desc(d).get("printed_at") and "rest" not in j


def test_nothing_sent_when_the_page_cannot_be_prepared(client, printer, monkeypatch, tmp_path):
    from lib.z9_client import rasterstream
    _use(_z9())
    cid, d = _chart(client)
    p = printer()

    def full(f, *a, **k):
        f.write(b"x" * 100)
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(rasterstream, "write_rasterstream", full)
    assert _go(client, cid, confirm_warnings=_accept_all(client, cid)).status_code == 200
    j = _wait()
    assert j["state"] == "error" and j["result"] == "not_sent" and "No space left" in j["error"]
    assert p.connections == 0 and not _desc(d).get("printed_at")
    assert z9_restart.pending(None, SERIAL) is None
    assert not list((tmp_path / "work").glob("*.rs"))


def test_abandon_sends_nothing_more(client, printer):
    _use(_z9())
    cid, d = _chart(client)
    p = printer(print_phase=[("PRINTING", "COLORIMETRY", "PERCENTAGE", 10)] * 100000)
    assert _go(client, cid, confirm_warnings=_accept_all(client, cid)).status_code == 200
    deadline = time.monotonic() + 10
    while p.count("status") < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert client.post(f"/api/charts/{cid}/print-and-measure/abandon").json() == {"abandoning": True}
    j = _wait()
    assert j["result"] == "indeterminate" and j["rest"] == "abandoned"
    assert p.count("scan") == 0 and p.count("footer") == 0


# ── the measurement saved before the wait for rest ───────────────────────────────────────
_BUSY = {"ActivitiesOverview": {"MostRelevantActivity": {"Name": "Printing"}},
         "StatusOverview": {"StatusSeverity": "Ok"}}


def _measured_then(client, printer, monkeypatch, tmp_path, z9, then, stab=0):
    """A coupled session that measures; ``then(real, read, pause, kw)`` replaces the wait for
    rest, after a look at what is on disk and recorded when the wait begins."""
    from lib.z9_client import printer_rest
    _use(z9)
    cid, d = _chart(client)
    desc0 = _desc(d)
    _expected_as_read(monkeypatch, desc0, tmp_path)
    printer(result_reply=fake.result(_cgats(desc0)))
    seen = {}
    real = printer_rest.wait_for_rest

    def at_the_wait(read, pause, **kw):
        meas = d / "measurements"
        seen.update(cgats=sorted(p.name for p in meas.glob("*.cgats")),
                    ti3=sorted(p.name for p in meas.glob("*.ti3")),
                    record=_desc(d)["print_params"].get("measurement"),
                    job=dict(chart_scan_job.status() or {}))
        return then(real, read, pause, kw)
    monkeypatch.setattr(printer_rest, "wait_for_rest", at_the_wait)
    r = _go(client, cid, color_stab_minutes=stab, confirm_warnings=_accept_all(client, cid))
    assert r.status_code == 200, r.text
    return cid, d, desc0, seen, _wait()


def test_measurement_saved_before_a_printer_that_never_comes_to_rest(client, printer, monkeypatch,
                                                                     tmp_path):
    z9 = _z9()

    def busy_for_ever(real, read, pause, kw):
        z9.device.device_status.return_value = _BUSY
        return real(read, pause, **{**kw, "limit": 0.3, "interval": 0.01})
    cid, d, desc0, seen, j = _measured_then(client, printer, monkeypatch, tmp_path, z9,
                                            busy_for_ever)
    ti3 = j["ti3"]
    assert seen["cgats"] == [ti3.replace(".ti3", ".cgats")] and seen["ti3"] == [ti3]
    assert seen["record"] == ti3 and seen["job"].get("measurement_saved") is True
    assert j["state"] == "done" and j["result"] == "measured" and j["rest"] == "timeout"
    assert (d / "measurements" / ti3.replace(".ti3", ".cgats")).read_bytes() == _cgats(desc0)
    assert _desc(d)["print_params"]["rest"] == "timeout"


def test_measurement_saved_when_the_wait_for_rest_is_abandoned(client, printer, monkeypatch,
                                                                tmp_path):
    z9 = _z9()

    def abandoned_while_waiting(real, read, pause, kw):
        z9.device.device_status.return_value = _BUSY
        chart_scan_job.abandon()
        return real(read, pause, **kw)
    cid, d, desc0, seen, j = _measured_then(client, printer, monkeypatch, tmp_path, z9,
                                            abandoned_while_waiting)
    ti3 = j["ti3"]
    assert seen["cgats"] == [ti3.replace(".ti3", ".cgats")] and seen["record"] == ti3
    assert j["result"] == "measured" and j["rest"] == "abandoned"
    assert (d / "measurements" / ti3).is_file()


# ── printed again by the plain print ─────────────────────────────────────────────────────
def test_printed_again_each_measurement_stays_with_its_print(client, printer, monkeypatch,
                                                              tmp_path):
    sent = []
    monkeypatch.setattr(printing.PrintOps, "send", lambda self, job, **kw: (
        sent.append(job) or SimpleNamespace(duration_seconds=1.0, prn_size_bytes=1)))
    cid, d, desc0, seen, j = _measured_then(client, printer, monkeypatch, tmp_path, _z9(),
                                            lambda real, read, pause, kw: real(read, pause, **kw),
                                            stab=10)
    coupled = j["ti3"]
    # the same chart printed again by the plain print (PDF)
    r = client.post(f"/api/charts/{cid}/print", json={"quality": "HIGH"})
    assert r.status_code == 200, r.text
    assert len(sent) == 1
    desc = _desc(d)
    old, new = desc["print_history"][-1], desc["print_params"]
    assert old["mode"] == "coupled" and old["pdl"] == "RasterStream"
    assert old["measurement"] == coupled and old["selectors"]["Quality"] == "BEST"
    assert old["color_stab"] == {"minutes": 10, "seconds": 600}
    assert old["result"] == "measured" and old["rest"] == "rest"
    assert new.get("mode") != "coupled" and new.get("pdl") == "PDF" and "measurement" not in new
    assert desc["printed_at"] == new["printed_at"]
    # no longer printed coupled: a scan alone gets past that refusal (and stops at the
    # cooldown, before anything is sent)
    summary = client.get(f"/api/charts/{cid}/print-summary").json()
    assert summary["existing"]["printed_coupled"] is False
    assert client.post(f"/api/charts/{cid}/scan", json={}).status_code == 429
    # each measurement counts its delay from its own print: the coupled print 1 min before
    # its measurement, the plain print 10 min after it, a scan alone 10 min after that
    at = datetime.strptime(coupled[:15], "%Y%m%d_%H%M%S")
    old["printed_at"] = (at - timedelta(minutes=1)).isoformat(timespec="seconds")
    reprinted = (at + timedelta(minutes=10)).isoformat(timespec="seconds")
    desc["printed_at"] = new["printed_at"] = reprinted
    (d / "chart.json").write_text(json.dumps(desc), encoding="utf-8")
    alone = (at + timedelta(minutes=20)).strftime("%Y%m%d_%H%M%S") + ".ti3"
    shutil.copy(d / "measurements" / coupled, d / "measurements" / alone)
    scans = {s["ti3"]: s for s in client.get(f"/api/charts/{cid}").json()["scans"]}
    assert scans[coupled]["delay_seconds"] == 60 and scans[alone]["delay_seconds"] == 600


# ── exclusivity ──────────────────────────────────────────────────────────────────────────
def test_nothing_else_reaches_the_printer_during_a_session(client, printer, monkeypatch):
    _use(_z9())
    cid, d = _chart(client)
    p = printer(print_phase=[("PRINTING", "COLORIMETRY", "PERCENTAGE", 10)] * 100000)
    assert _go(client, cid, confirm_warnings=_accept_all(client, cid)).status_code == 200
    deadline = time.monotonic() + 10
    while p.count("status") < 2 and time.monotonic() < deadline:     # the session is printing
        time.sleep(0.01)
    assert chart_scan_job.is_busy() and p.count("print") == 1
    r = client.post(f"/api/charts/{cid}/print", json={"quality": "HIGH"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "sol_session_in_progress"
    r = client.post("/api/print", json={"file_id": "x", "params": {}})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "sol_session_in_progress"
    from webapp.backend.routes.status import get_z9
    app.dependency_overrides[get_z9] = lambda: _z9()
    r = client.post("/api/printers/z9-restart")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "sol_session_in_progress"
    r = client.post(f"/api/papers/{MID}/calibrate")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "sol_session_in_progress"
    r = _go(client, cid, confirm_warnings=_accept_all(client, cid))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "sol_session_in_progress"
    chart_scan_job.abandon()
    _wait()
    assert p.connections == 1                                   # only the session reached it


@pytest.mark.parametrize("busy,code", [("print", "print_in_progress"),
                                       ("calibration", "calibration_in_progress"),
                                       ("restart", "restart_in_progress")])
def test_no_session_while_freeglaz_uses_the_printer(client, printer, monkeypatch, busy, code):
    _use(_z9())
    cid, _ = _chart(client)
    p = printer()
    if busy == "print":
        monkeypatch.setattr(printing, "sends_in_progress", lambda: 1)
    elif busy == "calibration":
        monkeypatch.setattr(calibration_jobs, "is_busy", lambda: True)
    else:
        monkeypatch.setattr(z9_restart, "is_busy", lambda: True)
    r = _go(client, cid, confirm_warnings=_accept_all(client, cid))
    assert r.status_code == 409 and r.json()["detail"]["code"] == code and p.connections == 0
    r = client.post(f"/api/charts/{cid}/scan", json={})
    assert r.status_code == 409 and r.json()["detail"]["code"] == code


def test_conflict_sees_every_activity_in_progress(monkeypatch):
    from webapp.backend.services import printer_activity as pa
    monkeypatch.setattr(chart_scan_job, "is_busy", lambda: True)
    with pa.claimed(pa.PRINT):
        assert pa.busy_kinds() == [pa.MEASUREMENT, pa.PRINT]
        assert pa.conflict()["code"] == "sol_session_in_progress"
        assert pa.conflict([pa.PRINT, pa.CALIBRATION])["code"] == "print_in_progress"
    assert pa.conflict([pa.PRINT]) is None and pa.busy_kinds() == [pa.MEASUREMENT]


def test_requests_are_in_the_way_from_their_start(client, printer, monkeypatch):
    """Each request that reads the printer before sending (resident profile, modes) is
    counted from its start: a session cannot slip in before its first byte, nor the reverse."""
    from fastapi import HTTPException
    from webapp.backend.routes import printing as printing_routes
    from webapp.backend.routes.status import get_z9
    from webapp.backend.services import file_storage
    from webapp.backend.services import printer_activity as pa
    _use(_z9())
    cid, _ = _chart(client)
    seen = {}

    def stop_there(name):
        def f(*a, **k):
            seen[name] = pa.busy_kinds()
            raise HTTPException(418, detail="stop here (test)")
        return f
    monkeypatch.setattr(charts_routes, "_coupled_check", stop_there("coupled"))
    monkeypatch.setattr(charts_routes, "_chart_print_inputs", stop_there("chart"))
    assert _go(client, cid).status_code == 418
    assert client.post(f"/api/charts/{cid}/print", json={"quality": "HIGH"}).status_code == 418
    assert seen == {"coupled": [pa.MEASUREMENT], "chart": [pa.PRINT]}

    done = threading.Event()

    async def photo_job(*a, **k):
        seen["photo"] = pa.busy_kinds()
        done.set()
    monkeypatch.setattr(printing_routes, "run_mock_job", photo_job)
    monkeypatch.setattr(file_storage, "get_source", lambda file_id: object())
    app.dependency_overrides[get_z9] = lambda: None              # the mock print path
    assert client.post("/api/print", json={"file_id": "x", "params": {}}).status_code == 202
    assert done.wait(5) and seen["photo"] == [pa.PRINT]
    deadline = time.monotonic() + 5                              # released when the job ends
    while pa.busy_kinds() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert pa.busy_kinds() == []


# ── what the printer said, kept for diagnosis ────────────────────────────────────────────
# The first coupled session of P2 (10/12): printed, colour stabilisation, preparing the scan, then
# the measurement cancelled by the printer; all the interface could say was "measurement failed".
_P2_TRIAL_1_SCAN = [("DRYING", "COLORIMETRY", "TIME_LEFT", 900), ("DRYING", "COLORIMETRY", "TIME_LEFT", 885),
                    ("PREPARING_SCAN", "COLORIMETRY"), ("OP_CANCELLED_SCAN_ERROR", "READY")]


def _session_files(d):
    return sorted((d / "sol_sessions").glob("*.json"))


def _session(d):
    f, = _session_files(d)
    return json.loads(f.read_text(encoding="utf-8")), f


def _states(trace):
    return [e["status"]["OperationStatus"] for e in trace if "status" in e]


def test_measurement_failure_names_the_state_and_keeps_the_trace(client, printer, caplog):
    _use(_z9())
    cid, d = _chart(client)
    printer(scan_phase=_P2_TRIAL_1_SCAN)
    with caplog.at_level("INFO"):
        assert _go(client, cid, confirm_warnings=_accept_all(client, cid)).status_code == 200
        j = _wait()
    assert j["state"] == "error" and j["result"] == "measure_failed" and j["printed"] is True
    assert j["error"] == ("measurement failed: PrinterStatus = READY, OperationStatus = "
                          "OP_CANCELLED_SCAN_ERROR, ProgressType = N/A, Progress = 0")
    pp = _desc(d)["print_params"]
    assert pp["result"] == "measure_failed" and pp["error"] == j["error"]
    assert _states(pp["sol_trace"]) == ["PREPARING_PROCESS", "PRINTING", "OP_FINISHED_OK", "DRYING",
                                        "PREPARING_SCAN", "OP_CANCELLED_SCAN_ERROR"]
    rec, f = _session(d)
    assert pp["session_file"] == f"sol_sessions/{f.name}"
    assert rec["chart_id"] == cid and rec["printed"] is True and rec["error"] == j["error"]
    assert rec["sol_trace"] == pp["sol_trace"] and rec["rest"] == "rest"
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "OperationStatus = DRYING" in logged and "OperationStatus = PREPARING_SCAN" in logged
    assert (f"coupled session of {cid}: measure_failed, printed True, rest rest: "
            f"{j['error']}") in logged
    assert f"coupled session of {cid}: 120 patches" in logged


@pytest.mark.parametrize("scenario,result,cause", [
    (dict(print_reply=fake.REFUSED), "print_failed", "print refused: 'HTTP/1.1 400 BAD REQUEST'"),
    (dict(print_phase=[("PRINTING", "COLORIMETRY", "PERCENTAGE", 5), ("OP_CANCELLED", "READY")]),
     "print_failed", "print failed: PrinterStatus = READY, OperationStatus = OP_CANCELLED"),
    (dict(silent_at_status=3), "indeterminate", "print: status unreadable ("),
])
def test_a_chart_that_did_not_print_still_has_its_session_file(client, printer, scenario, result,
                                                                cause):
    _use(_z9())
    cid, d = _chart(client)
    printer(**scenario)
    assert _go(client, cid, confirm_warnings=_accept_all(client, cid)).status_code == 200
    j = _wait()
    assert j["result"] == result and j["printed"] is False and j["error"].startswith(cause)
    assert not _desc(d).get("print_params")                     # no print record: not printed
    rec, _f = _session(d)
    assert rec["result"] == result and rec["printed"] is False and rec["error"] == j["error"]
    assert rec["sol_trace"][0]["command"] == "POST /Colorimetry/Print"
    assert rec["stream_bytes"] > 0 and rec["scan_request"] and rec["selectors"]


def test_a_measured_session_keeps_a_compact_trace(client, printer, monkeypatch, tmp_path):
    _use(_z9())
    cid, d = _chart(client)
    desc0 = _desc(d)
    _expected_as_read(monkeypatch, desc0, tmp_path)
    printer(result_reply=fake.result(_cgats(desc0)),
            print_phase=[("PRINTING", "COLORIMETRY", "PERCENTAGE", n) for n in range(0, 100, 5)]
            + [fake.DONE])
    assert _go(client, cid, confirm_warnings=_accept_all(client, cid)).status_code == 200
    j = _wait()
    assert j["state"] == "done" and j["result"] == "measured" and "error" not in _desc(d)["print_params"]
    trace = _desc(d)["print_params"]["sol_trace"]
    assert _states(trace) == ["PRINTING", "OP_FINISHED_OK", "PREPARING_PROCESS", "SCANNING",
                              "OP_FINISHED_OK"]
    printing = next(e for e in trace if e.get("status", {}).get("OperationStatus") == "PRINTING")
    assert printing["reads"] == 20 and printing["last"]["Progress"] == "95"
    assert trace[-1]["footer"] == "sent" and len(trace) == 12
    rec, _f = _session(d)
    assert rec["result"] == "measured" and rec["measurement"] == j["ti3"] and rec["rest"] == "rest"


def test_diagnosis_that_cannot_be_kept_changes_nothing(client, printer, monkeypatch, tmp_path):
    """The session file cannot be written: the same session, the same outcome, the same record."""
    _use(_z9())
    cid, d = _chart(client)
    p = printer(scan_phase=_P2_TRIAL_1_SCAN)
    (d / "sol_sessions").write_text("not a folder")
    assert _go(client, cid, confirm_warnings=_accept_all(client, cid)).status_code == 200
    j = _wait()
    assert j["result"] == "measure_failed" and "OP_CANCELLED_SCAN_ERROR" in j["error"]
    assert p.count("footer") == 1 and p.count("result") == 0
    pp = _desc(d)["print_params"]
    assert pp["error"] == j["error"] and _states(pp["sol_trace"])[-1] == "OP_CANCELLED_SCAN_ERROR"
    assert (d / "sol_sessions").read_text() == "not a folder"


# ── the computer kept awake until the printer is at rest ────────────────────────────────
@pytest.fixture
def awake_log(monkeypatch):
    """Each taking and letting go of the keep-awake: the thread, the job's state at that moment."""
    log = []

    def acquire(reason):
        log.append(("taken", threading.get_ident()))
        return lambda: log.append(("released", threading.get_ident(),
                                   (chart_scan_job.status() or {}).get("state")))
    monkeypatch.setattr(host_awake, "_acquire", acquire)
    return log


def _rest_then(z9, outcome, awake_log, seen):
    def then(real, read, pause, kw):
        seen["held_during_rest_wait"] = [e[0] for e in awake_log] == ["taken"]
        if outcome == "raises":
            raise RuntimeError("rest wait broke")
        if outcome == "abandoned":
            z9.device.device_status.return_value = _BUSY
            chart_scan_job.abandon()
        elif outcome == "timeout":
            z9.device.device_status.return_value = _BUSY
            kw = {**kw, "limit": 0.3}
        elif outcome == "silent":
            z9.device.device_status.side_effect = OSError("printer gone")
        elif outcome == "error":
            z9.device.device_status.return_value = {
                "ActivitiesOverview": {"MostRelevantActivity": {"Name": "NoActivity"}},
                "StatusOverview": {"StatusSeverity": "Error"}}
        return real(read, pause, **kw)
    return then


@pytest.mark.parametrize("outcome", ["rest", "timeout", "silent", "error", "abandoned", "raises"])
def test_kept_awake_until_the_printer_is_at_rest(client, printer, monkeypatch, tmp_path,
                                                 awake_log, outcome):
    z9, seen = _z9(), {}
    cid, d, desc0, at_wait, j = _measured_then(client, printer, monkeypatch, tmp_path, z9,
                                               _rest_then(z9, outcome, awake_log, seen))
    # held while waiting for the rest; let go once, after it, in the thread that took it, and
    # before the job's final state is published
    assert seen["held_during_rest_wait"] is True
    (t0, taker), (t1, releaser, job_state) = awake_log
    assert (t0, t1) == ("taken", "released") and releaser == taker and job_state == "running"
    assert at_wait["job"].get("measurement_saved") is True and (d / "measurements" / at_wait["ti3"][0]).is_file()
    if outcome == "raises":
        assert j["state"] == "error" and j["error"] == "rest wait broke"
    else:
        assert j["state"] == "done" and j["result"] == "measured" and j["rest"] == outcome
        assert _desc(d)["print_params"]["kept_awake"] is True


@pytest.mark.parametrize("scenario,result", [
    (dict(print_reply=fake.REFUSED), "print_failed"),
    (dict(scan_phase=_P2_TRIAL_1_SCAN), "measure_failed"),
    (dict(silent_at_status=3), "indeterminate"),
])
def test_let_go_after_a_session_without_measurement(client, printer, awake_log, scenario, result):
    _use(_z9())
    cid, d = _chart(client)
    printer(**scenario)
    assert _go(client, cid, confirm_warnings=_accept_all(client, cid)).status_code == 200
    j = _wait()
    assert j["result"] == result and j["rest"] == "rest"
    (t0, taker), (t1, releaser, job_state) = awake_log
    assert releaser == taker and job_state == "running"


def test_let_go_when_nothing_was_sent_or_the_session_abandoned(client, printer, awake_log,
                                                                tmp_path):
    _use(_z9())
    cid, d = _chart(client)
    printer()
    (tmp_path / "store" / "z9_restart").write_text("not a folder")   # the advice cannot be kept
    assert _go(client, cid, confirm_warnings=_accept_all(client, cid)).status_code == 200
    assert _wait()["result"] == "not_sent"
    assert [e[0] for e in awake_log] == ["taken", "released"] and awake_log[1][2] == "running"

    (tmp_path / "store" / "z9_restart").unlink()
    awake_log.clear()
    chart_scan_job.reset()
    cid2, _d2 = _chart(client)
    p = printer(print_phase=[("PRINTING", "COLORIMETRY", "PERCENTAGE", 10)] * 100000)
    assert _go(client, cid2, confirm_warnings=_accept_all(client, cid2)).status_code == 200
    deadline = time.monotonic() + 10
    while p.count("status") < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert client.post(f"/api/charts/{cid2}/print-and-measure/abandon").json() == {"abandoning": True}
    j = _wait()
    assert j["result"] == "indeterminate" and j["rest"] == "abandoned"
    assert [e[0] for e in awake_log] == ["taken", "released"] and awake_log[1][2] == "running"


def test_never_taken_when_the_page_cannot_be_prepared(client, printer, monkeypatch, awake_log):
    from lib.z9_client import rasterstream
    _use(_z9())
    cid, d = _chart(client)
    printer()

    def full(f, *a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(rasterstream, "write_rasterstream", full)
    assert _go(client, cid, confirm_warnings=_accept_all(client, cid)).status_code == 200
    assert _wait()["result"] == "not_sent" and awake_log == []


# ── memory of the whole chain (heavy, on demand) ─────────────────────────────────────────
_PEAKS: dict = {}


def _status_kib(field):
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(field + ":"):
            return int(line.split()[1])
    raise AssertionError(field)


@contextmanager
def _anon_peak(out: dict, every=0.02):
    """Highest anonymous resident memory of the process during the block (KiB), sampled: the
    pages of files read through a memory map (chart.tif) are file pages, not counted here."""
    stop = threading.Event()
    out["anon0"] = out["anon"] = _status_kib("RssAnon")

    def sample():
        while not stop.wait(every):
            out["anon"] = max(out["anon"], _status_kib("RssAnon"))
    t = threading.Thread(target=sample, daemon=True)
    t.start()
    try:
        yield out
    finally:
        stop.set()
        t.join()
        out["anon"] = max(out["anon"], _status_kib("RssAnon"))


@pytest.mark.skipif(os.environ.get("FREEGLAZ_TEST_COUPLED_CHAIN") != "1",
                    reason="heavy: FREEGLAZ_TEST_COUPLED_CHAIN=1 (run under lourd.sh)")
@pytest.mark.parametrize("n", [2000, 10000])
def test_memory_of_the_whole_chain(client, printer, monkeypatch, tmp_path, n):
    """From the go to the printer at rest: page, stream, sending, measurement, ti3, row check.
    The peak must not grow with the chart's length: Python allocations (numpy included) and
    anonymous resident memory. The resident pages of chart.tif (16-bit, read through a memory
    map: file pages the system takes back when it needs them) are reported, not bounded."""
    _use(_z9())
    cid, d = _chart(client, n)
    desc0 = _desc(d)
    _expected_as_read(monkeypatch, desc0, tmp_path)
    p = printer(result_reply=fake.result(_cgats(desc0)), keep_stream=False)
    accept = _accept_all(client, cid)
    tif_mib = (d / "chart.tif").stat().st_size / 2**20
    Path("/proc/self/clear_refs").write_text("5")               # resets VmHWM
    rss0 = _status_kib("VmRSS")
    mem: dict = {}
    tracemalloc.start()
    t0 = time.monotonic()
    with _anon_peak(mem):
        assert _go(client, cid, confirm_warnings=accept).status_code == 200
        j = _wait(timeout=1200)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    anon = (mem["anon"] - mem["anon0"]) * 1024
    rss = (_status_kib("VmHWM") - rss0) * 1024
    _PEAKS[n] = (peak, anon)
    print(f"\ncoupled chain, {n} patches: {time.monotonic() - t0:.1f} s, chart.tif "
          f"{tif_mib:.0f} MiB, stream {p.stream_bytes / 2**20:.0f} MiB, Python peak "
          f"{peak / 2**20:.1f} MiB, anonymous peak +{anon / 2**20:.1f} MiB, resident peak "
          f"+{rss / 2**20:.1f} MiB")
    assert j["state"] == "done" and j["n_patches"] == n and p.stream_bytes > 0
    if n == 10000 and 2000 in _PEAKS:
        small = _PEAKS[2000]
        assert peak <= 1.5 * small[0] + 16 * 2**20
        assert anon <= 1.5 * small[1] + 64 * 2**20
