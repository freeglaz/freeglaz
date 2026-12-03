"""``freeglaz print``: the Gloss Enhancer of the command line (note 198 §14.7).

The GE also chooses the resident profile the values are printed with, so it is decided once,
before that resident is read, and never changed afterwards:

- no ``--gloss``: FULLPAGE on a paper the printer confirms capable; OFF on a paper it confirms
  not capable, said; refused when the capability cannot be read (a failed read is no proof of
  an incompatibility);
- explicit ``--gloss FULLPAGE``: printed on a confirmed paper only, refused otherwise;
- explicit ``--gloss OFF``: printed, no capability needed.

Every job sent goes through the real PrintOps to a local sink: the PJL value and the one profile
embedded in the PDF are those of the Gloss Enhancer printed. Every refusal: no resident read,
no connection to the port, exit code 1, a message that names the cause and the way out.
The CLI has one print engine (PDF); the PCL3GUI path is guarded the same way by the library
(test_gloss_guard.py).
"""
import functools
import hashlib
import importlib.util
import io
import sys
from argparse import Namespace
from importlib.machinery import SourceFileLoader
from pathlib import Path

import numpy as np
import pytest
import tifffile

from lib.z9_client.client import Z9Client
from lib.z9_client.exceptions import Z9Error
from webapp.backend.tests.test_pcl3gui import _Sink
from webapp.backend.tests.test_print_cancel import _srgb_icc

_SCRIPT = Path(__file__).resolve().parents[3] / "freeglaz"
_FIX = Path(__file__).resolve().parent / "fixtures"
RESIDENT = {"FULLPAGE": (_FIX / "synthetic_test_resident_A.icc").read_bytes(),
            "OFF": (_FIX / "synthetic_test_resident_B.icc").read_bytes()}
PAPER = "0123456789ABCDEF0123456789ABCDEF"
CONFIRMED, NOT_CAPABLE = {"supports_gloss_enhancer": True}, {"supports_gloss_enhancer": False}
UNKNOWN, READ_FAILS = {"supports_gloss_enhancer": None}, Z9Error("getMediumList failed (test)")


@pytest.fixture(scope="module")
def cli():
    loader = SourceFileLoader("freeglaz_cli_print_gloss", str(_SCRIPT))
    spec = importlib.util.spec_from_loader("freeglaz_cli_print_gloss", loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["freeglaz_cli_print_gloss"] = mod
    loader.exec_module(mod)
    return mod


class _Paper:
    def __init__(self, caps):
        self.caps, self.calls = caps, 0

    def capabilities(self, _ref):
        self.calls += 1
        if isinstance(self.caps, Exception):
            raise self.caps
        return self.caps


class _Soap:
    def __init__(self):
        self.reads = []

    def get_profile(self, medium_id, gloss_enhancer="FULLPAGE", color_space="PRINTER_RGB", **_):
        self.reads.append(gloss_enhancer)
        return {"icc_bytes": RESIDENT[gloss_enhancer]}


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


def _run(cli, monkeypatch, tmp_path, *, gloss, caps):
    """``freeglaz print photo.tif [--gloss …] --yes`` against a fake printer and a local sink."""
    tif = tmp_path / "photo.tif"
    icc = _srgb_icc()
    y, x = np.mgrid[0:300, 0:400]
    tifffile.imwrite(tif, np.stack([x % 256, y % 256, (x + y) % 256], -1).astype(np.uint8),
                     photometric="rgb", resolution=(300, 300), resolutionunit="INCH",
                     extratags=[(34675, "B", len(icc), icc, True)])
    client = Z9Client("127.0.0.1")
    client.paper, client.soap = _Paper(caps), _Soap()
    sink = _Sink()
    client.print.send_raw = functools.partial(client.print.send_raw, port=sink.port)
    monkeypatch.setattr(cli, "_resolve_print_paper",
                        lambda *_a, **_k: (PAPER, "Test paper", 210.0, 297.0, "MANUALFEED"))
    args = Namespace(source=str(tif), paper="loaded", sheet_width=None, sheet_height=None,
                     mediasource="AUTO", image_width=None, image_height=None, offset_x=None,
                     offset_y=None, gloss=gloss, quality="HIGH", rendermode="COLOR",
                     max_detail="OFF", drytime="NORMAL", copies=1, username="test", yes=True,
                     work_dir=tmp_path / "work", skip_preflight=False)
    rc = cli.cmd_print(args, client)
    if rc == 0:
        sink.thread.join(10)
    return rc, bytes(sink.data), sink.connections, client


def _sent_as(data, gloss):
    pjl = data.split(b"ENTER LANGUAGE")[0]
    assert f"@PJL SET GLOSSENHANCER = {gloss}".encode() in pjl
    assert _pdf_icc_md5s(data) == {hashlib.md5(RESIDENT[gloss]).hexdigest()}


# ─── printed: the PJL and the one profile embedded agree ────────────────────────────────


@pytest.mark.parametrize("gloss,caps,sent", [
    (None, CONFIRMED, "FULLPAGE"),          # no choice, capable paper: the default, as before
    (None, NOT_CAPABLE, "OFF"),             # no choice, confirmed not capable: OFF, said
    ("FULLPAGE", CONFIRMED, "FULLPAGE"),    # explicit ON, confirmed
    ("OFF", CONFIRMED, "OFF"),              # explicit OFF
    ("OFF", NOT_CAPABLE, "OFF"),
    ("OFF", READ_FAILS, "OFF"),             # explicit OFF needs no capability
    ("OFF", UNKNOWN, "OFF"),
])
def test_printed_with_the_resident_of_the_gloss_sent(cli, monkeypatch, tmp_path, capsys, gloss, caps, sent):
    rc, data, _, client = _run(cli, monkeypatch, tmp_path, gloss=gloss, caps=caps)
    out = capsys.readouterr()
    assert rc == 0, out.err
    _sent_as(data, sent)
    assert client.soap.reads == [sent]                   # one resident read, the one sent
    assert f"Gloss        : {sent}" in out.out
    if gloss == "OFF":
        assert client.paper.calls == 0                   # no capability asked for OFF
    said = "does not support the Gloss Enhancer: printed without it (OFF)"
    assert (said in out.err + out.out) == (gloss is None and sent == "OFF")


# ─── refused: no resident read, nothing on the port ─────────────────────────────────────


@pytest.mark.parametrize("gloss,caps,code_words,hint", [
    (None, READ_FAILS, "could not be verified", "on by default on a paper the printer confirms capable"),
    (None, UNKNOWN, "could not be verified", "on by default on a paper the printer confirms capable"),
    ("FULLPAGE", NOT_CAPABLE, "does not support the Gloss Enhancer", "Use --gloss OFF to print without it"),
    ("FULLPAGE", READ_FAILS, "could not be verified", "Retry once the printer answers, or use --gloss OFF"),
    ("FULLPAGE", UNKNOWN, "could not be verified", "Retry once the printer answers, or use --gloss OFF"),
])
def test_refused_before_anything_is_read_or_sent(cli, monkeypatch, tmp_path, capsys, gloss, caps, code_words, hint):
    rc, data, connections, client = _run(cli, monkeypatch, tmp_path, gloss=gloss, caps=caps)
    out = capsys.readouterr()
    assert rc == 1
    assert connections == 0 and data == b""
    assert client.soap.reads == []                       # never the GE OFF resident to carry on
    assert code_words in out.err and hint in out.err
    if caps is not NOT_CAPABLE:
        assert "does not support" not in out.err         # a failed read is not an incompatibility
    if gloss is not None:
        assert "on by default" not in out.err            # the hint fits an explicit choice
    assert not (tmp_path / "work").exists() or not any((tmp_path / "work").rglob("*.prn"))


def test_resolution_table(cli):
    """The decision alone, before any resident: explicit values kept; no choice → OFF only on
    a confirmed incompatibility."""
    def resolve(requested, caps):
        client = Z9Client("127.0.0.1")
        client.paper = _Paper(caps)
        return cli._resolve_gloss(client, PAPER, requested)[0], client.paper.calls
    assert resolve(None, CONFIRMED) == ("FULLPAGE", 1)
    assert resolve(None, NOT_CAPABLE) == ("OFF", 1)
    assert resolve(None, READ_FAILS) == ("FULLPAGE", 1)  # then refused as unverified
    assert resolve(None, UNKNOWN) == ("FULLPAGE", 1)
    for caps in (CONFIRMED, NOT_CAPABLE, READ_FAILS, UNKNOWN):
        assert resolve("FULLPAGE", caps) == ("FULLPAGE", 0)
        assert resolve("OFF", caps) == ("OFF", 0)


def test_public_syntax_unchanged(cli):
    """Same option, same choices; only the default is now "not chosen" (None)."""
    parser = cli.build_parser()
    assert parser.parse_args(["print", "x.tif"]).gloss is None
    assert parser.parse_args(["print", "x.tif", "--gloss", "OFF"]).gloss == "OFF"
    assert parser.parse_args(["print", "x.tif", "--gloss", "FULLPAGE"]).gloss == "FULLPAGE"
    with pytest.raises(SystemExit):
        parser.parse_args(["print", "x.tif", "--gloss", "ON"])
