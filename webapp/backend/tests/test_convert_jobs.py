"""ICC conversion as a job (note 198, P7).

- the commands are the lib's, argument for argument (tiffgamut, collink, cctiff, the
  abstract link): the conversion itself is unchanged;
- fake ArgyllCMS tools (scripts that write as the real ones do, with CR, in pieces) drive
  the steps: a percentage only while collink fills the link table, never for tiffgamut,
  the gamut mapping or cctiff;
- cancellation stops the tool and its descendants, removes the partial TIFF, never
  publishes it, leaves the source untouched, and says "cancelled" only once stopped;
- failures and time-outs have a code, the raw output goes to the log only;
- jobs are isolated, the backend shutdown stops them;
- with the real tools: the job's TIFF is the synchronous route's, byte for byte, and the
  link table is the same with or without -v.
Nothing reaches a printer.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from webapp.backend.services import convert_jobs as cj
from webapp.backend.tests.test_pcl3gui import golden_image, golden_image16, write_tiff

ASSETS = Path(__file__).resolve().parents[3] / "lib" / "z9_client" / "assets"
SRGB = (ASSETS / "sRGB_IEC61966-2.1.icc").read_bytes()
ECI = (ASSETS / "eciRGB_v2.icc").read_bytes()


# --------------------------------------------------------------------------- the commands

def test_argv_are_the_lib_ones(monkeypatch, tmp_path):
    """Each command the job runs is the one the lib functions run, unchanged."""
    import subprocess
    from lib.z9_client import devicelink, tiffgamut
    from webapp.backend.services import luminance_priority
    seen = []

    class Done:
        returncode, stdout, stderr = 0, "", ""

    def fake_run(argv, **_):
        seen.append(list(argv))
        Path(argv[argv.index("-O") + 1] if "-O" in argv else argv[-1]).write_bytes(b"x")
        return Done()

    monkeypatch.setattr(subprocess, "run", fake_run)
    for mod in (devicelink, tiffgamut):
        monkeypatch.setattr(mod, "resolve_argyll_binary", lambda n: f"/bin/{n}")
    monkeypatch.setattr(luminance_priority, "resolve_argyll_binary", lambda n: f"/bin/{n}")
    s, d, t, g, link, out, emb = (tmp_path / n for n in
                                  ("s.icc", "d.icc", "in.tif", "i.gam", "l.icc", "o.tif", "p.icc"))
    tiffgamut.run_tiffgamut(s, t, g)
    assert seen[-1] == cj.tiffgamut_argv("/bin/tiffgamut", s, t, g)
    devicelink.apply_cctiff(link, t, out, embed_icc=emb, uncompressed=True)
    assert seen[-1] == cj.cctiff_argv("/bin/cctiff", link, t, out, emb)
    luminance_priority.build_link(s, d, link, b"abstract")
    lib_argv = seen[-1]
    job_argv = cj.collink_abstract_argv("/bin/collink", s, d, Path(lib_argv[6]), link)
    assert lib_argv == job_argv                  # same command; the abstract's temp path aside
    for intent in cj.NATIVE_INTENT.values():
        for gam in (None, g):
            for vc in (None, "pp", "pm"):
                devicelink.run_collink(s, d, link, intent=intent, quality="h", image_gam=gam,
                                       dest_viewcond=vc)
                assert seen[-1] == devicelink.build_collink_argv(
                    "/bin/collink", s, d, link, intent=intent, quality="h", image_gam=gam,
                    dest_viewcond=vc)


def test_names_and_command_unchanged():
    assert cj.output_name("relative", 1.0, "h", False, "default") == (
        "converted_relative_h.tif", "converted_relative.tif")
    assert cj.output_name("perceptual", 1.0, "u", True, "pp") == (
        "converted_perceptual_u_ia_pp.tif", "converted_perceptual_ia_pp.tif")
    assert cj.output_name("luminance_priority", 0.75, "h", True, "pp") == (
        "converted_luminance_priority_tau0.75_h.tif", "converted_luminance_priority_tau0.75.tif")
    assert cj.full_command("relative", 1.0, "h", True, "pm") == (
        "collink -v -qh -G <image.gam> -ir -d pm source.icc dest.icc link.icc")


def test_steps_per_intent():
    assert cj.steps_for("relative", False) == ["profiles", "link_prepare", "link_table", "apply"]
    assert cj.steps_for("perceptual", True)[1] == "image_gamut"
    assert cj.steps_for("relative_bpc", True)[1] == "abstract"          # image-aware ignored
    assert cj.steps_for("relative", False, register=True)[-1] == "register"


# --------------------------------------------------------------------------- fake tools

FAKE = textwrap.dedent('''\
    #!{python}
    import os, sys, time, subprocess
    name = os.path.basename(sys.argv[0])
    out = sys.argv[sys.argv.index("-O") + 1] if "-O" in sys.argv else sys.argv[-1]
    mode = os.environ.get("FAKE_" + name.upper(), "ok")
    pidfile = os.environ.get("FAKE_PIDS")
    if pidfile:
        with open(pidfile, "a") as f: f.write(f"{{os.getpid()}}\\n")
    def say(s):
        sys.stdout.write(s); sys.stdout.flush(); time.sleep(0.01)
    if mode == "fail":
        sys.stderr.write("Error - get xlookup object failed\\n"); sys.exit(1)
    if mode == "spawn":
        child = subprocess.Popen(["sleep", "60"])
        with open(pidfile, "a") as f: f.write(f"{{child.pid}}\\n")
    if name == "collink":
        # as through a pipe: the text up to the table filling comes in one buffered block,
        # before the gamut mapping is done; the percentages come one by one
        say("Got options\\nCreating Gamut Mapping\\nCreating link profile\\nFilling in Lut table\\n")
        if mode in ("hang", "spawn"): time.sleep(60)
        time.sleep(0.4)
        say("\\rRev cache RAM = 1 Mbytes\\n")
        for p in range(10, 101, 10): say(f"\\r{{p:3d}}%")
        say("\\nWriting ICC file '" + out + "'\\n")
        open(out, "wb").write(b"LINK")
    elif name == "cctiff":
        with open(out, "wb") as f:
            for i in range(20):
                f.write(b"\\0" * 1000); f.flush()
                if mode in ("hang", "spawn") and i == 3: time.sleep(60)
                time.sleep(0.01)
    elif name == "tiffgamut":
        say("Reading image\\n")
        open(out, "wb").write(b"GAM")
''')


@pytest.fixture
def fake_argyll(monkeypatch, tmp_path):
    d = tmp_path / "bin"
    d.mkdir()
    for n in ("collink", "cctiff", "tiffgamut"):
        p = d / n
        p.write_text(FAKE.format(python=sys.executable))
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(cj, "resolve_argyll_binary", lambda n: str(d / n))
    monkeypatch.setenv("FAKE_PIDS", str(tmp_path / "pids"))
    work = tmp_path / "work"
    (work / "tmp").mkdir(parents=True)
    monkeypatch.setattr(cj, "_tmp_parent", lambda: str(work / "tmp"))
    return tmp_path


def _source(tmp_path, bits=16):
    p = tmp_path / "files" / "source.tif"
    p.parent.mkdir(parents=True, exist_ok=True)
    write_tiff(p, golden_image16() if bits == 16 else golden_image(), ppi=300)
    return p


def _run_job(tmp_path, intent="relative", image_aware=False, **kw):
    src = _source(tmp_path)
    out = src.parent / "converted.tif"
    seen = []

    def work(control):
        cj.convert(gamut_intent=intent, tau=1.0, quality="h", image_aware=image_aware,
                   dest_viewcond="default", src_tiff=src, src_icc=SRGB, dest_icc=ECI,
                   out_tiff=out, control=control)
        return {"ok": True}

    store = cj.ConvertJobStore()
    job = store.start(cj.steps_for(intent, image_aware), work)
    orig = job.control._on_change

    def record():
        seen.append((job.control.step, job.control.fraction))
        if orig:
            orig()
    job.control._on_change = record
    return store, job, src, out, seen


def _wait(job, statuses=("done", "error", "cancelled"), timeout=20):
    t = time.monotonic() + timeout
    while job.status not in statuses and time.monotonic() < t:
        time.sleep(0.02)
    return job.status


def _pids(tmp_path):
    f = tmp_path / "pids"
    return [int(x) for x in f.read_text().split()] if f.exists() else []


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # a zombie child of ours is dead for this purpose
    try:
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except OSError:
        return False


def test_steps_and_measured_progress(fake_argyll):
    store, job, src, out, seen = _run_job(fake_argyll, image_aware=True)
    assert _wait(job) == "done", job.error
    steps = [s for s, _ in seen]
    assert steps[0] == "image_gamut" and "link_prepare" in steps and steps[-1] == "apply"
    measured = [(s, f) for s, f in seen if f is not None]
    assert measured and all(s == "link_table" for s, _ in measured)        # nowhere else
    fr = [f for _, f in measured]
    assert fr == sorted(fr) and fr[0] == 0.1 and fr[-1] == 1.0              # from the first % reached
    # the buffered "Filling in Lut table" line does not start the measured step
    i = steps.index("link_table")
    assert steps[i - 1] == "link_prepare" and seen[i][1] == 0.1
    assert out.read_bytes() == b"\0" * 20000                                # complete, renamed
    assert not list(out.parent.glob(".converting_*"))
    snap = job.snapshot()
    assert snap["status"] == "done" and snap["fraction"] is None            # apply measures nothing
    assert not list((fake_argyll / "work" / "tmp").iterdir())               # temp folder removed


@pytest.mark.parametrize("where", ["collink", "cctiff"])
@pytest.mark.parametrize("mode", ["hang", "spawn"])
def test_cancel_stops_everything_and_publishes_nothing(fake_argyll, monkeypatch, where, mode):
    monkeypatch.setenv(f"FAKE_{where.upper()}", mode)
    store, job, src, out, seen = _run_job(fake_argyll)
    before = hashlib.sha256(src.read_bytes()).hexdigest()
    target = "link_prepare" if where == "collink" else "apply"
    t = time.monotonic() + 10
    while job.control.step != target and time.monotonic() < t:
        time.sleep(0.02)
    if where == "cctiff":       # the partial TIFF is there while cctiff writes
        t = time.monotonic() + 10
        while not list(out.parent.glob(".converting_*")) and time.monotonic() < t:
            time.sleep(0.02)
        assert list(out.parent.glob(".converting_*"))
    time.sleep(0.3)
    store.cancel(job.id)
    assert job.status == "cancelling"                       # not announced before it stops
    assert _wait(job) == "cancelled"
    for pid in _pids(fake_argyll):                          # the tool and its descendants
        assert not _alive(pid), pid
    assert not out.exists() and not list(out.parent.glob(".converting_*"))
    assert hashlib.sha256(src.read_bytes()).hexdigest() == before
    assert not list((fake_argyll / "work" / "tmp").iterdir())


@pytest.mark.parametrize("tool,code", [("collink", "collink_failed"), ("cctiff", "cctiff_failed"),
                                       ("tiffgamut", "tiffgamut_failed")])
def test_failures_have_a_code_and_keep_the_raw_output_out(fake_argyll, monkeypatch, caplog,
                                                          tool, code):
    monkeypatch.setenv(f"FAKE_{tool.upper()}", "fail")
    store, job, src, out, _ = _run_job(fake_argyll, image_aware=True)
    assert _wait(job) == "error"
    assert job.error["code"] == code
    assert "xlookup" not in repr(job.error)                  # the raw output: log only
    assert "xlookup" in caplog.text
    assert not out.exists() and not list(out.parent.glob(".converting_*"))


def test_timeout_is_a_failure_and_stops_the_tool(fake_argyll, monkeypatch):
    monkeypatch.setenv("FAKE_COLLINK", "hang")
    monkeypatch.setattr(cj, "TOOL_TIMEOUT_S", 0.5)
    monkeypatch.setattr(cj.run_tool, "__kwdefaults__", {"on_text": None, "timeout": 0.5})
    store, job, *_ = _run_job(fake_argyll)
    assert _wait(job) == "error" and job.error["code"] == "collink_failed"
    assert job.error["params"].get("timed_out") is True
    for pid in _pids(fake_argyll):
        assert not _alive(pid)


def test_disk_full_is_said_before_writing(fake_argyll, monkeypatch):
    class Usage:
        free = 1000
    monkeypatch.setattr(cj.shutil, "disk_usage", lambda _p: Usage())
    store, job, src, out, _ = _run_job(fake_argyll)
    assert _wait(job) == "error" and job.error["code"] == "disk_insufficient"
    assert job.error["params"]["need_bytes"] > 0 and not out.exists()


def test_jobs_are_isolated_and_shutdown_stops_them(fake_argyll, monkeypatch):
    a = _run_job(fake_argyll / "a")
    b = _run_job(fake_argyll / "b")
    assert _wait(a[1]) == "done" and _wait(b[1]) == "done"
    assert a[3].exists() and b[3].exists() and a[3] != b[3]
    monkeypatch.setenv("FAKE_COLLINK", "hang")
    store, job, *_ = _run_job(fake_argyll / "c")
    t = time.monotonic() + 10
    while job.control.step != "link_prepare" and time.monotonic() < t:
        time.sleep(0.02)
    store.cancel_all(wait_s=10)
    assert job.status == "cancelled"


# --------------------------------------------------------------------------- routes

def _client(monkeypatch, tmp_path, resident=ECI):
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from webapp.backend.main import app
    from webapp.backend.routes.status import get_z9
    from webapp.backend.services import file_storage
    from webapp.backend.tests.test_pcl3gui_webapp import _fake_z9
    monkeypatch.setattr("webapp.backend.services.file_storage.ROOT", tmp_path / "storage")
    fid, d = file_storage.new_storage()
    write_tiff(d / "source.tif", golden_image16(), ppi=300, iccprofile=SRGB)
    file_storage.save_original_name(d, "Portrait été.tif")
    app.state.capabilities_cache = {}
    z9 = _fake_z9()
    # the loaded paper's resident: a real output-capable profile (the fake printer's sRGB
    # made with PIL is not one collink accepts)
    z9.soap = SimpleNamespace(get_profile=lambda *a, **k: {"outcome": "OK", "icc_bytes": resident})
    app.dependency_overrides[get_z9] = lambda: z9
    return TestClient(app), fid, app


def _poll(c, job_id, timeout=60):
    t = time.monotonic() + timeout
    while time.monotonic() < t:
        s = c.get(f"/api/convert/jobs/{job_id}").json()
        if s["status"] in ("done", "error", "cancelled"):
            return s
        time.sleep(0.05)
    raise AssertionError("job did not end")


def test_job_route_with_fake_tools(fake_argyll, monkeypatch):
    c, fid, app = _client(monkeypatch, fake_argyll)
    try:
        r = c.post("/api/convert/jobs", json={"file_id": fid, "gloss_enhancer": "OFF"})
        assert r.status_code == 202, r.text
        s = r.json()
        assert s["steps"] == ["profiles", "link_prepare", "link_table", "apply", "register"]
        s = _poll(c, s["job_id"])
        assert s["status"] == "done", s
        assert not any("/" in str(v) for v in (s["result"] or {}).values())   # no server path
        f = c.get(f"/api/convert/jobs/{s['job_id']}/file")
        assert f.status_code == 200
        assert "Portrait%20%C3%A9t%C3%A9_relative.tif" in f.headers["content-disposition"]
        # checks that need no printer answer at once, with the same codes as before
        r = c.post("/api/convert/jobs", json={"file_id": fid, "gloss_enhancer": "OFF",
                                              "gamut_intent": "bogus"})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_gamut_intent"
        assert c.get("/api/convert/jobs/nope").status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_job_route_cancel(fake_argyll, monkeypatch):
    monkeypatch.setenv("FAKE_COLLINK", "hang")
    c, fid, app = _client(monkeypatch, fake_argyll)
    try:
        s = c.post("/api/convert/jobs", json={"file_id": fid, "gloss_enhancer": "OFF"}).json()
        t = time.monotonic() + 10
        while c.get(f"/api/convert/jobs/{s['job_id']}").json()["step"] != "link_prepare":
            assert time.monotonic() < t
            time.sleep(0.05)
        r = c.post(f"/api/convert/jobs/{s['job_id']}/cancel")
        assert r.status_code == 202 and r.json()["status"] in ("cancelling", "cancelled")
        assert _poll(c, s["job_id"])["status"] == "cancelled"
        assert c.get(f"/api/convert/jobs/{s['job_id']}/file").status_code == 409
    finally:
        app.dependency_overrides.clear()


# --------------------------------------------------------------------------- real tools

def _real_argyll():
    return all(shutil.which(n) for n in ("collink", "cctiff", "tiffgamut"))


@pytest.mark.skipif(not _real_argyll(), reason="ArgyllCMS not installed")
@pytest.mark.parametrize("intent,image_aware", [("relative", False), ("perceptual", True)])
def test_job_tiff_is_the_synchronous_one(monkeypatch, tmp_path, intent, image_aware):
    """The job and POST /api/convert give the same device TIFF, byte for byte."""
    c, fid, app = _client(monkeypatch, tmp_path)
    body = {"file_id": fid, "gloss_enhancer": "OFF", "gamut_intent": intent,
            "image_aware": image_aware, "quality": "l"}
    try:
        sync = c.post("/api/convert", json=body)
        assert sync.status_code == 200, sync.text
        s = _poll(c, c.post("/api/convert/jobs", json=body).json()["job_id"], timeout=300)
        assert s["status"] == "done", s
        job = c.get(f"/api/convert/jobs/{s['job_id']}/file").content
    finally:
        app.dependency_overrides.clear()
    assert hashlib.sha256(job).hexdigest() == hashlib.sha256(sync.content).hexdigest()


@pytest.mark.skipif(not _real_argyll(), reason="ArgyllCMS not installed")
def test_link_table_identical_with_and_without_v(tmp_path):
    """-v is verbosity only: the colour table of the link (A2B0) is the same; only the
    header date and the description (the output file name) differ between runs."""
    import struct
    import subprocess
    from lib.z9_client import devicelink
    s, d = tmp_path / "s.icc", tmp_path / "d.icc"
    s.write_bytes(devicelink.normalize_icc_for_argyll(SRGB))
    d.write_bytes(devicelink.normalize_icc_for_argyll(ECI))

    def a2b0(path):
        b = path.read_bytes()
        for i in range(struct.unpack(">I", b[128:132])[0]):
            sig, off, sz = struct.unpack(">4sII", b[132 + 12 * i:144 + 12 * i])
            if sig == b"A2B0":
                return b[off:off + sz]
    out = {}
    for v in ("-v", None):
        link = tmp_path / f"link{v or ''}.icc"
        argv = devicelink.build_collink_argv("collink", s, d, link, intent="r", quality="l")
        if v is None:
            argv = [a for a in argv if a != "-v"]
        subprocess.run(argv, check=True, capture_output=True)
        out[v] = a2b0(link)
    assert out["-v"] and out["-v"] == out[None]


# --------------------------------------------------------------------------- hand-off (P8)

def _storage_dirs(tmp_path):
    root = tmp_path / "storage"
    return sorted(p.name for p in root.iterdir()) if root.exists() else []


def test_converted_file_is_stored_with_its_name_and_provenance(fake_argyll, monkeypatch):
    """The server stores the converted TIFF as a file of its own, under the original
    document's name, with where it comes from; the source stays as it was."""
    from webapp.backend.services import file_storage
    c, fid, app = _client(monkeypatch, fake_argyll)
    src = file_storage.get_source(fid)
    before = hashlib.sha256(src.read_bytes()).hexdigest()
    try:
        s = c.post("/api/convert/jobs", json={"file_id": fid, "gloss_enhancer": "OFF",
                                              "image_aware": True}).json()
        assert s["steps"][-1] == "register"
        s = _poll(c, s["job_id"])
        assert s["status"] == "done", s
        res = s["result"]
        assert res["file_id"] != fid and res["name"] == "Portrait été.tif"
        assert res["download_name"] == "Portrait été_relative_ia.tif"
        prov = res["provenance"]
        assert prov["source"] == {"file_id": fid, "name": "Portrait été.tif"}
        assert (prov["gamut_intent"], prov["image_aware"], prov["gloss_enhancer"]) == ("relative", True, "OFF")
        assert prov["paper"]["id"] and prov["technical_name"] == "converted_relative_h_ia.tif"
        assert "/" not in repr({k: v for k, v in res.items() if k != "provenance"})
        # the fake cctiff writes no image: a real device TIFF in its place for the inspection
        write_tiff(file_storage.get_source(res["file_id"]), golden_image16(), ppi=300, iccprofile=ECI)
        info = c.get(f"/api/files/{res['file_id']}/info").json()
        assert info["provenance"] == prov and info["is_printable"] is True
        assert file_storage.get_original_name(res["file_id"]) == "Portrait été.tif"
        f = c.get(f"/api/convert/jobs/{s['job_id']}/file")
        assert "Portrait" in f.headers["content-disposition"]
    finally:
        app.dependency_overrides.clear()
    assert hashlib.sha256(src.read_bytes()).hexdigest() == before
    assert sorted(p.name for p in src.parent.iterdir()) == [".original_name", "source.tif"]


@pytest.mark.parametrize("mode", ["fail", "hang"])
def test_a_conversion_that_does_not_complete_leaves_no_file(fake_argyll, monkeypatch, mode):
    monkeypatch.setenv("FAKE_CCTIFF", mode)
    c, fid, app = _client(monkeypatch, fake_argyll)
    dirs = _storage_dirs(fake_argyll)
    try:
        s = c.post("/api/convert/jobs", json={"file_id": fid, "gloss_enhancer": "OFF"}).json()
        if mode == "hang":
            t = time.monotonic() + 10
            while c.get(f"/api/convert/jobs/{s['job_id']}").json()["step"] != "apply":
                assert time.monotonic() < t
                time.sleep(0.05)
            time.sleep(0.2)
            c.post(f"/api/convert/jobs/{s['job_id']}/cancel")
        s = _poll(c, s["job_id"])
        assert s["status"] == ("error" if mode == "fail" else "cancelled")
        assert s["result"] is None
    finally:
        app.dependency_overrides.clear()
    assert _storage_dirs(fake_argyll) == dirs          # the new file's folder is gone


@pytest.mark.parametrize("pdl", ["PDF", "PCL3GUI"])
def test_print_after_conversion_names_the_original_document(fake_argyll, monkeypatch, pdl):
    """Both print paths take the converted file as it is (no new conversion) and name the
    job after the original document, in the usual PJL format."""
    import asyncio
    from lib.z9_client.printing import pjl_job_identity
    from webapp.backend.models import PrintParams
    from webapp.backend.services.print_worker import run_real_job
    from webapp.backend.tests.test_pcl3gui_webapp import _fake_z9
    c, fid, app = _client(monkeypatch, fake_argyll)
    try:
        s = _poll(c, c.post("/api/convert/jobs", json={"file_id": fid, "gloss_enhancer": "OFF"})
                  .json()["job_id"])
    finally:
        app.dependency_overrides.clear()
    new_id = s["result"]["file_id"]
    # the fake tools write no image: put a real device TIFF in its place for the print
    from webapp.backend.services import file_storage
    write_tiff(file_storage.get_source(new_id), golden_image16(), ppi=300, iccprofile=ECI)
    monkeypatch.setenv("FREEGLAZ_WORK_DIR", str(fake_argyll / "work"))
    seen = {}

    def send(job, on_progress=None, **_):
        seen.update(name=job.source_filename, pdl=job.pdl, path=job.tiff_path)
        on_progress("done", {})

    events = []
    asyncio.run(run_real_job(new_id, PrintParams(pdl=pdl), sink=events.append,
                             z9=_fake_z9(send=send), capabilities_cache={}))
    assert events[-1].stage.value == "done", events[-1]
    assert seen["name"] == "Portrait été.tif" and seen["pdl"] == pdl
    assert seen["path"] == file_storage.get_source(new_id)
    ident = pjl_job_identity(SimpleNamespace(source_filename=seen["name"], username="u",
                                             tiff_path=None, pdf_path=None))
    assert ident["job_filename"] == "Portrait t.tif"           # PJL-safe, as for any upload


@pytest.mark.parametrize("name,pjl", [
    ('Tirage "final"\r\n@PJL ENTER LANGUAGE=PCL.tif', "Tirage _final____PJL ENTER LANGUAGE_PCL.tif"),
    ("Été à Ouessant — n°3.tif", "t Ouessant n3.tif"),
    ("x" * 300 + ".tif", "x" * 60),
    ("../../etc/passwd", ".._.._etc_passwd"),
])
def test_pjl_job_name_stays_protected(name, pjl):
    """Unicode, quotes, line breaks, long names: the PJL field keeps its whitelist and
    length; the interface keeps the full name."""
    from lib.z9_client.printing import pjl_job_identity
    ident = pjl_job_identity(SimpleNamespace(source_filename=name, username="u",
                                             tiff_path=None, pdf_path=None))
    assert ident["job_filename"] == pjl
    assert '"' not in ident["job_filename"] and "\n" not in ident["job_filename"]


@pytest.mark.parametrize("pdl", ["PDF", "PCL3GUI"])
def test_paper_change_after_conversion_gets_the_icc_warning(monkeypatch, tmp_path, pdl):
    """A converted file carries the profile of the paper it was converted for: the same
    paper matches; another paper gets the one profile warning, on both print paths."""
    from webapp.backend.services import file_storage
    from webapp.backend.tests.test_pcl3gui_webapp import _srgb_icc
    for resident, match, warnings in ((ECI, "match", []), (_srgb_icc(), "mismatch", ["icc_mismatch"])):
        c, fid, app = _client(monkeypatch, tmp_path / match, resident=resident)
        # what the conversion writes: device values tagged with the converted-for paper's profile
        write_tiff(file_storage.get_source(fid), golden_image16(), ppi=300, iccprofile=ECI)
        app.state.paper_icc_cache = {}
        app.state.printmodes_cache = {}
        try:
            d = c.post("/api/print/preview", json={"file_id": fid, "params": {"pdl": pdl}}).json()
        finally:
            app.dependency_overrides.clear()
        assert d["icc_match"] == match and d["can_print"] is True
        assert [m["code"] for m in d["messages"] if m["level"] == "warning"] == warnings


# --------------------------------------------------------------------------- Gloss Enhancer

def _ge_client(monkeypatch, tmp_path, capable, residents):
    """A client whose paper is Gloss Enhancer-capable or not, with one resident per GE
    state; every profile read is recorded."""
    from types import SimpleNamespace
    c, fid, app = _client(monkeypatch, tmp_path)
    z9 = app.dependency_overrides[__import__("webapp.backend.routes.status",
                                             fromlist=["get_z9"]).get_z9]()
    reads = []

    def get_profile(medium_id=None, gloss_enhancer="FULLPAGE", color_space="PRINTER_RGB", **_):
        reads.append((gloss_enhancer, color_space))
        return {"outcome": "OK", "icc_bytes": residents[gloss_enhancer]}
    z9.soap = SimpleNamespace(get_profile=get_profile)
    z9.paper.capabilities = lambda _ref: {"supports_gloss_enhancer": capable}
    app.state.capabilities_cache = {}
    app.state.paper_icc_cache = {}
    app.state.printmodes_cache = {}
    return c, fid, app, reads


def test_conversion_gloss_enhancer_follows_the_paper(fake_argyll, monkeypatch):
    """The resident targeted is the one of the GE state asked for, on a capable paper; on a
    paper without the Gloss Enhancer, GE ON is refused (print sends OFF there), never
    converted toward another slot. The provenance records the state converted for."""
    from webapp.backend.tests.test_pcl3gui_webapp import _srgb_icc
    residents = {"FULLPAGE": ECI, "OFF": ECI}
    c, fid, app, reads = _ge_client(monkeypatch, fake_argyll / "capable", True, residents)
    try:
        s = _poll(c, c.post("/api/convert/jobs", json={"file_id": fid, "gloss_enhancer": "FULLPAGE"})
                  .json()["job_id"])
        assert s["status"] == "done", s
        assert s["result"]["provenance"]["gloss_enhancer"] == "FULLPAGE"
        assert reads == [("FULLPAGE", "PRINTER_RGB")]
    finally:
        app.dependency_overrides.clear()
    c, fid, app, reads = _ge_client(monkeypatch, fake_argyll / "matte", False, residents)
    try:
        dirs = _storage_dirs(fake_argyll / "matte")
        s = _poll(c, c.post("/api/convert/jobs", json={"file_id": fid, "gloss_enhancer": "FULLPAGE"})
                  .json()["job_id"])
        assert s["status"] == "error" and s["error"]["code"] == "gloss_not_supported", s
        assert reads == []                    # refused before any profile read or Argyll call
        assert _storage_dirs(fake_argyll / "matte") == dirs        # and nothing left behind
        s = _poll(c, c.post("/api/convert/jobs", json={"file_id": fid, "gloss_enhancer": "OFF"})
                  .json()["job_id"])
        assert s["status"] == "done" and s["result"]["provenance"]["gloss_enhancer"] == "OFF"
        assert reads == [("OFF", "PRINTER_RGB")]
    finally:
        app.dependency_overrides.clear()
    assert _srgb_icc()                         # the other resident of the next test exists


def test_conversion_gloss_capability_unread_is_not_an_incompatibility(fake_argyll, monkeypatch):
    """The paper's capability cannot be read (getMediumList fails): GE ON is refused as
    unverified, never as "does not support"; nothing read, nothing left. GE OFF converts.
    Once the printer answers again (after the retry delay), GE ON converts: the failure was
    not remembered as the paper's capability (note 198 §14.7)."""
    import json
    from lib.z9_client.exceptions import Z9Error
    from webapp.backend.routes import status as status_routes
    residents = {"FULLPAGE": ECI, "OFF": ECI}
    c, fid, app, reads = _ge_client(monkeypatch, fake_argyll / "unread", True, residents)
    z9 = app.dependency_overrides[status_routes.get_z9]()
    answers = {"fail": True}

    def capabilities(_ref):
        if answers["fail"]:
            raise Z9Error("getMediumList failed (test)")
        return {"supports_gloss_enhancer": True}
    z9.paper.capabilities = capabilities
    try:
        dirs = _storage_dirs(fake_argyll / "unread")
        s = _poll(c, c.post("/api/convert/jobs", json={"file_id": fid, "gloss_enhancer": "FULLPAGE"})
                  .json()["job_id"])
        assert s["status"] == "error" and s["error"]["code"] == "gloss_unverified", s
        assert "does not support" not in json.dumps(s["error"])
        assert reads == [] and _storage_dirs(fake_argyll / "unread") == dirs
        s = _poll(c, c.post("/api/convert/jobs", json={"file_id": fid, "gloss_enhancer": "OFF"})
                  .json()["job_id"])
        assert s["status"] == "done" and s["result"]["provenance"]["gloss_enhancer"] == "OFF"
        answers["fail"] = False
        monkeypatch.setattr(status_routes, "CAPS_RETRY_AFTER_S", 0.0)
        s = _poll(c, c.post("/api/convert/jobs", json={"file_id": fid, "gloss_enhancer": "FULLPAGE"})
                  .json()["job_id"])
        assert s["status"] == "done" and s["result"]["provenance"]["gloss_enhancer"] == "FULLPAGE", s
        assert reads == [("OFF", "PRINTER_RGB"), ("FULLPAGE", "PRINTER_RGB")]
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize("pdl", ["PDF", "PCL3GUI"])
def test_print_compares_with_the_resident_of_its_gloss_enhancer(monkeypatch, tmp_path, pdl):
    """Distinct GE ON and GE OFF residents: a file converted for one matches when printed
    with the same Gloss Enhancer and gets the one profile warning with the other, on both
    print paths. The comparison is the colour tables', never the names alone."""
    from webapp.backend.services import file_storage
    from webapp.backend.tests.test_pcl3gui_webapp import _srgb_icc
    residents = {"FULLPAGE": ECI, "OFF": _srgb_icc()}
    c, fid, app, reads = _ge_client(monkeypatch, tmp_path, True, residents)
    write_tiff(file_storage.get_source(fid), golden_image16(), ppi=300, iccprofile=ECI)
    try:
        out = {}
        for ge in ("FULLPAGE", "OFF"):
            app.state.paper_icc_cache = {}
            out[ge] = c.post("/api/print/preview", json={
                "file_id": fid, "params": {"pdl": pdl, "gloss_enhancer": ge}}).json()
    finally:
        app.dependency_overrides.clear()
    assert out["FULLPAGE"]["icc_match"] == "match" and out["OFF"]["icc_match"] == "mismatch"
    assert [m["code"] for m in out["FULLPAGE"]["messages"] if m["level"] == "warning"] == []
    assert [m["code"] for m in out["OFF"]["messages"] if m["level"] == "warning"] == ["icc_mismatch"]
    assert ("FULLPAGE", "PRINTER_RGB") in reads and ("OFF", "PRINTER_RGB") in reads
