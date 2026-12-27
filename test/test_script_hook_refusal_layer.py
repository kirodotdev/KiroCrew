"""Script-hook refusals name the layer and, for a profile, the profile that refused.

A commands-list, hooks-list or event refusal tells an operator which policy or
profile file to edit, without including the hook command. These tests drive the
refusal builders with a policy and with one of several profiles, and compare
the named profile/layer with what ``policy explain`` reports for the same
session.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from kiro_crew.platform.governance import parse_policy, parse_profile

SCOPE = "capabilities.script_hooks"
SECRET_COMMAND = "relay --token=s3cr3t-value"


def _policy(
    *,
    enabled: bool = True,
    events: list[str] | None = None,
    hooks: list[str] | None = None,
    commands: list[str] | None = None,
) -> object:
    scopes: dict = {}
    if events is not None:
        scopes["events"] = {"mode": "allow", "allow": events}
    if hooks is not None:
        scopes["hooks"] = {"mode": "allow", "allow": hooks}
    if commands is not None:
        scopes["commands"] = {"mode": "allow", "allow": commands}
    gate: dict = {"enabled": enabled}
    if scopes:
        gate["scopes"] = scopes
    return parse_policy(
        {"version": 1, "boot": {"fail_closed": True}, "capabilities": {"script_hooks": gate}}
    )


def _profile(
    name: str = "cron",
    *,
    enabled: bool = True,
    events: list[str] | None = None,
    hooks: list[str] | None = None,
    commands: list[str] | None = None,
) -> object:
    scopes: dict = {}
    if events is not None:
        scopes["events"] = {"mode": "allow", "allow": events}
    if hooks is not None:
        scopes["hooks"] = {"mode": "allow", "allow": hooks}
    if commands is not None:
        scopes["commands"] = {"mode": "allow", "allow": commands}
    gate: dict = {"enabled": enabled}
    if scopes:
        gate["scopes"] = scopes
    return parse_profile(
        {
            "name": name,
            "bind": {"type": "surface", "id": "cron" if name == "cron" else "slack"},
            "capabilities": {"script_hooks": gate},
        }
    )


def _install(
    monkeypatch: pytest.MonkeyPatch,
    *,
    policy: object | None,
    profiles: dict[str, object] | None = None,
    default_profile: object | None = None,
) -> None:
    from kiro_crew.platform import context as pc
    from kiro_crew.platform import governance_profiles as gp

    monkeypatch.setattr("kiro_crew.edition.EDITION", "oss")
    real = pc.current_context()
    ctx = SimpleNamespace(governance=policy, security=real.security)
    monkeypatch.setattr(pc, "current_context", lambda: ctx)
    by_key = profiles or {}
    monkeypatch.setattr(
        gp,
        "resolve_active_scope",
        lambda session_key="", **_: by_key.get(session_key, default_profile),
    )


def _spec_hook(agent: str = "mate", command: str = "exit 0") -> object:
    from kiro_crew.agent_sdk.spec_hooks import _convert

    hooks, _ = _convert(agent, {"hooks": {"preToolUse": [{"command": command}]}})
    return dataclasses.replace(hooks[0], spec_origin="user")


def _explain(policy: object | None, scope: str, item: str, session_key: str) -> dict:
    from kiro_crew.cli_commands_security import _explain_record

    return _explain_record(policy, scope, item, session_key, "", "")


def _fail_closed() -> SimpleNamespace:
    return SimpleNamespace(
        permitted=False,
        layer="",
        rule="default",
        reason="governance error; denied (fail-closed)",
    )


def test_commands_refusal_names_the_profile_that_refused_and_never_its_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.hook_event_governance import hook_refusal
    from kiro_crew.hooks import ScriptHook

    policy = _policy(commands=["exit 0", SECRET_COMMAND])
    cron = _profile("cron", commands=["exit 0"])
    _install(monkeypatch, policy=policy, default_profile=cron)
    hook = ScriptHook(id="relay1", name="relay", event="PreToolUse", command=SECRET_COMMAND)

    refused = hook_refusal("cron:job:1", hook)

    assert refused is not None
    assert f"not in {SCOPE}.scopes.commands" in refused
    assert "profile 'cron'" in refused
    assert "profile layer" in refused
    assert SECRET_COMMAND not in refused
    assert "s3cr3t-value" not in refused
    explained = _explain(policy, SCOPE, f"commands:{SECRET_COMMAND}", "cron:job:1")
    assert explained["profile"] == "cron" and explained["layer"] == "profile"


def test_commands_refusal_names_the_policy_layer_when_policy_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.hook_event_governance import hook_refusal
    from kiro_crew.hooks import ScriptHook

    policy = _policy(commands=["exit 0"])
    cron = _profile("cron")
    _install(monkeypatch, policy=policy, default_profile=cron)
    hook = ScriptHook(id="relay1", name="relay", event="PreToolUse", command=SECRET_COMMAND)

    refused = hook_refusal("cron:job:1", hook)

    assert refused is not None
    assert "policy layer" in refused
    assert "profile 'cron'" not in refused
    assert SECRET_COMMAND not in refused
    explained = _explain(policy, SCOPE, f"commands:{SECRET_COMMAND}", "cron:job:1")
    assert explained["profile"] == "cron" and explained["layer"] == "policy"


def test_hooks_list_refusal_names_the_profile_that_refused_and_never_the_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.hook_event_governance import hook_refusal

    policy = _policy()
    cron = _profile("cron", hooks=["other/PreToolUse/1"])
    _install(monkeypatch, policy=policy, default_profile=cron)
    hook = _spec_hook(command=SECRET_COMMAND)

    refused = hook_refusal("cron:job:1", hook)

    assert refused is not None
    assert "hooks list" in refused
    assert "profile 'cron'" in refused
    assert "profile layer" in refused
    assert "security policy's hooks list" not in refused
    assert "s3cr3t-value" not in refused
    explained = _explain(policy, SCOPE, "hooks:mate/PreToolUse/1", "cron:job:1")
    assert explained["profile"] == "cron" and explained["layer"] == "profile"


def test_hooks_list_refusal_names_the_policy_layer_when_policy_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.hook_event_governance import hook_refusal

    policy = _policy(hooks=["other/PreToolUse/1"])
    _install(monkeypatch, policy=policy, default_profile=None)
    refused = hook_refusal("cron:job:1", _spec_hook())

    assert refused is not None
    assert "security policy's hooks list" in refused
    assert "policy layer" in refused
    explained = _explain(policy, SCOPE, "hooks:mate/PreToolUse/1", "cron:job:1")
    assert explained["profile"] is None and explained["layer"] == "policy"


def test_event_refusal_names_the_profile_that_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.hook_event_governance import event_refusal

    policy = _policy(events=["PreToolUse", "Stop"])
    cron = _profile("cron", events=["AgentSpawn"])
    _install(monkeypatch, policy=policy, default_profile=cron)

    refused = event_refusal("cron:job:1", "Stop")

    assert refused is not None
    assert "hook event 'Stop'" in refused
    assert "profile 'cron'" in refused
    assert "profile layer" in refused
    assert "security policy" not in refused
    explained = _explain(policy, SCOPE, "events:Stop", "cron:job:1")
    assert explained["profile"] == "cron" and explained["layer"] == "profile"


def test_event_refusal_names_the_policy_layer_when_policy_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.hook_event_governance import event_refusal

    policy = _policy(events=["PreToolUse"])
    _install(monkeypatch, policy=policy, default_profile=None)

    refused = event_refusal("cron:job:1", "Stop")

    assert refused is not None
    assert "refused by the security policy" in refused
    assert "policy layer" in refused
    explained = _explain(policy, SCOPE, "events:Stop", "cron:job:1")
    assert explained["profile"] is None and explained["layer"] == "policy"


def test_with_several_profiles_the_refusal_names_the_one_resolved_for_the_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.hook_event_governance import event_refusal, hook_refusal
    from kiro_crew.hooks import ScriptHook

    policy = _policy()
    cron = _profile("cron", commands=["exit 0"], hooks=["*"])
    slack = _profile("slack", commands=["exit 0", SECRET_COMMAND], hooks=["*"])
    _install(
        monkeypatch,
        policy=policy,
        profiles={"cron:job:1": cron, "slack:thread:1": slack},
    )
    hook = ScriptHook(id="relay1", name="relay", event="PreToolUse", command=SECRET_COMMAND)

    cron_refusal = hook_refusal("cron:job:1", hook)
    assert cron_refusal is not None
    assert f"not in {SCOPE}.scopes.commands" in cron_refusal
    assert "profile 'cron'" in cron_refusal
    assert "profile 'slack'" not in cron_refusal
    assert SECRET_COMMAND not in cron_refusal
    assert "s3cr3t-value" not in cron_refusal
    assert hook_refusal("slack:thread:1", hook) is None

    # The same profile/layer pair policy explain reports for the hook's session.
    explained = _explain(policy, SCOPE, f"commands:{SECRET_COMMAND}", "cron:job:1")
    assert explained["profile"] == "cron" and explained["layer"] == "profile"
    assert (
        _explain(policy, SCOPE, f"commands:{SECRET_COMMAND}", "slack:thread:1")["verdict"]
        == "ALLOWED"
    )

    cron_only = _profile("cron", events=["Stop"])
    slack_only = _profile("slack", events=["PreToolUse"])
    _install(
        monkeypatch,
        policy=policy,
        profiles={"cron:job:1": cron_only, "slack:thread:1": slack_only},
    )
    assert event_refusal("cron:job:1", "Stop") is None
    slack_event = event_refusal("slack:thread:1", "Stop")
    assert slack_event is not None
    assert "profile 'slack'" in slack_event
    assert "profile 'cron'" not in slack_event


def test_unaudited_hook_refusal_names_the_same_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.hook_event_governance import hook_refusal_without_audit

    policy = _policy()
    cron = _profile("cron", hooks=["other/PreToolUse/1"])
    _install(monkeypatch, policy=policy, default_profile=cron)

    refused = hook_refusal_without_audit("cron:job:1", _spec_hook())

    assert refused is not None
    assert "profile 'cron'" in refused
    assert "profile layer" in refused


def test_a_fail_closed_command_refusal_does_not_blame_the_security_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.hook_event_governance import COMMANDS_LIST, hook_refusal
    from kiro_crew.hooks import ScriptHook
    from kiro_crew.platform import governance_profiles as gp

    monkeypatch.setattr(gp, "vet_and_audit", lambda *a, **k: SimpleNamespace(permitted=True))
    monkeypatch.setattr(gp, "governance_permits", lambda *a, **k: _fail_closed())
    hook = ScriptHook(id="relay1", name="relay", event="PreToolUse", command=SECRET_COMMAND)

    refused = hook_refusal("cron:job:1", hook)

    assert refused == f"hook 'relay' is not in {COMMANDS_LIST}"
    assert "security policy" not in refused
    assert SECRET_COMMAND not in refused
    assert "s3cr3t-value" not in refused


def test_a_fail_closed_hooks_list_refusal_keeps_the_base_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.hook_event_governance import hook_refusal
    from kiro_crew.platform import governance_profiles as gp

    monkeypatch.setattr(gp, "vet_and_audit", lambda *a, **k: _fail_closed())

    refused = hook_refusal("cron:job:1", _spec_hook())

    assert refused == "hook 'mate/PreToolUse/1' is not in the hooks list"
    assert "security policy" not in refused


def test_a_fail_closed_event_refusal_does_not_blame_the_security_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.hook_event_governance import event_refusal
    from kiro_crew.platform import governance_profiles as gp

    monkeypatch.setattr(gp, "governance_permits", lambda *a, **k: _fail_closed())

    refused = event_refusal("cron:job:1", "Stop")

    assert refused == "hook event 'Stop' refused by governance (fail-closed)"
    assert "security policy" not in refused
