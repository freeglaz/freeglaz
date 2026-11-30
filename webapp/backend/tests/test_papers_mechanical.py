"""Mechanical paper properties: DesignJet Z9 only, no invented value (note 191).

What is checked, with a fake printer that records every SOAP call:
  - Z9: GET returns what the printer reports (None + ``missing`` when absent, never a
    default); a valid POST / restore sends a SOAP body identical, byte for byte, to the one
    of v0.1.17-rc.2 (template copied below from that release);
  - any other family (Z9 Pro, other DesignJet, non-DesignJet) or a failed identification:
    GET shows none of the four Z9 fields, POST and restore are refused BEFORE any SOAP call;
  - R3: a partial or invalid POST, a printer change since the form was read, a failed read
    just before the write, or a paper whose properties are incomplete: refused, nothing sent;
  - identity of the destination: read again immediately before every write (POST and
    restore), not taken from the memoized family / serial, so another printer put behind
    the same address is refused; the restore also carries ``expected_serial``;
  - the library refuses on its own (last line of defence), and the other paper routes still
    work on a Z9 Pro.
All identities are synthetic; the paper list is the existing Z9 fixture.
"""
import itertools
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lib.z9_client.client import PaperOps
from lib.z9_client.exceptions import Z9ConnectionError, Z9PaperError
from webapp.backend.main import app
from webapp.backend.routes.status import get_z9
from webapp.backend.services import paper_state

_FIXTURE = (Path(__file__).parent / "fixtures" / "medium_list_sample.xml").read_text(encoding="utf-8")
CUSTOM = "6942DB437B91997EDC2C504EC342E570"     # custom paper of the fixture, all four fields

IDENT_Z9 = {"ModelName": "HP DesignJet Z9+ 24in PostScript Printer",
            "ModelNumber": "Z9+ 24in PS", "SerialNumber": "TESTZ9SERIAL1"}
IDENT_Z9_OTHER = {**IDENT_Z9, "SerialNumber": "TESTZ9SERIAL2"}
IDENT_PRO = {"ModelName": "HP DesignJet Z9 Pro 64in PS",
             "ModelNumber": "Z9 Pro 64in PS", "SerialNumber": "TESTPROSERIAL"}
IDENT_OTHER = {"ModelName": "HP DesignJet T1600dr PS", "SerialNumber": "TESTT1600"}
IDENT_NOT_DJ = {"ModelName": "Generic Office Printer", "SerialNumber": "TESTGENERIC"}


# ─── SOAP bodies of v0.1.17-rc.2 (lib/z9_client/client.py at 47fbb7b), verbatim ──────────

def _rc2_set_body(medium_id, pen_to_rib, dry_time_factor, star_wheels, cutter):
    sw = "".join(
        f"<EO:StarWheelPos{p}>{star_wheels}</EO:StarWheelPos{p}>"
        for p in ["LowerRoll", "LowerRoll1", "LowerRoll2",
                  "HigherRoll", "HigherRoll1", "HigherRoll2"]
    )
    return (
        f'<PM:SET-MEDIUM-PROPERTIES-REQUEST>'
        f'<PM:MediumId>{medium_id}</PM:MediumId>'
        f'<PM:Properties GlossEnhancerVolume="100" InkVolume="100">'
        f'{sw}'
        f'<EO:PenToRib>{pen_to_rib}</EO:PenToRib>'
        f'<EO:DryTimeFactor>{dry_time_factor}</EO:DryTimeFactor>'
        f'<EO:Cutter>{cutter}</EO:Cutter>'
        f'</PM:Properties>'
        f'</PM:SET-MEDIUM-PROPERTIES-REQUEST>'
    )


def _rc2_restore_body(medium_id):
    return (
        f'<PM:SET-DEFAULT-PAPER-PRESET-REQUEST>'
        f'<PM:MediumId>{medium_id}</PM:MediumId>'
        f'</PM:SET-DEFAULT-PAPER-PRESET-REQUEST>'
    )


_RC2_LITERAL = (
    '<PM:SET-MEDIUM-PROPERTIES-REQUEST><PM:MediumId>6942DB437B91997EDC2C504EC342E570</PM:MediumId>'
    '<PM:Properties GlossEnhancerVolume="100" InkVolume="100">'
    '<EO:StarWheelPosLowerRoll>INTERMEDIATE</EO:StarWheelPosLowerRoll>'
    '<EO:StarWheelPosLowerRoll1>INTERMEDIATE</EO:StarWheelPosLowerRoll1>'
    '<EO:StarWheelPosLowerRoll2>INTERMEDIATE</EO:StarWheelPosLowerRoll2>'
    '<EO:StarWheelPosHigherRoll>INTERMEDIATE</EO:StarWheelPosHigherRoll>'
    '<EO:StarWheelPosHigherRoll1>INTERMEDIATE</EO:StarWheelPosHigherRoll1>'
    '<EO:StarWheelPosHigherRoll2>INTERMEDIATE</EO:StarWheelPosHigherRoll2>'
    '<EO:PenToRib>HIGH</EO:PenToRib><EO:DryTimeFactor>150</EO:DryTimeFactor>'
    '<EO:Cutter>0</EO:Cutter></PM:Properties></PM:SET-MEDIUM-PROPERTIES-REQUEST>'
)


# ─── Fake printer ───────────────────────────────────────────────────────────────────────

class _FakeSoap:
    def __init__(self, xml, read_fail=False):
        self.xml = xml
        self.read_fail = read_fail
        self.reads = 0
        self.writes = []            # (SOAP action, body) of every PaperManagement call
        self.on_read = None         # hook: something happens while the paper list is read

    def get_medium_list(self, language="en_US"):
        self.reads += 1
        if self.on_read:
            self.on_read()
        if self.read_fail:
            raise Z9ConnectionError("SOAP getMediumList unreachable (test)")
        return self.xml

    def call_paper_mgmt(self, action, body):
        self.writes.append((action, body))
        return '<PM:RESPONSE outcome="OK"/>'


class _FakeZ9:
    """Z9Client stand-in: the real PaperOps on a recording SOAP layer."""
    host = "192.0.2.10"             # TEST-NET-1: never a real printer

    def __init__(self, ident, xml=_FIXTURE, ident_fail=False, read_fail=False):
        self._ident = ident
        self.ident_fail = ident_fail
        self.ident_calls = 0
        self.soap = _FakeSoap(xml, read_fail)
        self.paper = PaperOps(self)

    def identification(self):
        self.ident_calls += 1
        if self.ident_fail:
            raise Z9ConnectionError("identification unreachable (test)")
        return dict(self._ident)


def _without(xml, medium_id, element):
    """Synthetic variant of the fixture: drop one Variable element of one paper."""
    start = xml.index(f"<EngineOperations:MediumId >{medium_id}<")
    end = xml.index("</EngineOperations:Medium>", start)
    block = re.sub(rf"\s*<EngineOperations:{element} >[^<]*</EngineOperations:{element}>",
                   "", xml[start:end], count=1)
    return xml[:start] + block + xml[end:]


def _with_value(xml, medium_id, element, value):
    start = xml.index(f"<EngineOperations:MediumId >{medium_id}<")
    end = xml.index("</EngineOperations:Medium>", start)
    block = re.sub(rf"(<EngineOperations:{element} >)[^<]*(</EngineOperations:{element}>)",
                   rf"\g<1>{value}\g<2>", xml[start:end], count=1)
    return xml[:start] + block + xml[end:]


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _no_ledm_fetch(monkeypatch):
    from webapp.backend.services import ledm_calibration_cache
    monkeypatch.setattr(ledm_calibration_cache, "_cache", None)
    monkeypatch.setattr(ledm_calibration_cache, "_reader", None)
    monkeypatch.setattr(ledm_calibration_cache, "get_snapshot",
                        lambda z9_client, force_refresh=False: {})


@pytest.fixture(autouse=True)
def _isolate_state(tmp_path, monkeypatch):
    monkeypatch.setattr(paper_state, "DATA_DIR", tmp_path)
    monkeypatch.setattr(paper_state, "FAVORITES_FILE", tmp_path / "paper_favorites.json")
    monkeypatch.setattr(paper_state, "NOTES_FILE", tmp_path / "paper_notes.json")


def _use(z9):
    app.dependency_overrides[get_z9] = lambda: z9
    return z9


def _restore_body(serial="TESTZ9SERIAL1"):
    return {"expected_serial": serial}


def _memoize_identity(z9):
    """What the rest of the application has memoized about the printer (scan guard,
    per-serial backups...): family and serial of the printer seen first."""
    from lib.z9_client import printer_model, store
    printer_model.printer_family(z9)
    store.get_serial(z9)
    return z9.ident_calls


def _valid_body(serial="TESTZ9SERIAL1", **over):
    body = {"pen_to_rib": "HIGH", "dry_time_factor": 150,
            "star_wheels_position": "INTERMEDIATE", "cutter_enabled": False,
            "expected_serial": serial}
    body.update(over)
    return body


URL = f"/api/papers/{CUSTOM}/mechanical-properties"
RESTORE = f"/api/papers/{CUSTOM}/restore-default-preset"


# ─── GET ────────────────────────────────────────────────────────────────────────────────

def test_get_z9_returns_printer_values_and_serial():
    z9 = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        r = c.get(URL)
    assert r.status_code == 200
    d = r.json()
    assert d["supported"] is True and d["family"] == "z9" and d["serial"] == "TESTZ9SERIAL1"
    assert (d["pen_to_rib"], d["dry_time_factor"], d["star_wheel_pos"], d["cutter"]) == \
        ("LOW", 100, "LOW", True)
    assert d["missing"] == [] and d["complete"] is True and d["editable"] is True
    assert z9.soap.writes == []


@pytest.mark.parametrize("ident,family", [(IDENT_PRO, "z9pro"), (IDENT_OTHER, "designjet"),
                                          (IDENT_NOT_DJ, None)])
def test_get_outside_z9_shows_no_z9_field(ident, family):
    z9 = _use(_FakeZ9(ident))
    with TestClient(app) as c:
        r = c.get(URL)
    assert r.status_code == 200
    d = r.json()
    assert d == {"supported": False, "editable": False, "family": family,
                 "reason": "unsupported_model"}
    for field in ("pen_to_rib", "dry_time_factor", "star_wheel_pos", "cutter", "dry_time_preset"):
        assert field not in d
    assert z9.soap.reads == 0 and z9.soap.writes == []


def test_get_identification_failure_is_a_refusal():
    z9 = _use(_FakeZ9(IDENT_Z9, ident_fail=True))
    with TestClient(app) as c:
        r = c.get(URL)
    assert r.status_code == 502
    assert r.json()["detail"]["code"] == "printer_identification_failed"
    assert z9.soap.reads == 0 and z9.soap.writes == []


def test_get_read_failure_and_unknown_paper():
    _use(_FakeZ9(IDENT_Z9, read_fail=True))
    with TestClient(app) as c:
        assert c.get(URL).status_code == 502
    _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        assert c.get("/api/papers/ABCDEF0123456789ABCDEF0123456789/mechanical-properties"
                     ).status_code == 404


@pytest.mark.parametrize("element,field", [("PenToRib", "pen_to_rib"),
                                           ("DryTimeFactor", "dry_time_factor"),
                                           ("Cutter", "cutter")])
def test_get_missing_property_is_reported_never_defaulted(element, field):
    _use(_FakeZ9(IDENT_Z9, xml=_without(_FIXTURE, CUSTOM, element)))
    with TestClient(app) as c:
        d = c.get(URL).json()
    assert d[field] is None
    assert d["missing"] == [field] and d["complete"] is False and d["editable"] is False


def test_get_star_wheel_absent_everywhere_is_missing():
    xml = _FIXTURE
    for reg in ("StarWheelPosLowerRoll", "StarWheelPosLowerSheet"):
        xml = _without(xml, CUSTOM, reg)
    _use(_FakeZ9(IDENT_Z9, xml=xml))
    with TestClient(app) as c:
        d = c.get(URL).json()
    assert d["star_wheel_pos"] is None and d["missing"] == ["star_wheel_pos"]


def test_get_unrepresentable_value_is_missing():
    _use(_FakeZ9(IDENT_Z9, xml=_with_value(_FIXTURE, CUSTOM, "PenToRib", "MEDIUM")))
    with TestClient(app) as c:
        d = c.get(URL).json()
    assert d["pen_to_rib"] is None and d["missing"] == ["pen_to_rib"]


# ─── POST, valid Z9 requests: byte identity with rc.2 ───────────────────────────────────

def test_post_z9_body_identical_to_rc2_for_every_form_combination():
    combos = list(itertools.product(("LOW", "HIGH"), (0, 50, 100, 150),
                                    ("LOW", "INTERMEDIATE", "HIGH"), (True, False)))
    assert len(combos) == 48
    for pen, dry, wheel, cut in combos:
        z9 = _use(_FakeZ9(IDENT_Z9))
        with TestClient(app) as c:
            r = c.post(URL, json=_valid_body(pen_to_rib=pen, dry_time_factor=dry,
                                             star_wheels_position=wheel, cutter_enabled=cut))
        assert r.status_code == 200, r.text
        assert z9.soap.writes == [("setMediumProperties",
                                   _rc2_set_body(CUSTOM, pen, dry, wheel, 1 if cut else 0))]


def test_post_z9_body_equals_rc2_literal():
    z9 = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        r = c.post(URL, json=_valid_body())
    assert r.status_code == 200
    assert z9.soap.writes == [("setMediumProperties", _RC2_LITERAL)]
    d = r.json()
    assert d["supported"] is True and d["refreshed"] is True


def test_post_z9_keeps_a_non_standard_drying_factor_reported_by_the_printer():
    xml = _with_value(_FIXTURE, CUSTOM, "DryTimeFactor", "110")
    z9 = _use(_FakeZ9(IDENT_Z9, xml=xml))
    with TestClient(app) as c:
        r = c.post(URL, json=_valid_body(dry_time_factor=110))
    assert r.status_code == 200, r.text
    assert z9.soap.writes == [("setMediumProperties",
                               _rc2_set_body(CUSTOM, "HIGH", 110, "INTERMEDIATE", 0))]


# ─── POST refusals: nothing written ─────────────────────────────────────────────────────

@pytest.mark.parametrize("ident", [IDENT_PRO, IDENT_OTHER, IDENT_NOT_DJ])
def test_post_outside_z9_refused_before_any_soap(ident):
    z9 = _use(_FakeZ9(ident))
    with TestClient(app) as c:
        r = c.post(URL, json=_valid_body(serial=ident["SerialNumber"]))
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "mechanical_unsupported_model"
    assert z9.soap.writes == [] and z9.soap.reads == 0


def test_post_identification_failure_refused():
    z9 = _use(_FakeZ9(IDENT_Z9, ident_fail=True))
    with TestClient(app) as c:
        r = c.post(URL, json=_valid_body())
    assert r.status_code == 502
    assert r.json()["detail"]["code"] == "printer_identification_failed"
    assert z9.soap.writes == [] and z9.soap.reads == 0


@pytest.mark.parametrize("drop", ["pen_to_rib", "dry_time_factor", "star_wheels_position",
                                  "cutter_enabled", "expected_serial"])
def test_post_incomplete_request_refused(drop):
    z9 = _use(_FakeZ9(IDENT_Z9))
    body = _valid_body()
    body.pop(drop)
    with TestClient(app) as c:
        r = c.post(URL, json=body)
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert detail["code"] == "mechanical_request_incomplete" and detail["missing"] == [drop]
    assert z9.soap.writes == []


@pytest.mark.parametrize("payload", [None, {}, {"pen_to_rib": "LOW"}])
def test_post_empty_or_partial_body_refused(payload):
    z9 = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        r = c.post(URL, json=payload) if payload is not None else c.post(URL)
    assert r.status_code == 422
    assert z9.soap.writes == []


@pytest.mark.parametrize("field,value", [
    ("pen_to_rib", "MEDIUM"), ("star_wheels_position", "TOP"),
    ("dry_time_factor", "100"), ("dry_time_factor", True), ("dry_time_factor", 100.0),
    ("dry_time_factor", 110),            # printer reports 100: not a form value, not current
    ("cutter_enabled", 1), ("cutter_enabled", "true"), ("expected_serial", "   "),
])
def test_post_invalid_value_refused(field, value):
    z9 = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        r = c.post(URL, json=_valid_body(**{field: value}))
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["invalid"] == [field]
    assert z9.soap.writes == []


def test_post_direct_call_without_reading_first_is_refused():
    # A client that never did the GET cannot know the serial: refused, nothing sent.
    z9 = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        r = c.post(URL, json=_valid_body(serial="GUESSED-SERIAL"))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "printer_changed"
    assert z9.soap.writes == []


def test_printer_change_between_form_read_and_apply_z9_to_z9():
    a = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        serial = c.get(URL).json()["serial"]
        b = _use(_FakeZ9(IDENT_Z9_OTHER))            # another Z9 is now connected
        r = c.post(URL, json=_valid_body(serial=serial))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "printer_changed"
    assert a.soap.writes == [] and b.soap.writes == []


def test_printer_change_between_form_read_and_apply_z9_to_pro():
    a = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        serial = c.get(URL).json()["serial"]
        pro = _use(_FakeZ9(IDENT_PRO))
        r = c.post(URL, json=_valid_body(serial=serial))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "mechanical_unsupported_model"
    assert a.soap.writes == [] and pro.soap.writes == [] and pro.soap.reads == 0


def test_post_read_before_write_failure_refused():
    z9 = _use(_FakeZ9(IDENT_Z9, read_fail=True))
    with TestClient(app) as c:
        r = c.post(URL, json=_valid_body())
    assert r.status_code == 502 and r.json()["detail"]["code"] == "mechanical_read_failed"
    assert z9.soap.writes == []


def test_post_unknown_paper_refused():
    z9 = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        r = c.post("/api/papers/ABCDEF0123456789ABCDEF0123456789/mechanical-properties",
                   json=_valid_body())
    assert r.status_code == 404
    assert z9.soap.writes == []


@pytest.mark.parametrize("element", ["PenToRib", "DryTimeFactor", "Cutter"])
def test_post_when_printer_reports_incomplete_paper_refused(element):
    z9 = _use(_FakeZ9(IDENT_Z9, xml=_without(_FIXTURE, CUSTOM, element)))
    with TestClient(app) as c:
        r = c.post(URL, json=_valid_body())
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "mechanical_properties_incomplete"
    assert z9.soap.writes == []


# ─── Restore ────────────────────────────────────────────────────────────────────────────

def test_restore_z9_body_identical_to_rc2():
    z9 = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        r = c.post(RESTORE, json=_restore_body())
    assert r.status_code == 200, r.text
    assert z9.soap.writes == [("setDefaultPaperPresets", _rc2_restore_body(CUSTOM))]
    d = r.json()
    assert d["supported"] is True and d["serial"] == "TESTZ9SERIAL1"


@pytest.mark.parametrize("ident", [IDENT_PRO, IDENT_OTHER, IDENT_NOT_DJ])
def test_restore_outside_z9_refused(ident):
    z9 = _use(_FakeZ9(ident))
    with TestClient(app) as c:
        r = c.post(RESTORE, json=_restore_body(ident["SerialNumber"]))
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "mechanical_unsupported_model"
    assert z9.soap.writes == [] and z9.soap.reads == 0


def test_restore_identification_failure_refused():
    z9 = _use(_FakeZ9(IDENT_Z9, ident_fail=True))
    with TestClient(app) as c:
        r = c.post(RESTORE, json=_restore_body())
    assert r.status_code == 502
    assert r.json()["detail"]["code"] == "printer_identification_failed"
    assert z9.soap.writes == []


@pytest.mark.parametrize("payload", [None, {}, {"expected_serial": None}])
def test_restore_without_expected_serial_refused(payload):
    z9 = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        r = c.post(RESTORE, json=payload) if payload is not None else c.post(RESTORE)
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "mechanical_request_incomplete" and detail["missing"] == ["expected_serial"]
    assert z9.soap.writes == []


@pytest.mark.parametrize("value", ["", "   ", 42, True, ["TESTZ9SERIAL1"]])
def test_restore_invalid_expected_serial_refused(value):
    z9 = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        r = c.post(RESTORE, json={"expected_serial": value})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["invalid"] == ["expected_serial"]
    assert z9.soap.writes == []


def test_restore_direct_call_with_a_guessed_serial_refused():
    z9 = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        r = c.post(RESTORE, json=_restore_body("GUESSED-SERIAL"))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "printer_changed"
    assert z9.soap.writes == []


def test_restore_printer_change_between_form_read_and_restore_z9_to_z9():
    a = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        serial = c.get(URL).json()["serial"]
        b = _use(_FakeZ9(IDENT_Z9_OTHER))            # another Z9 is now connected
        r = c.post(RESTORE, json=_restore_body(serial))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "printer_changed"
    assert a.soap.writes == [] and b.soap.writes == []


# ─── Another printer behind the same address (identity read again before writing) ────────

def test_get_reports_the_printer_answering_now_not_the_memoized_one():
    z9 = _use(_FakeZ9(IDENT_Z9))
    _memoize_identity(z9)
    z9._ident = IDENT_Z9_OTHER                       # replaced, same address, same client
    with TestClient(app) as c:
        d = c.get(URL).json()
    assert d["serial"] == "TESTZ9SERIAL2"
    z9._ident = IDENT_PRO                            # replaced by a Z9 Pro
    with TestClient(app) as c:
        d = c.get(URL).json()
    assert d == {"supported": False, "editable": False, "family": "z9pro",
                 "reason": "unsupported_model"}
    # The memoized identity of the rest of the application is left as it was.
    assert z9._freeglaz_serial_cache == "TESTZ9SERIAL1" and z9._freeglaz_family_cache == "z9"


def test_post_refused_when_another_z9_is_put_behind_the_same_address():
    z9 = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        serial = c.get(URL).json()["serial"]
        _memoize_identity(z9)
        z9._ident = IDENT_Z9_OTHER                   # memoized: still TESTZ9SERIAL1
        r = c.post(URL, json=_valid_body(serial=serial))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "printer_changed"
    assert z9.soap.writes == []
    assert z9._freeglaz_serial_cache == "TESTZ9SERIAL1"


def test_post_refused_when_a_pro_is_put_behind_the_same_address():
    z9 = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        serial = c.get(URL).json()["serial"]
        _memoize_identity(z9)                        # memoized family: z9
        z9._ident = IDENT_PRO
        r = c.post(URL, json=_valid_body(serial=serial))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "mechanical_unsupported_model"
    assert z9.soap.writes == []


def test_post_refused_when_the_printer_is_replaced_during_the_read_before_write():
    # The identity is checked AFTER the read before write, immediately before the write.
    z9 = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        serial = c.get(URL).json()["serial"]
        _memoize_identity(z9)
        z9.soap.on_read = lambda: setattr(z9, "_ident", IDENT_Z9_OTHER)
        r = c.post(URL, json=_valid_body(serial=serial))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "printer_changed"
    assert z9.soap.writes == []


def test_post_refused_when_identification_fails_immediately_before_the_write():
    z9 = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        serial = c.get(URL).json()["serial"]
        _memoize_identity(z9)                        # the early (memoized) check passes
        z9.ident_fail = True
        r = c.post(URL, json=_valid_body(serial=serial))
    assert r.status_code == 502 and r.json()["detail"]["code"] == "printer_identification_failed"
    assert z9.soap.writes == []


def test_post_refused_when_identification_reports_no_serial():
    z9 = _use(_FakeZ9(IDENT_Z9))
    _memoize_identity(z9)
    z9._ident = {k: v for k, v in IDENT_Z9.items() if k != "SerialNumber"}
    with TestClient(app) as c:
        r = c.post(URL, json=_valid_body())
    assert r.status_code == 502 and r.json()["detail"]["code"] == "printer_identification_failed"
    assert z9.soap.writes == []


@pytest.mark.parametrize("ident,code", [(IDENT_Z9_OTHER, "printer_changed"),
                                        (IDENT_PRO, "mechanical_unsupported_model")])
def test_restore_refused_when_another_printer_is_put_behind_the_same_address(ident, code):
    z9 = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        serial = c.get(URL).json()["serial"]
        _memoize_identity(z9)
        z9._ident = ident
        r = c.post(RESTORE, json=_restore_body(serial))
    assert r.status_code == 409 and r.json()["detail"]["code"] == code
    assert z9.soap.writes == []


def test_restore_refused_when_identification_fails_immediately_before():
    z9 = _use(_FakeZ9(IDENT_Z9))
    with TestClient(app) as c:
        serial = c.get(URL).json()["serial"]
        _memoize_identity(z9)
        z9.ident_fail = True
        r = c.post(RESTORE, json=_restore_body(serial))
    assert r.status_code == 502
    assert z9.soap.writes == []


def test_one_identification_read_per_write_none_from_the_library():
    # Memoized identity known: the early check costs nothing, the library guard reads
    # nothing; the only identification read is the one immediately before the write.
    z9 = _use(_FakeZ9(IDENT_Z9))
    before = _memoize_identity(z9)
    with TestClient(app) as c:
        assert c.post(URL, json=_valid_body()).status_code == 200
        assert z9.ident_calls == before + 1
        assert c.post(RESTORE, json=_restore_body()).status_code == 200
        assert z9.ident_calls == before + 2
    assert [a for a, _ in z9.soap.writes] == ["setMediumProperties", "setDefaultPaperPresets"]


def test_the_same_client_is_used_for_the_whole_write():
    # A printer change in the settings during the request (app.state.z9 rebuilt) does not
    # move the write: identity, read and write all go to the client the request started with.
    a = _use(_FakeZ9(IDENT_Z9))
    b = _FakeZ9(IDENT_Z9_OTHER)
    with TestClient(app) as c:
        serial = c.get(URL).json()["serial"]
        a.soap.on_read = lambda: _use(b)
        r = c.post(URL, json=_valid_body(serial=serial))
    assert r.status_code == 200, r.text
    assert a.soap.writes == [("setMediumProperties", _RC2_LITERAL)]
    assert b.soap.writes == [] and b.soap.reads == 0 and b.ident_calls == 0


# ─── Library guard (last line of defence) ───────────────────────────────────────────────

@pytest.mark.parametrize("ident", [IDENT_PRO, IDENT_OTHER, IDENT_NOT_DJ])
def test_library_refuses_every_mechanical_write_outside_z9(ident):
    z9 = _FakeZ9(ident)
    with pytest.raises(Z9PaperError):
        z9.paper.set_mechanical_properties(CUSTOM, "LOW", 100, "LOW", 1)
    with pytest.raises(Z9PaperError):
        z9.paper.set_cutter(CUSTOM, False)
    with pytest.raises(Z9PaperError):
        z9.paper.restore_default_preset(CUSTOM)
    assert z9.soap.writes == []


def test_library_refuses_when_identification_fails():
    z9 = _FakeZ9(IDENT_Z9, ident_fail=True)
    with pytest.raises(Z9ConnectionError):
        z9.paper.set_mechanical_properties(CUSTOM)
    assert z9.soap.writes == []


def test_library_z9_bodies_unchanged():
    z9 = _FakeZ9(IDENT_Z9)
    z9.paper.set_mechanical_properties(CUSTOM)          # rc.2 defaults of the lib signature
    z9.paper.set_cutter(CUSTOM, False)
    z9.paper.restore_default_preset(CUSTOM)
    assert z9.soap.writes == [
        ("setMediumProperties", _rc2_set_body(CUSTOM, "LOW", 100, "INTERMEDIATE", 1)),
        ("setMediumProperties", PaperOps.build_cutter_only_body(CUSTOM, False)),
        ("setDefaultPaperPresets", _rc2_restore_body(CUSTOM)),
    ]


# ─── Other paper operations unaffected on a Z9 Pro ──────────────────────────────────────

def test_paper_list_still_works_on_a_pro():
    z9 = _use(_FakeZ9(IDENT_PRO))
    with TestClient(app) as c:
        r = c.get("/api/papers")
    assert r.status_code == 200 and r.json()["total"] > 10
    assert z9.soap.writes == []


def test_paper_favorite_still_works_on_a_pro():
    _use(_FakeZ9(IDENT_PRO))
    with TestClient(app) as c:
        r = c.post(f"/api/papers/{CUSTOM}/favorite")
    assert r.status_code == 200
