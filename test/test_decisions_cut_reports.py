"""A cut that keeps less of a credential than the text held says so.

The scrub finds nothing in the words a cut keeps, so the wake judge learns of a lost
credential from the cut's own report (``cut_head_noting``) and from nothing else. The
texts are the detector's own corpus, so a kind it learns is tried here by itself.
"""

from __future__ import annotations

from typing import Any

import pytest
from credential_cut_cases import CORPUS, led, spans_of
from redaction_structured_cases import PEM_BEGIN_PLAIN, PEM_BODY, jwt
from test_autonudge_wake_judge_point import _pr_rows

from kiro_crew.decisions.points import nudge_wake as point
from kiro_crew.probes import gh_pr
from kiro_crew.security.redaction_structured.stream import CONTEXT

MARK = "\u2026"
#: Longer than what decides a cut in ordinary text, and than all that a cut reads past it.
LENGTHS = (100, CONTEXT + 200)
AFTER = "\nthree four five six seven eight nine ten"
#: Keys the redaction plan leaves and only the gate's own spellings name.
GATE_ONLY = [("gate.vendor_key", "see sk-" + "a1B2c3D4e5" * 3 + " in the log")]


def _cut():
    """The module under test, imported per call, so that this file loads in a tree without it."""
    from kiro_crew import credential_cut

    return credential_cut


def _spans(text: str) -> list[tuple[int, int]]:
    return spans_of(text) + _cut()._vendor_keys(text)


def _longer(cases: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Each case with a part of its first value repeated to each of :data:`LENGTHS`, at the
    first place where the detector still reads the whole of it."""
    out = []
    for case, text in cases:
        start, end = spans_of(text)[0]
        tenth = (end - start) // 10
        for size in LENGTHS:
            for at in (
                range(start + tenth, end - tenth, tenth) if tenth and end - start < size else ()
            ):
                more = text[at : at + tenth] * (size // tenth + 1)
                whole = text[:at] + more + text[at:]
                if any(s == start and e >= end + len(more) for s, e in spans_of(whole)):
                    out.append((f"{case}/{size}", whole))
                    break
    return out


LONGER = _longer(CORPUS)
CASES = [
    *CORPUS,
    *GATE_ONLY,
    *LONGER,
    ("open-private-key", f"{PEM_BEGIN_PLAIN}\n" + f"{PEM_BODY}\n" * 8),
]


def test_the_long_texts_hold_each_unit_that_can_run_past_what_a_cut_reads() -> None:
    past = {
        case.split("/")[0].split(".")[0]
        for case, _text in LONGER
        if case.endswith(f"/{LENGTHS[-1]}")
    }
    assert {"jwt", "jwe", "pem", "pgp", "aws", "netrc", "url-password"} <= past, past


def _places(whole: str, start: int, end: int, count: int) -> list[int]:
    """Where to cut around one value: beside each end of it, and *count* places inside,
    with those the two limits of what a cut reads fall on."""
    near = {edge + step for edge in (start, end) for step in range(-3, 4)}
    near |= {end - back + step for back in (_cut().NEAR, CONTEXT) for step in (-1, 0, 1)}
    near |= set(range(start, end, max(1, (end - start) // count)))
    return sorted(at for at in near if 0 < at < min(len(whole) - 1, end + 4))


@pytest.mark.parametrize("text", [t for _c, t in CASES], ids=[c for c, _t in CASES])
def test_a_head_cut_reports_each_credential_it_leaves_out(text: str) -> None:
    module = _cut()
    for whole in (text, "one two\n" + text + AFTER, "one two\n" + text + AFTER * 40):
        spans = _spans(whole)
        for start, end in spans:
            for at in _places(whole, start, end, 40):
                kept, told = module.cut_head_noting(whole, at + 1)
                assert kept == module.cut_head(whole, at + 1)
                size = len(kept) - len(MARK)
                lost = [s for s, e in spans if s < at and e > size]
                assert told or not lost, (at, spans)
                # What a cut reads ends before a long text does, and a unit it leaves open
                # counts as lost. With all of the text read, only a credential does.
                if len(whole) <= at + CONTEXT:
                    assert told == bool(lost), (at, spans)


@pytest.mark.parametrize("text", [t for _c, t in CASES], ids=[c for c, _t in CASES])
def test_a_head_cut_before_a_credential_reports_none(text: str) -> None:
    words = "one two three four\n"
    for at in range(1, len(words) - 1):
        assert not _cut().cut_head_noting(words + text + AFTER, at + 1)[1], at


def test_a_cut_reports_a_loss_when_the_detector_cannot_say(monkeypatch) -> None:
    from kiro_crew.security.redaction_structured import compat

    monkeypatch.setattr(compat, "stream_read", lambda *_a, **_k: None)
    assert _cut().cut_head_noting("one two three " * 200, 40) == (MARK, True)


def test_ordinary_text_reports_nothing_wherever_it_is_cut() -> None:
    text = (
        'He said "wait", then: see https://example.com/a/b-c?page=2 (v1.2.3-rc4)\n'
        "- `def f(x): return x` fails at 0x7f3a and in tests/test_a.py::test_b[c-1]\n"
        "+    timeout: 30\nThe password is required. \u4e2d\u6587\u9875\u9762 caf\u00e9 9f86d081884c7d65\n"
    ) * 8
    assert not _spans(text)
    for at in range(1, len(text) - 1):
        assert not _cut().cut_head_noting(text, at + 1)[1], (at, text[at - 20 : at + 20])


# -- who turns the report into a refusal --------------------------------------


def _fresh_losses(rows: list[dict[str, Any]]) -> int:
    trace: dict[str, Any] = {}
    point.build_state("watch", evidence=rows, trace=trace)
    return int(trace["scrubbed_fresh"])


def _cut_at(text: str, cap: int) -> list[str]:
    """*text* after words, so that a cut to *cap* ends at each of a few places in its key."""
    (start, end), *_rest = _spans(text)
    inside = {start + 1, (start + end) // 2, end - 1, end - _cut().NEAR, end - CONTEXT}
    return [
        led(text, at, cap) + AFTER * 3 for at in sorted(inside) if start < at < min(end, cap - 1)
    ]


@pytest.mark.parametrize("text", [t for _c, t in CASES], ids=[c for c, _t in CASES])
def test_a_fresh_text_whose_cut_leaves_a_credential_out_is_a_fresh_loss(text: str) -> None:
    """A session's row at the item's cap, a remark at its own cap, and a remark at what
    is left of the cap of all remarks together."""
    for body in _cut_at(text, point.MAX_ITEM_CHARS):
        refusals: dict[str, int] = {}
        assert point.evidence_item("s", point.KIND_TRANSCRIPT_TAIL, 1.0, body, refusals) is None
        assert refusals == {"scrubbed": 1, "scrubbed_fresh": 1}
    for body in _cut_at(text, gh_pr._MAX_BODY_CHARS):
        assert _fresh_losses(_pr_rows(body)) == 1
    full = ("w " * gh_pr._MAX_BODY_CHARS)[: gh_pr._MAX_BODY_CHARS - 1] + "w"
    room = gh_pr._MAX_BODY_CHARS // 2
    before = [full] * (gh_pr._MAX_TOTAL_BODY_CHARS // gh_pr._MAX_BODY_CHARS - 1) + [full[:room]]
    before[-1] = before[-1][:-1] + "w"
    left = gh_pr._MAX_TOTAL_BODY_CHARS - sum(len(body) for body in before)
    for body in _cut_at(text, left):
        assert _fresh_losses(_pr_rows(*before, body)) == 1


def test_a_long_token_at_the_cap_fires_the_tick_and_words_there_do_not() -> None:
    token = jwt()
    body = "w " * (gh_pr._MAX_BODY_CHARS // 2 - 10) + token + " is what the build printed"
    assert _fresh_losses(_pr_rows(body)) == 1
    assert _fresh_losses(_pr_rows(body.replace(token, "https://example.com/" + "a/" * 40))) == 0
