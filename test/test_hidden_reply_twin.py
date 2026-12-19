"""The backend half of the hidden-reply pin: one verdict per fixture row.

``kiro_crew.dashboard.hidden_reply.is_hidden_reply_at`` is the twin of the
dashboard's ``isHiddenReplyAt``; ``website/src/test/hiddenReplyTwin.test.ts`` checks
the same rows against the TypeScript. A row whose verdict differs between the two
is a Regenerate that targets a row the dashboard does not show.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.dashboard.hidden_reply import (
    is_hidden_reply_at,
    reply_turn_stats,
    turn_had_policy_block,
)

FIXTURE = Path(__file__).parent / "fixtures" / "hidden_reply_rows.json"
CASES = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
STATS_CASES = [c for c in CASES if "stats" in c]


def test_the_fixture_has_enough_cases_to_mean_something() -> None:
    assert len(CASES) >= 25
    assert all(len(c["rows"]) == len(c["hidden"]) for c in CASES)
    # Both verdicts occur on the indexed rows, so an all-false predicate fails.
    assert {c["hidden"][-1] for c in CASES} == {True, False}
    assert len(STATS_CASES) >= 10
    assert all(len(c["rows"]) == len(c["stats"]) for c in STATS_CASES)


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_every_row_matches_the_fixture_verdict(case: dict) -> None:
    rows = case["rows"]
    assert [is_hidden_reply_at(rows, i) for i in range(len(rows))] == case["hidden"]


@pytest.mark.parametrize("case", STATS_CASES, ids=[c["name"] for c in STATS_CASES])
def test_every_row_shows_the_fixture_turn_stats(case: dict) -> None:
    # Named by the row whose own ``meta.turn_stats`` object is returned, as the
    # TypeScript half names what ``replyTurnStats`` returns.
    rows = case["rows"]

    def carrier(stats: object) -> int | None:
        if stats is None:
            return None
        return next(
            (k for k, row in enumerate(rows) if (row.get("meta") or {}).get("turn_stats") is stats),
            -1,
        )

    assert [carrier(reply_turn_stats(rows, i)) for i in range(len(rows))] == case["stats"]


def test_a_list_valued_notice_kind_is_an_ordinary_row() -> None:
    # Stored JSON can carry any shape in ``kind``; an unhashable one must not
    # raise from the notice-kind set lookup while the stats are read.
    rows = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "done"},
        {"role": "assistant", "content": "\u200b", "meta": {"kind": ["notice"]}},
    ]
    assert reply_turn_stats(rows, 1) is None


def test_a_row_without_content_is_hidden_like_the_dashboard() -> None:
    # The dashboard judges a missing content key as empty and hides the row.
    rows = [{"role": "user", "content": "plan"}, {"role": "assistant"}]
    assert is_hidden_reply_at(rows, 1) is True


@pytest.mark.parametrize(
    ("steer", "steered"),
    [
        (True, True),
        ({}, True),
        ([], True),
        ("x", True),
        (1, True),
        (False, False),
        (0, False),
        ("", False),
        (None, False),
    ],
)
def test_the_steer_flag_is_read_with_javascript_truthiness(steer: object, steered: bool) -> None:
    rows = [
        {"role": "user", "content": "plan", "meta": {"steer": steer}},
        {"role": "inject", "content": "[Tool blocked — reason sent to the agent] denied"},
        {"role": "assistant", "content": "[STEERING steer-0a: ok]"},
    ]
    assert turn_had_policy_block(rows, 2) is (not steered)
