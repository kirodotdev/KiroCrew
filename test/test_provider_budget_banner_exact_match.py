"""The provider-banner matchers compare fixed text exactly, with no regular expression.

The banner is ``You have <count> weighted tokens left``: its fixed parts are compared
exactly and the count is a run of ASCII digits. Ordinary assistant text that uses
similar words is kept.
"""

from __future__ import annotations

import pytest

from kiro_crew.dashboard import chat_utils_turn_text as turn_text

BANNER = "You have 8154 weighted tokens left"


@pytest.mark.parametrize(
    ("text", "rest"),
    [
        (BANNER, ""),
        (BANNER + ".", ""),
        ("  You have 8,154 weighted tokens left!\n\nDone.", "Done."),
        ("You have 12,345,678 weighted tokens left\r\n  Next", "Next"),
        (BANNER + "Here is the answer.", "Here is the answer."),
        ("\tYou have 0 weighted tokens left \t", ""),
    ],
)
def test_the_exact_banner_is_stripped(text: str, rest: str) -> None:
    assert turn_text.strip_provider_budget_banner(text) == (rest, True)


@pytest.mark.parametrize(
    "text",
    [
        "you have 8154 weighted tokens left",  # case differs
        "You have 8154 weighted tokens leftover",  # lowercase continuation
        "You have 8154 weighted tokens left, so here is more.",
        "You have 8154  weighted tokens left",  # two spaces
        "You have 1234,567 weighted tokens left",  # bad grouping
        "You have 8,154, weighted tokens left",
        "You have \u0668\u0661\u0665\u0664 weighted tokens left",  # non-ASCII digits
        "You have many weighted tokens left",
        "You have 8154 tokens left",
        "The tool said: You have 8154 weighted tokens left",  # not leading
        "> You have 8154 weighted tokens left",  # quoted
        "You have 8154 weighted tokens left.\r Done",  # a bare CR is no line break
        "I counted. You have 8154 weighted tokens left in the plan.",
    ],
)
def test_similar_assistant_text_is_kept(text: str) -> None:
    assert turn_text.strip_provider_budget_banner(text) == (text, False)


@pytest.mark.parametrize(
    ("message", "mentions"),
    [
        ("How many TOKENS do I have?", True),
        ("what is the\n  context   window here", True),
        ("check the quota.", True),
        ("context-window", False),
        ("tokenize this", False),
        ("my_budget_file", False),
        ("\u0130budget", False),  # a letter glued to the word
        ("please continue", False),
    ],
)
def test_the_topic_gate_compares_whole_words(message: str, mentions: bool) -> None:
    assert turn_text.mentions_provider_budget(message) is mentions


def test_the_banner_matchers_use_no_regex() -> None:
    for fn in (
        turn_text.strip_provider_budget_banner,
        turn_text.mentions_provider_budget,
    ):
        assert "re" not in fn.__code__.co_names, fn.__name__
