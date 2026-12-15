# SPDX-License-Identifier: Apache-2.0
"""A conductor's first turn: what shares its first model step, and how long a seed is.

Every model step waits seconds before any output, so a conductor reaches its
first dispatch sooner when the calls that do not wait for each other share one
step and the seed it writes is short. Three things make that so, and each is
held here: the host check and the status read need no load, the root charter
names the four calls of a new chat's first step, and the skill's short path says
what a seed holds.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import kiro_crew
from kiro_crew import agent
from kiro_crew.agent_sdk.tool_search import JOB_TOOLS

_CONDUCTORS = [
    "kirocrew-conductor",
    "kirocrew-ledger-conductor",
    "kirocrew-team-lead",
    "kirocrew-pipeline-conductor",
    "kirocrew-security-conductor",
]
_SKILL = Path(kiro_crew.__file__).resolve().parent / "builtin_skills" / "goal-conductor"


def _flat(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.parametrize("agent_name", _CONDUCTORS)
def test_a_conductor_checks_the_host_and_reads_a_status_with_no_load(agent_name: str) -> None:
    row = JOB_TOOLS[agent_name]
    assert "kirocrew-core::resource_status" in row
    assert "kirocrew-dashboard::session_status" in row


def _first_step() -> str:
    sections = dict(agent._CONDUCTOR_PROMPT_SECTIONS)
    return _flat(sections["first_step"])


def test_the_first_step_names_its_four_calls_and_keeps_all_of_them() -> None:
    rule = _first_step()
    assert "makes four calls together" in rule
    for call in (
        "`goal-conductor` skill read",
        "`resource_status`",
        "`work_ledger_read`",
        "`work_ledger_record` `action=goal`",
    ):
        assert call in rule, call


def test_the_dispatch_waits_for_the_host_check() -> None:
    assert "Dispatch in a later step, once `resource_status` has answered" in _first_step()


def test_only_a_new_chat_records_before_the_ledger_answers() -> None:
    rule = _first_step()
    assert "On the first message of a new chat" in rule
    assert "the turn carries no ledger snapshot" in rule
    assert (
        "every other turn keeps the usual order, the ledger read first and the "
        "record after its answer"
    ) in rule


def test_a_dispatched_conductor_reads_its_brief_before_it_records() -> None:
    assert "`work_brief` joins the first step and the goal record waits for its answer" in (
        _first_step()
    )


def test_every_tool_the_first_step_names_is_on_the_root_conductors_row() -> None:
    row = JOB_TOOLS["kirocrew-conductor"]
    for tool in (
        "kirocrew-core::resource_status",
        "kirocrew-work::work_ledger_read",
        "kirocrew-work::work_ledger_record",
        "kirocrew-work::work_brief",
    ):
        assert tool in row, f"{tool} needs a load, so it cannot share the first step"


def test_the_short_path_says_what_a_seed_holds() -> None:
    core = (_SKILL / "SKILL.md").read_text(encoding="utf-8")
    start = core.index("**One item, short path.**")
    short_path = _flat(core[start : core.index("### The boundary rule", start)])
    for part in (
        "the budget line",
        "the person's words",
        "the outcome that makes the work correct",
        "the acceptance",
        "`work_report`",
    ):
        assert part in short_path, part
    assert "A seed is a short summary." in short_path
    assert "go in by path, never typed again" in short_path
    assert "Write only what you alone know, kept short" in short_path
    assert "nothing the worker's prompt, memory and lessons carry" in short_path


def test_every_seed_is_held_to_the_short_path() -> None:
    core = _flat((_SKILL / "SKILL.md").read_text(encoding="utf-8"))
    assert (
        "Every seed opens with the item's `budget: <N>m` line (your prompt's item-budget "
        "rule) and is written as the short path says."
    ) in core
