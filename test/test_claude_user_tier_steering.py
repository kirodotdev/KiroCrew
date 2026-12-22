"""A steering file Claude Code's user tier loads is not sent a second time by Crew.

Claude Code loads ``CLAUDE.md`` and ``rules/**/*.md`` from the user's Claude config
directory, and what they import, in every session. Crew's steering load, the member
snapshot and the per-chat list leave those files to it, compared by resolved path
(``context_assembly.agent_spec.harness_user_files``).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import member_essential_context_helpers
import pytest

from kiro_crew import steering_plan as plan
from kiro_crew.agent_sdk.provider_identity import PROVIDER_CLAUDE_CODE
from kiro_crew.context_assembly import agent_spec, inclusion

SHARED = "SHARED-RULE-8d2f"
OTHER = "OTHER-RULE-1c7a"

env = member_essential_context_helpers.env
_close_skills_loaders = member_essential_context_helpers._close_skills_loaders


def _write(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home with two global steering documents and the default agent's spec."""
    home = tmp_path / "home"
    _write(home / ".kiro" / "steering" / "shared.md", f"{SHARED}\n")
    _write(home / ".kiro" / "steering" / "other.md", f"{OTHER}\n")
    _write(home / ".kiro" / "agents" / "kirocrew.json", json.dumps({"name": "kirocrew"}))
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("KIRO_HOME", str(home / ".kiro"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def _sent(provider_type: str = PROVIDER_CLAUDE_CODE, **kwargs) -> str:
    return inclusion.steering_resources_part(
        agent=None, provider_type=provider_type, essentials="", context_groups=None, **kwargs
    )


def _link(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target, target_is_directory=target.is_dir())


@pytest.mark.parametrize("steering_off", [frozenset(), frozenset({"/elsewhere.md"})])
@pytest.mark.parametrize("real_side", ["steering", "rules"])
def test_a_rule_linked_into_both_trees_is_left_to_claude_code(home, real_side, steering_off):
    steering = home / ".kiro" / "steering" / "shared.md"
    rule = home / ".claude" / "rules" / "team" / "shared.md"
    if real_side == "steering":
        _link(rule, steering)
    else:
        _write(rule, f"{SHARED}\n")
        steering.unlink()
        _link(steering, rule)
    sent = _sent(steering_off=steering_off)
    assert SHARED not in sent
    assert OTHER in sent
    # A harness that does not read Claude Code's user tier still gets it from Crew.
    assert SHARED in _sent("codex")


def test_a_linked_rules_folder_is_followed_and_a_link_cycle_ends(home):
    _link(home / ".claude" / "rules" / "all", home / ".kiro" / "steering")
    _link(home / ".kiro" / "steering" / "loop", home / ".claude" / "rules")
    assert _sent() == ""


def test_the_rules_walk_enters_a_bounded_number_of_folders(home, monkeypatch):
    monkeypatch.setattr(plan, "_CLAUDE_RULE_FOLDERS", 1)
    _write(home / ".claude" / "rules" / "top.md", "Top.\n")
    _write(home / ".claude" / "rules" / "sub" / "deep.md", "Deep.\n")
    assert {p.name for p in plan.claude_user_tier_files()} == {"top.md"}


@pytest.mark.parametrize(
    "files",
    [
        {".claude/CLAUDE.md": "@~/.kiro/steering/shared.md\n"},
        {".claude/rules/entry.md": "@../../.kiro/steering/shared.md\n"},
    ],
    ids=["claude-md-import", "rule-import"],
)
def test_a_file_the_user_tier_imports_is_left_to_claude_code(home, files):
    for rel, body in files.items():
        _write(home / rel, body)
    sent = _sent()
    assert SHARED not in sent
    assert OTHER in sent


def test_a_relocated_config_dir_replaces_the_default_one(home, tmp_path, monkeypatch):
    _link(home / ".claude" / "rules" / "other.md", home / ".kiro" / "steering" / "other.md")
    config = tmp_path / "claude-config"
    _link(config / "CLAUDE.md", home / ".kiro" / "steering" / "shared.md")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    sent = _sent()
    assert SHARED not in sent
    assert OTHER in sent


@pytest.mark.parametrize("why", ["paths", "excludes", "unreadable", "same-text", "failed"])
def test_a_file_claude_code_may_not_load_keeps_crews_copy(home, monkeypatch, why):
    steering = home / ".kiro" / "steering" / "shared.md"
    rule = home / ".claude" / "rules" / "shared.md"
    if why == "same-text":
        _write(rule, steering.read_text(encoding="utf-8"))
    else:
        _link(rule, steering)
    if why == "paths":
        _write(steering, f'---\npaths:\n  - "src/**/*.ts"\n---\n{SHARED}\n')
    elif why == "excludes":
        _write(home / ".claude" / "settings.json", '{"claudeMdExcludes": ["**/shared.md"]}')
    elif why == "unreadable":
        monkeypatch.setattr(plan, "safe_read_prefix", lambda *_a, **_k: None)
    elif why == "failed":

        def broken():
            raise ValueError("no")

        monkeypatch.setattr(plan, "claude_user_tier_files", broken)
    assert SHARED in _sent()


def test_the_steering_list_says_claude_code_loads_it(home, monkeypatch):
    from kiro_crew.dashboard.handlers import chat_steering

    _link(home / ".claude" / "rules" / "shared.md", home / ".kiro" / "steering" / "shared.md")
    monkeypatch.setattr(chat_steering, "_resolved_agent", lambda *_a: (None, False))
    rows = chat_steering._plan_blocking(
        SimpleNamespace(mode="", agent=""), "main", None, (), PROVIDER_CLAUDE_CODE, False
    )
    by_name = {r["name"]: (r["reaches"], r["reason"], r["switch"]) for r in rows}
    assert by_name["shared.md"] == (
        plan.REACHES_HARNESS,
        plan.REASON_HARNESS_NATIVE,
        plan.SWITCH_UNAVAILABLE,
    )
    assert by_name["other.md"] == (plan.REACHES_YES, "", plan.SWITCH_ON)


def test_a_member_snapshot_leaves_the_file_to_claude_code(env, monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    shared = _write(Path.home() / ".kiro" / "steering" / "shared.md", f"{SHARED}\n")
    _write(Path.home() / ".kiro" / "steering" / "other.md", f"{OTHER}\n")
    _link(Path.home() / ".claude" / "rules" / "shared.md", shared)
    # The member's Soul is core: it stays even when the user tier loads it too.
    _link(Path.home() / ".claude" / "rules" / "soul.md", env.project / "SOUL.md")

    def snapshot(provider_type: str, **kwargs) -> str:
        return env.builder._build_v2_essentials(
            env.store,
            member=env.member,
            project=str(env.project),
            provider_type=provider_type,
            **kwargs,
        )

    claude = snapshot(PROVIDER_CLAUDE_CODE)
    assert SHARED not in claude
    assert OTHER in claude
    assert "Project Soul: write with empathy." in claude
    assert SHARED in snapshot("codex")
    # A validation pass measures the largest envelope, so it keeps every guide.
    assert SHARED in snapshot(PROVIDER_CLAUDE_CODE, profile_overrides={"preferences.md": "x"})


def test_only_a_claude_code_label_has_user_files(home):
    _write(home / ".claude" / "CLAUDE.md", "Mine.\n")
    assert agent_spec.harness_user_files("kas") == frozenset()
    assert agent_spec.harness_user_files(None) == frozenset()
    assert len(agent_spec.harness_user_files(PROVIDER_CLAUDE_CODE)) == 1
