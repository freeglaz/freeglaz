"""The reflective USB spectrophotometers freeglaz measures with, beyond the first two: i1Studio,
i1Pro 3, i1Pro 2 and i1Pro (ArgyllCMS 3.5.0 drivers munki, i1pro3 and i1pro, compiled in the
engine). Their support follows ArgyllCMS's sources; none was read for real with freeglaz.

What is proven here, offline (fake chartread, real printtarg / colprof when installed):
- every pair of models is told apart before a reading, by the device's type line (when chartread
  opens it) or by its USB id (before the start and during the run), never by a looser match;
- the identity of a measurement, the brightener rule and the USB presence for each model;
- the whole path for each model: chart, session, calibration prompt, strips, checkpoints, pause
  and resume, publication, a second measurement, an averaged ICC profile.
With FREEGLAZ_ARGYLL_SRC naming an unpacked ArgyllCMS 3.5.0 source tree, the model table is also
compared with the drivers' own text (inst_name, inst_usb_match, the -v type lines)."""
import hashlib
import json
import os
import re
from pathlib import Path

import pytest

from lib.z9_client import measurement_identity as mi
from lib.z9_client import printtarg_chart as P
from lib.z9_client import profiling_strategies as ps
from lib.z9_client.chartread_fgk import run as R
from lib.z9_client.chartread_fgk import session as S
from lib.z9_client.chartread_fgk import usb_presence as U
from webapp.backend.tests.session_harness import (CALIBRATION_INSTRUCTION, TEST_SERIAL, drive, kinds,
                                                  make_chart, python_engine)

EXTERNAL = mi.external_models()
NEW = ("i1studio", "i1pro3", "i1pro2", "i1pro")
FILTER_OF = {k: ("n" if mi.INSTRUMENT_MODELS[k].filter_selectable else None) for k in EXTERNAL}


# ─── the model table ────────────────────────────────────────────────────────
def test_the_instruments_offered():
    assert EXTERNAL == ("colormunki", "i1studio", "i1pro3plus", "i1pro3", "i1pro2", "i1pro")
    assert set(EXTERNAL) == set(P.INSTRUMENTS)
    # the DTP20 (USB, in the engine) prints neither a type nor a serial number: it cannot pass the
    # identity check, and it is not offered
    assert not any("DTP20" in m.label for m in mi.INSTRUMENT_MODELS.values())


def test_every_pair_of_models_is_told_apart_before_a_reading():
    """Same type line → distinct USB ids, each naming its model; same USB id → distinct type lines
    (and the id only names a family). Nothing else lets the run tell two models apart."""
    for a in EXTERNAL:
        for b in EXTERNAL:
            if a >= b:
                continue
            ma, mb = mi.INSTRUMENT_MODELS[a], mi.INSTRUMENT_MODELS[b]
            if set(ma.instrument_types) & set(mb.instrument_types):
                assert not set(ma.usb_ids) & set(mb.usb_ids), (a, b)
                assert not ma.usb_family_only and not mb.usb_family_only, (a, b)
            if set(ma.usb_ids) & set(mb.usb_ids):
                assert ma.usb_family_only and mb.usb_family_only, (a, b)
                assert not set(ma.instrument_types) & set(mb.instrument_types), (a, b)


def test_a_shared_ti3_name_names_no_model():
    by_name = {}
    for k in EXTERNAL:
        for name in mi.INSTRUMENT_MODELS[k].reported_names:
            by_name.setdefault(name, []).append(mi.INSTRUMENT_MODELS[k])
    for name, models in by_name.items():
        if len(models) > 1:
            assert not any(m.header_identifies for m in models), name
            # the condition read from a header alone stays well defined
            assert len({m.filter_selectable for m in models}) == 1, name
    assert {n for n, ms in by_name.items() if len(ms) > 1} == {"X-Rite ColorMunki", "X-Rite i1 Pro 3"}


def test_conditions_lamps_and_layouts():
    m = mi.INSTRUMENT_MODELS
    assert [k for k in EXTERNAL if m[k].filter_selectable] == ["i1pro3plus", "i1pro3"]
    assert all(m[k].conditions == ("M0", "M1", "M2") for k in ("i1pro3plus", "i1pro3"))
    assert [k for k in EXTERNAL if m[k].condition_per_unit] == ["i1pro2", "i1pro"]
    assert [k for k in EXTERNAL if not m[k].fwa_lamp] == ["colormunki", "i1studio"]
    sel = {k: (P.INSTRUMENTS[k].selector, P.INSTRUMENTS[k].ti2_target_instrument) for k in EXTERNAL}
    assert sel == {"colormunki": ("CM", "X-Rite ColorMunki"), "i1studio": ("CM", "X-Rite ColorMunki"),
                   "i1pro3plus": ("3p", "GretagMacbeth i1 Pro"),
                   **{k: ("i1", "GretagMacbeth i1 Pro") for k in ("i1pro3", "i1pro2", "i1pro")}}
    for k in NEW:      # printtarg's own size, nothing the ColorMunki has that was not read
        spec = P.INSTRUMENTS[k]
        assert (spec.patch_scales, spec.high_density, spec.read_for_real) == ((1.0,), False, ())
    opts = {i["key"]: i for i in P.supported_options()["instruments"]}
    assert opts["colormunki"]["validation"] == {"status": "physical", "read_for_real": ["a4"]}
    assert all(opts[k]["validation"]["status"] == "experimental" for k in EXTERNAL if k != "colormunki")


# ─── ArgyllCMS's own text (optional: needs the 3.5.0 sources) ───────────────
ARGYLL_TYPE = {"colormunki": "instColorMunki", "i1studio": "instColorMunki", "i1pro": "instI1Pro",
               "i1pro2": "instI1Pro2", "i1pro3": "instI1Pro3", "i1pro3plus": "instI1Pro3"}


def _argyll_src() -> Path:
    root = os.environ.get("FREEGLAZ_ARGYLL_SRC")
    if not root:
        pytest.skip("FREEGLAZ_ARGYLL_SRC (ArgyllCMS 3.5.0 sources) not set")
    spectro = next(Path(root).rglob("spectro/insttypes.c"), None)
    if spectro is None:
        pytest.skip(f"no spectro/insttypes.c under {root}")
    return spectro.parent


def _usb_match(text: str) -> dict:
    """inst_usb_match(): (vid, pid) → the instrument types it may return."""
    out, vid, pid = {}, None, None
    body = text[text.index("instType inst_usb_match("):]
    for line in body.splitlines():
        if m := re.search(r"idVendor == 0x([0-9A-Fa-f]{4})", line):
            vid, pid = int(m.group(1), 16), None
        if m := re.search(r"idProduct == 0x([0-9A-Fa-f]{4})", line):
            pid = int(m.group(1), 16)
        if (m := re.search(r"return (inst\w+);", line)) and vid is not None and pid is not None:
            out.setdefault((vid, pid), set()).add(m.group(1))
        if line.startswith("}"):
            break
    return out


def test_the_model_table_is_argylls_text():
    src = _argyll_src()
    types = (src / "insttypes.c").read_text(encoding="latin-1")
    names = dict(re.findall(r"case (inst\w+):\s*return \"([^\"]*)\";", types))
    usb = _usb_match(types)
    for k in EXTERNAL:
        m, t = mi.INSTRUMENT_MODELS[k], ARGYLL_TYPE[k]
        assert m.reported_names == (names[t],), k                       # chartread's TARGET_INSTRUMENT
        assert all(t in usb[i] for i in m.usb_ids), k                    # inst_usb_match
        assert all(U.ARGYLL_USB_IDS.get(i) for i in m.usb_ids), k
    assert usb[(0x0971, 0x2000)] == {"instI1Pro", "instI1Pro2"}          # one id, two models
    assert usb[(0x0765, 0x6008)] == usb[(0x0971, 0x2007)] == {"instColorMunki"}
    # the -v type lines the drivers print when the device is opened
    munki = (src / "munki_imp.c").read_text(encoding="latin-1")
    assert '"Instrument Type:   ColorMunki\\n"' in munki
    i1pro = (src / "i1pro_imp.c").read_text(encoding="latin-1")
    assert '"Instrument Type:   %s\\n",inst_name(p->dtype)' in i1pro
    i1pro3 = (src / "i1pro3_imp.c").read_text(encoding="latin-1")
    assert re.search(r'"Instrument Type:   %s%s\\n",inst_name\(p->dtype\),\s*m->aperture \? " Plus" : ""', i1pro3)
    for k in ("i1pro", "i1pro2", "i1pro3"):
        assert mi.INSTRUMENT_MODELS[k].instrument_types == (names[ARGYLL_TYPE[k]],)
    assert mi.INSTRUMENT_MODELS["i1pro3plus"].instrument_types == (names["instI1Pro3"] + " Plus",)
    # the lamps (inst_illuminant): "No U.V." for the munki only
    illum = types[types.index("inst_illuminant("):]
    assert re.search(r"case instColorMunki:\s*return 1;\s*/\* No U\.V\. \*/", illum)
    for t in ("instI1Pro", "instI1Pro2", "instI1Pro3"):
        assert re.search(rf"case {t}:(\s*case \w+:)*\s*return standardIlluminant\(sp, icxIT_A", illum), t


# ─── measurement identity ───────────────────────────────────────────────────
BANDS = " ".join(f"SPEC_{380 + 10 * i}" for i in range(36))


def _ti3(name, instrument_filter=None, rows=3):
    head = ["CTI3", f'TARGET_INSTRUMENT "{name}"', 'DEVCALSTD "XRGA"']
    if instrument_filter:
        head.append(f'INSTRUMENT_FILTER "{instrument_filter}"')
    data = [f'{i} "A{i}" 50 50 50 20 21 22 ' + " ".join("0.5" for _ in range(36)) for i in range(1, rows + 1)]
    return "\n".join(head + ["BEGIN_DATA_FORMAT", f"SAMPLE_ID SAMPLE_LOC RGB_R RGB_G RGB_B XYZ_X XYZ_Y XYZ_Z {BANDS}",
                             "END_DATA_FORMAT", "BEGIN_DATA", *data, "END_DATA", ""]).encode()


def _ident(model, *, argv=("chartread-fgK", "-v", "c"), unit="0123456789abcdef", flt=None, rows=3):
    data = _ti3(mi.INSTRUMENT_MODELS[model].reported_names[0], flt, rows)
    rec = {"schema": mi.RECORD_SCHEMA, "schema_version": 1,
           "ti3": {"name": "x.ti3", "sha256": hashlib.sha256(data).hexdigest()}, "method": "external",
           "instrument": {"model": model, "serial": None, "unit_fingerprint": unit},
           "acquisition": {"tool": "chartread", "argv": list(argv)}, "chart": {}, "raw_files": []}
    return mi.identity_from_bytes(data, json.dumps(rec).encode())


def test_models_sharing_a_driver_are_still_different_instruments():
    for a, b, argv in (("colormunki", "i1studio", ("chartread", "c")),
                       ("i1pro3plus", "i1pro3", ("chartread", "-F", "n", "c")),
                       ("i1pro2", "i1pro", ("chartread", "c"))):
        ia, ib = _ident(a, argv=argv), _ident(b, argv=argv)
        assert (ia.instrument, ib.instrument) == (a, b)
        c = mi.compare_identities(ia, ib)
        assert c.status == mi.INCOMPATIBLE and "instrument_differs" in {d.code for d in c.differences}


def test_headers_name_the_i1pro_and_the_i1pro2_but_not_shared_names():
    def header(name):
        return mi.identity_from_bytes(_ti3(name), None)
    assert (header("GretagMacbeth i1 Pro").instrument, header("X-Rite i1 Pro 2").instrument) == ("i1pro", "i1pro2")
    assert header("X-Rite ColorMunki").instrument is None and header("X-Rite i1 Pro 3").instrument is None
    assert header("X-Rite ColorMunki").condition == mi.CONDITION_FIXED
    assert header("X-Rite i1 Pro 3").condition == mi.CONDITION_UNKNOWN


@pytest.mark.parametrize("model", ["i1pro2", "i1pro"])
def test_the_condition_of_an_i1pro_is_its_units(model):
    """Its UV filter (or none) is the unit's, recorded nowhere: only the same unit is the same
    condition. The ColorMunki's is the model's (UV cut by construction)."""
    a = _ident(model, unit="aaaaaaaaaaaaaaaa")
    assert a.condition == mi.CONDITION_FIXED
    assert mi.compare_identities(a, _ident(model, unit="aaaaaaaaaaaaaaaa", rows=4)).status == mi.COMPATIBLE
    c = mi.compare_identities(a, _ident(model, unit="bbbbbbbbbbbbbbbb"))
    assert c.status == mi.INCOMPATIBLE and [d.code for d in c.differences] == ["unit_differs"]
    c = mi.compare_identities(a, _ident(model, unit=None))
    assert c.status == mi.INSUFFICIENT and [d.code for d in c.differences] == ["unit_unknown"]
    header_only = mi.identity_from_bytes(_ti3(mi.INSTRUMENT_MODELS[model].reported_names[0]), None)
    assert mi.compare_identities(a, header_only).status == mi.INSUFFICIENT
    # a build manifest keeps the unit: compared again after a round trip
    back = mi.identity_from_dict(json.loads(json.dumps(a.to_dict())))
    assert mi.compare_identities(back, a).compatible
    assert mi.compare_identities(back, _ident(model, unit="bbbbbbbbbbbbbbbb")).status == mi.INCOMPATIBLE
    # the ColorMunki: two units, one condition
    assert mi.compare_identities(_ident("colormunki", unit="aaaaaaaaaaaaaaaa"),
                                 _ident("colormunki", unit="bbbbbbbbbbbbbbbb")).compatible


def test_records_are_checked_against_what_each_model_offers():
    with pytest.raises(mi.MeasurementRecordError) as e:            # -F refused by the i1pro driver
        _ident("i1pro2", argv=("chartread", "-F", "n", "c"))
    assert e.value.code == "measurement_record_mismatch"
    with pytest.raises(mi.MeasurementRecordError) as e:            # M3 (polariser) is not offered
        _ident("i1pro3", argv=("chartread", "-F", "p", "c"), flt="POLARIZED")
    assert e.value.code == "measurement_record_unsupported"
    with pytest.raises(mi.MeasurementRecordError) as e:
        _ident("i1pro", unit="not-a-fingerprint")
    assert e.value.code == "measurement_record_malformed"
    assert _ident("i1pro3", argv=("chartread", "-F", "u", "c"), flt="UVCUT").condition == "M2"


def test_brighteners_are_compensated_only_from_an_m0_reading_under_a_uv_lamp():
    assert ps.fwa_gate([_ident("i1studio")])["reason"] == "instrument_without_uv"
    assert ps.fwa_gate([_ident("i1pro2")])["reason"] == "condition_per_unit"
    assert ps.fwa_gate([_ident("i1pro")])["reason"] == "condition_per_unit"
    assert ps.fwa_gate([_ident("i1pro3", argv=("chartread", "-F", "n", "c"))]) == {"allowed": True, "reason": None}
    assert ps.fwa_gate([_ident("i1pro3", argv=("chartread", "-F", "u", "c"), flt="UVCUT")])["reason"] == "condition_not_m0"


def _scan_folder(tmp_path, chart_id, model, units):
    """A chart whose scans were read with ``model``; ``units`` = {scan name: unit fingerprint,
    None for a record without one, or "no record" for a hand-dropped ti3}."""
    from lib.z9_client import build_inputs as bi
    d = tmp_path / chart_id / "measurements"
    d.mkdir(parents=True)
    for name, unit in units.items():
        data = _ti3(mi.INSTRUMENT_MODELS[model].reported_names[0])
        (d / name).write_bytes(data)
        if unit != "no record":
            mi.record_path(d / name).write_text(json.dumps({
                "schema": mi.RECORD_SCHEMA, "schema_version": 1,
                "ti3": {"name": name, "sha256": hashlib.sha256(data).hexdigest()}, "method": "external",
                "instrument": {"model": model, "serial": None, "unit_fingerprint": unit},
                "acquisition": {"tool": "chartread", "argv": ["chartread-fgK", "-v", "-K", "c"]},
                "chart": {"chart_id": chart_id}, "raw_files": []}), encoding="utf-8")
    return bi.ChartSnapshot(chart_id=chart_id, chart_dir=d.parent, raw_scans=tuple(sorted(units)),
                            roles={}, rejected={})


@pytest.mark.parametrize("model", ["i1pro2", "i1pro"])
@pytest.mark.parametrize("units, code, difference", [
    ({"a.ti3": "aaaaaaaaaaaaaaaa", "b.ti3": "aaaaaaaaaaaaaaaa"}, None, None),
    ({"a.ti3": "aaaaaaaaaaaaaaaa", "b.ti3": "bbbbbbbbbbbbbbbb"}, "measurement_identity_incompatible", "unit_differs"),
    ({"a.ti3": "aaaaaaaaaaaaaaaa", "b.ti3": None}, "measurement_identity_insufficient", "unit_unknown"),
    ({"a.ti3": "aaaaaaaaaaaaaaaa", "b.ti3": "no record"}, "measurement_identity_insufficient", "unit_unknown"),
    ({"a.ti3": "no record", "b.ti3": "no record"}, "measurement_identity_insufficient", "unit_unknown"),
])
def test_an_average_needs_the_same_known_unit(tmp_path, model, units, code, difference):
    """The build itself (plan_inputs), not only the rule: an unknown unit is never averaged with
    a known one, nor two unknown units together, since their UV filters may differ."""
    from lib.z9_client import build_inputs as bi
    snap = _scan_folder(tmp_path, "CHT-A", model, units)
    request = bi.BuildRequest(base="average")
    if code is None:
        assert bi.plan_inputs(snap, [], request).identity_decision.compatible
        return
    with pytest.raises(bi.MeasurementIdentityError) as e:
        bi.plan_inputs(snap, [], request)
    assert e.value.code == code
    assert {d.code for _, _, c in e.value.decision.conflicts for d in c.differences} == {difference}


@pytest.mark.parametrize("model", ["i1pro2", "i1pro"])
def test_another_chart_of_an_unknown_unit_is_not_combined(tmp_path, model):
    from lib.z9_client import build_inputs as bi
    cur = _scan_folder(tmp_path, "CHT-A", model, {"a.ti3": "aaaaaaaaaaaaaaaa"})
    extra = _scan_folder(tmp_path, "CHT-B", model, {"x.ti3": "no record"})
    with pytest.raises(bi.MeasurementIdentityError) as e:
        bi.plan_inputs(cur, [extra], bi.BuildRequest(base="last"))
    assert e.value.code == "measurement_identity_insufficient"
    assert "remove_extra_chart" in e.value.remedies


# ─── USB presence (never opened) ────────────────────────────────────────────
def _dev(vid, pid):
    return U.UsbDevice(vid, pid, "1-1")


@pytest.mark.parametrize("model, plugged, status, family", [
    ("i1studio", (0x0765, 0x6008), "present", False),
    ("i1studio", (0x0971, 0x2007), "other", False),          # a ColorMunki: same driver, other product
    ("colormunki", (0x0765, 0x6008), "other", False),
    ("i1pro3", (0x0765, 0x6009), "present", True),           # Plus or not: checked at opening
    ("i1pro2", (0x0971, 0x2000), "present", True),           # i1Pro or i1Pro 2: checked at opening
    ("i1pro", (0x0971, 0x2000), "present", True),
    ("i1pro", (0x0765, 0x6009), "other", False),
    ("i1pro2", (0x0765, 0xD020), "other", False),            # a DTP20
])
def test_presence_of_each_model(model, plugged, status, family):
    p = U.check_presence(model, [_dev(*plugged)])
    assert (p.status, p.family_only) == (status, family)
    assert U.check_presence(model, [_dev(*plugged), _dev(0x0971, 0x2007)]).status in ("several",)


# ─── the identity check when chartread opens the device (Python fake) ───────
def _setup(tmp, model, **fake):
    chart = make_chart(tmp, n_useful=52, steps=26, model=model)
    exe, env = python_engine(tmp, chart, instruction=CALIBRATION_INSTRUCTION[model], **fake)
    eng = S.EngineSpec.for_test(str(exe))
    return chart, S.Session.create(chart.dir, model=model, filter_option=FILTER_OF[model], engine=eng), eng, env


@pytest.mark.parametrize("model, device", [
    ("i1pro3", "X-Rite i1 Pro 3 Plus"), ("i1pro3plus", "X-Rite i1 Pro 3"),
    ("i1pro2", "GretagMacbeth i1 Pro"), ("i1pro", "X-Rite i1 Pro 2"),
    ("i1studio", "X-Rite i1 Pro 2"), ("i1pro", "ColorMunki"),
])
def test_a_sibling_device_is_refused_before_any_prompt(tmp_path, model, device):
    chart, s, eng, env = _setup(tmp_path, model, type_name=device)
    run = R.Run.start(S.Session.open(s.dir), eng, lock=S.InstrumentLock(tmp_path / "lock"), env=env)
    ns = drive(run, timeout=60)
    assert run.ended["end"] == "error:instrument_type_mismatch"
    assert (run.ended["error"]["found"], run.ended["error"]["expected"]) == \
        (device, mi.INSTRUMENT_MODELS[model].instrument_types[0])
    assert not {"calibration_prompt", "ready", "checkpoint"} & set(kinds(ns))
    assert S.Session.open(s.dir).data["instrument"]["serial"] is None


@pytest.mark.parametrize("model", NEW)
def test_the_right_device_reads_with_its_own_calibration_prompt(tmp_path, model):
    chart, s, eng, env = _setup(tmp_path, model, button_ms=20)
    run = R.Run.start(S.Session.open(s.dir), eng, lock=S.InstrumentLock(tmp_path / "lock"), env=env)
    ns = drive(run, timeout=60)
    cal = [n for n in ns if n["kind"] == "calibration_prompt"]
    want = "sensor_position" if model == "i1studio" else "white_reference"
    assert cal and cal[0]["calibration"] == want
    assert run.ended["end"] == "finished"
    s2 = S.Session.open(s.dir)
    assert s2.data["instrument"]["instrument_type"] == mi.INSTRUMENT_MODELS[model].instrument_types[0]
    assert s2.data["instrument"]["serial"] == TEST_SERIAL and s2.summary()["passes_saved"] == 2


# ─── real charts (printtarg; skipped without Argyll) ────────────────────────
from webapp.backend.tests.test_printtarg_chart import (  # noqa: E402,F401  (fixtures)
    RESIDENT, NOW, _check_common, _check_transverse, _drop_tiffs_after_test, argyll)
from webapp.backend.tests.test_printtarg_layout_options import _patches_follow_the_ti2, _targen  # noqa: E402


def _chart(ti1, root, instrument, media_key, **kw):
    return P.orchestrate_printtarg_chart(ti1, media_key=media_key, reference_icc_path=RESIDENT,
                                         gloss_enhancer="OFF", charts_root=root, instrument=instrument,
                                         dpi=100, now=NOW, **kw)


@argyll
@pytest.mark.parametrize("instrument", ["i1pro3", "i1pro2", "i1pro"])
@pytest.mark.parametrize("media_key, n, steps, strips, length, columns", [
    # printtarg's 240 mm i1Pro row, reached from a 265 mm page; two pages side by side across
    # the 600 mm the 24" roll prints
    ("roll24", 400, 21, 20, 265.0, 2),
    ("a4", 400, 14, 29, 190.0, 1),      # 14 patches across the sheet, one block
])
def test_real_i1pro_layout(tmp_path, instrument, media_key, n, steps, strips, length, columns):
    ti1 = _targen(tmp_path, n)
    res = _chart(ti1, tmp_path / "charts", instrument, media_key)
    desc = _check_common(res, ti1)
    _check_transverse(desc)
    g, pt, geo = desc["geometry"], desc["printtarg"], desc["patch_geometry"]
    assert pt["argv"][2] == "-ii1" and "-P" not in pt["argv"] and "-h" not in pt["argv"] and "-a" not in pt["argv"]
    assert pt["ti2_keywords"]["TARGET_INSTRUMENT"] == "GretagMacbeth i1 Pro"
    assert desc["instrument"]["key"] == instrument
    assert (g["steps_in_pass"], g["total_strips"]) == (steps, strips)
    assert res.columns == desc["composition"]["columns"] == columns
    assert abs(g["tiff_w_mm"] - columns * length) < 0.3 * columns
    assert geo["nominal"] == P.patch_geometry(instrument) and geo["physically_validated"] is False
    assert abs(geo["measured"]["strip_pitch_mm"] - 8.0) < 0.4 and abs(geo["measured"]["patch_pitch_mm"] - 11.0) < 0.3
    assert _patches_follow_the_ti2(desc, res.chart_dir) > 0.9 * n


@argyll
@pytest.mark.parametrize("media_key, n, steps, strips, length", [("roll24", 400, 34, 12, 580.0), ("a4", 64, 8, 8, 190.0)])
def test_real_i1studio_layout_is_the_colormunkis(tmp_path, media_key, n, steps, strips, length):
    ti1 = _targen(tmp_path, n)
    studio = _check_common(r := _chart(ti1, tmp_path / "s", "i1studio", media_key), ti1)
    _check_transverse(studio)
    munki = _check_common(_chart(ti1, tmp_path / "m", "colormunki", media_key), ti1)
    g = studio["geometry"]
    assert studio["printtarg"]["argv"][2] == "-iCM" and studio["instrument"]["key"] == "i1studio"
    assert (g["steps_in_pass"], g["total_strips"]) == (steps, strips) and abs(g["tiff_w_mm"] - length) < 0.3
    # same driver, same printtarg layout: the same .ti2 rows and the same image as a ColorMunki chart
    assert studio["patches_by_location"] == munki["patches_by_location"]
    assert studio["patch_geometry"]["physically_validated"] is False
    assert munki["patch_geometry"]["physically_validated"] is (media_key == "a4")
    assert _patches_follow_the_ti2(studio, r.chart_dir) >= n - 8 - n // 20   # targen: a few duplicate or white RGB


# ─── the whole path, over the backend's routes (fake engine, real colprof when installed) ───
from webapp.backend.services import external_measure as em  # noqa: E402
from webapp.backend.tests.session_harness import approved_engine  # noqa: E402
from webapp.backend.tests.test_external_measure_service import (  # noqa: E402,F401  (fixture)
    SERIAL_SECRET, calibrate, lab, post, run_to_end, snap, wait)


@pytest.mark.parametrize("model", NEW)
def test_the_whole_path_for_each_new_model(lab, model):
    """Context, session, the driver's calibration prompt, strips with checkpoints, a pause and a
    resume (-r -N), publication with its record, a second measurement of the same unit, then one
    ICC profile on their average (real colprof, skipped without Argyll)."""
    from lib.z9_client.argyll import find_argyll_binary
    lab.mp.setattr(em.ExternalMeasureService, "CONTEXT_TTL_S", 0.0)
    tag = {"i1studio": "ST", "i1pro3": "PT", "i1pro2": "PD", "i1pro": "PU"}[model]
    # 536 patches: the first synthetic chart holding a white patch, which colprof needs
    chart = make_chart(lab.store, n_useful=536, steps=26, model=model, chart_id=f"CHT-20261126-1200-{tag}")
    base = f"/api/charts/{chart.chart_id}/external-measure"

    uv_line = {"uv_filter": "No"} if mi.INSTRUMENT_MODELS[model].uv_filter_line else {}

    def engine(**kw):
        return approved_engine(lab.tmp, chart, lab.mp, **{"serial": SERIAL_SECRET, "button_ms": 20,
                                                           "button_after_ack": True, **uv_line,
                                                           "instruction": CALIBRATION_INSTRUCTION[model], **kw})
    ctx = snap(lab, base)["context"]
    m = mi.INSTRUMENT_MODELS[model]
    assert ctx["model"] == model and ctx["filter_required"] == m.filter_selectable
    assert [o["condition"] for o in ctx["filter_options"]] == (["M0", "M1", "M2"] if m.filter_selectable else [])
    stems = []
    for k in range(2):
        engine(**({"button_limit": 3} if k == 0 else {}))
        s = lab.client.post(base, json={"filter_option": FILTER_OF[model]}).json()
        assert post(lab, "/start", s, base).status_code == 200
        calibrate(lab, base)
        if k == 0:            # three strips, a pause, then the rest with -r -N
            s = wait(lab, lambda x: x["state"] == "ready" and x["session"]["passes_saved"] == 3, base=base)
            assert post(lab, "/command", s, base, command="pause").status_code == 200
            s = run_to_end(lab, base)
            assert s["state"] == "idle" and s["session"]["passes_saved"] == 3 and "start" in s["actions"]
            engine()
            assert post(lab, "/start", s, base).status_code == 200
            s = wait(lab, lambda x: x["state"] in ("calibration", "ready") or not x["running"], base=base)
            if s["state"] == "calibration":
                calibrate(lab, base)
        s = run_to_end(lab, base)
        assert s["state"] == "complete" and s["session"]["patches_saved"] == 536, json.dumps(s["session"])[:2500]
        if k == 0:
            argv = S.Session.find_open(chart.dir).data["runs"][-1]["argv"]
            assert {"-r", "-N", "-K"} <= set(argv)
        r = post(lab, "/finalize", s, base)
        assert r.status_code == 200, r.text
        stems.append(r.json()["published"]["stem"])
    meas = chart.dir / "measurements"
    idents = [mi.read_identity(meas / f"{st}.ti3") for st in stems]
    want_cond = "M0" if m.filter_selectable else mi.CONDITION_FIXED
    assert all((i.method, i.instrument, i.condition, len(i.spectral_bands)) == ("external", model, want_cond, 36)
               for i in idents)
    assert idents[0].provenance.unit_fingerprint == idents[1].provenance.unit_fingerprint
    assert mi.compare_identities(*idents).compatible                 # same model, condition, unit
    # the unit's UV filter as its driver printed it (i1Pro, i1Pro 2), in every run of the session
    recs = [json.loads(mi.record_path(meas / f"{st}.ti3").read_text())["instrument"] for st in stems]
    if uv_line:
        assert [i.provenance.uv_filter for i in idents] == ["absent", "absent"]
        assert [(r["uv_filter"]["state"], r["uv_filter"]["reported"], r["uv_filter"]["white_calibration"])
                for r in recs] == [("absent", ["No"], True)] * 2
        assert (recs[0]["uv_filter"]["runs_reporting"], recs[0]["uv_filter"]["runs"]) == (2, 2)   # pause + resume
    else:
        assert all("uv_filter" not in r for r in recs) and all(i.provenance.uv_filter is None for i in idents)
    assert SERIAL_SECRET not in json.dumps(snap(lab, base))
    if find_argyll_binary("colprof") is None:
        pytest.skip("colprof (Argyll) absent")
    r = lab.client.post(f"/api/charts/{chart.chart_id}/profile",
                        json={"profile_base": "average", "colprof_flags": "-v -ql"})
    assert r.status_code == 200, r.text
    assert r.json()["averaged"] and r.json()["n_scans_averaged"] == 2
    assert (chart.dir / "builds" / r.json()["build_id"] / "profile.icc").stat().st_size > 1000
