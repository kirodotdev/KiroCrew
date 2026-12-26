"""A scoped shell ``ask`` or ``deny`` rule on KAS keeps only the commands it covers
at the prompt.

Beside a plain shell grant, ``{"capability": "shell", "match": ["sudo *"],
"effect": "ask"}`` restricts only the commands its globs cover. The projection
lifts the grant into the spec-denies record with the rule's globs
(``askedCommands``), and the gate answers only a command none of them may match
and that KAS itself, on that request, judged and matched to no rule
(``kas_spec_denies.with_kas_verdict``). Under a PreToolUse hook on the shell, KAS
naming the hook's own unscoped ``ask`` counts as no rule, and a rule's ``exclude``
carves the commands it names back out (``askedRules``).
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest
from test_tool_call_classification_kas import _kas_builtin_flow

from kiro_crew.acp import kas_agents, kas_spec_denies
from kiro_crew.acp.kas_permissions import (
    CREW_ANSWERED_BUILTINS_KEY,
    CREW_ANSWERED_COMMANDS_KEY,
    CREW_SPEC_DENIES_KEY,
    _shell_glob_pattern,
)
from kiro_crew.acp.kas_spec_denies import projected_spec_denies
from kiro_crew.acp.kas_subagent_targets import _record_refuses
from kiro_crew.acp.types import AcpEvent
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.hooks import (
    TOOL_AUTO_APPROVE,
    HookManager,
    HooksConfig,
    ToolCall,
    hook_gate_kwargs,
)
from kiro_crew.platform import allowed_commands
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.spec_denied_gate import denied_grant_applies
from kiro_crew.platform.spec_denied_grant import SpecDeniedGrant


@pytest.fixture(autouse=True)
def _no_profiles(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    _floor_monkeypatch.setattr(gp, "_PROFILES_DIR", profiles)
    gp.reset_store()
    yield
    gp.reset_store()
    ctx_mod.reset_context()


def _issue_spec(*shell_rules: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": "a",
        "prompt": "p",
        "allowedTools": ["read", "write", "shell", "grep", "glob"],
        "toolsSettings": {"write": {"allowedPaths": ["./**"]}},
        "permissions": {
            "rules": [
                {"capability": "fs_read", "effect": "allow"},
                {"capability": "fs_write", "match": ["./**"], "effect": "allow"},
                {"capability": "shell", "effect": "allow"},
                *shell_rules,
            ]
        },
    }


_SUDO_ASK = {"capability": "shell", "match": ["sudo *"], "effect": "ask"}


def _unmatched(command: str) -> dict[str, Any]:
    """KAS's consent block for a shell command it split and matched to no rule
    (captured live: ``test/fixtures/acp_frames/kas/side-read-only-live.jsonl``)."""
    return {
        "capability": "shell",
        "resource": command,
        "askType": "implicit",
        "triggeringResource": command,
        "workspaceRoot": "/work",
    }


def _params(consent: dict[str, Any] | None) -> dict[str, Any]:
    kiro: dict[str, Any] = {"toolId": "run_command"}
    if consent is not None:
        kiro["consent"] = consent
    return {"sessionId": "s", "_meta": {"kiro": kiro}}


def _judge(
    spec: dict[str, Any],
    command: str,
    consent: dict[str, Any] | None = None,
    hooks: tuple[str, ...] = (),
    own_request: bool = True,
):
    """*command* judged under *spec* with PreToolUse hooks on *hooks*, its request
    carrying *consent* (by default: KAS found no rule for it, so only Crew's own
    reading of the asked globs decides), raised by the session's own agent unless
    *own_request* is false."""
    out = kas_agents.to_client_custom_agent("a", spec, "p", pre_tool_hook_matchers=hooks)
    event: AcpEvent = _kas_builtin_flow(
        "run_command", title="Run Command", kind="execute", raw_input={"command": command}
    )
    event.spec_granted_builtins = frozenset(out.get(CREW_ANSWERED_BUILTINS_KEY, ()))
    event.spec_granted_commands = tuple(out.get(CREW_ANSWERED_COMMANDS_KEY, ()))
    event.spec_denied_grant = kas_spec_denies.with_kas_verdict(
        projected_spec_denies([out], "a", ""),
        _params(_unmatched(command) if consent is None else consent),
        own_request=own_request,
    )
    return HookManager(HooksConfig()).on_tool_call(event.title, **hook_gate_kwargs(event))


def test_the_issue_spec_lifts_the_shell_with_the_asked_globs() -> None:
    out = kas_agents.to_client_custom_agent("a", _issue_spec(_SUDO_ASK), "p")
    answered = out[CREW_ANSWERED_BUILTINS_KEY]
    # write.allowedPaths only grants (`without_grant_only_settings`), so fs_write is answered.
    assert {"fs_read", "fs_write", "glob", "grep"} <= set(answered)
    assert "execute_bash" not in answered
    record = out[CREW_SPEC_DENIES_KEY]
    assert record["builtins"] == ["execute_bash", "execute_pwsh"]
    assert record["askedCommands"] == ["sudo .*"]
    assert record["deniedCommands"] == [] and record["deniedPaths"] == []
    # The ask still reaches the engine, so a sub-agent's call there asks too.
    assert _SUDO_ASK in out["permissions"]["rules"]
    assert not _record_refuses(record)


@pytest.mark.parametrize("effect", ["ask", "deny"])
def test_only_a_command_the_scoped_rule_covers_keeps_its_prompt(effect: str) -> None:
    spec = _issue_spec({**_SUDO_ASK, "effect": effect})
    granted = _judge(spec, "make build")
    assert (granted.action, granted.tier) == (TOOL_AUTO_APPROVE, "spec-builtin-grant")
    for command in ("sudo make build", "make build && sudo rm x"):
        assert _judge(spec, command).action != TOOL_AUTO_APPROVE


@pytest.mark.parametrize(
    "rule",
    [
        {"capability": "shell", "effect": "ask"},
        {"capability": "shell", "match": [], "effect": "ask"},
        {"capability": "shell", "match": ["sudo ?"], "effect": "ask"},
        {"capability": "shell", "match": ["sudo *", 3], "effect": "ask"},
        {"capability": "builtin", "match": ["sudo *"], "effect": "ask"},
    ],
    ids=["unscoped", "empty-match", "unread-glob", "non-string", "meta-capability"],
)
def test_a_rule_crew_cannot_scope_still_withholds_the_whole_shell(rule: dict[str, Any]) -> None:
    spec = _issue_spec(rule)
    out = kas_agents.to_client_custom_agent("a", spec, "p")
    assert "execute_bash" not in out.get(CREW_ANSWERED_BUILTINS_KEY, [])
    assert CREW_SPEC_DENIES_KEY not in out
    assert _judge(spec, "make build").action != TOOL_AUTO_APPROVE


def test_a_glob_past_the_length_bound_lifts_nothing() -> None:
    assert _shell_glob_pattern("sudo " + "x" * 900 + " *") is not None
    glob = "sudo " + "x" * 1100 + " *"
    assert _shell_glob_pattern(glob) is None
    rule = {"capability": "shell", "match": [glob], "effect": "ask"}
    out = kas_agents.to_client_custom_agent("a", _issue_spec(rule), "p")
    assert CREW_SPEC_DENIES_KEY not in out


def test_globs_past_the_bound_lift_nothing() -> None:
    rule = {"capability": "shell", "match": [f"tool{i} *" for i in range(65)], "effect": "ask"}
    out = kas_agents.to_client_custom_agent("a", _issue_spec(rule), "p")
    assert CREW_SPEC_DENIES_KEY not in out


def test_a_scoped_ask_beside_a_denied_command_records_both() -> None:
    spec = _issue_spec(_SUDO_ASK)
    spec["toolsSettings"] = {"shell": {"deniedCommands": ["make clean"]}}
    record = kas_agents.to_client_custom_agent("a", spec, "p")[CREW_SPEC_DENIES_KEY]
    assert record["builtins"] == ["execute_bash", "execute_pwsh"]
    assert record["askedCommands"] == ["sudo .*"]
    assert record["deniedCommands"] == ["make clean"]
    assert _judge(spec, "make build").action == TOOL_AUTO_APPROVE
    assert _judge(spec, "sudo make build").action != TOOL_AUTO_APPROVE


def test_a_command_the_asked_globs_cannot_judge_keeps_its_prompt() -> None:
    lifted = SpecDeniedGrant(builtins=frozenset({"execute_bash"}))
    asked = dataclasses.replace(lifted, asked_commands=("sudo .*",))
    names = ("execute_bash",)
    for command, match, granted in (("ls", False, True), ("ls $(id)", None, False)):
        assert allowed_commands.denied_match(asked.asked_commands, command) is match
        call = ToolCall(title="Run Command", is_shell=True, command=command)
        assert denied_grant_applies(dataclasses.replace(call, spec_denied_grant=lifted), names)
        verdict = dataclasses.replace(asked, kas_unmatched=command)
        call = dataclasses.replace(call, spec_denied_grant=verdict)
        assert denied_grant_applies(call, names) is granted


def test_a_malformed_asked_list_grants_nothing() -> None:
    out = kas_agents.to_client_custom_agent("a", _issue_spec(_SUDO_ASK), "p")
    out[CREW_SPEC_DENIES_KEY] = {**out[CREW_SPEC_DENIES_KEY], "askedCommands": "sudo .*"}
    assert projected_spec_denies([out], "a", "") is None


@pytest.mark.parametrize(
    "consent",
    [
        {},
        {**_unmatched("make build"), "askType": "explicit", "matchedRule": _SUDO_ASK},
        {k: v for k, v in _unmatched("make build").items() if k != "triggeringResource"},
        {**_unmatched("make build"), "triggeringResource": "build"},
        {**_unmatched("make build"), "resource": "make", "triggeringResource": "make"},
        {**_unmatched("make build"), "capability": "fs_write"},
    ],
    ids=["empty-consent", "kas-matched-a-rule", "not-split", "piece", "other-command", "not-shell"],
)
def test_the_lifted_shell_waits_on_kas_finding_no_rule_for_the_command(
    consent: dict[str, Any],
) -> None:
    """Crew's globs clear ``make build``; it is answered only when KAS's own consent on
    the request says KAS split the command and matched it to no rule."""
    spec = _issue_spec(_SUDO_ASK)
    assert _judge(spec, "make build").action == TOOL_AUTO_APPROVE
    assert _judge(spec, "make build", consent=consent).action != TOOL_AUTO_APPROVE


def test_the_session_handle_stamps_kas_verdict_on_its_own_request_only() -> None:
    from test_kas_spec_builtin_grant import _handle

    from kiro_crew.acp.types import JsonRpcMessage

    out = kas_agents.to_client_custom_agent("a", _issue_spec(_SUDO_ASK), "p")
    handle = _handle(ACP_BACKEND_KAS)
    handle.kas_spec_denies = projected_spec_denies([out], "a", "")
    stamped = []
    for consent in (_unmatched("make build"), None):
        params = {
            **_params(consent),
            "sessionId": "own-sid",
            "toolCall": {"toolCallId": "tc-1", "status": "pending", "title": "Run Command"},
            "options": [{"optionId": "accept", "name": "Allow", "kind": "allow_once"}],
        }
        msg = JsonRpcMessage(id=7, method="session/request_permission", params=params)
        event = handle._build_permission_event(msg)
        assert event is not None
        stamped.append(event.spec_denied_grant.kas_unmatched)
    assert stamped == ["make build", ""]
    assert handle.kas_spec_denies.kas_unmatched == ""


_ALLOWS = ["cat *", "git status"]
_REDIRECT_DENY = {"capability": "shell", "match": ["* >*", "*>>*"], "effect": "deny"}
_CATCH_ALL = {"capability": "shell", "match": ["*"], "exclude": _ALLOWS, "effect": "deny"}
_HOOK_ASK = {"capability": "shell", "effect": "ask"}
_SHELL_HOOK = ("execute_bash",)


def _allow_spec(*rules: dict[str, Any]) -> dict[str, Any]:
    allow = {"capability": "shell", "match": _ALLOWS, "effect": "allow"}
    return {
        "name": "a",
        "prompt": "p",
        "tools": ["read", "shell"],
        "permissions": {"rules": [allow, *rules]},
    }


def _matched(command: str, rule: dict[str, Any] = _HOOK_ASK) -> dict[str, Any]:
    """KAS's consent for a shell command whose most restrictive matching rule is *rule*."""
    return {**_unmatched(command), "askType": "explicit", "matchedRule": rule}


@pytest.mark.parametrize(
    "rules", [(_REDIRECT_DENY,), (_REDIRECT_DENY, _CATCH_ALL)], ids=["scoped-deny", "catch-all"]
)
def test_a_shell_hook_leaves_a_spec_allowed_command_answered(rules: tuple[Any, ...]) -> None:
    spec = _allow_spec(*rules)
    out = kas_agents.to_client_custom_agent("a", spec, "p", pre_tool_hook_matchers=_SHELL_HOOK)
    assert _HOOK_ASK in out["permissions"]["rules"]
    assert out[CREW_SPEC_DENIES_KEY].get("hookShellAsk") is True
    granted = _judge(spec, "git status", _matched("git status"), _SHELL_HOOK)
    assert (granted.action, granted.tier) == (TOOL_AUTO_APPROVE, "spec-builtin-grant")
    for command in ("cat x > f", "make build"):
        assert _judge(spec, command, _matched(command), _SHELL_HOOK).action != TOOL_AUTO_APPROVE


@pytest.mark.parametrize(
    "hooks, rules, matched, own_request",
    [
        ((), (_REDIRECT_DENY,), _HOOK_ASK, True),
        (_SHELL_HOOK, (_REDIRECT_DENY, _SUDO_ASK), _SUDO_ASK, True),
        (_SHELL_HOOK, (_REDIRECT_DENY, _HOOK_ASK), _HOOK_ASK, True),
        (_SHELL_HOOK, (_REDIRECT_DENY,), _HOOK_ASK, False),
    ],
    ids=["no-hook", "author-scoped-ask", "author-unscoped-ask", "sub-agent-request"],
)
def test_only_the_hooks_own_ask_counts_as_no_rule(
    hooks: tuple[str, ...], rules: tuple[Any, ...], matched: dict[str, Any], own_request: bool
) -> None:
    spec = _allow_spec(*rules)
    consent = _matched("git status", matched)
    judged = _judge(spec, "git status", consent, hooks, own_request=own_request)
    assert judged.action != TOOL_AUTO_APPROVE


def test_the_session_handle_counts_the_hooks_ask_on_its_own_agents_request_only() -> None:
    from test_kas_spec_builtin_grant import _handle

    from kiro_crew.acp.types import JsonRpcMessage

    spec = _allow_spec(_REDIRECT_DENY)
    out = kas_agents.to_client_custom_agent("a", spec, "p", pre_tool_hook_matchers=_SHELL_HOOK)
    handle = _handle(ACP_BACKEND_KAS)
    handle.kas_spec_denies = projected_spec_denies([out], "a", "")
    stamped = []
    for requester in ({}, {"requester": {"subagent": {"agentName": "b", "depth": 1}}}):
        params = _params(_matched("git status"))
        params["_meta"]["kiro"].update(requester)
        params.update(
            sessionId="own-sid",
            toolCall={"toolCallId": "tc-1", "status": "pending", "title": "Run Command"},
            options=[{"optionId": "accept", "name": "Allow", "kind": "allow_once"}],
        )
        msg = JsonRpcMessage(id=7, method="session/request_permission", params=params)
        event = handle._build_permission_event(msg)
        assert event is not None
        unmatched = getattr(event.spec_denied_grant, "kas_unmatched", "")
        stamped.append((event.native_child_call, unmatched))
    assert stamped == [(False, "git status"), (True, "")]


def test_rules_too_many_to_carry_with_their_excludes_still_lift_by_their_match() -> None:
    carve_outs = [f"git cmd{n}" for n in range(64)]
    spec = _allow_spec(
        {"capability": "shell", "match": ["git *"], "exclude": carve_outs, "effect": "deny"}
    )
    record = kas_agents.to_client_custom_agent("a", spec, "p")[CREW_SPEC_DENIES_KEY]
    assert (record["askedCommands"], "askedRules" in record) == (["git .*"], False)
    assert _judge(spec, "cat x").action == TOOL_AUTO_APPROVE
    assert _judge(spec, "git status").action != TOOL_AUTO_APPROVE


@pytest.mark.parametrize(
    "spec, command, answered",
    [
        (_allow_spec(_CATCH_ALL), "git status", True),
        (_allow_spec(_CATCH_ALL), "cat x", True),
        (_allow_spec({**_CATCH_ALL, "exclude": ["cat *"]}), "git status", False),
        (_allow_spec({**_CATCH_ALL, "exclude": ["git st?tus"]}), "git status", False),
        (_issue_spec({**_CATCH_ALL, "exclude": ["make *"]}), "make build", True),
        (_issue_spec({**_CATCH_ALL, "exclude": ["make *"]}), "make build; rm x", False),
    ],
    ids=["excluded", "excluded-glob", "not-excluded", "unread-exclude", "builtin", "chain"],
)
def test_a_lifted_rule_covers_what_its_exclude_does_not_carve_out(
    spec: dict[str, Any], command: str, answered: bool
) -> None:
    assert (_judge(spec, command).action == TOOL_AUTO_APPROVE) is answered


def _denied_spec(*shell_rules: dict[str, Any]) -> dict[str, Any]:
    spec = _issue_spec(*shell_rules)
    spec["toolsSettings"] = {"shell": {"deniedCommands": ["make clean"]}}
    return spec


def test_crews_own_gate_only_shell_ask_leaves_a_granted_command_answered() -> None:
    """A ``deniedCommands`` record gets Crew's unscoped shell ask on the wire
    (``kas_gate_only_asks``); KAS then names that ask as the matched rule, and the
    command neither restriction covers is still answered, as under a hook's ask."""
    spec = _denied_spec(_SUDO_ASK)
    granted = _judge(spec, "make build", _matched("make build"))
    assert (granted.action, granted.tier) == (TOOL_AUTO_APPROVE, "spec-builtin-grant")
    for command in ("sudo make build", "make clean"):
        assert _judge(spec, command, _matched(command)).action != TOOL_AUTO_APPROVE


@pytest.mark.parametrize(
    "rules, own_request, scope",
    [
        ((_SUDO_ASK, _HOOK_ASK), True, "agent"),
        ((_SUDO_ASK,), False, "agent"),
        ((_SUDO_ASK,), True, "user"),
        ((_SUDO_ASK,), True, "organization"),
    ],
    ids=["author-unscoped-ask", "sub-agent-request", "user-rule-file", "organisation"],
)
def test_crews_shell_ask_does_not_lift_another_ask_or_a_sub_agents_request(
    rules: tuple[Any, ...], own_request: bool, scope: str
) -> None:
    consent = {**_matched("make build"), "scope": scope}
    judged = _judge(_denied_spec(*rules), "make build", consent, own_request=own_request)
    assert judged.action != TOOL_AUTO_APPROVE
