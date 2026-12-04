"""Disk-backed working storage (never /tmp): uploads, print job folders, tempfile.

The HTTP multipart spool, the uploaded source and the job files (PDF, PRN, rasters)
all live under ``paths.work_dir()``; a full disk is refused with a clear message and
leaves nothing behind.
"""
from __future__ import annotations

import asyncio
import errno
import os
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from webapp.backend import paths
from webapp.backend.services import file_storage, work_storage
from webapp.backend.tests.test_pcl3gui import golden_image, write_tiff


def test_work_dir_per_platform(monkeypatch):
    home = Path.home()
    assert paths.work_dir("linux", {"FREEGLAZ_WORK_DIR": "/data/fg"}) == Path("/data/fg")
    assert paths.work_dir("linux", {"XDG_CACHE_HOME": "/home/u/.var/app/x/cache"}) \
        == Path("/home/u/.var/app/x/cache/freeglaz/work")
    assert paths.work_dir("linux", {}) == home / ".cache" / "freeglaz" / "work"
    assert paths.work_dir("darwin", {}) == home / "Library" / "Caches" / "freeglaz" / "work"
    assert paths.work_dir("win32", {"LOCALAPPDATA": "C:/Users/u/AppData/Local"}) \
        == Path("C:/Users/u/AppData/Local/freeglaz/work")


def test_uploads_live_in_the_work_dir(tmp_path):
    # Default ROOT, in a fresh interpreter (conftest patches ROOT for every test here).
    import subprocess
    import sys
    env = {**os.environ, "FREEGLAZ_WORK_DIR": str(tmp_path / "w")}
    out = subprocess.run([sys.executable, "-c", "from webapp.backend.services import file_storage;"
                          "print(file_storage.ROOT)"], capture_output=True, text=True, env=env,
                         cwd=Path(__file__).resolve().parents[3], check=True).stdout.strip()
    assert Path(out) == tmp_path / "w" / "uploads"


def test_setup_redirects_tempfile_and_restore_undoes_it(monkeypatch, tmp_path):
    monkeypatch.setenv("FREEGLAZ_WORK_DIR", str(tmp_path / "work"))
    before, before_env = tempfile.gettempdir(), os.environ.get("TMPDIR")
    old = tmp_path / "work" / "jobs" / "stale"
    old.mkdir(parents=True)
    t = time.time() - 2 * 86400
    os.utime(old, (t, t))
    fresh = tmp_path / "work" / "jobs" / "fresh"
    fresh.mkdir()
    prev = work_storage.setup()
    try:
        assert tempfile.gettempdir() == str(tmp_path / "work" / "tmp")
        assert os.environ["TMPDIR"] == str(tmp_path / "work" / "tmp")
        assert not old.exists() and fresh.exists()
    finally:
        work_storage.restore(prev)
    assert tempfile.gettempdir() == before and os.environ.get("TMPDIR") == before_env


def _client_upload(client, path, name="in.tif"):
    with open(path, "rb") as f:
        return client.post("/api/files", files={"file": (name, f, "image/tiff")})


def test_multipart_spool_and_upload_are_on_the_work_dir(monkeypatch, tmp_path):
    from webapp.backend.main import app
    monkeypatch.setattr(file_storage, "ROOT", paths.work_dir() / "uploads")
    big = write_tiff(tmp_path / "big.tif", golden_image().repeat(6, axis=0).repeat(6, axis=1))
    assert big.stat().st_size > 1024 * 1024          # beyond Starlette's 1 MB in-memory spool
    spools = []
    real = tempfile.TemporaryFile

    def spy(*a, **k):
        spools.append(k.get("dir") or tempfile.gettempdir())
        return real(*a, **k)

    monkeypatch.setattr(tempfile, "TemporaryFile", spy)
    with TestClient(app) as client:
        r = _client_upload(client, big)
        assert r.status_code == 200, r.text
        src = file_storage.get_source(r.json()["file_id"])
    assert spools and all(Path(s) == work_storage.tmp_dir() for s in spools), spools
    assert src.parent.parent == paths.work_dir() / "uploads"


def test_upload_refused_when_the_copy_would_not_fit(monkeypatch, tmp_path):
    from webapp.backend.main import app
    from webapp.backend.routes import files as files_route
    monkeypatch.setattr(file_storage, "ROOT", tmp_path / "uploads")
    tif = write_tiff(tmp_path / "in.tif", golden_image())
    # room when the request arrives (middleware), none left once it is spooled (route)
    answers = iter([10**12, 1000])
    monkeypatch.setattr(files_route.shutil, "disk_usage",
                        lambda p: SimpleNamespace(total=10**12, used=0, free=next(answers, 1000)))
    with TestClient(app) as client:
        r = _client_upload(client, tif)
        assert r.status_code == 507
        assert r.json()["detail"]["code"] == "insufficient_storage"
        assert not any((tmp_path / "uploads").iterdir())


def test_upload_disk_full_during_copy_leaves_nothing(monkeypatch, tmp_path):
    from webapp.backend.main import app
    from webapp.backend.routes import files as files_route
    monkeypatch.setattr(file_storage, "ROOT", tmp_path / "uploads")
    tif = write_tiff(tmp_path / "in.tif", golden_image())

    def full(*a, **k):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(files_route.shutil, "copyfileobj", full)
    with TestClient(app) as client:
        r = _client_upload(client, tif)
        assert r.status_code == 507 and r.json()["detail"]["code"] == "insufficient_storage"
        assert not any((tmp_path / "uploads").iterdir())


def test_worker_disk_full_is_reported_and_cleaned(monkeypatch, tmp_path):
    from webapp.backend.tests.test_pcl3gui_webapp import _run_worker
    seen = {}

    def send(job, on_progress=None, work_dir=None, control=None, **_):
        seen["dir"] = Path(work_dir)
        (Path(work_dir) / "source.pdf.part").write_bytes(b"x")
        raise OSError(errno.ENOSPC, "No space left on device")

    _fid, events, coro = _run_worker(monkeypatch, tmp_path, send, params={})
    asyncio.run(coro)
    last = events[-1]
    assert last.stage.value == "error" and last.data["code"] == "ENOSPC"
    assert "Not enough disk space" in last.message and "nothing was sent" in last.message
    assert not seen["dir"].exists()


def test_shutdown_removes_job_folders_and_restores_tempdir(monkeypatch, tmp_path):
    from webapp.backend.main import app
    monkeypatch.setattr(file_storage, "ROOT", tmp_path / "uploads")
    before = tempfile.gettempdir()
    with TestClient(app):
        leftover = work_storage.new_job_dir()
        (leftover / "source.prn").write_bytes(b"x")
        assert tempfile.gettempdir() == str(work_storage.tmp_dir())
    assert not leftover.exists()
    assert tempfile.gettempdir() == before


def test_upload_refused_before_the_body_is_spooled(monkeypatch, tmp_path):
    """The guard answers 507 from Content-Length alone: the multipart parser never runs
    (on a full disk it would fail with a bare 400)."""
    from webapp.backend.main import app
    from webapp.backend.routes import files as files_route
    monkeypatch.setattr(file_storage, "ROOT", tmp_path / "uploads")
    tif = write_tiff(tmp_path / "in.tif", golden_image())
    monkeypatch.setattr(files_route.shutil, "disk_usage",
                        lambda p: SimpleNamespace(total=10**9, used=10**9 - 1000, free=1000))
    spools = []
    real = tempfile.SpooledTemporaryFile
    monkeypatch.setattr("starlette.formparsers.SpooledTemporaryFile",
                        lambda *a, **k: spools.append(1) or real(*a, **k))
    with TestClient(app) as client:
        r = _client_upload(client, tif)
    assert r.status_code == 507 and r.json()["detail"]["code"] == "insufficient_storage"
    assert "needs about" in r.json()["detail"]["message"]
    assert spools == []


def test_backend_caps_libvips_threads(tmp_path):
    import subprocess
    import sys
    env = {k: v for k, v in os.environ.items() if k != "VIPS_CONCURRENCY"}
    env["FREEGLAZ_WORK_DIR"] = str(tmp_path / "w")
    out = subprocess.run([sys.executable, "-c", "import os, webapp.backend.main;"
                          "print(os.environ['VIPS_CONCURRENCY'])"], capture_output=True, text=True,
                         env=env, cwd=Path(__file__).resolve().parents[3], check=True).stdout.strip()
    assert out == "2"
