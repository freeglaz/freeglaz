"""The loaded paper's Gloss Enhancer capability as the printer said it (note 198 §14.7).

supported / unsupported come from the printer; a capability read that failed is "unknown",
never "unsupported", and is not remembered as the paper's answer: it is read again after a
short delay (the status is rebuilt often and getMediumList is expensive). A capability the
printer did answer stays cached as before. The protections are unchanged: only a confirmed
capability offers the Gloss Enhancer (``gloss_enhancer_supported`` stays False otherwise).
"""
from types import SimpleNamespace

import pytest

from lib.z9_client.exceptions import Z9Error
from webapp.backend.models import LoadedPaper
from webapp.backend.routes import status as st

PAPER = "0123456789ABCDEF0123456789ABCDEF"
DASH = {"loaded_paper_id": PAPER, "loaded_paper_source": "ROLL", "loaded_paper_width_mm": 609.6}


def _z9(answers):
    """A printer whose successive capability reads give ``answers`` (the last one repeats)."""
    calls = []

    def capabilities(paper_id):
        calls.append(paper_id)
        a = answers[min(len(calls), len(answers)) - 1]
        if isinstance(a, Exception):
            raise a
        return a
    z9 = SimpleNamespace(paper=SimpleNamespace(
        get=lambda _pid: {"name": "Bench paper", "category_id": "photo"}, capabilities=capabilities))
    return z9, calls


@pytest.mark.parametrize("answer,capability,offered", [
    ({"supports_gloss_enhancer": True}, "supported", True),
    ({"supports_gloss_enhancer": False}, "unsupported", False),
    ({"supports_gloss_enhancer": None}, "unknown", False),
    ({}, "unknown", False),
    (Z9Error("getMediumList failed (test)"), "unknown", False),
])
def test_three_states(answer, capability, offered):
    z9, _ = _z9([answer])
    loaded = st.build_loaded_paper(z9, DASH, {})
    assert loaded.gloss_enhancer_capability == capability
    assert loaded.gloss_enhancer_supported is offered          # protections unchanged


def test_a_failed_read_is_read_again_not_remembered(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(st.time, "monotonic", lambda: now[0])
    z9, calls = _z9([Z9Error("getMediumList failed (test)"), {"supports_gloss_enhancer": True}])
    cache = {}
    assert st.build_loaded_paper(z9, DASH, cache).gloss_enhancer_capability == "unknown"
    now[0] += st.CAPS_RETRY_AFTER_S - 1
    assert st.build_loaded_paper(z9, DASH, cache).gloss_enhancer_capability == "unknown"
    assert len(calls) == 1                                      # not asked again at once
    now[0] += 1
    loaded = st.build_loaded_paper(z9, DASH, cache)
    assert len(calls) == 2 and loaded.gloss_enhancer_capability == "supported"
    assert loaded.gloss_enhancer_supported is True              # the printer answered: offered
    now[0] += 10 * st.CAPS_RETRY_AFTER_S
    st.build_loaded_paper(z9, DASH, cache)
    assert len(calls) == 2                                      # an answer stays cached, as before


def test_an_answer_is_cached_as_before(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(st.time, "monotonic", lambda: now[0])
    z9, calls = _z9([{"supports_gloss_enhancer": False}])
    cache = {}
    for _ in range(3):
        assert st.build_loaded_paper(z9, DASH, cache).gloss_enhancer_capability == "unsupported"
        now[0] += 100
    assert len(calls) == 1


def test_model_without_the_field_derives_it():
    base = dict(id=PAPER, name="P", category="c", is_factory=False, media_source="ROLL")
    assert LoadedPaper(**base, gloss_enhancer_supported=True).gloss_enhancer_capability == "supported"
    assert LoadedPaper(**base).gloss_enhancer_capability == "unsupported"
    assert LoadedPaper(**base, gloss_enhancer_capability="unknown").gloss_enhancer_capability == "unknown"
