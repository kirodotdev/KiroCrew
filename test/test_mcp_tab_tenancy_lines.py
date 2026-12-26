"""How the browser tab tenancy reads one Playwright tab line.

Playwright prints ``- <i>: [(current) ][<title>](<url>)[ [crashed]][ [isolatedContext: <ctx>]]``.
The page picks its own title, so a hostile one must cost linear time whether the
line is a tab line or not, and a crashed tab is still a tab with an owner.
"""

from __future__ import annotations

import re

import pytest
from denied_commands_security_helpers import _interpreter_work

from conftest import assert_rejected_without_backtracking
from kiro_crew.mcp_gateway import tab_tenancy

_A = tab_tenancy.context_name("dashboard:chat-a")
_B = tab_tenancy.context_name("dashboard:chat-b")

# The grammar the parser replaced, kept here to pin that every line it read
# still reads the same.
_OLD_TAB_LINE = re.compile(
    r"^- (?P<index>\d+): (?P<current>\(current\) )?\[.*\]\(.*\)"
    r"(?: \[isolatedContext: (?P<ctx>[^\]]+)\])?\s*$"
)

_LINES = [
    "- 0: [A](http://x/a)",
    "- 3: (current) [A](http://x/a)",
    f"- 1: [A](http://x/a) [isolatedContext: {_A}]",
    f"- 12: (current) [B](http://x/b) [isolatedContext: {_B}]  ",
    "- 0: [](about:blank)",
    "- 0: [a [b] (c)](http://x/?q=(1)[2])",
    f"- 0: [t [isolatedContext: {_B}]](http://x/) [isolatedContext: {_A}]",
    f"- 0: [t](http://x/ [isolatedContext: {_B}])",
    "- 0: [t](http://x/) [isolatedContext: ]",
    "- 0: [t](http://x/) [isolatedContext: a]b]",
    "- 0: [t](http://x/) tail",
    "- 0: [t] (http://x/)",
    "- 0: t](http://x/)",
    "- x: [t](http://x/)",
    "-  0: [t](http://x/)",
    "### Open tabs",
    "",
]


@pytest.mark.parametrize("line", _LINES)
def test_a_line_without_a_crash_marker_reads_as_it_always_did(line: str) -> None:
    m = _OLD_TAB_LINE.fullmatch(line)
    want = [tab_tenancy.Tab(int(m["index"]), bool(m["current"]), m["ctx"] or "")] if m else []
    assert tab_tenancy.parse_tabs(line) == want


@pytest.mark.parametrize(
    ("line", "ctx"),
    [
        ("- 2: [Gone](http://x/g) [crashed]", ""),
        (f"- 2: (current) [Gone](http://x/g) [crashed] [isolatedContext: {_A}]", _A),
    ],
)
def test_a_crashed_tab_is_a_tab(line: str, ctx: str) -> None:
    (tab,) = tab_tenancy.parse_tabs(line)
    assert (tab.index, tab.context) == (2, ctx)


def test_an_index_too_long_for_int_is_not_a_tab_line() -> None:
    # A title can carry a line separator ``splitlines`` honours, so a page can
    # forge a line whose index ``int()`` refuses (over 4300 digits).
    assert tab_tenancy.parse_tabs("x\u2028- " + "9" * 5000 + ": [a](b)") == []


def test_another_chats_crashed_tab_leaves_the_listing() -> None:
    text = (
        "### Open tabs\n"
        f"- 0: [Gone](http://x/g) [crashed] [isolatedContext: {_B}]\n"
        f"- 1: (current) [A](http://x/a) [crashed] [isolatedContext: {_A}]"
    )
    assert tab_tenancy.rewrite_listing(text, _A) == (
        f"### Open tabs\n- 0: (current) [A](http://x/a) [crashed] [isolatedContext: {_A}]"
    )


def test_a_hostile_title_costs_linear_time_on_a_crashed_line() -> None:
    def build(n: int) -> str:
        return f"- 0: [{']()' * n}](http://x/) [crashed] [isolatedContext: {_A}]"

    def reject(text: str) -> None:
        assert [t.context for t in tab_tenancy.parse_tabs(text)] == [_A]

    assert_rejected_without_backtracking(reject, build)


def test_a_title_of_repeated_context_openers_costs_linear_time() -> None:
    def build(n: int) -> str:
        return "- 0: [t" + " [isolatedContext: q" * n + "]"

    def reject(text: str) -> None:
        assert tab_tenancy.parse_tabs(text) == []

    assert_rejected_without_backtracking(reject, build)


@pytest.mark.parametrize(
    "build",
    [
        lambda n: "- 0: [t" + " [isolatedContext: q" * n + "]",
        lambda n: f"- 0: [{']()' * n}](http://x/) [crashed] [isolatedContext: {_A}]",
        lambda n: f"- 0: [{']()' * n}](http://x/) tail",
        lambda n: "- 0: [t](u)" + " [crashed]" * n + f" [isolatedContext: {_A}]",
    ],
    ids=["context-openers", "crashed-line", "not-a-tab", "crashed-markers"],
)
def test_one_tab_line_takes_the_same_python_steps_at_any_length(build) -> None:
    """A step repeated per opener, per ``]`` or per marker would add work as the
    pump grows; a fixed sequence of whole-line scans adds none. Each scan is one
    C call, linear in the line, so a fixed count of them keeps the line linear."""
    lines = [build(n) for n in (200, 400)]
    # Run each once first: the specializing interpreter can rewrite a function's
    # instructions on its early calls, which would bill a warm-up to one size.
    for line in lines:
        tab_tenancy.parse_tabs(line)
    work = [_interpreter_work(lambda line=line: tab_tenancy.parse_tabs(line)) for line in lines]
    # 200 more units through any per-unit loop adds hundreds of steps.
    assert abs(work[1] - work[0]) < 20, work


def test_a_hostile_title_costs_linear_time_on_a_line_that_is_not_a_tab() -> None:
    def build(n: int) -> str:
        return f"- 0: [{']()' * n}](http://x/) tail"

    def reject(text: str) -> None:
        assert tab_tenancy.parse_tabs(text) == []
        assert tab_tenancy.rewrite_listing(text, _A, whole=True) == text

    assert_rejected_without_backtracking(reject, build)
