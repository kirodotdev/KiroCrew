"""What the two readers of nested JSON escapes refuse, over awkward inputs.

``decisions.scan_text`` reads what a decision model is sent, and
``crew_api_memory._certified_memory_text`` what an app is given. They undo escapes the same
way and differ in how deep they read, in what half a surrogate pair reads as, and in what
they do with each layer. Each difference is held here, so sharing code cannot loosen one.
"""

from __future__ import annotations

from itertools import product

import pytest

from kiro_crew import memory_v2
from kiro_crew.dashboard import crew_api_memory
from kiro_crew.decisions import scan_text
from kiro_crew.testing.synthetic_credentials import github_classic

SECRET = github_classic(seed=54432)
WITHHELD = "[REDACTED: withheld memory]"
#: Levels of escapes each reader clears; one more is refused.
SCAN_LEVELS, MEMORY_LEVELS = 16, 63


def _nested(level: int, escape: str = "n") -> str:
    r"""A text with *level* levels to undo, the last one the escape ``\`` + *escape*."""
    return "\\" + "u005c" * (level - 1) + escape


def _scanned(text: str) -> tuple[list[str], bool]:
    """Each reading of *text*, and whether it was refused after them."""
    seen: list[str] = []
    try:
        for reading in scan_text.readings(text):
            seen.append(reading)
    except scan_text.UnreadDepthError:
        return seen, True
    return seen, False


@pytest.mark.parametrize("escape", ["n", "b", "f", '"', "\\", "u0041", "ud800"])
@pytest.mark.parametrize("level", [1, 2, 15, 16, 17, 18, 40, 63, 64, 65])
def test_each_reader_refuses_past_its_own_depth(level, escape):
    text = _nested(level, escape)
    seen, refused = _scanned(text)
    assert refused is (level > SCAN_LEVELS)
    # The layers before the limit are still handed over, and the one past it never is.
    assert len(seen) == min(level, SCAN_LEVELS)
    assert scan_text.without_unread(text) == (scan_text.UNREAD if refused else text)
    certified = crew_api_memory._certified_memory_text(text)
    assert certified == (WITHHELD if level > MEMORY_LEVELS else text)


@pytest.mark.parametrize("level", [1, 2, 15, 16, 17, 62, 63, 64])
def test_a_key_is_withheld_at_every_depth(level):
    """Each level hides the key's first letter behind one more escape."""
    text = "note: " + _nested(level, f"u{ord(SECRET[0]):04x}") + SECRET[1:]
    assert crew_api_memory._certified_memory_text(text) == WITHHELD
    seen, refused = _scanned(text)
    assert refused or SECRET in seen[-1]


@pytest.mark.parametrize(
    ("text", "last"),
    [
        (r"\ud83d\ude00", "\U0001f600"),
        (r"\ud800", "\ufffd"),
        (r"\udc00\ud800", "\ufffd\ufffd"),
        (r"\u005cud83d\u005cude00", "\U0001f600"),
        (r"a\ud800\\n", "a\ufffd\n"),
    ],
)
def test_the_scan_reads_half_a_surrogate_pair_as_the_replacement_character(text, last):
    seen, refused = _scanned(text)
    assert (seen[-1], refused) == (last, False)
    for reading in seen:
        reading.encode("utf-8")
    # The memory reader compares each layer as decoded, and returns what was stored.
    assert crew_api_memory._certified_memory_text(text) == text


@pytest.mark.parametrize("char", ["\b", "\f", "\x00", "\x7f"])
def test_a_control_character_passes_only_below_the_text_that_leaves(char):
    assert crew_api_memory._certified_memory_text(f"a{char}b") == WITHHELD
    for level in (1, 2, MEMORY_LEVELS):
        text = "a" + _nested(level, f"u{ord(char):04x}") + "b"
        assert crew_api_memory._certified_memory_text(text) == text
        assert crew_api_memory._certified_memory_text(text + char) == WITHHELD


def _plain_readings(text: str) -> tuple[list[str], bool]:
    """The scan's loop spelled out on its own, over the decoder alone."""
    seen: list[str] = []
    for _ in range(SCAN_LEVELS + 1):
        inner = memory_v2.decode_json_escapes(text)
        if inner == text:
            return seen, False
        text = inner.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
        seen.append(text)
    return seen[:SCAN_LEVELS], True


def _plain_certified(text: str) -> str:
    """The memory reader's loop spelled out on its own."""
    layer = text
    for at in range(MEMORY_LEVELS + 1):
        expected = crew_api_memory.strip_control_characters(layer) if at else text
        if crew_api_memory._redact_memory_field(layer) != expected:
            return WITHHELD
        inner = memory_v2.decode_json_escapes(layer)
        if inner == layer:
            return text
        layer = inner
    return WITHHELD


PIECES = ["", "a b", "\\", "\\u", r"\u005", r"\u005cn", r"\ud800", r"\udc00", r"\b\f", "\b", SECRET]
DEEP = [_nested(level) for level in (2, 16, 17, 63, 64)]


def test_both_readers_agree_with_their_loops_spelled_out():
    for parts in [*product(PIECES, repeat=2), *product(PIECES, DEEP), *product(DEEP, PIECES)]:
        text = "".join(parts)
        assert _scanned(text) == _plain_readings(text), ascii(text)
        assert crew_api_memory._certified_memory_text(text) == _plain_certified(text), ascii(text)
