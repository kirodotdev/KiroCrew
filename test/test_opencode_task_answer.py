"""The opencode ``task`` answer is read in time linear in the child's text."""

from __future__ import annotations

import re

import pytest

from kiro_crew.acp.client_native_children import _opencode_task_answer


@pytest.mark.parametrize(
    "text",
    [
        "",
        "no tags",
        "<task_result> answer </task_result>",
        "lead <task_result>\nline one\nline two\n</task_result> tail",
        "<task_result>a</task_result> between <task_result>b</task_result>",
        "<task_result>a <task_result>b</task_result>",
        "</task_result><task_result>",
        "<task_result>never closed",
        "<task_result></task_result>",
    ],
)
def test_the_answer_is_the_one_the_greedy_pattern_read(text):
    found = re.search(r"<task_result>(.*)</task_result>", text, re.DOTALL)
    assert _opencode_task_answer(text) == (found.group(1).strip() if found else "")


class _CountedText(str):
    """A ``str`` that records which searches were made of it."""

    def __init__(self, _value: str) -> None:
        self.searches: list[str] = []

    def find(self, sub, *args):
        self.searches.append(sub)
        return super().find(sub, *args)

    def rfind(self, sub, *args):
        self.searches.append(sub)
        return super().rfind(sub, *args)


def test_repeated_openers_are_read_with_one_search_for_each_tag():
    # Counted, not timed: a pattern retried at each opener makes neither call.
    text = _CountedText("<task_result>" * 50)
    assert _opencode_task_answer(text) == ""
    assert text.searches == ["<task_result>", "</task_result>"]
