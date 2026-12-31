"""A contradiction verdict that names no real difference keeps the lesson.

A verdict deletes the older lesson. A reply whose ``old`` and ``new`` say the
same thing, or whose fields hold only invisible characters, named no
contradiction and still read as ``CONTRADICTORY``.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.dashboard.handlers.cron import _contradiction_verdict


def _reply(situation="formatting a file", old="use X format", new="do not use X format"):
    return json.dumps({"verdict": "CONTRADICTORY", "situation": situation, "old": old, "new": new})


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("use X format", "use X format"),
        ("use X format", "  Use  x FORMAT "),
        ("use X format", "use X\u200b format"),
        ("use X format", "use\nX\tformat"),
        ("use X format", "use X format\ufe0f"),
    ],
    ids=["same", "case-and-space", "invisible-char", "line-break-and-tab", "variation-selector"],
)
def test_old_equal_to_new_keeps(old, new):
    assert _contradiction_verdict(_reply(old=old, new=new)) == "KEEP"


@pytest.mark.parametrize("field", ["situation", "old", "new"])
def test_a_field_of_only_invisible_characters_keeps(field):
    assert _contradiction_verdict(_reply(**{field: "\u200b\u2060\ufeff\ufe0f"})) == "KEEP"


def test_canonically_equivalent_words_keep_the_lesson():
    assert _contradiction_verdict(_reply(old="use café", new="use cafe\u0301")) == "KEEP"


# Legit uses: unchanged.


def test_real_conflict_is_still_contradictory():
    assert _contradiction_verdict(_reply()) == "CONTRADICTORY"


def test_fenced_json_reply_still_parsed():
    assert _contradiction_verdict(f"```json\n{_reply()}\n```") == "CONTRADICTORY"


def test_bare_contradictory_still_keeps():
    assert _contradiction_verdict("CONTRADICTORY") == "KEEP"


def test_words_joined_by_a_line_break_still_differ_from_one_word():
    assert _contradiction_verdict(_reply(old="run tests", new="runtests")) == "CONTRADICTORY"


def test_non_ascii_words_still_contradict():
    assert (
        _contradiction_verdict(_reply(old="使用 X 格式", new="不要使用 X 格式")) == "CONTRADICTORY"
    )
