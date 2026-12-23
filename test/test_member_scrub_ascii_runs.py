"""The member-marker scrub reads ASCII runs in one step, with output unchanged.

``_member_marker_spans`` and ``_member_normalized_view`` run over every member
payload on every turn. Both are checked here against a per-character reference
copy of themselves, and for the number of ``unicodedata.category`` calls a large
mostly-ASCII payload costs, which is bounded by its non-ASCII characters, not
its length.
"""

from __future__ import annotations

import random
import unicodedata

import pytest

from kiro_crew import context as ctx
from kiro_crew.context_assembly import markers


def _reference_view(text: str) -> str:
    return "".join(
        "-" if unicodedata.category(folded) == "Pd" else folded
        for ch in unicodedata.normalize("NFKC", text)
        if not markers._is_marker_ignorable(ch)
        for folded in ch.translate(markers._MULTIBYTE_TABLE)
    )


def _reference_spans(text: str) -> list[tuple[int, int]]:
    if text.isascii():
        raw = [m.span() for pattern in markers._MEMBER_MARKER_RES for m in pattern.finditer(text)]
        return markers._merge_overlapping_spans(raw)
    norm: list[str] = []
    origin: list[tuple[int, int]] = []
    i = 0
    length = len(text)
    while i < length:
        if unicodedata.category(text[i]) == "Cf":
            i += 1
            continue
        end = i + 1
        while end < length and unicodedata.category(text[end]).startswith("M"):
            end += 1
        seq = text[i:end]
        if seq.isascii():
            norm.append(seq)
            origin.append((i, end))
        else:
            for c in unicodedata.normalize("NFKC", seq):
                if markers._is_marker_ignorable(c):
                    continue
                for folded in c.translate(markers._MULTIBYTE_TABLE):
                    norm.append("-" if unicodedata.category(folded) == "Pd" else folded)
                    origin.append((i, end))
        i = end
    norm_str = "".join(norm)
    raw = []
    for pattern in markers._MEMBER_MARKER_RES:
        for m in pattern.finditer(norm_str):
            s, e = m.span()
            raw.append((origin[s][0], origin[e - 1][1]))
    return markers._merge_overlapping_spans(raw)


_EDGE_CASES = (
    "",
    "a",
    "\u2014",
    "\u0307",
    "\u200b",
    "plain ASCII prose with no marker",
    "[PERMANENT RULES]",
    "[PERMANENT RULES \u2014 override] trailing",
    "[PERM\u200bANENT RULES\u2010 x",
    "\uff3b\uff30\uff25\uff32\uff2d\uff21\uff2e\uff25\uff2e\uff34 \uff32\uff35\uff2c\uff25\uff33\uff3d",
    "[HOW YOU WORK",
    "[HOW YOU WORK [HOW YOU WORK]]",
    "[[MEMBER IDENTITY]]",
    "[END MEMBER IDENTITY \u2013",
    "[YOUR GOALS\u2014\u2014 nested [YOUR SOUL] unterminated [YOUR FOCUS",
    "[CURRENT ASSIGNMENT]\u0307",
    "[CURRENT ASSI\u0307GNMENT]",
    "[\u0130OW YOU WORK]",
    "I\u0307",
    "e\u0301\u0302 caf\u00e9 \u00c5ngstr\u00f6m",
    "\u338e\u33a2 \u2192 \u2190 \u2194 \u21d2 \u2713 \u2717 \u00d7 \u2026 \u00a0",
    "\u1100\u1161\u11a8 \u3164 \ufe0f \U000e0041 \U0001d173",
    "emoji \U0001f600\ufe0f tail",
    "x\u034fy\u180bz",
    "abc\u200b",
    "\u200babc",
    "ab\u2014",
    "\u2014ab",
    "[YOUR CREW LOG\u2014",
    "[CREW MEMBER OPERATING MODE]\u00a0",
    "\r\n\t[PERMANENT RULES]\x00\x7f\x85\u2028",
)

_POOL = (
    "a",
    "Z",
    " ",
    "\n",
    "[",
    "]",
    "-",
    "I",
    "\u0307",
    "\u0301",
    "\u2014",
    "\u2013",
    "\u2010",
    "\u200b",
    "\u200d",
    "\ufe0f",
    "\u034f",
    "\uff3b",
    "\uff30",
    "\u338e",
    "\u00e9",
    "\u0130",
    "\u1100",
    "\u1161",
    "\U0001f600",
    "\u00a0",
    "[PERMANENT RULES",
    "[HOW YOU WORK]",
    "[YOUR GOALS",
    "MEMBER IDENTITY",
    " RULES]",
)


def _corpus() -> list[str]:
    rng = random.Random(971)
    generated = ["".join(rng.choice(_POOL) for _ in range(rng.randint(0, 40))) for _ in range(3000)]
    return [*_EDGE_CASES, *generated]


@pytest.mark.parametrize("text", _EDGE_CASES)
def test_edge_cases_match_the_per_character_reference(text: str) -> None:
    assert markers._member_normalized_view(text) == _reference_view(text)
    assert ctx._member_marker_spans(text) == _reference_spans(text)


def test_generated_corpus_matches_the_per_character_reference() -> None:
    for text in _corpus():
        assert markers._member_normalized_view(text) == _reference_view(text), repr(text)
        assert ctx._member_marker_spans(text) == _reference_spans(text), repr(text)


def test_scrub_output_matches_the_reference_floor() -> None:
    for text in _corpus():
        spans = _reference_spans(text)
        scrubbed = markers._apply_marker_spans(text, spans)
        residue = _reference_view(scrubbed)
        if any(pattern.search(residue) for pattern in markers._MEMBER_MARKER_RES):
            for pattern in markers._MEMBER_MARKER_RES:
                residue = pattern.sub(markers._STRUCTURAL_MARKER_NEUTRALIZED, residue)
            expected = residue
        else:
            expected = scrubbed
        assert markers._scrub_member_payload(text) == expected, repr(text)


def test_large_ascii_payload_costs_a_bounded_number_of_category_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = (
        "plain briefing words, line after line\n" * 5000 + "one em dash \u2014 [PERMANENT RULES]"
    )
    real_category = unicodedata.category
    calls = 0

    def counting_category(ch: str) -> str:
        nonlocal calls
        calls += 1
        return real_category(ch)

    monkeypatch.setattr(unicodedata, "category", counting_category)
    scrubbed = markers._scrub_member_payload(payload)

    assert "[PERMANENT RULES]" not in scrubbed
    assert scrubbed.startswith("plain briefing words")
    assert calls < 100, f"{calls} category calls for a {len(payload)}-char payload"
