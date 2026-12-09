"""RasterStream writer of the coupled measurement (lib/z9_client/rasterstream.py).

The image records (BI … EJ) of two chart pages, with and without the header band, are
compared to the byte with streams that printed and measured correctly in coupled
measurements (the headerless one on the Z9 and on the Z9 Pro). Only the digest of those
records is kept here; the pages are PNG files. The ticket carries freeglaz's own identity
and is checked against a reference XML.
"""
import hashlib
import io
import struct
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from lib.z9_client import rasterstream as rs

_FIX = Path(__file__).resolve().parent / "fixtures"

# Digest of the records BI … EJ (BJ and ST excluded) of the accepted streams.
_ACCEPTED = {
    "rasterstream_page_header.png": "a6a461ed6b1cad41eaa67d30e5e6362e834b1b0895a6814e150c8593c7142469",
    "rasterstream_page_headerless.png": "32ebfe18ec3d8c0379089576621553baf47708434803c023627f0029767c5e52",
}

_SELECTORS = {"Color": "COLOR", "Econofast": "OFF", "ExtraPasses": "OFF", "GlossEnhancer": "OFF",
              "MaximumDetail": "AUTO", "Quality": "NORMAL", "ResolutionEnhancement": "OFF",
              "Unidirectional": "OFF"}


def _ticket(**kw):
    base = dict(media_id="1100", selectors=_SELECTORS, job_name="freeglaz-chart-CHT-test",
                job_uuid="6f1c2a8e-3b4d-4e5f-8a9b-0c1d2e3f4a5b", timestamp="20261209120000",
                application_version="0.1.17rc6")
    base.update(kw)
    return rs.Ticket(**base)


def _records(stream: bytes) -> list:
    assert stream.startswith(rs.SIGNATURE)
    i, out = len(rs.SIGNATURE), []
    while i < len(stream):
        n = struct.unpack(">I", stream[i + 2:i + 6])[0]
        out.append((stream[i:i + 2], stream[i:i + 6 + n]))
        i += 6 + n
    assert i == len(stream)
    return out


def _write(img: np.ndarray, band_rows: int, ticket=None) -> bytes:
    h, w = img.shape[:2]
    buf = io.BytesIO()
    n = rs.write_rasterstream(buf, w, h, (img[y:y + band_rows] for y in range(0, h, band_rows)),
                              ticket or _ticket())
    assert n == len(buf.getvalue())
    return buf.getvalue()


@pytest.mark.parametrize("name", sorted(_ACCEPTED))
@pytest.mark.parametrize("band_rows", [7, 128, 100_000])
def test_image_records_identical_to_accepted_streams(name, band_rows):
    page = np.asarray(Image.open(_FIX / name).convert("RGB"))
    recs = _records(_write(page, band_rows))
    assert [c for c, _ in recs[:3]] == [b"BJ", b"ST", b"BI"]
    assert [c for c, _ in recs[-3:]] == [b"RS", b"EI", b"EJ"]
    image = b"".join(r for c, r in recs if c not in (b"BJ", b"ST"))
    assert hashlib.sha256(image).hexdigest() == _ACCEPTED[name]


def test_ticket_xml_freeglaz_identity():
    xml = rs.ticket_xml(7087, 488, _ticket(media_source="ROLL1")).decode()
    assert xml == "\n".join([
        '<Job uuid="6f1c2a8e-3b4d-4e5f-8a9b-0c1d2e3f4a5b" version="01-01">',
        "    <JobSettings>",
        '        <AccountId value="0" />',
        '        <ApplicationName value="freeglaz" />',
        '        <ApplicationVersion value="0.1.17rc6" />',
        '        <JobCopies value="1" />',
        '        <JobName value="freeglaz-chart-CHT-test" />',
        '        <JobUuid value="6f1c2a8e-3b4d-4e5f-8a9b-0c1d2e3f4a5b" />',
        '        <TimeStamp value="20261209120000" />',
        '        <UserName value="freeglaz" />',
        "    </JobSettings>",
        "    <Documents/>",
        "    <Processes>",
        "        <RipSettings>",
        "        </RipSettings>",
        "        <PrintSettings>",
        '            <Cutter value="DISABLED" />',
        "        </PrintSettings>",
        "    </Processes>",
        "    <Surfaces>",
        '        <Surface uuid="{00000000-0000-0000-0000-000000000000}">',
        "            <SurfaceSettings>",
        '                <Length value="QM6AAAAAAABAwsAAAAAAAA==" />',
        '                <Width value="QQuvAAAAAABAwsAAAAAAAA==" />',
        "            </SurfaceSettings>",
        "            <SurfaceRipSettings>",
        '                <RenderingResolution value="RES_300" />',
        "            </SurfaceRipSettings>",
        "            <SurfacePrintSettings>",
        '                <ColorSpace value="COLORSPACE_DEVICECALIBRATED" />',
        '                <MediaId value="1100" />',
        '                <MediaSource value="ROLL1" />',
        '                <PrintArea value="FULL_SIZE" />',
        "            </SurfacePrintSettings>",
        "            <Selectors>",
        '                <Color value="COLOR" />',
        '                <Econofast value="OFF" />',
        '                <ExtraPasses value="OFF" />',
        '                <GlossEnhancer value="OFF" />',
        '                <MaximumDetail value="AUTO" />',
        '                <Quality value="NORMAL" />',
        '                <ResolutionEnhancement value="OFF" />',
        '                <Unidirectional value="OFF" />',
        "            </Selectors>",
        "        </Surface>",
        "    </Surfaces>",
        "</Job>",
        ""])


def test_ticket_without_media_source_on_the_z9():
    xml = rs.ticket_xml(10, 10, _ticket()).decode()
    assert "MediaSource" not in xml and "PartnerId" not in xml
    assert '<PrintArea value="FULL_SIZE" />' in xml


def test_new_ticket_has_a_fresh_identity():
    a = rs.new_ticket("1100", _SELECTORS, job_name="x")
    b = rs.new_ticket("1100", _SELECTORS, job_name="x")
    assert a.job_uuid != b.job_uuid and a.job_uuid == a.job_uuid.lower()
    assert len(a.timestamp) == 14 and a.timestamp.isdigit()
    assert a.application_name == "freeglaz" and a.print_area == "FULL_SIZE" and a.cutter == "DISABLED"


def _palette_image(rng, h, w):
    pal = rng.integers(0, 256, (6, 3), dtype=np.uint8)
    pal[0], pal[1], pal[2] = 255, 0, 128
    return pal[rng.integers(0, 6, (h, w))]


@pytest.mark.parametrize("h,w", [(1, 1), (3, 5), (129, 131), (257, 600), (300, 513)])
def test_bands_of_any_height_give_the_same_stream(h, w):
    """Odd sizes: a height that is not a multiple of 128 nor of 2, a width giving a
    half-white last cell column, several superblock columns."""
    img = _palette_image(np.random.default_rng(h * 1000 + w), h, w)
    whole = _write(img, h)
    for rows in (1, 37, 128, 129):
        assert _write(img, rows) == whole


def test_white_page():
    recs = _records(_write(np.full((200, 300, 3), 255, np.uint8), 64))
    assert [c for c, _ in recs].count(b"RD") > 3


def test_cell_with_five_colours_is_refused():
    px = (0xFFFFFF, 0, 0x808080, 0x102030, 0x405060) + (0xFFFFFF,) * 11
    with pytest.raises(rs.CellColoursError):
        rs.encode_cell(px)


@pytest.mark.parametrize("bands,msg", [
    ([np.zeros((5, 4, 3), np.uint8)], "rows"),                     # 5 rows for a page of 6
    ([np.zeros((7, 4, 3), np.uint8)], "more than"),                # 7 rows for a page of 6
    ([np.zeros((6, 5, 3), np.uint8)], "expected"),                 # wrong width
    ([np.zeros((6, 4, 3), np.uint16)], "expected"),                # wrong type
])
def test_bands_must_match_the_page(bands, msg):
    with pytest.raises(ValueError, match=msg):
        rs.write_rasterstream(io.BytesIO(), 4, 6, iter(bands), _ticket())
