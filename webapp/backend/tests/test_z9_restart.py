"""Restart advised on a DesignJet Z9 after a SOL print (z9_restart_workaround, services.z9_restart,
routes /api/printers/z9-restart): power-up number from real event tables, the advice kept on disk
and cleared only by a power-up number read and different, the remote restart and its refusals."""
import importlib
import json
from types import SimpleNamespace

import pytest
import requests
from fastapi.testclient import TestClient

from lib.z9_client import events, printing
from lib.z9_client import z9_restart_workaround as wk
from lib.z9_client.exceptions import Z9AuthError, Z9ConnectionError, Z9RESTError
from webapp.backend.main import app
from webapp.backend.routes.status import get_z9
from webapp.backend.services import printer_activity, z9_restart

# Real event tables of the lab (our Z9, then the Z9 Pro), as event_table() returns them.
Z9_AFTER_WAKE = [  # a sleep and wake: PoweringDown then PowerUp, same power-up number
    {"category": "ConsumableEvent", "aging_stamp": "383-297",
     "resource_uri": "/DevMgmt/ConsumableConfigDyn.xml", "resource_type": "ledm:hpLedmConsumableConfigDyn"},
    {"category": "PowerUpEvent", "aging_stamp": "383-99",
     "resource_uri": "/DevMgmt/ProductStatusDyn.xml", "resource_type": "ledm:hpLedmProductStatusDyn"},
    {"category": "PoweringDownEvent", "aging_stamp": "383-98",
     "resource_uri": "/DevMgmt/ProductStatusDyn.xml", "resource_type": "ledm:hpLedmProductStatusDyn"},
]
Z9_BOOT_383 = [
    {"category": "PowerUpEvent", "aging_stamp": "383-1",
     "resource_uri": "/DevMgmt/ProductStatusDyn.xml", "resource_type": "ledm:hpLedmProductStatusDyn"},
    {"category": "ConsumableEvent", "aging_stamp": "383-171",
     "resource_uri": "/DevMgmt/ConsumableConfigDyn.xml", "resource_type": "ledm:hpLedmConsumableConfigDyn"},
]
Z9_BOOT_386 = [dict(Z9_BOOT_383[0], aging_stamp="386-1")]
PRO_BOOT_269 = [{"category": "PowerUpEvent", "aging_stamp": "269-1",
                 "resource_uri": "/DevMgmt/ProductStatusDyn.xml",
                 "resource_type": "ledm:hpLedmProductStatusDyn"}]
SERIAL = "CN0000TEST"


def _status(act="NoActivity", severity="Warning"):
    return {"ActivitiesOverview": {"MostRelevantActivity": {"Name": act}},
            "StatusOverview": {"StatusSeverity": severity}}


class _Client:
    """Fake printer: each read takes the next item (the last one repeats); an exception
    instance is raised."""

    def __init__(self, tables=(Z9_BOOT_383,), statuses=(None,), admin_pwd="pw",
                 model="HP DesignJet Z9+ 24in"):
        self.host, self.admin_pwd = "printer.invalid", admin_pwd
        self._tables, self._statuses = list(tables), [s or _status() for s in statuses]
        self.events = SimpleNamespace(event_table=lambda: self._next(self._tables))
        self.device = SimpleNamespace(device_status=lambda: self._next(self._statuses))
        self._model = model
        self.table_reads = 0

    def _next(self, items):
        if items is self._tables:
            self.table_reads += 1
        v = items.pop(0) if len(items) > 1 else items[0]
        if isinstance(v, Exception):
            raise v
        return v

    def identification(self):
        return {"ModelName": self._model, "SerialNumber": SERIAL}


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEGLAZ_STORE_ROOT", str(tmp_path / "store"))
    z9_restart.reset()
    yield
    z9_restart.reset()
    app.dependency_overrides.clear()


def _advice_file(tmp_path):
    return tmp_path / "store" / "z9_restart" / f"{SERIAL}.json"


# ── power-up number ──────────────────────────────────────────────────────────────────────
def test_boot_number_from_real_tables():
    assert events.power_up_number(Z9_AFTER_WAKE) == 383
    assert events.power_up_number(Z9_BOOT_383) == 383
    assert events.power_up_number(PRO_BOOT_269) == 269


@pytest.mark.parametrize("table", [
    [], None, [Z9_BOOT_383[1]],
    [dict(PRO_BOOT_269[0], aging_stamp="")],
    [dict(PRO_BOOT_269[0], aging_stamp="x-1")],
    [PRO_BOOT_269[0], dict(PRO_BOOT_269[0], aging_stamp="270-1")],
])
def test_boot_number_unreadable(table):
    assert events.power_up_number(table) is None


def test_read_boot_number_never_raises():
    assert wk.read_boot_number(_Client(tables=[Z9ConnectionError("down")])) is None
    assert wk.read_boot_number(_Client(tables=[Z9_BOOT_386])) == 386


def test_applies_to_the_z9_only():
    assert wk.applies("z9") and not wk.applies("z9pro") and not wk.applies(None)


# ── power cycle request ──────────────────────────────────────────────────────────────────
class _Session:
    def __init__(self, status=202, error=None):
        self.status, self.error, self.calls = status, error, []

    def put(self, url, **kw):
        self.calls.append((url, kw))
        if self.error:
            raise self.error
        return SimpleNamespace(status_code=self.status, text="")


def test_power_cycle_request(monkeypatch):
    s = _Session(202)
    monkeypatch.setattr(wk, "make_z9_session", lambda: s)
    assert wk.power_cycle(_Client()) == 202
    (url, kw), = s.calls
    assert url == "https://printer.invalid/ProductActions/PowerCycle"
    assert kw["auth"] == ("admin", "pw") and kw["headers"] == {"Content-Type": "text/xml"}
    assert kw["data"] == wk.POWER_CYCLE_BODY.encode()
    assert b">true</prdact:PowerCycle>" in kw["data"]


@pytest.mark.parametrize("session,exc", [
    (_Session(401), Z9AuthError),
    (_Session(400), Z9RESTError),
    (_Session(error=requests.exceptions.ConnectionError("no route")), Z9ConnectionError),
])
def test_power_cycle_failures(monkeypatch, session, exc):
    monkeypatch.setattr(wk, "make_z9_session", lambda: session)
    with pytest.raises(exc):
        wk.power_cycle(_Client())


def test_power_cycle_without_password_sends_nothing(monkeypatch):
    s = _Session(202)
    monkeypatch.setattr(wk, "make_z9_session", lambda: s)
    with pytest.raises(Z9AuthError):
        wk.power_cycle(_Client(admin_pwd=None))
    assert s.calls == []


# ── advice ───────────────────────────────────────────────────────────────────────────────
def test_recorded_before_the_raster_and_kept_between_launches(tmp_path):
    rec = z9_restart.before_sol_raster(_Client(), SERIAL, "z9")
    assert rec["boot_ref"] == 383
    assert json.loads(_advice_file(tmp_path).read_text())["boot_ref"] == 383
    importlib.reload(z9_restart)                       # a new launch of freeglaz
    assert z9_restart.pending(None, SERIAL)["boot_ref"] == 383
    assert z9_restart.pending(_Client(tables=[Z9_BOOT_383]), SERIAL)["boot_ref"] == 383


def test_not_recorded_on_the_z9_pro(tmp_path):
    assert z9_restart.before_sol_raster(_Client(tables=[PRO_BOOT_269]), SERIAL, "z9pro") is None
    assert not _advice_file(tmp_path).exists()


def test_recorded_even_when_the_number_cannot_be_read(tmp_path):
    rec = z9_restart.before_sol_raster(_Client(tables=[Z9ConnectionError("x")]), SERIAL, "z9")
    assert rec["boot_ref"] is None and _advice_file(tmp_path).exists()
    # with no reference, no number read clears it
    assert z9_restart.pending(_Client(tables=[Z9_BOOT_386]), SERIAL) is not None


def test_a_failed_write_prevents_the_session(tmp_path):
    (tmp_path / "store").mkdir()
    (tmp_path / "store" / "z9_restart").write_text("not a folder")
    with pytest.raises(OSError):
        z9_restart.before_sol_raster(_Client(), SERIAL, "z9")


def test_cleared_only_by_a_number_read_and_different(tmp_path):
    z9_restart.before_sol_raster(_Client(tables=[Z9_BOOT_383]), SERIAL, "z9")
    assert z9_restart.pending(_Client(tables=[Z9ConnectionError("down")]), SERIAL)
    assert z9_restart.pending(_Client(tables=[[]]), SERIAL)            # no power-up event
    assert z9_restart.pending(_Client(tables=[Z9_AFTER_WAKE]), SERIAL)  # sleep and wake
    assert z9_restart.pending(_Client(tables=[Z9_BOOT_386]), SERIAL) is None
    assert not _advice_file(tmp_path).exists()


def test_an_unreadable_advice_stays_advised(tmp_path):
    _advice_file(tmp_path).parent.mkdir(parents=True)
    _advice_file(tmp_path).write_text("{broken")
    assert z9_restart.pending(_Client(tables=[Z9_BOOT_386]), SERIAL) is not None


def test_cleared_by_the_user():
    z9_restart.before_sol_raster(_Client(), SERIAL, "z9")
    z9_restart.clear_by_user(SERIAL)
    assert z9_restart.pending(None, SERIAL) is None


def test_second_session_keeps_the_first_date_unless_restarted():
    first = z9_restart.before_sol_raster(_Client(tables=[Z9_BOOT_383]), SERIAL, "z9")
    again = z9_restart.before_sol_raster(_Client(tables=[Z9_BOOT_383]), SERIAL, "z9")
    assert again["since"] == first["since"] and again["boot_ref"] == 383
    unknown = z9_restart.before_sol_raster(_Client(tables=[Z9ConnectionError("x")]), SERIAL, "z9")
    assert unknown["boot_ref"] is None and unknown["since"] == first["since"]


def test_a_record_made_while_reading_is_not_cleared(monkeypatch):
    z9_restart.before_sol_raster(_Client(tables=[Z9_BOOT_383]), SERIAL, "z9")
    real_read, inside = wk.read_boot_number, []

    def read_then_session(client):
        if inside:                                    # the session's own read
            return real_read(client)
        inside.append(1)
        # while this read is on its way, the printer restarts and a session records 386
        z9_restart.before_sol_raster(_Client(tables=[Z9_BOOT_386]), SERIAL, "z9")
        return 383 + 1000                             # a number that predates that record

    monkeypatch.setattr(wk, "read_boot_number", read_then_session)
    assert z9_restart.pending(_Client(), SERIAL)["boot_ref"] == 386
    monkeypatch.setattr(wk, "read_boot_number", real_read)
    assert z9_restart.pending(_Client(tables=[Z9_BOOT_386]), SERIAL)["boot_ref"] == 386
    assert z9_restart.pending(_Client(tables=[Z9_BOOT_383]), SERIAL) is None


# ── remote restart ───────────────────────────────────────────────────────────────────────
class _Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def pause(self, s):
        self.t += s


def _start(client, family="z9", busy=None, **kw):
    c = _Clock()
    in_the_way = {"code": busy, "message": "busy"} if busy else None
    return z9_restart.start_restart(client, SERIAL, family, busy=lambda: in_the_way,
                                    pause=c.pause, clock=c, background=False, **kw)


@pytest.mark.parametrize("client,family,busy,code", [
    (_Client(), "z9pro", None, "not_z9"),
    (_Client(admin_pwd=None), "z9", None, "no_admin_password"),
    (_Client(), "z9", "sol_session_in_progress", "sol_session_in_progress"),
    (_Client(), "z9", "print_in_progress", "print_in_progress"),
    (_Client(statuses=[Z9ConnectionError("down")]), "z9", None, "unreachable"),
    (_Client(statuses=[_status("Printing")]), "z9", None, "not_at_rest"),
    (_Client(statuses=[_status("NoActivity", "Error")]), "z9", None, "not_at_rest"),
])
def test_restart_refusals(monkeypatch, client, family, busy, code):
    sent = []
    monkeypatch.setattr(wk, "power_cycle", lambda c: sent.append(c) or 202)
    with pytest.raises(z9_restart.RestartRefused) as e:
        _start(client, family, busy)
    assert e.value.code == code and sent == []


def test_restart_refused_while_one_runs(monkeypatch):
    monkeypatch.setattr(z9_restart, "_run", lambda *a: None)
    _start(_Client())
    assert z9_restart.is_busy()
    with pytest.raises(z9_restart.RestartRefused) as e:
        _start(_Client())
    assert e.value.code == "restart_running"


def test_restart_followed_until_back_at_rest(monkeypatch):
    z9_restart.before_sol_raster(_Client(tables=[Z9_BOOT_383]), SERIAL, "z9")
    monkeypatch.setattr(wk, "power_cycle", lambda c: 202)
    down = Z9ConnectionError("restarting")
    client = _Client(tables=[Z9_BOOT_383, Z9_BOOT_383, Z9_BOOT_386],
                     statuses=[_status(), down, down, _status("NotInitialized", "Error"),
                               _status("NoActivity")])
    _start(client)
    st = z9_restart.restart_status()
    assert st["state"] == "done" and st["boot_before"] == 383 and st["boot_after"] == 386
    assert z9_restart.pending(None, SERIAL) is None and not z9_restart.is_busy()


def test_restart_without_a_readable_number_needs_the_printer_to_go_down(monkeypatch):
    z9_restart.before_sol_raster(_Client(tables=[Z9ConnectionError("x")]), SERIAL, "z9")
    monkeypatch.setattr(wk, "power_cycle", lambda c: 202)
    client = _Client(tables=[Z9ConnectionError("x")],
                     statuses=[_status(), _status(), Z9ConnectionError("down"), _status()])
    _start(client)
    assert z9_restart.restart_status()["state"] == "done"
    assert z9_restart.pending(None, SERIAL) is None


@pytest.mark.parametrize("error,code", [(Z9AuthError("401"), "auth_refused"),
                                        (Z9ConnectionError("x"), "unreachable"),
                                        (Z9RESTError(400, "u", "bad"), "refused")])
def test_restart_command_refused_keeps_the_advice(monkeypatch, error, code):
    z9_restart.before_sol_raster(_Client(), SERIAL, "z9")

    def refuse(c):
        raise error
    monkeypatch.setattr(wk, "power_cycle", refuse)
    _start(_Client())
    st = z9_restart.restart_status()
    assert st["state"] == "error" and st["error_code"] == code
    assert z9_restart.pending(None, SERIAL) is not None


def test_restart_not_confirmed_keeps_the_advice(monkeypatch):
    z9_restart.before_sol_raster(_Client(), SERIAL, "z9")
    monkeypatch.setattr(wk, "power_cycle", lambda c: 202)
    _start(_Client(tables=[Z9_BOOT_383]), limit=60)     # never restarts
    assert z9_restart.restart_status()["state"] == "unconfirmed"
    assert z9_restart.pending(None, SERIAL) is not None


# ── busy: what freeglaz is doing with the printer ────────────────────────────────────────
def test_print_sends_are_counted(monkeypatch):
    seen = []
    monkeypatch.setattr(printing.PrintOps, "_send_job",
                        lambda self, *a: seen.append(printing.sends_in_progress()) or "ok")
    ops = printing.PrintOps(SimpleNamespace())
    assert ops.send(object()) == "ok" and seen == [1]
    assert printing.sends_in_progress() == 0

    def fail(self, *a):
        raise RuntimeError("boom")
    monkeypatch.setattr(printing.PrintOps, "_send_job", fail)
    with pytest.raises(RuntimeError):
        ops.send(object())
    assert printing.sends_in_progress() == 0


def test_busy_reason(monkeypatch):
    from webapp.backend.services import calibration_jobs, chart_scan_job
    assert printer_activity.busy_reason() is None and printer_activity.conflict() is None
    monkeypatch.setattr(chart_scan_job, "is_busy", lambda: True)
    assert printer_activity.busy_reason() == "measurement"
    monkeypatch.setattr(chart_scan_job, "is_busy", lambda: False)
    monkeypatch.setattr(printing, "sends_in_progress", lambda: 1)
    assert printer_activity.busy_reason() == "print"
    monkeypatch.setattr(printing, "sends_in_progress", lambda: 0)
    monkeypatch.setattr(calibration_jobs, "is_busy", lambda: True)
    assert printer_activity.busy_reason() == "calibration"
    monkeypatch.setattr(calibration_jobs, "is_busy", lambda: False)
    monkeypatch.setattr(z9_restart, "is_busy", lambda: True)
    assert printer_activity.busy_reason() == "restart"
    assert printer_activity.conflict()["code"] == "restart_in_progress"
    assert printer_activity.conflict(["measurement"]) is None
    assert printer_activity.conflict(["measurement", "restart"])["reason"] == "restart"


# ── routes ───────────────────────────────────────────────────────────────────────────────
def _routes(client):
    app.dependency_overrides[get_z9] = lambda: client
    return TestClient(app)


def test_route_reports_the_advice():
    z9_restart.before_sol_raster(_Client(), SERIAL, "z9")
    with _routes(_Client()) as c:
        body = c.get("/api/printers/z9-restart").json()
    assert body["applies"] and body["advised"]["boot_ref"] == 383 and body["admin_password"]


def test_route_on_the_z9_pro_offers_nothing():
    with _routes(_Client(model="HP DesignJet Z9+ Pro 64in", tables=[PRO_BOOT_269])) as c:
        assert c.get("/api/printers/z9-restart").json() == {
            "applies": False, "advised": None, "admin_password": False, "restart": None}
        r = c.post("/api/printers/z9-restart")
        assert r.status_code == 409 and r.json()["detail"]["code"] == "not_z9"


def test_route_restart_refused_while_freeglaz_prints(monkeypatch):
    monkeypatch.setattr(printing, "sends_in_progress", lambda: 1)
    with _routes(_Client()) as c:
        r = c.post("/api/printers/z9-restart")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "print_in_progress"


def test_route_restart_started(monkeypatch):
    ran = []
    monkeypatch.setattr(z9_restart, "_run", lambda *a: ran.append(a))
    monkeypatch.setattr(z9_restart, "_spawn", lambda fn: fn())
    with _routes(_Client()) as c:
        r = c.post("/api/printers/z9-restart")
        assert r.status_code == 202 and r.json()["restart"]["state"] == "sending"
        assert c.get("/api/printers/z9-restart").json()["restart"]["state"] == "sending"
    assert len(ran) == 1


def test_route_user_says_restarted():
    z9_restart.before_sol_raster(_Client(), SERIAL, "z9")
    with _routes(_Client()) as c:
        assert c.post("/api/printers/z9-restart/done").json() == {"advised": None}
        assert c.get("/api/printers/z9-restart").json()["advised"] is None
