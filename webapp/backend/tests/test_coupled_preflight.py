"""Before a coupled measurement: the models allowed, the print mode of the ticket, the
preflight (lib/z9_client/coupled_page.py), and the wait for the printer's rest
(lib/z9_client/printer_rest.py)."""
from pathlib import Path

import pytest

from lib.z9_client import coupled_page as cp
from lib.z9_client import printer_model, printer_rest
from lib.z9_client.parsers import parse_supported_printmodes

_FIX = Path(__file__).resolve().parent / "fixtures"


def _modes(name):
    return parse_supported_printmodes((_FIX / name).read_text(encoding="utf-8"))


# ── models ───────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("family,ok", [("z9", True), ("z9pro", True), ("designjet", False),
                                       (None, False)])
def test_coupled_measure_allow_list(family, ok):
    assert printer_model.coupled_measure_supported(family) is ok
    # The scan alone stays the Z9's.
    assert printer_model.scan_supported(family) is (family == "z9")


# ── print mode ───────────────────────────────────────────────────────────────────────────
def test_simplest_declared_mode_of_the_quality():
    m = cp.choose_mode(_modes("printmodes_2020.xml"), "BEST", "OFF")
    assert m["passes"] == 12
    assert m["selectors"] == {"Color": "COLOR", "MaximumDetail": "AUTO", "GlossEnhancer": "OFF",
                              "Econofast": "OFF", "Quality": "BEST",
                              "ResolutionEnhancement": "OFF", "Unidirectional": "OFF",
                              "ExtraPasses": "OFF"}
    assert cp.choose_mode(_modes("printmodes_2020.xml"), "AUTOSELECT", "OFF")["passes"] == 8


def test_mode_follows_the_gloss_enhancer():
    modes = _modes("printmodes_photolustre_rc.xml")
    m = cp.choose_mode(modes, "BEST", "FULLPAGE")
    assert m["selectors"]["GlossEnhancer"] == "FULLPAGE" and m["selectors"]["MaximumDetail"] == "AUTO"
    assert m["selectors"]["ExtraPasses"] == "OFF" and m["passes"] == 12
    assert cp.choose_mode(_modes("printmodes_2020.xml"), "BEST", "FULLPAGE") is None


@pytest.mark.parametrize("modes,quality", [(None, "BEST"), ({}, "BEST"),
                                           ("printmodes_2020.xml", "NORMAL")])
def test_no_declared_mode(modes, quality):
    if isinstance(modes, str):
        modes = _modes(modes)
    assert cp.choose_mode(modes, quality, "OFF") is None


# ── preflight ────────────────────────────────────────────────────────────────────────────
class _Page:
    page_mm = (600.0, 196.34)
    rows = 12


def _check(**over):
    args = dict(family="z9", coupled_supported=True, chart_paper_id="P1", chart_gloss="OFF",
                loaded_paper_id="P1", loaded_source="ROLL", roll_width_mm=610.0,
                media_key="roll24", cols=40, mode={"selectors": {}, "passes": 12},
                page=_Page(), page_error=None, cutter_enabled=False, queued_jobs=0,
                z9_restart_advised=False, keep_awake=True, color_stab_time_s=0,
                pro_coupled_since_boot=False)
    args.update(over)
    return cp.preflight(**args)


def _codes(items):
    return [i["code"] for i in items]


def test_nominal_preflight():
    p = _check()
    assert p.ok and _codes(p.warnings) == ["prints_after_last_print"]
    assert p.info["paper_length_mm"] == 196.34
    assert p.info["estimated_s"] == cp.estimated_seconds(196.34, 12)
    assert _check(color_stab_time_s=600).info["estimated_s"] == p.info["estimated_s"] + 600


@pytest.mark.parametrize("over,code", [
    ({"coupled_supported": False, "family": "designjet"}, "coupled_unsupported_model"),
    ({"loaded_paper_id": None}, "no_paper_loaded"),
    ({"loaded_paper_id": "P2"}, "paper_mismatch"),
    ({"loaded_source": "MANUAL_FEED"}, "not_on_roll"),
    ({"family": "z9pro", "loaded_source": "ROLL2"}, "not_on_roll"),
    ({"mode": None}, "no_declared_mode"),
    ({"page": None, "page_error": "the first row below the header cut is not white"},
     "page_not_conform"),
    ({"roll_width_mm": 432.0}, "page_too_wide"),
])
def test_refusals(over, code):
    p = _check(**over)
    assert not p.ok and code in _codes(p.refusals)


def test_pro_roll_wording():
    p = _check(family="z9pro", loaded_source="ROLL2")
    assert "first roll" in p.refusals[0]["text"]


@pytest.mark.parametrize("over,code", [
    ({"cutter_enabled": True}, "cutter_enabled"),
    ({"queued_jobs": 2}, "jobs_queued"),
    ({"z9_restart_advised": True}, "z9_restart_advised"),
    ({"keep_awake": False}, "host_may_sleep"),
])
def test_warnings(over, code):
    p = _check(**over)
    assert p.ok and code in _codes(p.warnings)


@pytest.mark.parametrize("over,words,item", [
    ({"media_key": "roll44", "cols": 73, "roll_width_mm": 1118.0}, "this chart format",
     "chart_format"),
    ({"chart_gloss": "FULLPAGE"}, "Gloss Enhancer on", "gloss_enhancer"),
    ({"color_stab_time_s": 1801}, "over 30 minutes", "long_stabilisation"),
    ({"family": "z9pro", "pro_coupled_since_boot": True}, "second session", "second_session"),
    ({"roll_width_mm": 1118.0}, "roll wider", "wider_roll"),
])
def test_not_yet_proven_is_a_warning(over, words, item):
    p = _check(**over)
    assert p.ok
    w = next(w for w in p.warnings if w["code"] == "not_yet_proven")
    assert words in w["text"] and w["items"] == [item]


def test_not_yet_proven_lists_every_item():
    p = _check(chart_gloss="FULLPAGE", color_stab_time_s=3600)
    w = next(w for w in p.warnings if w["code"] == "not_yet_proven")
    assert w["items"] == ["gloss_enhancer", "long_stabilisation"]


def test_proven_conditions_have_no_mention():
    p = _check(color_stab_time_s=1800, family="z9", pro_coupled_since_boot=True)
    assert "not_yet_proven" not in _codes(p.warnings)


# ── rest ─────────────────────────────────────────────────────────────────────────────────
class _Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def _wait(readings, limit=printer_rest.LIMIT_S):
    clock, it, seen = _Clock(), iter(readings), []

    def read():
        r = next(it)
        if isinstance(r, Exception):
            raise r
        return r
    out = printer_rest.wait_for_rest(read, clock.sleep, clock=clock, limit=limit,
                                     on_read=lambda a, s, e: seen.append((a, s, e is not None)))
    return out, clock.t, seen


def test_rest_after_two_no_activity_in_a_row():
    out, t, seen = _wait([("Drying", "Ok"), ("NoActivity", "Ok"), ("Printing", "Ok"),
                          ("NoActivity", "Ok"), ("NoActivity", "Ok")])
    assert out == printer_rest.REST and t == 4 * printer_rest.INTERVAL_S and len(seen) == 5


def test_silent_after_three_failed_reads():
    # Like the Z9 when it stops: it answers, then nothing from a couple of seconds after.
    out, _, seen = _wait([("Printing", "Ok"), OSError("timeout"), OSError("timeout"),
                          OSError("timeout")])
    assert out == printer_rest.SILENT and seen[-1] == (None, None, True)


def test_a_failed_read_between_good_ones_is_not_silence():
    out, _, _ = _wait([("NoActivity", "Ok"), OSError("x"), ("NoActivity", "Ok"),
                       OSError("y"), OSError("z"), ("NoActivity", "Ok"), ("NoActivity", "Ok")])
    assert out == printer_rest.REST


@pytest.mark.parametrize("severity", ["Error", "Critical", "Fatal"])
def test_serious_status_is_an_error(severity):
    out, _, _ = _wait([("Printing", "Ok"), ("NoActivity", severity)])
    assert out == printer_rest.ERROR


def test_timeout():
    out, t, _ = _wait([("Drying", "Warning")] * 1000, limit=60)
    assert out == printer_rest.TIMEOUT and t >= 60


def test_read_activity_from_the_device_status():
    class _Device:
        def device_status(self):
            return {"ActivitiesOverview": {"MostRelevantActivity": {"Name": "NoActivity"}},
                    "StatusOverview": {"StatusSeverity": "Ok"}}

    class _Client:
        device = _Device()
    assert printer_rest.read_activity(_Client()) == ("NoActivity", "Ok")
