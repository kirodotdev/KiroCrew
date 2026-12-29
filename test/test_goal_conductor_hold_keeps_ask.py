"""A person's hold on an item is not the conductor's decision.

When the conductor relays a worker's question and the person answers "hold it"
or "wait for my next instruction", the item still waits on the person. A
``decide`` for that hold clears the ask record, so the item reads as its
worker's again, and once it is quiet past the stale window the conductor's
sidebar row counts it as stalled (``test_crew_work_summary`` pins both reads).
These tests pin the rule in the ledger conductor's prompt and in the
goal-conductor skill: the ask stands, no ``decide`` is recorded and the worker
is sent nothing until the person gives the instruction.
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew.skills import _BUILTIN_SKILLS_DIR

GOAL_DIR = Path(_BUILTIN_SKILLS_DIR) / "goal-conductor"


def _flat(path: Path) -> str:
    return " ".join(path.read_text(encoding="utf-8").split())


def test_asking_the_person_keeps_the_ask_through_a_hold():
    body = _flat(GOAL_DIR / "references" / "patrol-statuses.md")
    step = body[body.index("## Step 2: asking the person") :]
    assert "**A hold is not a decision.**" in step
    assert (
        "leave the ask standing: record no `decide` and send the worker nothing"
        " until they give that instruction" in step
    )
    # A worker's report releases the ask, so the hold is recorded again.
    assert (
        "When a worker's new report releases a held ask, record it again with"
        " `work_ask_record`" in step
    )
    # Re-running the checklist on a later cycle neither defaults nor closes it.
    assert "A hold is ask case (e), one they said they will decide" in step
    assert "it neither picks a default for it nor closes the item" in step


def test_the_question_row_records_no_decide_for_a_hold():
    body = _flat(GOAL_DIR / "SKILL.md")
    start = body.index("| `question` |")
    row = body[start : body.index(" | ", body.index("`session_read_message` the reply", start))]
    assert row.endswith("A person's hold: no send, no `decide`")


def test_the_conductor_prompt_takes_no_hold_as_an_answer():
    from kiro_crew import agent

    rule = " ".join(agent._LEDGER_CONDUCTOR_RULES["act_by_status"].split())
    question = rule[rule.index("- **`question`**") : rule.index("- **`progress`**")]
    assert 'A person\'s hold ("wait for my next instruction") is not an answer' in question
    assert (
        "leave the ask standing and the item open, send the worker nothing"
        " and record no `decide`" in question
    )
