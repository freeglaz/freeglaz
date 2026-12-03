"""Gloss Enhancer guard (O1, note 198 §14): the Gloss Enhancer also chooses the resident
profile the values are read with, so it is never changed behind the user's back.

GE ON is sent only to a paper the printer confirms capable. A confirmed incompatibility
(``gloss_unsupported``) or a capability that cannot be read (``gloss_unverified``; a failed
read is no proof of incompatibility) refuses the job before anything is built or sent, on
both print paths and for every caller (photo, chart, CLI). GE OFF needs no capability. The
caller resolves the GE once, before reading the resident; the guard of ``send`` does not ask
again for a confirmed job."""
import functools
import hashlib
import io

import pytest

from lib.z9_client.client import Z9Client
from lib.z9_client.exceptions import Z9Error, Z9GlossEnhancerError
from lib.z9_client.printing import PrintJob, PrintOps, PrintResult, gloss_refusal


# ─── Pure decision function ─────────────────────────────────────────


@pytest.mark.parametrize("requested,capable,code", [
    ("FULLPAGE", False, "gloss_unsupported"),   # confirmed incompatibility → refused
    ("FULLPAGE", None,  "gloss_unverified"),    # unknown / failed read → refused, not "unsupported"
    ("FULLPAGE", True,  None),                  # confirmed capable → as asked
    ("OFF",      False, None),                  # GE not asked → nothing to check
    ("OFF",      None,  None),
    ("OFF",      True,  None),
])
def test_gloss_refusal(requested, capable, code):
    r = gloss_refusal(requested, capable)
    assert (r[0] if r else None) == code
    if r:
        assert "not sent" in r[1] and "Gloss Enhancer" in r[1]


# ─── Capability lookup (firmware caps → True/False/None) ────────────


class _FakePaper:
    def __init__(self, caps):
        self._caps = caps
        self.calls = 0

    def capabilities(self, paper_id):
        self.calls += 1
        if isinstance(self._caps, Exception):
            raise self._caps
        return self._caps


def _ops_with_caps(caps):
    client = Z9Client.__new__(Z9Client)
    client.host = "127.0.0.1"
    client.admin_pwd = None
    client.paper = _FakePaper(caps)
    return PrintOps(client)


@pytest.mark.parametrize("caps,expected", [
    ({"supports_gloss_enhancer": False}, False),
    ({"supports_gloss_enhancer": True},  True),
    ({"supports_gloss_enhancer": None},  None),
    ({}, None),                                   # key absent → unknown
])
def test_gloss_enhancer_capable_lookup(caps, expected):
    assert _ops_with_caps(caps)._gloss_enhancer_capable("MID") is expected


def test_gloss_enhancer_capable_failed_read_is_unknown(caplog):
    ops = _ops_with_caps(Z9Error("SOAP cannot reach the printer: boom"))
    assert ops._gloss_enhancer_capable("MID") is None          # unknown, not False
    assert "boom" in caplog.text                                # the raw error stays in the log


# ─── The guard: refuses, never changes the Gloss Enhancer ───────────


def _job(gloss):
    return PrintJob(paper_id="MID", paper_name="Photo Lustre", gloss=gloss)


@pytest.mark.parametrize("caps,code", [
    ({"supports_gloss_enhancer": False}, "gloss_unsupported"),
    ({"supports_gloss_enhancer": None}, "gloss_unverified"),
    ({}, "gloss_unverified"),
    (Z9Error("getMediumList failed"), "gloss_unverified"),
])
def test_guard_refuses_ge_on_when_not_confirmed(caps, code):
    ops = _ops_with_caps(caps)
    job, result = _job("FULLPAGE"), PrintResult()
    with pytest.raises(Z9GlossEnhancerError) as e:
        ops._apply_gloss_guard(job, result)
    assert e.value.code == code and e.value.paper_id == "MID"
    assert job.gloss == "FULLPAGE" and job.gloss_confirmed_for is None   # never changed
    assert result.warnings == []


def test_guard_keeps_ge_on_when_confirmed_and_asks_once():
    ops = _ops_with_caps({"supports_gloss_enhancer": True})
    job, result = _job("FULLPAGE"), PrintResult()
    ops.confirm_gloss_enhancer(job)                  # the caller, before reading the resident
    assert job.gloss == "FULLPAGE" and job.gloss_confirmed_for == "MID"
    ops._client.paper._caps = Z9Error("getMediumList failed")    # a later failure ...
    ops._apply_gloss_guard(job, result)               # ... is not asked: the context stands
    assert ops._client.paper.calls == 1 and job.gloss == "FULLPAGE" and result.warnings == []


def test_confirmation_is_for_its_paper():
    ops = _ops_with_caps({"supports_gloss_enhancer": True})
    job = _job("FULLPAGE")
    ops.confirm_gloss_enhancer(job)
    job.paper_id = "OTHER"                            # another paper: asked again
    ops._client.paper._caps = {"supports_gloss_enhancer": False}
    with pytest.raises(Z9GlossEnhancerError):
        ops.confirm_gloss_enhancer(job)


@pytest.mark.parametrize("caps", [Z9Error("getMediumList failed"), {"supports_gloss_enhancer": False}, {}])
def test_ge_off_needs_no_capability(caps):
    ops = _ops_with_caps(caps)
    job, result = _job("OFF"), PrintResult()
    ops._apply_gloss_guard(job, result)
    assert job.gloss == "OFF" and ops._client.paper.calls == 0 and result.warnings == []


# ─── send(): refused before anything is built or sent, both print paths ─────


def _real_ops(caps):
    ops = Z9Client("127.0.0.1").print
    ops._client.paper = _FakePaper(caps)
    return ops


@pytest.mark.parametrize("pdl", ["PDF", "PCL3GUI"])
@pytest.mark.parametrize("caps,code", [(Z9Error("getMediumList failed"), "gloss_unverified"),
                                       ({"supports_gloss_enhancer": False}, "gloss_unsupported")])
def test_send_refuses_before_building_anything(tmp_path, pdl, caps, code):
    """The defect of note 198 §14.1: the GE ON resident read, then the capability read fails.
    Before: the PJL went OFF with the GE ON resident embedded. Now: refused, nothing written,
    nothing sent, the job's Gloss Enhancer unchanged."""
    from webapp.backend.tests.test_print_cancel import _pdf_job
    job = _pdf_job(tmp_path)                           # GE ON, the GE ON resident embedded
    job.pdl = pdl
    ops = _real_ops(caps)
    sent = []
    ops.send_raw = lambda *a, **k: sent.append(a) or 0
    stages = []
    work = tmp_path / "work"
    with pytest.raises(Z9GlossEnhancerError) as e:
        ops.send(job, work_dir=work, on_progress=lambda s, d: stages.append(s))
    assert e.value.code == code
    assert stages == ["validate"] and sent == []
    assert not work.exists() or not any(work.iterdir())
    assert job.gloss == "FULLPAGE"


def _pdf_icc_md5s(data: bytes) -> set:
    import pikepdf
    i, j = data.index(b"%PDF-"), data.rindex(b"%%EOF") + 5
    out = set()
    with pikepdf.open(io.BytesIO(data[i:j])) as doc:
        for obj in doc.objects:
            if isinstance(obj, pikepdf.Stream):
                raw = obj.read_bytes()
                if len(raw) > 128 and raw[36:40] == b"acsp":
                    out.add(hashlib.md5(raw).hexdigest())
    return out


@pytest.mark.parametrize("pdl", ["PDF", "PCL3GUI"])
@pytest.mark.parametrize("gloss,caps", [("FULLPAGE", {"supports_gloss_enhancer": True}),
                                        ("OFF", Z9Error("getMediumList failed"))])
def test_send_keeps_the_context(tmp_path, pdl, gloss, caps):
    """GE ON confirmed, or GE OFF whatever the capability read: built and sent with the
    Gloss Enhancer asked; on the PDF path, the resident it was given is the only profile."""
    from webapp.backend.tests.test_pcl3gui import _Sink
    from webapp.backend.tests.test_print_cancel import _pdf_job
    sink = _Sink()
    job = _pdf_job(tmp_path)
    job.pdl, job.gloss = pdl, gloss
    ops = _real_ops(caps)
    ops.send_raw = functools.partial(ops.send_raw, port=sink.port)
    res = ops.send(job, work_dir=tmp_path / "work")
    sink.thread.join(10)
    data = bytes(sink.data)
    assert res.sent and f"@PJL SET GLOSSENHANCER = {gloss}".encode() in data.split(b"ENTER LANGUAGE")[0]
    if pdl == "PDF":
        assert _pdf_icc_md5s(data) == {hashlib.md5(job.icc_override).hexdigest()}
    else:
        assert b"%PDF-" not in data                    # a raster: no profile embedded in it


# ─── The print worker: resolved before the resident, a coded refusal, nothing left ───


def _run(monkeypatch, tmp_path, *, gloss, pdl, caps):
    import asyncio
    from webapp.backend.models import PrintParams
    from webapp.backend.services.print_worker import run_real_job
    from webapp.backend.tests.test_pcl3gui_webapp import _fake_z9, _upload_600ppi
    monkeypatch.setattr("webapp.backend.services.file_storage.ROOT", tmp_path / "storage")
    monkeypatch.setenv("FREEGLAZ_WORK_DIR", str(tmp_path / "work"))
    fid = _upload_600ppi(tmp_path)
    seen = {}

    def send(job, on_progress=None, work_dir=None, control=None, **_):
        seen.update(gloss=job.gloss, confirmed=job.gloss_confirmed_for, icc=job.icc_override)
    z9 = _fake_z9(send=send)
    reads = []
    real_get = z9.soap.get_profile
    z9.soap.get_profile = lambda *a, **k: reads.append(k.get("gloss_enhancer")) or real_get(*a, **k)

    def capabilities(_ref):
        if isinstance(caps, Exception):
            raise caps
        return caps
    z9.paper.capabilities = capabilities
    events = []
    asyncio.run(run_real_job(fid, PrintParams(gloss_enhancer=gloss, pdl=pdl), sink=events.append,
                             z9=z9, capabilities_cache={}))
    return events, seen, reads


@pytest.mark.parametrize("pdl", ["PDF", "PCL3GUI"])
@pytest.mark.parametrize("caps,code", [(Z9Error("getMediumList failed"), "gloss_unverified"),
                                       ({"supports_gloss_enhancer": False}, "gloss_unsupported")])
def test_worker_refuses_ge_on_not_confirmed(monkeypatch, tmp_path, pdl, caps, code):
    events, seen, reads = _run(monkeypatch, tmp_path, gloss="FULLPAGE", pdl=pdl, caps=caps)
    last = events[-1]
    assert last.stage.value == "error" and last.data["message_code"] == code
    assert last.data["code"] == "Z9GlossEnhancerError" and "not sent" in last.message
    assert seen == {} and reads == []              # nothing sent, the resident not even read
    jobs = tmp_path / "work" / "jobs"
    assert not jobs.exists() or not any(jobs.iterdir())
    assert not any(e.stage.value == "done" for e in events)


@pytest.mark.parametrize("pdl", ["PDF", "PCL3GUI"])
def test_worker_ge_on_confirmed_and_ge_off_without_capability(monkeypatch, tmp_path, pdl):
    events, seen, reads = _run(monkeypatch, tmp_path, gloss="FULLPAGE", pdl=pdl,
                               caps={"supports_gloss_enhancer": True})
    assert seen["gloss"] == "FULLPAGE" and seen["confirmed"] and reads == ["FULLPAGE"]
    events, seen, reads = _run(monkeypatch, tmp_path / "off", gloss="OFF", pdl=pdl,
                               caps=Z9Error("getMediumList failed"))
    assert seen["gloss"] == "OFF" and reads == ["OFF"]
    assert events[-1].stage.value != "error"
