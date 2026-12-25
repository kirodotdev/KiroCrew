"""A scratch kiro home and KAS's own reading of the skills it would offer."""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew.acp import kas_skill_scope
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.config import paths as paths_mod


class KasSkillHome:
    """``~/.kiro/skills`` under a scratch home, and the entry KAS is handed there."""

    rule_bound = kas_skill_scope._MAX_PATTERNS_PER_RULE

    def __init__(self, kiro: Path, checkout: Path) -> None:
        self.skills = kiro / "skills"
        self.checkout = checkout

    def skill(self, folder: str, extra: str = "", *, name: str = "") -> None:
        path = self.skills / folder / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text(
            f"---\nname: {name or folder}\ndescription: d\n{extra}---\nbody\n", encoding="utf-8"
        )

    async def entry(self, agent: str, session_key: str = "") -> dict:
        extras = await KasHarness().session_extras(
            agent, work_dir=str(self.checkout), session_key=session_key
        )
        [entry] = extras.custom_agents or []
        return entry


@pytest.fixture
def kas_skill_home(monkeypatch, tmp_path):
    monkeypatch.setattr(paths_mod, "kiro_home", lambda: tmp_path / "kiro")
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    monkeypatch.setattr(agent_mod, "require_fresh_derived_spec", lambda *_a, **_k: None)
    (tmp_path / "checkout").mkdir()
    return KasSkillHome(tmp_path / "kiro", tmp_path / "checkout")


def skill_rules(entry: dict) -> list[dict]:
    rules = (entry.get("permissions") or {}).get("rules") or []
    return [rule for rule in rules if rule.get("capability") == "skill"]


def kas_offers(home: KasSkillHome, entry: dict) -> set[str]:
    """The skills KAS loads (its default tree and *entry*'s resources) less those denied."""
    globs = [str(home.skills / "*" / "SKILL.md")]
    globs += [
        uri.removeprefix("skill://")
        for uri in entry.get("resources", [])
        if uri.startswith("skill://")
    ]

    def denied(name: str) -> bool:
        return any(
            any(fnmatchcase(name, p) for p in rule.get("match", ["*"]))
            and not any(fnmatchcase(name, p) for p in rule.get("exclude", []))
            for rule in skill_rules(entry)
            if rule.get("effect") == "deny"
        )

    return {name for name in kas_skill_scope.skill_names(globs) if not denied(name)}
