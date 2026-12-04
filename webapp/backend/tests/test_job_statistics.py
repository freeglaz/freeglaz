"""Mode recorded by the printer after each PCL3GUI print of freeglaz (lot 187, C8).

Fixture: the three E1 jobs of 2026-12-01 and one cancelled job, from our Z9's
/JobStatistics/JobStatistics.xml (anonymised). Nothing reaches a printer.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from lib.z9_client import job_statistics as js
from webapp.backend.services import job_statistics

FIX = Path(__file__).parent / "fixtures" / "job_statistics_e1.xml"
E1A = "B0F7CE0E-8BDA-4C64-89EE-316D1C14471C"
E1B = "F25DA7E9-20D1-415D-9A41-9CD9E943A9CC"
E1C = "7E627523-397D-48DD-9FFB-9378FB3BC90A"
CANCELLED = "28BD6CFD-BBA5-477E-B038-02B576BB9215"


@pytest.fixture(autouse=True)
def _clean():
    job_statistics.reset()
    yield
    job_statistics.reset()


def stats() -> dict:
    return js.parse_job_statistics(FIX.read_text(encoding="utf-8"))


def test_parse_matches_the_e1_results():
    s = stats()
    assert set(s) == {E1A, E1B, E1C, CANCELLED}          # keyed by queue uuid, upper case
    assert (s[E1B]["print_resolution_setting"], s[E1B]["passes"], s[E1B]["maximum_detail"]) == \
        ("fast600dpi", 16, True)
    assert (s[E1C]["print_resolution_setting"], s[E1C]["passes"], s[E1C]["cross_feed_dpi"]) == \
        ("fast1200dpi", 16, 1200)
    assert (s[E1A]["print_resolution_setting"], s[E1A]["passes"], s[E1A]["maximum_detail"]) == \
        ("fast600dpi", 12, False)
    assert s[E1A]["media_key"] == "0000000000000000000000000000C057"
    assert s[E1A]["print_quality"] == "Best" and s[E1A]["media_input"] == "ManualFeed"


def test_recorded_mode_only_for_a_completed_job_with_passes():
    s = stats()
    assert js.recorded_mode(s[E1C])["print_resolution_setting"] == "fast1200dpi"
    assert js.recorded_mode(s[CANCELLED]) is None          # 9600dpi, 0 passes
    assert js.recorded_mode(None) is None
    assert js.recorded_mode({**s[E1A], "passes": 0}) is None


class _Reader:
    def __init__(self, answers):
        self.answers, self.calls, self.closed = list(answers), 0, False

    def read(self):
        self.calls += 1
        a = self.answers.pop(0) if self.answers else {}
        if isinstance(a, Exception):
            raise a
        return a

    def close(self):
        self.closed = True


def _snapshot(uuid, pdl="PCL3GUI", status="Completed"):
    return {"jobs": [{"uuid": uuid, "pdl_name": pdl, "status": status}]}


def _run(watcher, *snapshots):
    async def go():
        for snap in snapshots:
            watcher.on_snapshot(snap)
        await asyncio.gather(*list(watcher.tasks))
    asyncio.run(go())


def test_watcher_records_a_completed_pcl3gui_job_of_freeglaz():
    reader = _Reader([stats()])
    w = job_statistics.Watcher(lambda: reader, is_freeglaz_job=lambda u: True, delays=(0, 0, 0))
    _run(w, _snapshot(E1C))
    assert job_statistics.recorded_for(E1C)["passes"] == 16
    assert job_statistics.recorded_for(E1C.lower())["print_resolution_setting"] == "fast1200dpi"
    assert reader.calls == 1 and reader.closed


def test_watcher_records_a_pdf_job_of_freeglaz_too():
    """The queue shows the same facts whatever the print path (note 198, P9)."""
    reader = _Reader([stats()])
    w = job_statistics.Watcher(lambda: reader, is_freeglaz_job=lambda u: True, delays=(0, 0, 0))
    _run(w, _snapshot(E1C, pdl="PDF"))
    assert job_statistics.recorded_for(E1C)["passes"] == 16 and reader.calls == 1


def test_document_name_kept_by_queue_id():
    job_statistics.reset()
    job_statistics.expect_name(E1C.lower(), "Portrait été.tif")
    job_statistics.expect_name(E1A, None)
    assert job_statistics.display_name_for(E1C) == "Portrait été.tif"
    assert job_statistics.display_name_for(E1A) is None
    job_statistics.reset()
    assert job_statistics.display_name_for(E1C) is None


@pytest.mark.parametrize("snap,freeglaz", [
    (_snapshot(E1C, status="Printing"), True),
    (_snapshot(E1C), False),                   # not submitted by freeglaz
])
def test_watcher_ignores_other_jobs(snap, freeglaz):
    reader = _Reader([stats()])
    w = job_statistics.Watcher(lambda: reader, is_freeglaz_job=lambda u: freeglaz, delays=(0,))
    _run(w, snap)
    assert reader.calls == 0 and job_statistics.recorded_for(E1C) is None


def test_watcher_reads_once_per_job_and_retries_until_filled():
    s = stats()
    not_yet = {E1A: {**s[E1A], "passes": 0}}
    reader = _Reader([RuntimeError("busy"), not_yet, s])
    w = job_statistics.Watcher(lambda: reader, is_freeglaz_job=lambda u: True, delays=(0, 0, 0))
    _run(w, _snapshot(E1A), _snapshot(E1A), _snapshot(E1A))
    assert reader.calls == 3
    assert job_statistics.recorded_for(E1A)["passes"] == 12
    _run(w, _snapshot(E1A))                    # already handled: no new read
    assert reader.calls == 3


def test_missing_statistics_change_nothing():
    reader = _Reader([RuntimeError("down"), {}, {}])
    w = job_statistics.Watcher(lambda: reader, is_freeglaz_job=lambda u: True, delays=(0, 0, 0))
    _run(w, _snapshot(E1B))
    assert reader.calls == 3 and job_statistics.recorded_for(E1B) is None


def test_demo_printer_has_no_watcher():
    from types import SimpleNamespace
    assert job_statistics.watcher_for(SimpleNamespace(host="demo")) is None
    assert job_statistics.watcher_for(SimpleNamespace()) is None
    assert job_statistics.watcher_for(SimpleNamespace(host="192.0.2.1")) is not None


def test_subscriber_survives_a_failing_hook(monkeypatch):
    from types import SimpleNamespace
    from webapp.backend.services.z9_jobs_subscriber import Z9JobsSubscriber
    snaps = []

    def get_jobs_snapshot():
        snaps.append(1)
        return {"queue_status": "Running", "number_of_jobs": 0, "modification_number": len(snaps),
                "timestamp": "t", "jobs": []}

    def hook(_snap):
        raise RuntimeError("hook bug")

    z9 = SimpleNamespace(jobs=SimpleNamespace(get_jobs_snapshot=get_jobs_snapshot))
    sub = Z9JobsSubscriber(z9, poll_interval=0.01, on_snapshot=hook)

    async def go():
        await sub.start()
        await asyncio.sleep(0.08)
        await sub.stop()
    asyncio.run(go())
    assert len(snaps) >= 2 and sub.current_snapshot()["_meta"]["consecutive_failures"] == 0


def test_jobs_route_carries_the_recorded_mode(monkeypatch):
    from fastapi.testclient import TestClient
    from webapp.backend.main import app
    job_statistics._store(E1C, js.recorded_mode(stats()[E1C]))

    class _Sub:
        def current_snapshot(self):
            return {"queue_status": "Running", "number_of_jobs": 2, "modification_number": 1,
                    "timestamp": "", "_meta": {},
                    "jobs": [{"uuid": E1C, "pdl_name": "PCL3GUI", "status": "Completed"},
                             {"uuid": E1A, "pdl_name": "PCL3GUI", "status": "Completed"}]}

    monkeypatch.setattr(app.state, "z9_jobs_subscriber", _Sub(), raising=False)
    jobs = TestClient(app).get("/api/jobs").json()["jobs"]
    assert jobs[0]["recorded_mode"]["print_resolution_setting"] == "fast1200dpi"
    assert jobs[1]["recorded_mode"] is None


# ─── paper reported for the job (lot 186, note 196) ────────────────────────

ROLL_FIX = Path(__file__).parent / "fixtures" / "job_statistics_roll.xml"
ROLL_DONE = "5C2F0B9E-1860-4F86-9A3E-000000000186"     # a chart printed on a 24in roll (PDF)
ROLL_CANCELLED = "5C2F0B9E-1860-4F86-9A3E-000000000187"


def roll_stats() -> dict:
    return js.parse_job_statistics(ROLL_FIX.read_text(encoding="utf-8"))


def test_a_sheet_reports_the_whole_sheet_as_measured():
    """E1: the PJL page was about 102 mm long; the printer reports the A4 it measured."""
    s = stats()
    assert s[E1A]["media_size_mm"] == {"length": 294.0, "width": 210.0}
    assert s[E1B]["media_size_mm"] == {"length": 293.0, "width": 210.0}
    assert s[E1A]["image_size_mm"] == {"length": 80.0, "width": 190.0}
    assert s[E1A]["media_fed_sq_in"] == 96.0 and s[E1A]["media_input"] == "ManualFeed"
    assert s[CANCELLED]["media_size_mm"] is None             # cancelled before printing: 0 x 0


def test_a_roll_reports_the_length_used():
    s = roll_stats()
    r = s[ROLL_DONE]
    assert r["media_input"] == "Roll1" and r["state"] == "Completed"
    assert r["media_size_mm"] == {"length": 683.0, "width": 609.0}
    assert r["image_size_mm"] == {"length": 673.0, "width": 584.0}
    # the page of the economical roll: 5 mm + image + 5 mm, to the millimetre reported
    assert r["media_size_mm"]["length"] - r["image_size_mm"]["length"] == 10.0
    # its area is the paper fed for the job (square inches)
    area = r["media_size_mm"]["length"] * r["media_size_mm"]["width"] / 645.16
    assert abs(area - r["media_fed_sq_in"]) < 2
    assert s[ROLL_CANCELLED]["media_size_mm"] is None and s[ROLL_CANCELLED]["media_fed_sq_in"] is None


def test_the_recorded_mode_carries_the_reported_sizes():
    m = js.recorded_mode(roll_stats()[ROLL_DONE])
    assert m["media_size_mm"] == {"length": 683.0, "width": 609.0}
    assert m["image_size_mm"]["length"] == 673.0 and m["media_input"] == "Roll1"
    assert js.recorded_mode(roll_stats()[ROLL_CANCELLED]) is None


@pytest.mark.parametrize("unit,factor", [("millimeters", 1.0), ("inches", 25.4), ("furlongs", None)])
def test_sizes_are_converted_or_dropped(unit, factor):
    xml = ROLL_FIX.read_text(encoding="utf-8").replace("<dd:Unit>millimeters</dd:Unit>",
                                                       f"<dd:Unit>{unit}</dd:Unit>")
    r = js.parse_job_statistics(xml)[ROLL_DONE]
    if factor is None:
        assert r["media_size_mm"] is None
    else:
        assert r["media_size_mm"] == {"length": round(683 * factor, 1), "width": round(609 * factor, 1)}


def test_the_page_asked_is_kept_per_job_and_bounded():
    job_statistics.expect_page("ab-1", {"length": 102.3, "width": 200.0})
    assert job_statistics.requested_page_for("AB-1") == {"length": 102.3, "width": 200.0}
    job_statistics.expect_page("ab-2", None)
    assert job_statistics.requested_page_for("ab-2") is None
    for i in range(job_statistics.MAX_ENTRIES + 5):
        job_statistics.expect_page(f"x-{i}", {"length": 1.0, "width": 1.0})
    assert job_statistics.requested_page_for("ab-1") is None
    assert job_statistics.requested_page_for(f"x-{job_statistics.MAX_ENTRIES + 4}") is not None


def test_the_page_asked_comes_from_the_prn(tmp_path):
    from lib.z9_client.printing import pjl_geometry
    from webapp.backend.services import job_lifecycle
    from webapp.backend.tests.test_pcl3gui_roll import roll_job
    from webapp.backend.tests.test_pcl3gui import build, golden_image, write_tiff
    tif = write_tiff(tmp_path / "g.tif", golden_image())
    job = roll_job(tif, 300, 250, offset=(25, 25))
    b = build(job, tmp_path / "r.prn")
    g = pjl_geometry(job)
    page = job_lifecycle.extract_page_from_prn(b.prn_path)
    assert page == {"length": round(g["paperlength"] / 720 * 25.4, 1),
                    "width": round(g["paperwidth"] / 720 * 25.4, 1)}
    (tmp_path / "bad.prn").write_bytes(b"no pjl here")
    assert job_lifecycle.extract_page_from_prn(tmp_path / "bad.prn") is None
    assert job_lifecycle.extract_page_from_prn(tmp_path / "missing.prn") is None


def test_finalize_keeps_the_page_asked(monkeypatch, tmp_path):
    from webapp.backend.services import job_lifecycle
    prn = tmp_path / "j.prn"
    prn.write_bytes(b'@PJL SET JOBATTR = "JobAcct5=11111111-2222-3333-4444-555555555555"\n'
                    b"@PJL SET PAPERWIDTH = 5669\n@PJL SET PAPERLENGTH = 3544\n")
    monkeypatch.setattr(job_lifecycle, "detect_new_firmware_uuid", lambda z9, before: "q-uuid")
    monkeypatch.setattr(job_lifecycle.job_mapping, "register", lambda a, b: None)
    monkeypatch.setattr(job_lifecycle.job_preview, "generate_thumbnail", lambda *a, **k: None)
    assert job_lifecycle.finalize_submitted_job(None, tmp_path / "s.tif", prn, set())[1] == "q-uuid"
    assert job_statistics.requested_page_for("Q-UUID") == {"length": 125.0, "width": 200.0}


def test_statistics_never_make_a_roll_combination_qualified():
    """The reported sizes are information: no automatic promotion to qualified."""
    from lib.z9_client import pcl3gui, printer_model
    job_statistics._store(ROLL_DONE, js.recorded_mode(roll_stats()[ROLL_DONE]))
    assert pcl3gui.qualification(printer_model.FAMILY_Z9, 600, "HIGH", "OFF",
                                 media_source="ROLL") is None


def test_jobs_route_carries_the_reported_paper_and_the_page_asked(monkeypatch):
    from fastapi.testclient import TestClient
    from webapp.backend.main import app
    job_statistics._store(E1C, js.recorded_mode(stats()[E1C]))
    job_statistics.expect_page(E1C, {"length": 102.4, "width": 200.0})
    job_statistics.expect_name(E1C, "Portrait été.tif")

    class _Sub:
        def current_snapshot(self):
            return {"queue_status": "Running", "number_of_jobs": 2, "modification_number": 1,
                    "timestamp": "", "_meta": {},
                    "jobs": [{"uuid": E1C, "pdl_name": "PCL3GUI", "status": "Completed"},
                             {"uuid": E1A, "pdl_name": "PCL3GUI", "status": "Completed"}]}

    monkeypatch.setattr(app.state, "z9_jobs_subscriber", _Sub(), raising=False)
    jobs = TestClient(app).get("/api/jobs").json()["jobs"]
    assert jobs[0]["recorded_mode"]["media_size_mm"] == {"length": 294.0, "width": 210.0}
    assert jobs[0]["requested_page_mm"] == {"length": 102.4, "width": 200.0}
    assert jobs[1]["recorded_mode"] is None and jobs[1]["requested_page_mm"] is None
    # the document's name kept at submission; none for a job freeglaz did not submit
    assert jobs[0]["display_name"] == "Portrait été.tif" and jobs[1]["display_name"] is None
