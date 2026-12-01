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


@pytest.mark.parametrize("snap,freeglaz", [
    (_snapshot(E1C, pdl="PDF"), True),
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
