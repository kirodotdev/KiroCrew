"""The Skills page's "Loaded by N agents" names only agents a person can pick.

A Side Chat turn on an agent publishes that agent's derived read-only spec
(``<agent>--readonly``, or ``<agent>--readonly-<8 hex>`` for a project-scope
agent; ``dashboard.side_readonly_spec``) into the user agents directory, and the
copy keeps the agent's ``resources``. An app launch copy
(``kirocrew-app-launch-*``) and a skill-view alias (``kirocrew-skill-view-*``)
sit in the same directory. None of them is on an agent list
(``agent_discovery.is_internal_agent_spec``), so none of them is credited with a
skill in ``loaded_by_agents``. A spec the user wrote under a ``--readonly`` name,
without Kiro Crew's owner marker, is their own agent and still counts.

Counts the names in ``loaded_by_agents``; no clocks.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from skill_browser_helpers import (  # noqa: F401 -- the fixture is requested by name
    _write_skill,
    fake_home_fixture,
)

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers._shared import (
    _load_parsed_agents,
    collect_skills_blocking,
)
from kiro_crew.dashboard.side_readonly_spec import publish_readonly_spec

_TRACKER = "skill://~/.kiro/skills/tracker/SKILL.md"


def _agent(agents: Path, name: str, uri: str, **spec) -> None:
    agents.mkdir(parents=True, exist_ok=True)
    data = {"name": name, "resources": [uri], **spec}
    (agents / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")


def _loaded_by(skill_key: str) -> list[str]:
    loader = MagicMock()
    loader.list_skills.return_value = []
    [row] = [
        r for r in collect_skills_blocking(loader, [], project_dir=None) if r["key"] == skill_key
    ]
    return row["loaded_by_agents"]


@pytest.fixture
def user_agents(fake_home, monkeypatch):
    """A private user agents directory, read by the listing and written by publication.

    Not the ambient ``~/.kiro/agents``: publication refuses that shared directory from a
    linked worktree checkout, and a redirected one is provably private.
    """
    _write_skill(fake_home / ".kiro" / "skills", "tracker", description="tracks")
    agents = fake_home / "agents"
    agents.mkdir()
    monkeypatch.setattr("kiro_crew.config.paths._agents_dir_override", lambda: agents)
    KiroCrewConfig().save()
    with patch("kiro_crew.agent.KIRO_AGENTS_DIR", agents):
        yield agents


def test_side_turn_spec_is_not_listed_as_loading_the_skill(user_agents):
    _agent(user_agents, "researcher", _TRACKER)
    assert _loaded_by("kiro-user/tracker") == ["researcher"]

    published = publish_readonly_spec("researcher")  # what one Side Chat turn leaves

    assert published.name == "researcher--readonly"
    assert (user_agents / "researcher--readonly.json").is_file()
    assert _loaded_by("kiro-user/tracker") == ["researcher"]
    assert [name for name, _data, _path in _load_parsed_agents()] == ["researcher"]


def test_a_project_agents_side_turn_spec_credits_no_one(user_agents, tmp_path):
    """The listing reads user-level specs only, so a project agent's skill is credited
    to nobody before its first side turn, and the copy does not change that."""
    project = tmp_path / "checkout"
    _agent(project / ".kiro" / "agents", "helper", _TRACKER)
    assert _loaded_by("kiro-user/tracker") == []

    published = publish_readonly_spec("helper", project_dir=str(project))

    assert published.name.startswith("helper--readonly-")
    assert (user_agents / f"{published.name}.json").is_file()
    assert _loaded_by("kiro-user/tracker") == []


@pytest.mark.parametrize(
    "copy_name", ["kirocrew-app-launch-tracker-app", "kirocrew-skill-view-researcher"]
)
def test_an_app_launch_copy_or_skill_view_alias_is_not_listed(user_agents, copy_name):
    _agent(user_agents, "researcher", _TRACKER)
    _agent(user_agents, copy_name, _TRACKER)

    assert _loaded_by("kiro-user/tracker") == ["researcher"]


def test_a_hand_written_agent_named_like_a_side_turn_spec_still_counts(user_agents):
    """Only Kiro Crew's own file (its owner marker) is left out, not the name shape."""
    _agent(user_agents, "notes--readonly", "skill://~/.kiro/skills/*/SKILL.md")

    assert _loaded_by("kiro-user/tracker") == ["notes--readonly"]
