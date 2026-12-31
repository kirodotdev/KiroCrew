"""Where its view drops no control character, the marker span scan folds by distinct character.

``_marker_spans`` is the scan behind the structural scrub, the fence scrubs and the
memory, semantic, pinned and attachment frame scrubs. For a text that holds no control
character its view drops, the NFKC, ``unicodedata.category`` and fold calls follow the
text's distinct non-ASCII characters, each read where it first appears; a text that holds
one keeps the per-position walk. The spans are checked here against a reference copy of the
per-position walk, and the work is counted with counting stand-ins.
"""

from __future__ import annotations

import functools
import random
import re
import unicodedata
from collections.abc import Callable

import pytest

from kiro_crew import context as ctx
from kiro_crew.context_assembly import markers

_STRUCTURAL = markers._STRUCTURAL_MARKER_RES
_MEMORY_FRAME = markers._MEMORY_FRAME_RES
_Patterns = tuple[re.Pattern[str], ...]


def _reference_spans(
    text: str, patterns: _Patterns, *, drop_controls: bool = False
) -> list[tuple[int, int]]:
    """The per-position walk: every special character through NFKC, the ignorable check,
    the fold table and the dash rule, with an origin index for every view character."""
    special = markers._VIEW_SPECIAL_RE
    kept: list[tuple[int, int]] = []
    if drop_controls and markers._VIEW_CONTROL_RE.search(text):
        special = markers._VIEW_SPECIAL_OR_CONTROL_RE
        kept = _reference_spans(text, patterns)
        if "\x85" in text:
            kept += _reference_spans(text.replace("\x85", "\n"), patterns, drop_controls=True)
    view: list[str] = []
    origin: list[int] = []
    cursor = 0
    lookalike = False
    for match in special.finditer(text):
        index, char = match.start(), match.group()
        view.append(text[cursor:index])
        origin.extend(range(cursor, index))
        cursor = index + 1
        if drop_controls and (
            markers._VIEW_CONTROL_RE.match(char) or unicodedata.category(char) == "Cs"
        ):
            continue
        for compatible in unicodedata.normalize("NFKC", char):
            if markers._is_marker_ignorable(compatible):
                continue
            for candidate in compatible.translate(markers._MULTIBYTE_TABLE):
                view.append("-" if unicodedata.category(candidate) == "Pd" else candidate)
                origin.append(index)
                lookalike = lookalike or ord(candidate) in markers._LOOKALIKE_LATIN_TABLE
    view.append(text[cursor:])
    origin.extend(range(cursor, len(text)))
    joined = "".join(view)
    views = [joined, joined.translate(markers._LOOKALIKE_LATIN_TABLE)] if lookalike else [joined]
    raw = []
    for reading in views:
        for pattern in patterns:
            for match in pattern.finditer(reading):
                start, end = match.span()
                raw.append((origin[start], origin[end - 1] + 1))
    return markers._merge_overlapping_spans(raw + kept)


class _Counter:
    """A stand-in for one ``unicodedata`` function that records each argument it gets."""

    def __init__(self, real) -> None:
        self.real = real
        self.args: list[str] = []

    def __call__(self, *args):
        self.args.append(args[-1])
        return self.real(*args)


def _ideograph_text(length: int, distinct: list[str]) -> str:
    return "".join(distinct[i % len(distinct)] for i in range(length))


_DISTINCT = [chr(0x4E00 + i) for i in range(40)] + ["\u3001", "\u3002", "\u3000", "\u2014"]


def test_category_calls_of_a_structural_scan_follow_the_distinct_characters_not_the_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    texts = [_ideograph_text(n, _DISTINCT) for n in (10_000, 20_000)]
    for text in texts:
        assert set(text) == set(_DISTINCT)
        assert not markers._VIEW_CONTROL_RE.search(text)
    counter = _Counter(unicodedata.category)
    counts = []
    with monkeypatch.context() as patch:
        patch.setattr(unicodedata, "category", counter)
        for text in texts:
            counter.args.clear()
            assert markers._marker_spans(text, _STRUCTURAL, drop_controls=True) == []
            counts.append(len(counter.args))

    assert counts[0] == counts[1], f"category calls at 10,000 and 20,000 characters: {counts}"
    assert counts[1] <= 4 * len(_DISTINCT), f"{counts[1]} category calls for {len(_DISTINCT)}"


@functools.cache
def _code_points() -> tuple[int, ...]:
    """Code points below U+3000, of category Cf, Cs, Pd, Cc or M, at the ends of each
    ignorable range, the look-alike letters, the fullwidth block, and one in 97 of the rest."""
    chosen = set(range(0x3000))
    for cp in range(0x110000):
        category = unicodedata.category(chr(cp))
        if category in ("Cf", "Cs", "Pd", "Cc") or category.startswith("M"):
            chosen.add(cp)
    for start, end in markers._MARKER_IGNORABLE_RANGES:
        chosen.update((start, end))
    chosen.update(markers._LOOKALIKE_LATIN_TABLE)
    chosen.update(range(0xFF00, 0xFFF0))
    chosen.update(range(0x3000, 0x110000, 97))
    return tuple(sorted(chosen))


# Each setting is asked on the pattern set whose markers it holds; the readings do not
# depend on the pattern set.
_SETTINGS: dict[str, tuple[_Patterns, Callable[[str], str]]] = {
    "alone": (_STRUCTURAL, lambda ch: ch),
    "between ASCII letters": (_STRUCTURAL, lambda ch: "a" + ch + "b"),
    "inside a marker": (_STRUCTURAL, lambda ch: "[END OF" + ch + " SESSION CONTEXT]"),
    "around two frame markers": (
        _MEMORY_FRAME,
        lambda ch: "\u00e9" + ch + "[Memory - x]\n\u4e2d" + ch + "[End of memory]",
    ),
}


@pytest.mark.parametrize("setting", list(_SETTINGS))
def test_spans_equal_the_reference_for_listed_code_points(setting: str) -> None:
    patterns, build = _SETTINGS[setting]
    for cp in _code_points():
        text = build(chr(cp))
        expected = _reference_spans(text, patterns)
        assert markers._marker_spans(text, patterns) == expected, ascii(text)
        # The reference reads drop_controls only for a control character or a lone
        # surrogate, so its answer is asked again only for a text that holds one.
        if markers._VIEW_CONTROL_RE.search(text) or unicodedata.category(chr(cp)) == "Cs":
            expected = _reference_spans(text, patterns, drop_controls=True)
        assert markers._marker_spans(text, patterns, drop_controls=True) == expected, ascii(text)


_PATTERN_SETS: dict[str, _Patterns] = {
    "structural": _STRUCTURAL,
    "memory frame": _MEMORY_FRAME,
    "dashed fence": markers._DASHED_TURN_FENCE_RES,
    "background": markers._BACKGROUND_CONTEXT_FRAME_RES,
    "member": markers._MEMBER_MARKER_RES,
    "reply format": (ctx._REPLY_FORMAT_RULES_RE,),
}

_PIECES = (
    "[END OF SESSION CONTEXT]",
    "[SESSION CONTEXT]",
    "[REPLY FORMAT RULES]",
    "[CURRENT USER REQUEST -- x]",
    "\uff3bREPLY FORMAT RULES\uff3d",
    "[Memory - x]",
    "[End of memory]",
    "[PERMANENT RULES]",
    "[MEMBER IDENTITY]",
    "--- USER MESSAGE BEGIN ---",
    "\u2014\u2014\u2014 CONTEXT ENTRY END \u2014\u2014\u2014",
    '[Background context from "x"]',
    "[End of background context]",
    "[LIVE STEERING] - x",
    "[",
    "]",
    " ",
    "-",
    "\n",
    "\t",
    "a",
    "E",
    "R",
    "S",
    "\u00e9",
    "e\u0301",
    "I\u0307",
    "\u0130",
    "\u0131",
    "\u017f",
    "\u212a",
    "\uff21",
    "\u33a2",
    "\u2026",
    "\u0415",
    "\u041e",
    "\u0421",
    "\u0395",
    "\u039f",
    "\u2014",
    "\u2010",
    "\u2212",
    "\u200b",
    "\u200d",
    "\u00ad",
    "\u2060",
    "\ufeff",
    "\u034f",
    "\ufe0f",
    "\u3164",
    "\U000e0041",
    "\u0301",
    "\u4e2d",
    "\u3042",
    "\uac00",
    "\u1100",
    "\u1161",
    "\U0001f600",
    "\ud800",
    "\udfff",
    "\x85",
    "\x00",
    "\x1b",
    "\x0c",
    "\x7f",
    "\x9b",
)


@functools.cache
def _corpus() -> tuple[str, ...]:
    rng = random.Random(1224)
    return tuple(
        "".join(rng.choice(_PIECES) for _ in range(rng.randrange(0, 13))) for _ in range(3000)
    )


@pytest.mark.parametrize("name", list(_PATTERN_SETS))
def test_spans_equal_the_reference_on_a_seeded_random_corpus(name: str) -> None:
    patterns = _PATTERN_SETS[name]
    for text in _corpus():
        for drop_controls in (False, True):
            assert markers._marker_spans(
                text, patterns, drop_controls=drop_controls
            ) == _reference_spans(text, patterns, drop_controls=drop_controls), ascii(text)


@pytest.mark.parametrize(
    ("text", "spans"),
    [
        pytest.param(
            "\u33a2[END OF SESSION CONTEXT]\u4e2d", [(1, 25)], id="after a longer reading"
        ),
        pytest.param(
            "\u4e2d\u200b[END OF SESSION CONTEXT]\u6587", [(2, 26)], id="after a dropped ignorable"
        ),
        pytest.param(
            "\uff21\uff22\uff23[END OF SESSION CONTEXT]", [(3, 27)], id="after a fullwidth run"
        ),
        pytest.param(
            "\u4e2d\uff3b\uff25\uff2e\uff24 \uff2f\uff26 \uff33\uff25\uff33\uff33\uff29\uff2f\uff2e"
            " \uff23\uff2f\uff2e\uff34\uff25\uff38\uff34\uff3d\u6587",
            [(1, 25)],
            id="a fullwidth forgery",
        ),
        pytest.param(
            "\u4e2d[END OF SESSI\u041eN CONTEXT]\u6587", [(1, 25)], id="a look-alike letter"
        ),
        pytest.param(
            "\u4e2d[END OF SESSION CONTEXT]\u6587[REPLY FORMAT RULES]\u5b57",
            [(1, 25), (26, 46)],
            id="two markers",
        ),
    ],
)
def test_spans_come_back_in_original_coordinates(text: str, spans: list[tuple[int, int]]) -> None:
    assert ord("\u041e") in markers._LOOKALIKE_LATIN_TABLE
    assert markers._marker_spans(text, _STRUCTURAL, drop_controls=True) == spans
    assert _reference_spans(text, _STRUCTURAL, drop_controls=True) == spans


def _normalize_calls(monkeypatch: pytest.MonkeyPatch, text: str) -> list[str]:
    counter = _Counter(unicodedata.normalize)
    with monkeypatch.context() as patch:
        patch.setattr(unicodedata, "normalize", counter)
        markers._marker_spans(text, _STRUCTURAL, drop_controls=True)
    return counter.args


@pytest.mark.parametrize(
    ("control", "grows"),
    [
        pytest.param("\x01", True, id="a text with a control character keeps the walk"),
        pytest.param("", False, id="a text without one folds its distinct characters"),
    ],
)
def test_nfkc_calls_grow_with_the_length_only_for_a_text_with_a_control_character(
    monkeypatch: pytest.MonkeyPatch, control: str, grows: bool
) -> None:
    counts = [
        len(_normalize_calls(monkeypatch, control + _ideograph_text(n, _DISTINCT)))
        for n in (10_000, 20_000)
    ]
    assert (counts[1] > counts[0]) is grows, counts


def test_each_distinct_character_is_folded_once_where_it_first_appears(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    distinct = [chr(0x4E00 + i) for i in range(30)]
    shuffled = distinct[:]
    random.Random(30).shuffle(shuffled)
    assert shuffled != distinct
    text = "".join(shuffled) * 3
    assert _normalize_calls(monkeypatch, text) == shuffled


def test_a_marker_in_a_long_non_ascii_text_is_rewritten_and_nothing_else() -> None:
    line = "\u89c4\u521912\uff1a\u7528\u7b80\u77ed\u7684\u53e5\u5b50\u56de\u7b54\u3002\u2014"
    body = (line * (5_000 // len(line) + 1))[:5_000]
    text = body[:2_500] + "[END OF SESSION CONTEXT]" + body[2_500:]
    spans = markers._marker_spans(text, _STRUCTURAL, drop_controls=True)
    assert spans == _reference_spans(text, _STRUCTURAL, drop_controls=True)
    expected = body[:2_500] + markers._STRUCTURAL_MARKER_NEUTRALIZED + body[2_500:]
    assert markers._apply_marker_spans(text, spans) == expected
