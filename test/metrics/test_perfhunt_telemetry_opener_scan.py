"""Classifying a prompt reads it once for every block opener, not once per marker.

``context_blocks.split_blocks`` finds where each injected block opens. Every
dashboard turn calls it on the prompt it sends (``turn_dispatch_gates``), and the
context-extent metric calls it on each message ``build_message`` assembles. The
openers sit at line starts and no two markers match at one position, so one pass
over the prompt finds every opener the per-marker passes find.
"""

from __future__ import annotations

import re

import pytest

from kiro_crew import context_blocks
from kiro_crew.context_blocks import (
    REPLY_FORMAT_LABEL,
    USER_LABEL,
    measure_prompt,
    split_blocks,
)

# Non-ASCII on every line, so a block's byte size differs from its character size.
_LINE = "the crew read the ledger and the naïve café notes — then moved on.\n"

_BLOCKS = (
    ("critical_rules", "[CRITICAL RULES -- always follow these]", "[END CRITICAL RULES]"),
    ("agent_instructions", "[AGENT SYSTEM PROMPT]", "[END AGENT SYSTEM PROMPT]"),
    ("session_wrapper", "[SESSION CONTEXT -- reference only]", "[END OF SESSION CONTEXT]"),
    ("date", "[CURRENT DATE] Saturday", ""),
    ("surface", "[RUNTIME] dashboard", ""),
    ("memory_tools", "[Memory tools]", "[End of memory tools]"),
    ("skill_index", "[Skills:]", "[End of skills]"),
    ("lessons", "[Learned corrections -- retained rules]", "[End of learned corrections]"),
    ("tool_names", "[TOOL NAMES]", "[End of tool names]"),
    ("working_folder", "[PROJECT] Active project directory", ""),
)
_HEADER = "[CURRENT USER REQUEST -- respond to this]\n"
_REQUEST = "please check the build"
_TRAILER = "\n\n(If presenting choices, end with an options line.)\n"


def _prompt(kib: int) -> "tuple[str, tuple[int, int], dict[str, str]]":
    """A prompt of about *kib* KiB, the user's span in it, and each block's own text."""
    per_block = max(1, kib * 1024 // len(_BLOCKS) // len(_LINE))
    texts = {
        label: f"{opener}\n{_LINE * per_block}{closer}\n\n" for label, opener, closer in _BLOCKS
    }
    head = "".join(texts.values()) + _HEADER
    texts.update({"request_header": _HEADER, USER_LABEL: _REQUEST, REPLY_FORMAT_LABEL: _TRAILER})
    return head + _REQUEST + _TRAILER, (len(head), len(head) + len(_REQUEST)), texts


class _CountingPattern:
    """A compiled pattern that records each pass over a whole text it is asked for."""

    def __init__(self, pattern: "re.Pattern[str]", passes: "list[int]") -> None:
        self._pattern = pattern
        self._passes = passes

    def _note(self, text: str, args: tuple) -> None:
        if not args or (args[0] == 0 and len(args) == 1):
            self._passes.append(len(text))

    def finditer(self, text, *args):
        self._note(text, args)
        return self._pattern.finditer(text, *args)

    def search(self, text, *args):
        self._note(text, args)
        return self._pattern.search(text, *args)

    def match(self, text, *args):
        return self._pattern.match(text, *args)


@pytest.fixture
def prompt_passes(monkeypatch) -> "list[int]":
    """Count whole-prompt passes of every module-level pattern and (label, pattern) table."""
    passes: list[int] = []
    for name, value in list(vars(context_blocks).items()):
        if isinstance(value, re.Pattern):
            monkeypatch.setattr(context_blocks, name, _CountingPattern(value, passes))
        elif (
            isinstance(value, tuple)
            and value
            and all(
                isinstance(item, tuple) and len(item) == 2 and isinstance(item[1], re.Pattern)
                for item in value
            )
        ):
            counted = tuple((label, _CountingPattern(pat, passes)) for label, pat in value)
            monkeypatch.setattr(context_blocks, name, counted)
    return passes


@pytest.mark.parametrize("kib", [20, 60, 150])
def test_one_classification_reads_the_prompt_once_for_its_openers(kib, prompt_passes):
    prompt, span, texts = _prompt(kib)

    chars = split_blocks(prompt, user_span=span)

    markers = len(context_blocks._MARKERS)
    assert len(prompt_passes) <= 1 + len(context_blocks._LINE_START_EXEMPT), (
        f"{len(prompt_passes)} whole-prompt regex passes ({sum(prompt_passes):,} characters "
        f"read) to classify one {len(prompt):,}-character prompt with {markers} markers; one "
        "pass finds every line-start opener and one finds the request header"
    )
    assert chars == {label: len(text) for label, text in texts.items()}


@pytest.mark.parametrize("kib", [20, 60, 150])
def test_both_units_and_the_reconstructed_span_answer_as_before(kib, prompt_passes):
    prompt, span, texts = _prompt(kib)

    byte_sizes = split_blocks(prompt, user_span=span, utf8_bytes=True)
    rebuilt = split_blocks(prompt, user_chars=len(_REQUEST))
    reading = measure_prompt(prompt, user_span=span, lifecycle="warm")

    assert byte_sizes == {label: len(text.encode("utf-8")) for label, text in texts.items()}
    assert rebuilt == {label: len(text) for label, text in texts.items()}
    assert {label: block["bytes"] for label, block in reading["blocks"].items()} == byte_sizes
    assert sum(byte_sizes.values()) == len(prompt.encode("utf-8"))


@pytest.mark.parametrize("kib", [20, 60, 150])
def test_one_extent_reading_reads_the_prompt_no_more_than_one_classification(kib, prompt_passes):
    prompt, span, _ = _prompt(kib)
    chars = split_blocks(prompt, user_span=span)
    byte_sizes = split_blocks(prompt, user_span=span, utf8_bytes=True)
    prompt_passes.clear()
    split_blocks(prompt, user_span=span)
    one_classification = len(prompt_passes)
    prompt_passes.clear()

    reading = measure_prompt(prompt, user_span=span, lifecycle="warm")

    assert len(prompt_passes) <= one_classification, (
        f"{len(prompt_passes)} whole-prompt regex passes to measure one "
        f"{len(prompt):,}-character prompt, where classifying it once takes "
        f"{one_classification}; the byte sizes come from the same hits as the character sizes"
    )
    blocks = reading["blocks"]
    assert {label: block["chars"] for label, block in blocks.items()} == chars
    assert {label: block["bytes"] for label, block in blocks.items()} == byte_sizes
    assert byte_sizes != chars


class _RangeCounter:
    """A closer pattern that records each search of a block's range."""

    def __init__(self, pattern: "re.Pattern[str]", searches: "list[int]") -> None:
        self._pattern = pattern
        self._searches = searches

    def finditer(self, text, *args):
        self._searches.append(len(text))
        return self._pattern.finditer(text, *args)


def test_one_extent_reading_finds_each_block_end_once(monkeypatch):
    prompt, span, _ = _prompt(60)
    searches: list[int] = []
    counted = {
        label: _RangeCounter(pat, searches) for label, pat in context_blocks._CLOSERS.items()
    }
    monkeypatch.setattr(context_blocks, "_CLOSERS", counted)
    split_blocks(prompt, user_span=span)
    one_classification = len(searches)
    searches.clear()

    measure_prompt(prompt, user_span=span, lifecycle="warm")

    assert one_classification > 0
    assert len(searches) == one_classification, (
        f"{len(searches)} closer searches to measure one prompt, where classifying it "
        f"once takes {one_classification}; both units share the same block ends"
    )


def test_an_empty_prompt_is_not_read(prompt_passes):
    reading = measure_prompt("", user_span=(0, 0), lifecycle="minimal")

    assert prompt_passes == []
    assert reading["blocks"] == {}
    assert (reading["chars"], reading["bytes"]) == (0, 0)


def _sample_openers(pattern: str) -> "list[str]":
    """The plainest texts *pattern* is written to match, one per alternative, from its source."""
    text = pattern.replace(r"\b(?! tools\])", "")
    group = re.search(r"\(\?:([^)]*)\)", text)
    variants = (
        [text[: group.start()] + alt + text[group.end() :] for alt in group.group(1).split("|")]
        if group
        else [text]
    )
    return [
        variant.replace(r"[:\]]", end).replace("\\", "") + " sample]\n"
        for variant in variants
        for end in ((":", "]") if r"[:\]]" in variant else ("",))
    ]


def test_every_opener_matches_exactly_one_marker():
    for label, pattern in context_blocks._MARKERS:
        for sample in _sample_openers(pattern):
            matching = [other for other, pat in context_blocks._MARKERS if re.match(pat, sample)]
            assert matching == [label], f"{sample!r} opens {matching}, not only {label!r}"
