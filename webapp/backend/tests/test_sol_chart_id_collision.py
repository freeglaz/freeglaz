"""A chart id drawn twice never makes one chart write into another (sol_chart).

A chart id is CHT-<date>-<HHMM>-<2 base36 chars>: 1296 per minute, so two charts made in
the same minute can draw the same one. Its folder is reserved atomically: a taken name is
never written into, another suffix of the same minute is drawn, a bounded number of times,
then an explicit error. Only a taken name draws again (not a permission or disk error), and
a creation that fails after its reservation removes its own folder, never another one.

Collisions are forced, never left to chance: the same ``now`` gives the same first id, and
the further draws are replaced by a known sequence.
"""
import errno
import hashlib
import itertools
import json
import threading
from datetime import datetime
from pathlib import Path

import pytest

from lib.z9_client import sol_chart as SC

from webapp.backend.tests.test_sol_chart import _orch, _write_ti1

NOW = datetime(2026, 12, 4, 10, 0, 7, 123456)        # same now → same first id


def _snapshot(root: Path) -> dict:
    """Every file under root, with its bytes' sha256."""
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def _chart(tmp_path, root, n=40, **kw):
    ti1 = tmp_path / f"c{n}.ti1"
    if not ti1.exists():
        _write_ti1(ti1, n)
    kw.setdefault("now", NOW)
    return _orch(ti1, "a4", 8, charts_root=root, paper={"name": "Test paper"}, **kw)


@pytest.fixture
def draws(monkeypatch):
    """The further suffixes drawn after a taken name: a known sequence (thread-safe)."""
    lock, calls = threading.Lock(), []
    seq = {"it": iter(range(1, 36 * 36))}

    def draw(tried):
        with lock:
            calls.append(set(tried))
            return next(n for n in seq["it"] if n not in tried)
    monkeypatch.setattr(SC, "_draw_suffix", draw)
    return {"calls": calls, "set": lambda it: seq.__setitem__("it", iter(it))}


def _id(n):
    return SC._format_chart_id(NOW, n)


# ── the collision itself ─────────────────────────────────────────────────────
def test_a_colliding_id_never_touches_the_existing_chart(tmp_path):
    root = tmp_path / "charts"
    first = _chart(tmp_path, root)
    before = _snapshot(root)
    second = _chart(tmp_path, root)                         # same minute, same first id
    assert second.chart_id != first.chart_id
    assert second.chart_id[:-2] == first.chart_id[:-2]      # same format, same minute
    after = _snapshot(root)
    assert {k: v for k, v in after.items() if k.startswith(first.chart_id + "/")} == before
    assert json.loads(Path(first.descriptor_path).read_text())["chart_id"] == first.chart_id
    assert sorted(p.name for p in root.iterdir()) == sorted([first.chart_id, second.chart_id])


def test_the_new_id_is_the_one_in_every_file_and_record(tmp_path):
    root = tmp_path / "charts"
    first = _chart(tmp_path, root)
    second = _chart(tmp_path, root)
    cdir = Path(second.chart_dir)
    assert cdir == root / second.chart_id and Path(second.descriptor_path).parent == cdir
    desc = json.loads(Path(second.descriptor_path).read_text())
    assert desc["chart_id"] == second.chart_id
    assert second.chart_id in desc["printed_id"]["text"] and first.chart_id not in json.dumps(desc)
    assert desc["created_at"] == NOW.isoformat(timespec="seconds")
    for f in desc["files"].values():                        # tiff, sidecar, preview: its own folder
        assert (cdir / f).is_file()
    for p in (second.tiff_path, second.sidecar_path, second.preview_path):
        assert Path(p).parent == cdir
    # same patches, same everything but the printed id: the footers differ
    assert Path(second.tiff_path).read_bytes() != Path(first.tiff_path).read_bytes()
    assert SC.load_chart(second.chart_id, charts_root=root)["chart_id"] == second.chart_id
    assert SC.load_chart(first.chart_id, charts_root=root)["chart_id"] == first.chart_id
    assert {c["chart_id"] for c in SC.list_charts(charts_root=root)} == {first.chart_id, second.chart_id}


def test_a_free_first_id_is_unchanged(tmp_path):
    cid, cdir, stamp = SC.reserve_chart_dir(tmp_path / "charts", NOW)
    assert cid == SC.generate_chart_id(NOW) and cdir == tmp_path / "charts" / cid and stamp == NOW
    assert cdir.is_dir() and not any(cdir.iterdir())


# ── repeated collisions, exhaustion ──────────────────────────────────────────
def test_repeated_collisions_then_a_free_id(tmp_path, draws):
    root = tmp_path / "charts"
    first = _chart(tmp_path, root)                          # takes the first id
    for n in (1, 2, 3):                                     # the next three draws are taken too
        (root / _id(n)).mkdir()
        (root / _id(n) / "keep.txt").write_text(f"chart {n}")
    before = _snapshot(root)
    second = _chart(tmp_path, root, n=41)
    assert second.chart_id == _id(4)
    assert len(draws["calls"]) == 4                         # first id + 3 taken, then free
    assert {k: v for k, v in _snapshot(root).items() if not k.startswith(second.chart_id)} == before
    assert first.chart_id in {p.name for p in root.iterdir()}


def test_exhaustion_is_an_explicit_error_that_creates_and_touches_nothing(tmp_path, draws):
    root = tmp_path / "charts"
    _chart(tmp_path, root)
    for n in range(1, SC.CHART_ID_ATTEMPTS):
        (root / _id(n)).mkdir()
        (root / _id(n) / "keep.txt").write_text(f"chart {n}")
    before = _snapshot(root)
    names = sorted(p.name for p in root.iterdir())
    with pytest.raises(SC.ChartIdUnavailable) as e:
        _chart(tmp_path, root, n=41)
    assert isinstance(e.value, ValueError)                  # the route answers 422 with the text
    msg = str(e.value)
    assert "No free chart identifier" in msg and f"the {SC.CHART_ID_ATTEMPTS} drawn" in msg
    assert sorted(p.name for p in root.iterdir()) == names and _snapshot(root) == before


def test_every_suffix_taken_ends_without_drawing_forever(tmp_path, monkeypatch):
    root = tmp_path / "charts"
    root.mkdir()
    for n in range(36 * 36):
        (root / _id(n)).mkdir()
    with pytest.raises(SC.ChartIdUnavailable):
        SC.reserve_chart_dir(root, NOW, attempts=36 * 36 + 5)
    assert len(list(root.iterdir())) == 36 * 36


# ── other errors are not collisions ──────────────────────────────────────────
@pytest.mark.parametrize("error", [PermissionError(errno.EACCES, "Permission denied"),
                                   OSError(errno.ENOSPC, "No space left on device")])
def test_a_permission_or_disk_error_is_not_a_collision(tmp_path, monkeypatch, draws, error):
    root = tmp_path / "charts"
    root.mkdir()
    real = Path.mkdir

    def mkdir(self, *a, **k):
        if self.parent == root:
            raise error
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "mkdir", mkdir)
    with pytest.raises(OSError) as e:
        _chart(tmp_path, root)
    assert type(e.value) is type(error) and e.value.errno == error.errno
    assert not isinstance(e.value, SC.ChartIdUnavailable)
    assert draws["calls"] == [] and list(root.iterdir()) == []


# ── concurrent creations ─────────────────────────────────────────────────────
def test_concurrent_creations_in_the_same_minute_get_their_own_folder(tmp_path, draws):
    root = tmp_path / "charts"
    k = 6
    for i in range(k):
        _write_ti1(tmp_path / f"c{30 + i}.ti1", 30 + i)
    start, results, errors = threading.Barrier(k), {}, []

    def make(i):
        try:
            start.wait()
            results[i] = _chart(tmp_path, root, n=30 + i)
        except Exception as e:  # noqa: BLE001 - reported below
            errors.append(repr(e))
    threads = [threading.Thread(target=make, args=(i,)) for i in range(k)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors
    ids = [r.chart_id for r in results.values()]
    assert len(set(ids)) == k and sorted(ids) == sorted(p.name for p in root.iterdir())
    for i, r in results.items():                            # each folder holds its own chart only
        desc = json.loads(Path(r.descriptor_path).read_text())
        assert desc["chart_id"] == r.chart_id == Path(r.chart_dir).name
        assert desc["geometry"]["patch_count"] == 30 + i


def test_concurrent_reservations_never_share_a_folder(tmp_path, draws):
    root = tmp_path / "charts"
    k = 32
    start, got = threading.Barrier(k), []

    def reserve():
        start.wait()
        got.append(SC.reserve_chart_dir(root, NOW)[0])
    threads = [threading.Thread(target=reserve) for _ in range(k)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(got) == k and len(set(got)) == k and len(list(root.iterdir())) == k


# ── a failure after the reservation ──────────────────────────────────────────
@pytest.mark.parametrize("where", ["generate_refonte", "save_chart_descriptor"])
def test_a_failure_after_reservation_removes_its_own_folder_only(tmp_path, monkeypatch, where):
    root = tmp_path / "charts"
    first = _chart(tmp_path, root)                          # the same first id: a collision too
    before, names = _snapshot(root), sorted(p.name for p in root.iterdir())
    real = getattr(SC, where)
    reserved = []

    def fail(*a, **k):
        reserved.extend(p.name for p in root.iterdir() if p.name not in names)
        if where == "save_chart_descriptor":
            real(*a, **k)                                   # written, then the failure
        raise RuntimeError(f"{where} failed (test)")
    monkeypatch.setattr(SC, where, fail)
    with pytest.raises(RuntimeError, match="failed"):
        _chart(tmp_path, root)
    assert len(reserved) == 1 and reserved[0] != first.chart_id      # it had its own folder
    assert sorted(p.name for p in root.iterdir()) == names and _snapshot(root) == before
