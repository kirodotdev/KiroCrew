# Copyright Kiro Crew contributors
# SPDX-License-Identifier: Apache-2.0
"""A crew's private copy of the default agent sees what the default agent sees.

The dashboard forks a crew's template on its first definition edit and names the
copy after the crew (``default.json`` before reserved ids were skipped,
``default-2.json`` now), so the copy of ``kirocrew`` is a custom name with no
``skill://`` entry. Keyed on the name, the skill scope read it as an unmapped custom
agent: ``skill_search`` listed nothing and the session got no skill directory,
while its prompt still told it to use the bundled skills. The lineage the fork
records is what says the copy is the default agent.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import agent_state
from kiro_crew.acp import kas_skill_scope
from kiro_crew.agent_discovery import (
    clear_list_agents_cache,
    session_skill_globs,
)
from kiro_crew.context import _skills_injection_plan

#: The default spec's own resource: a steering glob, no ``skill://`` entry.
_STEERING = "file://.kiro/steering/**/*.md"


@pytest.fixture
def agents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "agents"
    directory.mkdir()
    monkeypatch.setattr("kiro_crew.agent_discovery._KIRO_AGENTS_DIR", directory)
    clear_list_agents_cache()
    yield directory
    clear_list_agents_cache()


def _write(agents: Path, name: str, resources: list[str]) -> dict:
    spec = {
        "name": name,
        "tools": ["@kirocrew-core"],
        "mcpServers": {"kirocrew-core": {"command": "kirocrew"}},
        "resources": resources,
    }
    (agents / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")
    clear_list_agents_cache()
    return spec


@pytest.mark.parametrize("copy", ["default", "default-2"])
def test_an_unmapped_copy_of_the_default_agent_sees_the_whole_catalog(agents, copy):
    spec = _write(agents, copy, [_STEERING])
    agent_state.set_fork_info(copy, forked_from="kirocrew", private_to="default")

    assert session_skill_globs("", copy) is None
    assert _skills_injection_plan(copy, is_cc=False) == (True, [])
    assert kas_skill_scope.scope_globs(copy, spec, agents_dir=agents, work_dir=None) is None


def test_a_copy_of_a_copy_follows_the_lineage_to_the_default_agent(agents):
    _write(agents, "second", [_STEERING])
    agent_state.set_fork_info("first", forked_from="kirocrew", private_to="A")
    agent_state.set_fork_info("second", forked_from="first", private_to="B")

    assert session_skill_globs("", "second") is None


def test_a_named_allow_does_not_narrow_an_unmapped_copy(agents, monkeypatch):
    """The skill directory lists the whole catalog for the copy, so ``skill_search``
    must too: a skill its ``permissions`` allow by name does not become its only one."""
    named = ["/user/skills/one/SKILL.md"]
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.named_skill_allows.with_named_skill_allows",
        lambda _agent, _spec, globs, _project, _skills: [*globs, *named],
    )
    _write(agents, "default", [_STEERING])
    _write(agents, "mine", [_STEERING])
    agent_state.set_fork_info("default", forked_from="kirocrew", private_to="default")

    assert session_skill_globs("", "default", skills=object()) is None
    assert session_skill_globs("", "mine", skills=object()) == named


def test_a_copy_that_maps_skills_keeps_its_mapping(agents, tmp_path):
    mapped = f"skill://{tmp_path}/skills/widgets/SKILL.md"
    _write(agents, "default", [_STEERING, mapped])
    agent_state.set_fork_info("default", forked_from="kirocrew", private_to="default")

    assert session_skill_globs("", "default") == [f"{tmp_path}/skills/widgets/SKILL.md"]


def test_an_unmapped_custom_agent_is_not_widened(agents):
    """No lineage, or lineage to a custom template: still no skills on a non-kiro-cli harness."""
    _write(agents, "default", [_STEERING])
    assert session_skill_globs("", "default") == []

    _write(agents, "mine-copy", [_STEERING])
    agent_state.set_fork_info("mine-copy", forked_from="mine", private_to="A")
    assert session_skill_globs("", "mine-copy") == []


def test_an_unreadable_lineage_answers_the_narrower_scope(agents, monkeypatch):
    _write(agents, "default", [_STEERING])
    agent_state.set_fork_info("default", forked_from="kirocrew", private_to="default")
    state = agent_state._state_path()
    state.write_text("{not json", encoding="utf-8")

    assert session_skill_globs("", "default") == []


def test_no_scope_reader_asks_the_name_set_directly():
    """Every whole-catalog decision goes through the predicate, so a copy cannot be
    whole-catalog on one path and custom on another. The owner module is the one
    exception: the predicate itself, and the strict read of a template with no file."""
    import re

    import kiro_crew
    from kiro_crew.agent_discovery_parts import skill_scope

    root = Path(kiro_crew.__file__).parent
    membership = re.compile(r"\bin\s+WHOLE_CATALOG_TEMPLATES\b")
    offenders = [
        f"{path.relative_to(root)}:{number}"
        for path in sorted(root.rglob("*.py"))
        if path != Path(skill_scope.__file__)
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if membership.search(line) and not line.lstrip().startswith(("#", "``"))
    ]
    assert offenders == [], "use is_whole_catalog_template: " + ", ".join(offenders)
