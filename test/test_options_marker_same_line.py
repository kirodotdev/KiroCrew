"""Same-line and nested ``[OPTIONS:]`` markers parse as the web parser reads them.

Cases mirror the web dashboard's same-line, nesting-depth and terminator
tests. Each is checked on every channel reader:
the line grammar's Slack and dashboard readers, and the trailer grammar's
renderer, so the two grammars cannot answer one shape differently.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from named_cases_helpers import named_cases

from kiro_crew.constants import OPTIONS_RE_LINE, OPTIONS_RE_TRAILER
from kiro_crew.dashboard.state_parts.slot_transcript import _parse_options, _strip_options
from kiro_crew.messaging.renderer import split_options_trailer
from kiro_crew.slack.format import extract_options


def _readers(raw: str) -> dict[str, tuple[str, list[str]]]:
    return {
        "slack": extract_options(raw),
        "dashboard": (_strip_options(raw), _parse_options(raw)),
        "renderer": split_options_trailer(raw),
    }


def _assert_every_reader(raw: str, text: str, options: list[str]) -> None:
    for name, got in _readers(raw).items():
        assert got == (text, options), name


_SAME_LINE_CHAIN = named_cases(
    "test_a_same_line_chain_strips_every_marker_and_the_last_offers",
    ("raw", "text", "options"),
    [
        ("Body [OPTIONS: A] [OPTIONS: B]", "Body", ["B"]),
        ("[OPTIONS: A] [OPTIONS: B] [OPTIONS: C]", "", ["C"]),
        ("[OPTIONS: A] [OPTIONS: B then arr[0]]", "", ["B then arr[0]"]),
        ("Body [OPTIONS: A](OPTIONS) [OPTIONS: B]", "Body", ["B"]),
    ],
)


def test_a_long_same_line_chain_is_one_run():
    line = "[OPTIONS: A] " * 255 + "[OPTIONS: B]"
    _assert_every_reader(line, "", ["B"])


@pytest.mark.parametrize(
    "raw",
    [
        "See [OPTIONS: A | B] for details",
        "[OPTIONS: A] [OPTIONS: B] in docs",
        "[OPTIONS: A] [OPTIONS: B] [OPTIONS: C] see above",
        "[OPTIONS: A] [OPTIONS: B then arr[0]",
        "[OPTIONS: A] [OPTIONS: B] [OPTIONS: C then arr[0]",
        "[OPTIONS: dropped [OPTIONS: A | B]",
        "[options: dropped [OPTIONS: A | B]",
        "[OPTIONS: x, then [OPTIONS: Yes | No]",
    ],
)
def test_a_line_that_does_not_parse_whole_keeps_all_its_text(raw):
    _assert_every_reader(raw, raw, [])
    assert OPTIONS_RE_LINE.sub("", raw) == raw
    assert OPTIONS_RE_TRAILER.search(raw) is None


def test_a_broken_chain_does_not_poison_a_marker_on_another_line():
    raw = "[OPTIONS: A] [OPTIONS: B then arr[0]\n[OPTIONS: C]"
    _assert_every_reader(raw, "[OPTIONS: A] [OPTIONS: B then arr[0]", ["C"])


@pytest.mark.parametrize(
    "prose",
    [
        "The `[OPTIONS:` line goes last.",
        "Write ``[OPTIONS:`` last.",
        "Use `[option:` or `[OPTIONS: x` here.",
        "Path `C:\\` then `[OPTIONS:` last.",
        "\\``[OPTIONS: x` is code.",
    ],
)
def test_a_head_inside_inline_code_does_not_block_the_real_marker(prose):
    _assert_every_reader(prose + " [OPTIONS: A | B]", prose, ["A", "B"])


@pytest.mark.parametrize(
    "raw",
    [
        "Use [option: x to pick. [OPTIONS: A | B]",
        "[OPTIONS: dropped `x` [OPTIONS: A | B]",
        "Use `[OPTIONS: then [OPTIONS: A | B]",
        "Use ``[OPTIONS:` then [OPTIONS: A | B]",
        "Use \\`[OPTIONS: x\\` then [OPTIONS: A | B]",
        "\\``a ``b` [OPTIONS: x`` [OPTIONS: A | B]",
    ],
)
def test_a_head_outside_a_closed_code_span_still_blocks(raw):
    _assert_every_reader(raw, raw, [])


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        ("Use [OPTIONS: A | B], then pick [OPTIONS: Yes | No]", "Use [OPTIONS: A | B], then pick"),
        ("Use [OPTIONS: A],then [OPTIONS: Yes | No]", "Use [OPTIONS: A],then"),
    ],
)
def test_a_head_closed_before_inline_prose_does_not_stay_open(raw, text):
    _assert_every_reader(raw, text, ["Yes", "No"])


@pytest.mark.parametrize(
    ("raw", "options"),
    [
        ("[OPTIONS: Alpha ] | Bravo ]]", ["Alpha ]", "Bravo ]"]),
        ("[OPTIONS: Alpha ], Bravo ]", ["Alpha ]", "Bravo"]),
    ],
)
def test_a_label_that_carries_a_closer_still_parses(raw, options):
    _assert_every_reader(raw, "", options)


_PIPES_OR_COMMAS = named_cases(
    "test_labels_split_on_pipes_when_present_else_on_commas",
    ("raw", "text", "options"),
    [
        ("Pick [OPTIONS: A, B]", "Pick", ["A", "B"]),
        ("Pick [OPTIONS: Merge, Rebase, Hold]", "Pick", ["Merge", "Rebase", "Hold"]),
        ("Pick [OPTIONS: Rebase, then merge | Hold]", "Pick", ["Rebase, then merge", "Hold"]),
        ("Pick [OPTIONS: Rebase, then merge |]", "Pick", ["Rebase, then merge"]),
    ],
)


@pytest.mark.parametrize(("raw", "text", "options"), [*_SAME_LINE_CHAIN, *_PIPES_OR_COMMAS])
def test_every_reader_strips_the_markers_and_reads_the_labels(raw, text, options):
    _assert_every_reader(raw, text, options)


_LABEL_CORPUS = json.loads(
    (Path(__file__).parent / "fixtures" / "option_label_corpus.json").read_text(encoding="utf-8")
)["cases"]


@pytest.mark.parametrize("case", _LABEL_CORPUS, ids=[case["name"] for case in _LABEL_CORPUS])
def test_every_reader_splits_the_labels_as_the_shared_corpus_says(case):
    # website/src/test/optionMarkerSeparator.test.ts asserts the same corpus on the web parser.
    _assert_every_reader(f"Pick [OPTIONS: {case['labels']}]", "Pick", case["options"])


@pytest.mark.parametrize("last", ["[OPTIONS: ,]", "[OPTIONS: , ,]", "[OPTIONS: |]"])
def test_siblings_stay_when_the_last_marker_offers_only_separators(last):
    _assert_every_reader(f"[OPTIONS: A] {last}", "[OPTIONS: A]", [])


def test_siblings_stay_when_the_last_marker_offers_nothing():
    raw = "[OPTIONS: A] [OPTIONS:]"
    _assert_every_reader(raw, "[OPTIONS: A]", [])


def test_a_message_over_the_head_cap_parses_no_marker():
    raw = ("[OPTIONS: A] " * 257).rstrip()
    _assert_every_reader(raw, raw, [])
    assert OPTIONS_RE_LINE.sub("", raw) == raw


class _CopyMeter(str):
    """Counts the characters ``find``, slicing and indexing walk, read or copy."""

    walked = 0

    def find(self, sub, start=0, end=None):
        stop = len(self) if end is None else end
        type(self).walked += max(stop - start, 0)
        return super().find(sub, start, end)

    def __getitem__(self, key):
        if isinstance(key, slice):
            type(self).walked += len(range(*key.indices(len(self))))
        else:
            type(self).walked += 1
        return super().__getitem__(key)


def test_the_line_walk_stays_linear_on_comma_followed_closers():
    text = _CopyMeter("[OPTIONS: " + "a], " * 400 + "[OPTIONS: B]")
    _CopyMeter.walked = 0
    list(OPTIONS_RE_LINE.finditer(text))
    assert _CopyMeter.walked <= 8 * len(text)


@pytest.mark.parametrize(
    "prose",
    [
        "".join("`" * width + " " for width in range(1, 60)),
        "`x` " * 400,
        "`[OPTIONS: ` " * 200,
    ],
)
def test_the_line_walk_stays_linear_on_backtick_runs(prose):
    text = _CopyMeter(prose + "[OPTIONS: B]")
    _CopyMeter.walked = 0
    list(OPTIONS_RE_LINE.finditer(text))
    assert _CopyMeter.walked <= 8 * len(text)
