# SPDX-License-Identifier: Apache-2.0
"""A Bot's file judged off KAS on what it adds to the worker base.

The worker base reaches every worker without the Bot's file, so a hook the file
repeats from the base, on an event the backend fires, is no policy of the file's
own: a backend that applies no spec policy must not refuse the worker for it. A
repeated entry the backend does not run (a ``preToolUse`` check on claude, a
permission rule, a tool setting) and anything the file adds beyond the base still
refuse.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import mate_worker, mate_worker_kit
from kiro_crew.agent_sdk.backends import ACP_BACKEND_PI
from kiro_crew.config import paths
from kiro_crew.mate_spec_policy import SpecPolicyUncarried

BASE_HOOK = {"matcher": "execute_bash", "command": "crew-audit.sh"}
BASE_CHECK = {"matcher": "execute_bash", "command": "crew-check.sh"}
OWN_HOOK = {"matcher": "execute_bash", "command": "bot-audit.sh"}
BASE_RULE = {"capability": "web_fetch", "effect": "allow"}
DENY = {"capability": "filesystem", "match": ["/etc/**"], "effect": "deny"}
BASE_SETTING = {"allowedPaths": ["~/notes"]}

WORKER_BASE = {
    "name": "kirocrew-mate-worker",
    "prompt": "base",
    "tools": ["*"],
    "allowedTools": ["fs_read"],
    "mcpServers": {},
    "hooks": {"postToolUse": [BASE_HOOK], "preToolUse": [BASE_CHECK]},
    "permissions": {"rules": [BASE_RULE]},
    "toolsSettings": {"fs_write": BASE_SETTING},
}


@pytest.fixture(autouse=True)
def _no_ceiling(_floor_monkeypatch):
    from kiro_crew.platform import governance

    _floor_monkeypatch.setattr(
        governance, "sanitize_agent_config_governance", lambda spec, **_k: None
    )


def _bot_file(monkeypatch, tmp_path, policy: dict) -> None:
    spec = {"name": "pixel", "prompt": "Bot.", "tools": ["*"], "mcpServers": {}, **policy}
    (tmp_path / "pixel.json").write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.setattr(paths, "mate_agents_dir", lambda: tmp_path)
    monkeypatch.setattr(mate_worker, "mate_file_for_member", lambda member_id, config=None: "pixel")
    monkeypatch.setattr(mate_worker_kit, "_worker_base_or_none", lambda: dict(WORKER_BASE))


def _resolve() -> dict:
    return mate_worker.resolve_worker_spec(
        dict(WORKER_BASE), "m-1", refuse_spec_policy=True, spec_policy_backend="claude"
    )


def test_an_observer_hook_the_base_already_holds_does_not_refuse_the_worker(monkeypatch, tmp_path):
    _bot_file(monkeypatch, tmp_path, {"hooks": {"postToolUse": [BASE_HOOK]}})
    merged = _resolve()
    assert merged["hooks"]["postToolUse"] == [BASE_HOOK]
    assert mate_worker.kas_only_worker_fields("m-1", "claude") == ()


def test_a_hook_the_base_does_not_hold_still_refuses(monkeypatch, tmp_path):
    _bot_file(monkeypatch, tmp_path, {"hooks": {"postToolUse": [BASE_HOOK, OWN_HOOK]}})
    with pytest.raises(SpecPolicyUncarried) as caught:
        _resolve()
    assert caught.value.fields == ["hooks"]
    assert mate_worker.kas_only_worker_fields("m-1", "claude") == ("hooks",)


def test_a_base_held_check_claude_never_fires_still_refuses(monkeypatch, tmp_path):
    _bot_file(monkeypatch, tmp_path, {"hooks": {"preToolUse": [BASE_CHECK]}})
    with pytest.raises(SpecPolicyUncarried) as caught:
        _resolve()
    assert caught.value.fields == ["hooks"]
    assert mate_worker.kas_only_worker_fields("m-1", "claude") == ("hooks",)


def test_a_base_held_rule_still_refuses_off_kas(monkeypatch, tmp_path):
    _bot_file(monkeypatch, tmp_path, {"permissions": {"rules": [BASE_RULE]}})
    with pytest.raises(SpecPolicyUncarried) as caught:
        _resolve()
    assert caught.value.fields == ["permissions"]
    assert mate_worker.kas_only_worker_fields("m-1", "claude") == ("permissions",)


def test_a_deny_rule_beside_a_base_held_rule_still_refuses(monkeypatch, tmp_path):
    _bot_file(monkeypatch, tmp_path, {"permissions": {"rules": [BASE_RULE, DENY]}})
    with pytest.raises(SpecPolicyUncarried) as caught:
        _resolve()
    assert caught.value.fields == ["permissions"]
    assert mate_worker.kas_only_worker_fields("m-1", "claude") == ("permissions",)


def test_a_base_held_tool_setting_still_shows_for_the_harness(monkeypatch, tmp_path):
    _bot_file(monkeypatch, tmp_path, {"toolsSettings": {"fs_write": BASE_SETTING}})
    assert mate_worker.kas_only_worker_fields("m-1", "claude") == ("toolsSettings",)


def test_kas_judges_every_base_held_entry_as_held(monkeypatch, tmp_path):
    _bot_file(
        monkeypatch,
        tmp_path,
        {
            "hooks": {"preToolUse": [BASE_CHECK]},
            "permissions": {"rules": [BASE_RULE]},
            "toolsSettings": {"fs_write": BASE_SETTING},
        },
    )
    from kiro_crew.mate_spec_policy import unheld_policy

    assert (
        unheld_policy(json.loads((tmp_path / "pixel.json").read_text()), WORKER_BASE, "kas") == {}
    )


def test_an_unread_base_judges_the_whole_file(monkeypatch, tmp_path):
    _bot_file(monkeypatch, tmp_path, {"hooks": {"postToolUse": [BASE_HOOK]}})
    monkeypatch.setattr(mate_worker_kit, "_worker_base_or_none", lambda: None)
    assert mate_worker.kas_only_worker_fields("m-1", "claude") == ("hooks",)


KEY = "dashboard:chat-9"


def _worker_session(monkeypatch, tmp_path, policy: dict) -> None:
    """``pixel``'s file beside the worker base on disk; its worker session is ``KEY``."""
    from types import SimpleNamespace

    from kiro_crew.acp import session_mcp

    _bot_file(monkeypatch, tmp_path, policy)
    (tmp_path / "kirocrew-mate-worker.json").write_text(json.dumps(WORKER_BASE), encoding="utf-8")
    monkeypatch.setattr(mate_worker, "globally_disabled_refs", lambda names: [])
    monkeypatch.setattr(session_mcp, "_global_settings", lambda: {})
    monkeypatch.setattr(
        "kiro_crew.execution_context.read_session_execution",
        lambda key, **_kw: SimpleNamespace(member_id="m-1") if key == KEY else None,
    )


def _claude_projection():
    from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE
    from kiro_crew.providers.mirrors.registry import mirror_for

    return mirror_for(ACP_BACKEND_CLAUDE).session_projection(
        "kirocrew-mate-worker", permission_surface_owned=True, session_key=KEY
    )


def test_the_claude_worker_start_takes_a_base_held_observer_hook(monkeypatch, tmp_path):
    _worker_session(monkeypatch, tmp_path, {"hooks": {"postToolUse": [BASE_HOOK]}})
    assert _claude_projection() is not None


def test_the_claude_worker_start_refuses_a_base_held_check(monkeypatch, tmp_path):
    _worker_session(monkeypatch, tmp_path, {"hooks": {"preToolUse": [BASE_CHECK]}})
    with pytest.raises(SpecPolicyUncarried) as caught:
        _claude_projection()
    assert caught.value.fields == ["hooks"]


@pytest.mark.parametrize("backend", [ACP_BACKEND_PI, ""])
def test_a_backend_that_fires_no_spec_hook_sets_nothing_of_the_base_aside(backend):
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.mate_spec_policy import policy_of, unheld_policy

    caps = capabilities_for(backend)
    assert not caps.crew_fires_spec_hooks and not caps.crew_fires_spec_observer_hooks
    assert unheld_policy(WORKER_BASE, WORKER_BASE, backend) == policy_of(WORKER_BASE)


def test_the_claude_worker_deny_rules_take_a_base_held_observer_hook(monkeypatch, tmp_path):
    from kiro_crew.acp.session_mcp_crewmate import crewmate_worker_deny_rules

    _worker_session(monkeypatch, tmp_path, {"hooks": {"postToolUse": [BASE_HOOK]}})
    rules = crewmate_worker_deny_rules(
        "kirocrew-mate-worker", work_dir=None, session_key=KEY, backend="claude"
    )
    assert rules == []
