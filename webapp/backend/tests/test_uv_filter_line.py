"""The UV filter of an i1Pro / i1Pro 2 unit, as its driver prints it (ArgyllCMS 3.5.0).

The i1pro driver prints "U.V. filter ?:     Yes|No" in its verbose block when chartread opens
the device (i1pro_imp.c:1437), from the EEPROM's physical-filter field (physfilt == 0x82). The
same field sets the white-reference tolerance the driver checks at each white calibration
(i1pro_check_white_reference1: little light at 380-390 nm behind a UV filter, more without),
so a calibration that went through corroborates the line. freeglaz records it in the
measurement record with its source, as present / absent / unknown, never as an ISO 13655
condition. The same-unit rule for combining readings is kept; one unit has one filter, so two
readings that disagree are never combined.

Offline: the prompt parser, the record, the identity, and a whole session with the Python fake."""
import hashlib
import json
from types import SimpleNamespace

import pytest

from lib.z9_client import measurement_identity as mi
from lib.z9_client import profiling_strategies as ps
from lib.z9_client.chartread_fgk.prompts import PromptParser
from webapp.backend.services import external_measure as em

BANDS = " ".join(f"SPEC_{380 + 10 * i}" for i in range(36))


def _ti3(name):
    data = [f'{i} "A{i}" 50 50 50 20 21 22 ' + " ".join("0.5" for _ in range(36)) for i in range(1, 4)]
    return "\n".join(["CTI3", f'TARGET_INSTRUMENT "{name}"', 'DEVCALSTD "XRGA"', "BEGIN_DATA_FORMAT",
                      f"SAMPLE_ID SAMPLE_LOC RGB_R RGB_G RGB_B XYZ_X XYZ_Y XYZ_Z {BANDS}", "END_DATA_FORMAT",
                      "BEGIN_DATA", *data, "END_DATA", ""]).encode()


def _record(model, data, uv=None, unit="aaaaaaaaaaaaaaaa"):
    inst = {"model": model, "serial": None, "unit_fingerprint": unit}
    if uv is not None:
        inst["uv_filter"] = uv
    return json.dumps({"schema": mi.RECORD_SCHEMA, "schema_version": 1,
                       "ti3": {"name": "x.ti3", "sha256": hashlib.sha256(data).hexdigest()},
                       "method": "external", "instrument": inst,
                       "acquisition": {"tool": "chartread", "argv": ["chartread-fgK", "-v", "-K", "c"]},
                       "chart": {}, "raw_files": []}).encode()


def _uv(state, reported):
    return {"state": state, "reason": None, "source": mi.UV_FILTER_SOURCE, "line": mi.UV_FILTER_LINE,
            "reported": reported, "runs_reporting": len(reported), "runs": 1, "white_calibration": True}


def _ident(model="i1pro2", uv=None, unit="aaaaaaaaaaaaaaaa"):
    data = _ti3(mi.INSTRUMENT_MODELS[model].reported_names[0])
    return mi.identity_from_bytes(data, _record(model, data, uv, unit))


# ─── which drivers print it, and the parser ─────────────────────────────────
def test_only_the_i1pro_driver_prints_the_line():
    assert {k for k, m in mi.INSTRUMENT_MODELS.items() if m.uv_filter_line} == {"i1pro", "i1pro2"}
    assert all(mi.INSTRUMENT_MODELS[k].condition_per_unit for k in ("i1pro", "i1pro2"))


@pytest.mark.parametrize("line, value", [("U.V. filter ?:     Yes", "Yes"), ("U.V. filter ?:     No", "No")])
def test_the_parser_reads_the_line(line, value):
    evs = PromptParser().feed(line + "\n", 0.0)
    assert [(e.kind, e.data) for e in evs] == [("instrument_field", {"name": "U.V. filter ?", "value": value})]


# ─── the record's state, from the runs of the session ──────────────────────
def _session(model, runs):
    return SimpleNamespace(model=model, data={"runs": runs})


@pytest.mark.parametrize("runs, state, reason, calibrated", [
    ([{"identity": "confirmed", "uv_filter_line": "No", "white_calibration": True}], "absent", None, True),
    ([{"identity": "confirmed", "uv_filter_line": "Yes"},
      {"identity": "confirmed", "uv_filter_line": "Yes"}], "present", None, False),
    ([{"identity": "confirmed"}], "unknown", "not_reported", False),
    ([{"identity": "confirmed", "uv_filter_line": "Maybe"}], "unknown", "unrecognised", False),
    ([{"identity": "confirmed", "uv_filter_line": "Yes"},
      {"identity": "confirmed", "uv_filter_line": "No"}], "unknown", "inconsistent", False),
    # a run whose device was refused (another unit, another model) says nothing about this unit
    ([{"identity": "refused", "uv_filter_line": "Yes", "white_calibration": True},
      {"identity": "confirmed", "uv_filter_line": "No"}], "absent", None, False),
])
def test_the_record_states_what_every_run_reported(runs, state, reason, calibrated):
    uv = em.uv_filter_record(_session("i1pro2", runs))
    assert (uv["state"], uv["reason"], uv["white_calibration"]) == (state, reason, calibrated)
    assert uv["source"] == "driver_verbose_line" and uv["line"] == "U.V. filter ?"
    # the record it goes into is valid, and its identity carries the state
    data = _ti3("X-Rite i1 Pro 2")
    assert mi.identity_from_bytes(data, _record("i1pro2", data, uv)).provenance.uv_filter == state


def test_other_models_record_no_uv_filter():
    for k in ("colormunki", "i1studio", "i1pro3", "i1pro3plus"):
        assert em.uv_filter_record(_session(k, [{"identity": "confirmed", "uv_filter_line": "No"}])) is None


@pytest.mark.parametrize("model, uv, code", [
    ("i1pro2", {"state": "absent", "source": "driver_verbose_line", "reported": ["Yes"]}, "measurement_record_mismatch"),
    ("i1pro2", {"state": "present", "source": "driver_verbose_line", "reported": []}, "measurement_record_mismatch"),
    ("i1pro2", {"state": "maybe", "source": "driver_verbose_line"}, "measurement_record_malformed"),
    ("i1pro2", {"state": "absent", "source": "guess", "reported": ["No"]}, "measurement_record_malformed"),
    ("colormunki", {"state": "absent", "source": "driver_verbose_line", "reported": ["No"]},
     "measurement_record_unsupported"),
])
def test_a_record_cannot_claim_a_state_its_driver_did_not_report(model, uv, code):
    with pytest.raises(mi.MeasurementRecordError) as e:
        _ident(model, uv)
    assert e.value.code == code


def test_a_record_without_the_field_stays_valid():
    assert _ident("i1pro2").provenance.uv_filter is None


# ─── identity and combinations ──────────────────────────────────────────────
def test_the_same_unit_rule_is_kept_and_one_unit_has_one_filter():
    absent, present = _uv("absent", ["No"]), _uv("present", ["Yes"])
    assert mi.compare_identities(_ident(uv=absent), _ident(uv=absent)).compatible
    # another unit, even with the same filter: still refused (the per-unit rule is kept)
    c = mi.compare_identities(_ident(uv=absent), _ident(uv=absent, unit="bbbbbbbbbbbbbbbb"))
    assert c.status == mi.INCOMPATIBLE and [d.code for d in c.differences] == ["unit_differs"]
    # the same unit reported both ways: never combined
    c = mi.compare_identities(_ident(uv=absent), _ident(uv=present))
    assert c.status == mi.INCOMPATIBLE and "uv_filter_differs" in {d.code for d in c.differences}
    # unknown on one side changes nothing to the unit rule
    assert mi.compare_identities(_ident(uv=absent), _ident(uv=_uv("unknown", []))).compatible
    # a build manifest keeps it
    back = mi.identity_from_dict(json.loads(json.dumps(_ident(uv=present).to_dict())))
    assert back.provenance.uv_filter == "present"
    assert mi.compare_identities(back, _ident(uv=absent)).status == mi.INCOMPATIBLE


def test_brightener_compensation_is_still_refused():
    """Not changed by this field (proposal in the note): the i1Pro and i1Pro 2 stay refused."""
    assert ps.fwa_gate([_ident(uv=_uv("absent", ["No"]))])["reason"] == "condition_per_unit"
