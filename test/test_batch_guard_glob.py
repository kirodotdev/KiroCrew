"""How the batch guard reads the patterns in an agent's KAS rules.

KAS compiles a pattern to Cedar ``like``, where ``*`` is any run of characters, a slash
included, and so does the guard. Where a shell glob, which KAS takes to the letter, makes
a difference, a matcher of its own reads the policy in bounded time: ``**`` crosses path
segments, ``*`` and ``?`` stay inside one. The guard runs it while it projects every new
session's agent spec, so a pattern with a long run of ``*`` must not backtrack
exponentially: that would hold the GIL and freeze the gateway. The bound is
checked by counting the matcher's steps, not by timing it.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest

from kiro_crew.acp.batch_guard import _auto_approved

_WRITE = "kirocrew-core/send_message"
_EVERY = {"capability": "mcp", "effect": "allow"}
_HOLDS = [{"capability": "mcp", "effect": effect} for effect in ("ask", "deny")]


def _lets_run(pattern: str) -> set[bool]:
    """Whether *pattern* lets the write run, in an ``allow`` and as what a hold leaves out."""
    policies = [[_EVERY, {**hold, "exclude": [pattern]}] for hold in _HOLDS]
    policies.append([{**_EVERY, "match": [pattern]}])
    return {_auto_approved(rules, _WRITE) for rules in policies}


def _holds(pattern: str, *beside: dict[str, Any]) -> set[bool]:
    """Whether *pattern* holds the write back, in a hold and as what an ``allow`` leaves out,
    with the rules *beside* it."""
    policies = [[_EVERY, {**hold, "match": [pattern]}] for hold in _HOLDS]
    policies.append([{**_EVERY, "exclude": [pattern]}])
    return {not _auto_approved([*rules, *beside], _WRITE) for rules in policies}


@pytest.mark.parametrize(
    ("pattern", "covers"),
    [
        (_WRITE, True),
        ("kirocrew-core/*", True),
        ("kirocrew-dashboard/*", False),
        ("*", True),
        ("*send_message", True),
        ("*/send_*", True),
        ("kirocrew-*message", True),
        ("*send_messages", False),
        # A matcher that tries every split of the star run would not come back.
        ("kirocrew-core/" + "*" * 200 + "x*", False),
    ],
)
def test_a_star_crosses_the_slash_as_it_does_in_kas(pattern, covers):
    assert _lets_run(pattern) == _holds(pattern) == {covers}


@pytest.mark.parametrize(
    ("pattern", "lets_run", "holds"),
    [
        ("kirocrew-core/send_messag?", True, True),
        ("kirocrew-core/spawn_ru?", False, False),
        # Beside a question mark a star stays inside its segment.
        ("*send_messag?", False, False),
        ("**send_messag?", True, True),
        # One that is not read lets nothing run and holds everything back.
        ("kirocrew-core/{send_message,spawn_run}", False, True),
        ("docs/[l]ookup", False, True),
        ("docs/!(lookup)", False, True),
    ],
)
def test_a_shell_glob_is_read_by_the_guards_own_matcher(pattern, lets_run, holds):
    assert _lets_run(pattern) == {lets_run}
    assert _holds(pattern) == {holds}


@pytest.mark.parametrize("glob", ["docs/read_?", "docs/{lookup,search}"])
def test_a_star_holds_the_write_beside_a_shell_glob_for_another_tool(glob):
    assert _holds("*send_message", {**_EVERY, "match": [glob]}) == {True}


@pytest.mark.parametrize("hold", _HOLDS, ids=["ask", "deny"])
@pytest.mark.parametrize(
    ("allowed", "spared"),
    [
        # KAS takes the question mark to the letter: it allows nothing. The guard's own
        # matcher stops the star at the slash: it spares nothing.
        ("kirocrew-core/send_messag?", "*send_message"),
        ("*", "kirocrew-core/send_messag?"),
    ],
)
def test_one_answer_never_mixes_the_two_readings(hold, allowed, spared):
    rules = [{**_EVERY, "match": [allowed]}, {**hold, "exclude": [spared]}]
    assert _auto_approved(rules, _WRITE) is False


def test_a_rule_about_files_is_not_matched_against_a_tool():
    guard = importlib.import_module("kiro_crew.acp.batch_guard")
    guard._read_glob_matches.cache_clear()
    files = {"capability": "fs_read", "match": ["docs/?"], "effect": "deny"}
    assert _auto_approved([_EVERY, files], _WRITE) is True
    assert guard._read_glob_matches.cache_info().currsize == 0


def _glob_matches(pattern: str, resource: str) -> bool:
    guard = importlib.import_module("kiro_crew.acp.batch_guard")
    return guard._glob_matches(pattern, resource, unread=False)


@pytest.mark.parametrize(
    ("pattern", "resource", "expected"),
    [
        ("kirocrew-work/work_report", "kirocrew-work/work_report", True),
        ("kirocrew-work/work_report", "kirocrew-work/work_reports", False),
        ("kirocrew-work/*", "kirocrew-work/work_report", True),
        ("kirocrew-work/*?", "kirocrew-work/a/b", False),
        ("*?", "kirocrew-work/work_report", False),
        ("**", "kirocrew-work/work_report", True),
        ("**", "", True),
        ("*", "", True),
        ("***", "a/b", True),
        ("kirocrew-work/work_?eport", "kirocrew-work/work_report", True),
        ("kirocrew-work/work_?eport", "kirocrew-work/work_/eport", False),
        ("kirocrew-*/session_*", "kirocrew-dashboard/session_send", True),
        ("**/session_send", "kirocrew-dashboard/session_send", True),
        # A segment star must hand the slash back to an earlier ** to match.
        ("a**b*c", "ab/bc", True),
        ("a.b/c", "aXb/c", False),
    ],
)
def test_a_shell_glob_reads_star_globstar_and_question_mark(pattern, resource, expected):
    assert _glob_matches(pattern, resource) is expected


def test_a_long_run_of_stars_is_matched_in_bounded_work():
    guard = importlib.import_module("kiro_crew.acp.batch_guard")
    pattern = "a" + "*" * 30 + "b"
    resource = "a" * 5000
    matched, steps = guard._glob_match_steps(pattern, resource)
    assert matched is False
    assert steps <= (len(pattern) + 1) * (len(resource) + 1)
    # The matcher is not a regex translation, which backtracks on star runs.
    assert not hasattr(guard, "re")


_PATTERNS = ["kirocrew-work/*", "**", "*", "a**b*c", "kirocrew-*/session_?end", "x/y", "**/z", ""]
_RESOURCES = [
    "kirocrew-work/work_report",
    "kirocrew-dashboard/session_send",
    "ab/bc",
    "x/y",
    "a/b/z",
    "",
]


def test_the_memoized_answer_is_the_matchers_own_for_every_pair():
    """The cache sits on a pure function of two strings: whatever is cached is what
    the matcher answers, in either call order, so a hit can never change a result."""
    guard = importlib.import_module("kiro_crew.acp.batch_guard")
    guard._read_glob_matches.cache_clear()
    for _ in range(2):  # the second pass is answered from the cache
        for pattern in _PATTERNS:
            for resource in _RESOURCES:
                expected = guard._glob_match_steps(pattern, resource)[0]
                assert guard._glob_matches(pattern, resource, unread=not expected) is expected
    info = guard._read_glob_matches.cache_info()
    assert info.hits == info.misses == len(_PATTERNS) * len(_RESOURCES)
    assert info.maxsize is not None, "the cache is bounded"


def test_an_unread_pattern_still_answers_the_callers_side_and_is_not_cached():
    guard = importlib.import_module("kiro_crew.acp.batch_guard")
    guard._read_glob_matches.cache_clear()
    assert guard._glob_matches("kirocrew-[w]ork/*", "kirocrew-work/x", unread=True) is True
    assert guard._glob_matches("kirocrew-[w]ork/*", "kirocrew-work/x", unread=False) is False
    assert guard._read_glob_matches.cache_info().currsize == 0


def test_the_cached_matcher_reads_no_module_state():
    """Purity, pinned on the code itself: the memoized function and the matcher it
    calls name no module-level object but the matcher, so no setting, file, policy
    or clock can reach an answer the cache keeps."""
    guard = importlib.import_module("kiro_crew.acp.batch_guard")

    def names(code):
        out = set(code.co_names)
        for const in code.co_consts:
            if hasattr(const, "co_names"):
                out |= names(const)
        return out

    used = names(guard._read_glob_matches.__wrapped__.__code__) | names(
        guard._glob_match_steps.__code__
    )
    assert used & set(vars(guard)) == {"_glob_match_steps"}


def test_an_oversized_name_is_matched_but_never_kept():
    """A tool name is a server's own text: one longer than the memo's bound is
    matched as before and not retained by the cache."""
    guard = importlib.import_module("kiro_crew.acp.batch_guard")
    guard._read_glob_matches.cache_clear()
    long_name = "s/" + "t" * (guard._MEMO_MAX_CHARS + 1)
    assert guard._glob_matches("s/*", long_name, unread=False) is True
    assert (
        guard._glob_matches("s/" + "*" * (guard._MEMO_MAX_CHARS + 1), "s/t", unread=False) is True
    )
    assert guard._read_glob_matches.cache_info().currsize == 0
