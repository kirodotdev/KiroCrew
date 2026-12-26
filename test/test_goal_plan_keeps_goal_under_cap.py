"""The conductor's goal_plan rule leaves a rewritten goal room under the store cap.

``work_ledger_record action=goal`` refuses a goal longer than ``MAX_GOAL_CHARS``.
A rule that lets the goal fill the cap, or lets its ``Changed:`` part grow on
every rewrite, makes every later rewrite overflow and be refused. All goal text
here is synthetic.
"""

from __future__ import annotations

import re

from kiro_crew.agent_parts import spec_prompts
from kiro_crew.validation import WORK_LEDGER_RECORD_SCHEMA, validate_tool_args
from kiro_crew.work_ledger_records import MAX_GOAL_CHARS

RULE = " ".join(spec_prompts._LEDGER_CONDUCTOR_RULES["goal_plan"].split())

#: What one rewrite adds outside the Changed part: a new Plan step or a longer
#: Done when condition is about this size.
_REWRITE_GROWTH = 150


def _target() -> int:
    match = re.search(r"`action=goal` text under (\d+) characters", RULE)
    assert match, RULE
    return int(match.group(1))


def _changed_line(n: int) -> str:
    return f"- 2026-12-01T{n % 24:02d}:00Z: re-planned after synthetic report {n}"


def _goal(plan: str, changed: range) -> str:
    return "\n".join(
        [
            "Outcome: the synthetic exporter writes one CSV per fixture board.",
            "Done when: every fixture board exports; CI is green on the exporter PR.",
            f"Plan: {plan}",
            "Parked: none.",
            "Changed:",
            *(_changed_line(n) for n in changed),
        ]
    )


def _record(goal: str) -> None:
    validate_tool_args({"action": "goal", "goal": goal}, WORK_LEDGER_RECORD_SCHEMA)


def test_the_changed_part_keeps_only_the_two_latest_rewrites():
    assert "Changed: a time and why for each of the two latest rewrites, newest last." in RULE
    assert "A rewrite adds its line and drops the oldest, so this part never grows." in RULE
    # The Board shows the Changed part's last entry as the latest change.
    assert "to five parts, Changed last:" in RULE


def test_a_rewrite_of_a_goal_at_the_target_still_fits_the_cap():
    target = _target()
    assert f"(the tool refuses more than {MAX_GOAL_CHARS})" in RULE
    plan = "step"
    while len(_goal(plan + " step", range(2))) < target:
        plan += " step"
    goal = _goal(plan, range(2))
    assert target - 5 <= len(goal) < target
    _record(goal)

    # Following the rule: the Plan grows, the newest Changed line replaces the oldest.
    rewritten = _goal(plan + " x" * (_REWRITE_GROWTH // 2), range(1, 3))
    assert len(rewritten) <= MAX_GOAL_CHARS
    _record(rewritten)
