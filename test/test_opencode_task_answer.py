"""The opencode ``task`` answer is read in time linear in the child's text."""

from __future__ import annotations

import re

import pytest

from kiro_crew.acp.client_native_children import _opencode_task_answer
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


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


@pytest.mark.timeout(FALLBACK_TIMEOUT_SECS)
def test_repeated_openers_with_no_closer_are_read_at_once():
    # About 2.6 MB: minutes for a pattern retried at each opener.
    assert _opencode_task_answer("<task_result>" * 200_000) == ""
