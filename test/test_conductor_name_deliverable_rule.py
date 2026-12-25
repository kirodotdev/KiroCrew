"""The conductor rule ``name_deliverable``: a seed names the deliverable, its reader
and what must be true when it is done, and leaves its words to the worker.

Every conductor prompt that carries the ``send_files`` pass-through rule carries
this one beside it: the root charter, a Bot's ``conductor.patrol``, a Bot's
conducting worker and the team lead.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import agent
from kiro_crew.agent_materialization import service_agents
from kiro_crew.context_assembly import member


def _team_lead_prompt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    from kiro_crew.agent_files import TEAM_LEAD_AGENT_FILENAME

    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: tmp_path)
    service_agents._install_team_lead_agent()
    spec = json.loads((tmp_path / TEAM_LEAD_AGENT_FILENAME).read_text(encoding="utf-8"))
    return spec["prompt"]


def _prompts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    return {
        "root charter": agent._CONDUCTOR_SYSTEM_PROMPT,
        "conductor.patrol": member.operating_mode_block("Cove", ledger=True),
        "worker.conducts": member.ledger_rules_block("worker.conducts"),
        "team lead": _team_lead_prompt(tmp_path, monkeypatch),
    }


def test_every_conductor_prompt_with_the_send_files_rule_names_the_deliverable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    send_files = agent._LEDGER_CONDUCTOR_RULES["send_files"].strip()
    rule = agent._LEDGER_CONDUCTOR_RULES["name_deliverable"].strip()
    for name, text in _prompts(tmp_path, monkeypatch).items():
        assert send_files in text, name
        assert rule in text, f"{name} carries send_files but not name_deliverable"


def test_the_rule_leaves_the_words_to_the_worker_and_keeps_approved_text() -> None:
    rule = " ".join(agent._LEDGER_CONDUCTOR_RULES["name_deliverable"].split())
    for phrase in (
        "who it is for and what must be true when it is done",
        "Never write its text or its layout",
        "the worker's own skills",
        "are facts, not words: give them",
        "approved only when the person approved it. Otherwise mark it as their draft",
        "Approved words are not permission to send",
        "The seed carries the action the person asked for: revise, draft or post",
    ):
        assert phrase in rule
