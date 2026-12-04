"""Source profiles of a multi-source build take part in the measurement identity rule
(lib/z9_client/build_inputs.py, webapp/backend/routes/charts.py).

Before, a source profile was not identity-checked: only the paper guard and concat_ti3's
DEVCALSTD / INSTRUMENT_FILTER keywords stood between its measurements and the current scans,
and an i1Pro never writes its UV filter in a ti3. Now the identity of a profile's measurements
comes from what can be established, and the combination is refused otherwise:
- the freeglaz build manifest of the profile (recorded with its repo copy, checked against the
  file's sha256, or the chart's current profile): the identities of its scans, with their
  records (unit, UV filter), and of its own tracked source profiles;
- else the measurements the profile embeds, when their header is the measuring tool's own:
  a native CTI3 (chartread / freeglaz), or a Z9 firmware CGATS.17 (the printer's spectro);
- never an X-Rite CxF tag (instrument and condition not recorded), a freeglaz merge of several
  sources without its manifest, or an unreadable profile.
A profile used for targen -c or colprof -S is not concerned."""
import hashlib
import json
import struct
from pathlib import Path

import pytest

from lib.z9_client import build_inputs as bi
from lib.z9_client import cache
from lib.z9_client import measurement_identity as mi
from webapp.backend.tests.test_build_inputs import grid_rows, make_chart, ti3_text
from webapp.backend.tests.test_multipass_conditions import ti3

SOL = "HP DesignJet Z9 embedded spectro"


def icc_with(path: Path, tags: dict) -> Path:
    """A minimal ICC (valid header and tag table) carrying ``tags`` = {signature: text or bytes},
    each text in an ICC 'text' tag, as colprof and freeglaz embed measurements."""
    bodies = [(sig.encode("ascii").ljust(4), (b"text\0\0\0\0" + v.encode("ascii") + b"\0")
               if isinstance(v, str) else v) for sig, v in tags.items()]
    offset = 128 + 4 + 12 * len(bodies)
    table, data = b"", b""
    for sig, body in bodies:
        table += sig + struct.pack(">II", offset + len(data), len(body))
        data += body + b"\0" * (-len(body) % 4)
    header = bytearray(128)
    header[36:40] = b"acsp"
    blob = bytes(header) + struct.pack(">I", len(bodies)) + table + data
    struct.pack_into(">I", bytearray(blob), 0, len(blob))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(blob)
    return path


def _ti3_body(instrument=SOL, descriptor="freeglaz from native SOL scan", **kw):
    return ti3(instrument, rows=grid_rows(2), **kw).replace('DESCRIPTOR "synthetic"', f'DESCRIPTOR "{descriptor}"')


CGATS17 = ("CGATS.17\nDESCRIPTOR \"firmware\"\nNUMBER_OF_SETS 2\nBEGIN_DATA_FORMAT\n"
           "SAMPLE_ID RGB_R RGB_G RGB_B " + " ".join(f"SPECTRAL_{380 + 10 * i}" for i in range(36)) +
           "\nEND_DATA_FORMAT\nBEGIN_DATA\n" +
           "\n".join(f"{k} {v} {v} {v} " + " ".join("0.5" for _ in range(36)) for k, v in ((1, 0), (2, 255))) +
           "\nEND_DATA\n")


# ─── the identity of what a profile embeds ──────────────────────────────────
def test_a_native_cti3_is_identified_by_its_own_header(tmp_path):
    p = bi.profile_identity_from_icc(icc_with(tmp_path / "a.icc", {"targ": _ti3_body()}))
    assert (p.source, p.established, p.tag) == ("embedded_measurements", True, "targ")
    assert (p.members[0].method, p.members[0].instrument) == ("sol", "hp_z9_embedded")
    # CIED is read first, as the extraction does
    p = bi.profile_identity_from_icc(icc_with(tmp_path / "b.icc", {"targ": _ti3_body("X-Rite i1 Pro 2"),
                                                                   "CIED": _ti3_body()}))
    assert p.tag == "CIED" and p.members[0].method == "sol"


def test_a_z9_firmware_profile_is_the_printers_spectro(tmp_path):
    p = bi.profile_identity_from_icc(icc_with(tmp_path / "hp.icc", {"CIED": CGATS17}))
    assert p.established and (p.members[0].method, p.members[0].instrument) == ("sol", "hp_z9_embedded")


@pytest.mark.parametrize("tags, reason", [
    ({"CxF ": b"CxF3 compressed XML"}, "cxf_measurements"),
    ({"desc": "a profile"}, "no_measurements"),
    ({"targ": _ti3_body(descriptor="freeglaz multi-source CHT-X")}, "merged_without_manifest"),
    ({"targ": CGATS17}, "not_cti3"),
])
def test_what_is_not_established(tmp_path, tags, reason):
    p = bi.profile_identity_from_icc(icc_with(tmp_path / "x.icc", tags))
    assert (p.established, p.reason) == (False, reason)


def test_an_unknown_filter_leaves_the_condition_unknown_and_the_combination_refused(tmp_path):
    icc = icc_with(tmp_path / "r" / "p.icc", {"targ": _ti3_body("X-Rite i1 Pro 3", INSTRUMENT_FILTER="SOMETHING")})
    p = bi.profile_identity_from_icc(icc)
    assert p.established and p.members[0].condition == mi.CONDITION_UNKNOWN
    with pytest.raises(bi.MeasurementIdentityError) as e:
        _plan(tmp_path, ti3("X-Rite i1 Pro 3", DEVCALSTD="XRGA", INSTRUMENT_FILTER="UVCUT"), icc)
    assert e.value.code == "measurement_identity_insufficient"


def test_an_unreadable_profile_is_not_established(tmp_path):
    (tmp_path / "x.icc").write_bytes(b"ICC")
    assert bi.profile_identity_from_icc(tmp_path / "x.icc").reason == "unreadable_profile"


# ─── the plan ───────────────────────────────────────────────────────────────
def _plan(tmp_path, scan_text, icc, resolver=bi.profile_identity_from_icc, **req):
    snap = make_chart(tmp_path, "CHT-A", {"a.ti3": scan_text})
    return bi.plan_inputs(snap, [], bi.BuildRequest(source_profiles=(str(icc),), **req), profile_identity=resolver)


def test_historical_sol_multisource_is_kept(tmp_path):
    plan = _plan(tmp_path, ti3_text(grid_rows()), icc_with(tmp_path / "r" / "p.icc", {"CIED": _ti3_body()}))
    d = plan.to_dict()["source_profiles"][0]
    assert d["identity_tracked"] and d["identity_source"] == "embedded_measurements"
    assert d["measurement_identity"][0]["method"] == "sol"
    assert plan.identity_decision.compatible and plan.identity_decision.combined


@pytest.mark.parametrize("tags, code", [
    ({"CxF ": b"CxF3"}, "measurement_identity_insufficient"),                  # i1Profiler profile
    ({"targ": _ti3_body("X-Rite i1 Pro 2")}, "measurement_identity_incompatible"),   # another method
    ({"targ": _ti3_body(descriptor="freeglaz multi-source CHT-Z")}, "measurement_identity_insufficient"),
])
def test_sol_scans_with_a_profile_that_cannot_be_combined(tmp_path, tags, code):
    with pytest.raises(bi.MeasurementIdentityError) as e:
        _plan(tmp_path, ti3_text(grid_rows()), icc_with(tmp_path / "r" / "p.icc", tags))
    assert e.value.code == code and "remove_source_profile" in e.value.remedies


def _with_record(snap, model, unit, uv=None, argv=("chartread-fgK", "-v", "-K", "c")):
    for name in snap.raw_scans:
        p = snap.chart_dir / "measurements" / name
        inst = {"model": model, "serial": None, "unit_fingerprint": unit}
        if uv:
            inst["uv_filter"] = {"state": uv, "source": "driver_verbose_line", "reported": [{"absent": "No", "present": "Yes"}[uv]]}
        mi.record_path(p).write_text(json.dumps({
            "schema": mi.RECORD_SCHEMA, "schema_version": 1,
            "ti3": {"name": name, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}, "method": "external",
            "instrument": inst, "acquisition": {"tool": "chartread", "argv": list(argv)},
            "chart": {"chart_id": snap.chart_id}, "raw_files": []}))
    return snap


def test_an_i1pro2_profile_without_its_manifest_is_not_combined(tmp_path):
    """Its embedded header names the model but not the unit, nor its UV filter."""
    snap = _with_record(make_chart(tmp_path, "CHT-A", {"a.ti3": ti3("X-Rite i1 Pro 2", DEVCALSTD="XRGA")}),
                        "i1pro2", "aaaaaaaaaaaaaaaa", "absent")
    icc = icc_with(tmp_path / "r" / "p.icc", {"targ": _ti3_body("X-Rite i1 Pro 2", DEVCALSTD="XRGA")})
    with pytest.raises(bi.MeasurementIdentityError) as e:
        bi.plan_inputs(snap, [], bi.BuildRequest(source_profiles=(str(icc),)))
    assert e.value.code == "measurement_identity_insufficient"
    assert {d.code for _, _, c in e.value.decision.conflicts for d in c.differences} == {"unit_unknown"}


def _manifest_resolver(identities, source_profiles=()):
    return lambda _p: bi.profile_identity_from_manifest([i.to_dict() for i in identities], list(source_profiles))


def test_a_profile_built_by_freeglaz_from_the_same_unit_is_combined(tmp_path):
    snap = _with_record(make_chart(tmp_path, "CHT-A", {"a.ti3": ti3("X-Rite i1 Pro 2", DEVCALSTD="XRGA")}),
                        "i1pro2", "aaaaaaaaaaaaaaaa", "absent")
    same = mi.read_identity(snap.chart_dir / "measurements" / "a.ti3")
    icc = icc_with(tmp_path / "r" / "p.icc", {"targ": _ti3_body("X-Rite i1 Pro 2", DEVCALSTD="XRGA")})
    plan = bi.plan_inputs(snap, [], bi.BuildRequest(source_profiles=(str(icc),)),
                          profile_identity=_manifest_resolver([same]))
    d = plan.to_dict()["source_profiles"][0]
    assert d["identity_source"] == "build_manifest" and d["measurement_identity"][0]["provenance"]["uv_filter"] == "absent"
    assert plan.identity_decision.compatible
    eff = bi.materialize(plan, tmp_path / "w", extract_profile=lambda _i, out, _d: out.write_text(
        _ti3_body("X-Rite i1 Pro 2", DEVCALSTD="XRGA")))
    assert eff.profile_ti3.name == "CHT-A_multisource.ti3"
    # another unit: refused
    other = mi.identity_from_dict({**same.to_dict(), "provenance": {"unit_fingerprint": "bbbbbbbbbbbbbbbb"}})
    with pytest.raises(bi.MeasurementIdentityError) as e:
        bi.plan_inputs(snap, [], bi.BuildRequest(source_profiles=(str(icc),)),
                       profile_identity=_manifest_resolver([other]))
    assert e.value.code == "measurement_identity_incompatible"


@pytest.mark.parametrize("scans, entries, reason", [
    ([None], [], "manifest_incomplete"),
    ([], [], "manifest_incomplete"),
    (["ok"], [{"name": "old.icc", "identity_tracked": False, "measurement_identity": None}],
     "manifest_untracked_source_profile"),
    ([{"identity_version": 99}], [], "manifest_unreadable"),
])
def test_an_incomplete_manifest_is_not_established(scans, entries, reason):
    ok = mi.identity_from_header(mi.read_ti3_header(ti3_text(grid_rows()))).to_dict()
    p = bi.profile_identity_from_manifest([ok if s == "ok" else s for s in scans], entries)
    assert (p.established, p.reason) == (False, reason)


def test_a_tracked_source_profile_of_a_profile_counts():
    ok = mi.identity_from_header(mi.read_ti3_header(ti3_text(grid_rows()))).to_dict()
    p = bi.profile_identity_from_manifest([ok], [{"name": "s.icc", "identity_tracked": True,
                                                  "measurement_identity": [ok, ok]}])
    assert p.established and len(p.members) == 3


def test_a_gamut_mapping_profile_is_not_a_source(tmp_path):
    """colprof -S / targen -c profiles are not combined measurements: no identity check."""
    snap = make_chart(tmp_path, "CHT-A", {"a.ti3": ti3_text(grid_rows())})
    gm = tmp_path / "gm.icc"
    gm.write_bytes(b"ICC")
    plan = bi.plan_inputs(snap, [], bi.BuildRequest(colprof_flags=("-S", str(gm))))
    assert plan.profiles == () and plan.identity_decision.compatible
    assert plan.to_dict()["colprof_flag_files"][0]["path"] == str(gm)


# ─── the route: the freeglaz manifest of a repo profile ─────────────────────
def test_the_route_reads_the_manifest_written_for_this_very_file(tmp_path, monkeypatch):
    from webapp.backend.routes import charts as routes
    monkeypatch.setenv("FREEGLAZ_STORE_ROOT", str(tmp_path))
    icc = icc_with(tmp_path / "repo" / "z9" / "p.icc", {"targ": _ti3_body("X-Rite ColorMunki", DEVCALSTD="XRGA")})
    ident = mi.identity_from_dict({**mi.identity_from_header(mi.read_ti3_header(
        _ti3_body("X-Rite ColorMunki", DEVCALSTD="XRGA"))).to_dict(), "instrument": "colormunki",
        "method": "external", "origin": "record"})
    manifest = {"build_id": "b1", "plan": {"current_scans": [{"chart_id": "CHT-A", "scan": "a.ti3",
                                                              "measurement_identity": ident.to_dict()}],
                                           "extra_scans": [], "source_profiles": []}}
    meta_path = cache._repo_z9_meta_path(icc)
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps({"icc_sha256": hashlib.sha256(icc.read_bytes()).hexdigest(), "build": manifest}))
    p = routes._source_profile_identity(icc)
    assert p.source == "build_manifest" and p.members[0].instrument == "colormunki"
    # the sidecar of another file (the profile was replaced): not this profile's manifest; the
    # embedded header names no model ("X-Rite ColorMunki" is also the i1Studio's)
    meta_path.write_text(json.dumps({"icc_sha256": "0" * 64, "build": manifest}))
    p = routes._source_profile_identity(icc)
    assert p.source == "embedded_measurements" and p.members[0].instrument is None
