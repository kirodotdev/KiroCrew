"""A KAS built-in the agent spec grants in ``allowedTools`` runs without a prompt,
and Crew's own checks still run on it.

The KAS projection keeps the shell and filesystem families at ``ask``
(``kas_permissions.WITHHELD_FROM_AUTO_APPROVE``): an allow rule would make KAS run
the call with no permission request, so the deny floor and the sensitive-path check
would never see it. Each call therefore raises ``session/request_permission``, and
the gate's ``spec-builtin-grant`` tier answers it on the spec's behalf -- after every
deny tier and governance. These tests pin both directions:

* granted and safe -> auto-approved by ``spec-builtin-grant`` (no prompt);
* granted but refused by the deny floor or the sensitive-path check -> denied;

and the plumbing that carries the grant from the projection to the gate: the entry
key, its removal from the wire, the session record, a mode switch, and the handle
stamping only its OWN requests.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from denied_builtins_on import config_with_builtins_on, manager_with_builtins_on
from test_tool_call_classification_kas import _kas_builtin_flow

from kiro_crew.acp import kas_agents, kas_spec_carry
from kiro_crew.acp._dispatch import attach_kas_custom_agents
from kiro_crew.acp.kas_permissions import (
    CREW_ANSWERED_BUILTINS_KEY,
    WITHHELD_FROM_AUTO_APPROVE,
    crew_answered_builtins,
)
from kiro_crew.acp.types import AcpEvent, JsonRpcMessage
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.dashboard.chat_turn.tool_approval import _spec_keys_notice
from kiro_crew.hooks import (
    TOOL_ALLOW,
    TOOL_AUTO_APPROVE,
    TOOL_DENY,
    HookManager,
    hook_gate_kwargs,
)
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.bootstrap import build_default_context
from kiro_crew.platform.governance import parse_policy

_HOME = Path.home()
#: Spelled in two pieces so this file's own text is not one destructive command line.
_DESTRUCTIVE = "rm " + "-rf /"


@pytest.fixture(autouse=True)
def _no_profiles(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    _floor_monkeypatch.setattr(gp, "_PROFILES_DIR", profiles)
    gp.reset_store()
    yield
    gp.reset_store()
    ctx_mod.reset_context()


def _install_governance(body: dict[str, Any]) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    base = build_default_context(KiroCrewConfig.load())
    ctx_mod.set_context(dataclasses.replace(base, governance=parse_policy(body)))


def _shell(command: str) -> AcpEvent:
    return _kas_builtin_flow(
        "run_command", title="Run Command", kind="execute", raw_input={"command": command}
    )


def _read(path: str) -> AcpEvent:
    return _kas_builtin_flow("read_file", raw_input={"path": path})


def _judge(event: AcpEvent, grants: set[str] | frozenset[str], **surface: Any):
    event.spec_granted_builtins = frozenset(grants)
    return HookManager(config_with_builtins_on(**surface.pop("config", {}))).on_tool_call(
        event.title, **hook_gate_kwargs(event), **surface
    )


# ── granted and safe: no prompt ───────────────────────────────────────────────


def test_a_granted_shell_command_is_answered_by_crew_without_a_prompt() -> None:
    """``make build`` is not provably read-only, so without the grant it reaches the
    prompt (``allow``); with the spec's ``execute_bash`` grant Crew approves it."""
    event = _shell("make build")
    assert event.kas_builtin_ids and event.mcp_identity_trusted and event.is_shell
    ungranted = _judge(event, set())
    assert (ungranted.action, ungranted.tier) == (TOOL_ALLOW, "")
    granted = _judge(event, {"execute_bash"})
    assert (granted.action, granted.tier) == (TOOL_AUTO_APPROVE, "spec-builtin-grant")


def test_a_granted_edit_is_answered_by_crew_without_a_prompt() -> None:
    event = _kas_builtin_flow(
        "str_replace",
        title="Edit",
        kind="edit",
        raw_input={"path": "/tmp/probe-note.txt", "oldStr": "a", "newStr": "b"},
    )
    assert _judge(event, set()).action == TOOL_ALLOW
    granted = _judge(event, {"fs_write"})
    assert (granted.action, granted.tier) == (TOOL_AUTO_APPROVE, "spec-builtin-grant")


def test_a_granted_read_is_answered_by_crew() -> None:
    granted = _judge(_read("/tmp/probe-note.txt"), {"fs_read"})
    assert (granted.action, granted.tier) == (TOOL_AUTO_APPROVE, "spec-builtin-grant")


# ── granted but refused: the checks still run ─────────────────────────────────


def test_the_deny_floor_still_refuses_a_granted_shell_command() -> None:
    verdict = _judge(_shell(_DESTRUCTIVE), {"execute_bash"})
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "deny-rules")


def test_the_sensitive_path_check_still_refuses_a_granted_read() -> None:
    verdict = _judge(_read(str(_HOME / ".aws" / "credentials")), {"fs_read"})
    assert verdict.action == TOOL_DENY
    assert verdict.tier in ("param-paths", "sensitive-path")


def test_a_governance_deny_still_refuses_a_granted_call() -> None:
    _install_governance(
        {
            "version": 1,
            "boot": {"fail_closed": True},
            "tools": {"mode": "deny", "deny": ["execute_bash"]},
        }
    )
    verdict = _judge(_shell("make build"), {"execute_bash"}, session_key="cli_chat")
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "governance")


def test_a_ceiling_with_an_opinion_on_the_tool_withholds_the_grant() -> None:
    """A ceiling that speaks about ``commands`` at all keeps a permitted command at
    the prompt: the grant is the ceiling's to give, as on every other grant path."""
    _install_governance(
        {
            "version": 1,
            "boot": {"fail_closed": True},
            "commands": {"mode": "deny", "deny": ["*backdoor*"]},
        }
    )
    verdict = _judge(_shell("make build"), {"execute_bash"})
    assert verdict.action == TOOL_ALLOW
    assert verdict.tier != "spec-builtin-grant"


def test_confirm_tools_withholds_the_grant() -> None:
    verdict = _judge(_shell("make build"), {"execute_bash"}, config={"confirm_tools": ["*"]})
    assert verdict.action == TOOL_ALLOW


# ── what the grant never covers ───────────────────────────────────────────────


def test_a_write_grant_does_not_approve_delete_file() -> None:
    """``delete_file`` is governed under ``fs_write`` but never mounted by it."""
    event = _kas_builtin_flow(
        "delete_file", title="Delete", kind="delete", raw_input={"path": "/tmp/probe-note.txt"}
    )
    assert _judge(event, {"fs_write"}).tier != "spec-builtin-grant"


def test_a_powershell_grant_answers_a_kas_shell_call() -> None:
    """Both KAS shell tools reach the permission frame as ``run_command``."""
    granted = _judge(_shell("make build"), {"execute_pwsh"})
    assert (granted.action, granted.tier) == (TOOL_AUTO_APPROVE, "spec-builtin-grant")
    assert _judge(_shell(_DESTRUCTIVE), {"execute_pwsh"}).action == TOOL_DENY


def _facts(event: AcpEvent, grants: set[str], **surface: Any):
    from kiro_crew.hooks import GateFacts, ToolCall

    event.spec_granted_builtins = frozenset(grants)
    return GateFacts(
        manager_with_builtins_on(),
        ToolCall.from_event(event),
        session_key="",
        agent="",
        app="",
        classifier_only=bool(surface.get("classifier_only", False)),
    )


def test_the_shared_helper_takes_an_allow_predicate_that_only_narrows() -> None:
    """``kiro_crew.hooks.grant_spec_builtin`` is the helper another grant reuses:
    its ``allow`` predicate is asked last, with the facts and the call's names, and
    can only withhold."""
    from kiro_crew.hooks import grant_spec_builtin

    seen: list[tuple[str, ...]] = []

    def allow_all(facts: Any, names: tuple[str, ...]) -> bool:
        seen.append(names)
        return True

    facts = _facts(_shell("make build"), {"execute_bash"})
    assert grant_spec_builtin(facts).action == TOOL_AUTO_APPROVE
    assert grant_spec_builtin(facts, allow=allow_all).action == TOOL_AUTO_APPROVE
    assert seen == [("run_command", "execute_bash", "execute_pwsh")]
    assert grant_spec_builtin(facts, allow=lambda facts, names: False) is None
    # The predicate never widens: an ungranted call gets no grant and is not asked.
    seen.clear()
    assert grant_spec_builtin(_facts(_shell("make build"), set()), allow=allow_all) is None
    assert seen == []
    unattended = _facts(_shell("make build"), {"execute_bash"}, classifier_only=True)
    assert grant_spec_builtin(unattended, allow=allow_all) is None


def test_a_grant_for_another_tool_approves_nothing() -> None:
    assert _judge(_shell("make build"), {"fs_read"}).action == TOOL_ALLOW


def test_an_unattended_read_only_surface_ignores_the_grant() -> None:
    verdict = _judge(_shell("make build"), {"execute_bash"}, classifier_only=True)
    assert verdict.action != TOOL_AUTO_APPROVE


@pytest.mark.parametrize(
    "change",
    [
        {"mcp_identity_trusted": False},
        {"kas_builtin_ids": False},
        {"mcp_server_name": "ops"},
        {"tool_name": ""},
    ],
    ids=["untrusted-identity", "not-kas", "mcp-served", "no-identity"],
)
def test_only_a_host_identified_kas_builtin_is_granted(change: dict[str, Any]) -> None:
    event = _shell("make build")
    for name, value in change.items():
        setattr(event, name, value)
    assert _judge(event, {"execute_bash"}).tier != "spec-builtin-grant"


# ── the projection ────────────────────────────────────────────────────────────


def _spec(**extra: Any) -> dict[str, Any]:
    return {"name": "a", "prompt": "p", **extra}


def test_the_projection_records_the_grants_and_relays_no_allow_rule() -> None:
    spec = _spec(
        tools=["*"], allowedTools=["fs_read", "shell", "grep", "glob", "code", "web_fetch"]
    )
    out = kas_agents.to_client_custom_agent("a", spec, "p")
    assert out[CREW_ANSWERED_BUILTINS_KEY] == ["execute_bash", "fs_read", "glob", "grep"]
    rules = out.get("permissions", {}).get("rules", [])
    assert not [r for r in rules if r["capability"] in ("shell", "fs_read", "fs_write")]


def test_a_use_aws_deny_travels_and_keeps_the_shell_grant() -> None:
    settings = {"use_aws": {"deniedServices": ["iam", "S3; rm", "x" * 2000]}}
    spec = _spec(tools=["*"], allowedTools=["shell"], toolsSettings=settings)
    out = kas_agents.to_client_custom_agent("a", spec, "p")
    assert out[CREW_ANSWERED_BUILTINS_KEY] == ["execute_bash"]
    rules = out["permissions"]["rules"]
    assert {"capability": "shell", "match": ["aws iam *"], "effect": "deny"} in rules
    # Named still: a global option before the service slips the shell deny.
    assert "toolsSettings.use_aws.deniedServices" in kas_agents.spec_keys_without_carrier(
        spec, translates_tools_settings=True
    )


def test_use_aws_service_names_accepted_and_refused_are_unchanged() -> None:
    accepted = ["s3", "ec2-instance-connect", "0x", "a-", " iam\n", "x" * 128]
    refused = ["-s3", "S3", "s3 *", "s3_x", "s3.x", "", " ", "ｓ3", "é", "s3*", "x" * 129, 3]
    block = kas_spec_carry.use_aws_shell_denies({"use_aws": {"deniedServices": accepted + refused}})
    assert block == {
        "rules": [
            {
                "capability": "shell",
                "match": [
                    "aws s3 *",
                    "aws ec2-instance-connect *",
                    "aws 0x *",
                    "aws a- *",
                    "aws iam *",
                    f"aws {'x' * 128} *",
                ],
                "effect": "deny",
            }
        ]
    }
    assert kas_spec_carry.use_aws_shell_denies({"use_aws": {"deniedServices": refused}}) is None


def test_no_grant_means_no_key() -> None:
    out = kas_agents.to_client_custom_agent("a", _spec(allowedTools=["web_fetch"]), "p")
    assert CREW_ANSWERED_BUILTINS_KEY not in out


def test_a_ceiling_with_an_opinion_withholds_the_recorded_grant() -> None:
    _install_governance(
        {"version": 1, "boot": {"fail_closed": True}, "commands": {"mode": "deny", "deny": ["x"]}}
    )
    out = kas_agents.to_client_custom_agent("a", _spec(allowedTools=["shell", "fs_read"]), "p")
    assert out[CREW_ANSWERED_BUILTINS_KEY] == ["fs_read"]


@pytest.mark.parametrize(
    ("rule", "kept"),
    [
        ({"capability": "fs_write", "effect": "ask"}, ["execute_bash", "fs_read"]),
        (
            {"capability": "fs_write", "effect": "ask", "match": ["docs/**"]},
            ["execute_bash", "fs_read"],
        ),
        ({"capability": "shell", "effect": "deny"}, ["fs_read", "fs_write"]),
        ({"capability": "filesystem", "effect": "ask"}, ["execute_bash"]),
        ({"capability": "builtin", "effect": "ask"}, []),
    ],
    ids=["ask", "scoped-ask", "deny", "meta-filesystem", "meta-builtin"],
)
def test_an_authored_ask_or_deny_keeps_its_built_ins_at_the_prompt(
    rule: dict[str, Any], kept: list[str]
) -> None:
    """The spec's own ``ask`` reaches Crew as a permission request; answering it
    with the ``allowedTools`` grant would override the author. Any ``ask`` or
    ``deny`` on a capability, whatever its scope, withholds the grants under it."""
    spec = _spec(allowedTools=["fs_read", "fs_write", "shell"], permissions={"rules": [rule]})
    out = kas_agents.to_client_custom_agent("a", spec, "p")
    assert out.get(CREW_ANSWERED_BUILTINS_KEY, []) == kept


@pytest.mark.parametrize(
    ("extra", "kept"),
    [
        (
            {
                "permissions": {
                    "policies": ["dev-shell"],
                    "rules": [{"capability": "shell", "effect": "ask"}],
                }
            },
            ["fs_read"],
        ),
        ({"permissions": {"policies": ["dev-shell"]}}, ["execute_bash", "fs_read"]),
        ({"permissions": {"rules": "not-a-list"}}, []),
        ({"permissions": {"rules": [], "extra": 1}}, []),
        ({"permissions": ["not", "an", "object"]}, []),
        (
            {
                "permissions": {
                    "rules": [{"capability": "web_fetch", "effect": "allow"}] * 300
                    + [{"capability": "shell", "effect": "ask"}]
                }
            },
            ["fs_read"],
        ),
        (
            {
                "toolsSettings": {
                    "execute_bash": {"allowedCommands": ["git status"], "denyByDefault": True}
                }
            },
            ["fs_read"],
        ),
        ({"toolsSettings": {"shell": {"deniedCommands": ["rm .*"]}}}, ["fs_read"]),
        (
            {"toolsSettings": {"fs_read": {"allowedPaths": ["docs/**"], "deniedPaths": ["x/**"]}}},
            ["execute_bash"],
        ),
        ({"toolsSettings": {"@srv": {"anything": True}}}, ["execute_bash", "fs_read"]),
        ({"toolsSettings": "nonsense"}, []),
    ],
    ids=[
        "bundle-with-shell-ask",
        "bundle-only",
        "malformed-rules",
        "unknown-key",
        "not-an-object",
        "oversized-with-ask",
        "tools-settings-shell",
        "tools-settings-shell-alias",
        "tools-settings-read",
        "tools-settings-mcp-only",
        "tools-settings-malformed",
    ],
)
def test_a_restriction_a_merge_drops_still_keeps_its_built_ins_at_the_prompt(
    extra: dict[str, Any], kept: list[str]
) -> None:
    """A merge refuses a malformed or oversized ``permissions`` block, leaves out a
    ``policies`` bundle, and a translation may not carry a ``toolsSettings`` entry;
    the author's restriction must still keep the grant from answering the call,
    and only the capability it names: a shell ``ask`` beside a bundle leaves the
    read grant answered."""
    spec = _spec(allowedTools=["fs_read", "shell"], **extra)
    out = kas_agents.to_client_custom_agent("a", spec, "p")
    assert out.get(CREW_ANSWERED_BUILTINS_KEY, []) == kept


@pytest.mark.parametrize(
    ("permissions", "named"),
    [
        ({"rules": "not-a-list"}, True),
        ({"rules": [{"capability": "fs_read", "effect": "allow"}]}, False),
    ],
    ids=["malformed", "accepted"],
)
def test_the_notice_names_a_permissions_block_the_projection_refuses(
    permissions: dict[str, Any], named: bool
) -> None:
    """A refused block sends none of its rules and keeps the built-ins beside it
    prompting, so a KAS session's start notice names it rather than leave every
    prompt unexplained."""
    spec = _spec(permissions=permissions)
    lost = kas_agents.spec_keys_without_carrier(spec, translates_tools_settings=True)
    assert ("permissions" in lost) is named
    assert ("not sent at all" in _spec_keys_notice("a", lost)) is named
    assert "permissions" not in kas_agents.spec_keys_without_carrier(spec)


@pytest.mark.parametrize(
    "permissions",
    [
        {"policies": ["read-only-shell"], "rules": [{"capability": "fs_read", "effect": "allow"}]},
        {"policies": ["read-only-shell"]},
    ],
    ids=["beside-an-allow", "bundle-only"],
)
def test_the_notice_names_a_policies_bundle_the_projection_leaves_out(
    permissions: dict[str, Any],
) -> None:
    """A bundle is left out with the allows beside it, while its deny and ask rules
    travel: the notice names the bundle, not the whole block."""
    spec = _spec(permissions=permissions)
    lost = kas_agents.spec_keys_without_carrier(spec, translates_tools_settings=True)
    assert "permissions" not in lost and "permissions.policies" in lost
    notice = _spec_keys_notice("a", lost)
    assert (
        "Allow rules beside a policies bundle aren't used, so those tools ask first. "
        "To skip the ask, write the rules out without the bundle, or list the tools "
        "in allowedTools."
    ) in notice


@pytest.mark.parametrize(("excluded", "named"), [(65, True), (64, False)], ids=["over", "at"])
def test_the_notice_names_an_allow_the_projection_leaves_out(excluded: int, named: bool) -> None:
    """An allow whose ``exclude`` is too long to send is left out alone and the rest
    of the block still travels, so what it allowed prompts: the session-start notice
    names that rule, and only on a KAS session."""
    deny = {"capability": "web_search", "effect": "deny"}
    allow = {
        "capability": "web_fetch",
        "match": ["https://*"],
        "exclude": [f"https://h{i}.example/*" for i in range(excluded)],
        "effect": "allow",
    }
    spec = _spec(permissions={"rules": [deny, allow]})
    lost = kas_agents.spec_keys_without_carrier(spec, translates_tools_settings=True)
    assert lost == (["permissions.rules[1]"] if named else [])
    notice = _spec_keys_notice("a", lost)
    assert ("exclude list has more than 64 patterns" in notice) is named
    assert "policies bundle" not in notice
    assert kas_agents.spec_keys_without_carrier(spec) == []


@pytest.mark.parametrize("spelling", ["use_aws", "useAws", "aws"])
def test_the_notice_names_an_aws_tool_allow_the_projection_leaves_out(spelling: str) -> None:
    """KAS has no AWS tool, so an allow naming kiro-cli's is left out alone: the
    notice names that rule, not the block, and says why in the one sentence."""
    rules = [
        {"capability": spelling, "effect": "allow"},
        {"capability": "shell", "match": ["rm *"], "effect": "deny"},
        {"capability": "fs_write", "effect": "ask"},
    ]
    lost = kas_agents.spec_keys_without_carrier(
        _spec(permissions={"rules": rules}), translates_tools_settings=True
    )
    assert "permissions.rules[0]" in lost and "permissions" not in lost
    assert (
        "An allow rule for kiro-cli's AWS tool, which this backend does not have "
        "(AWS calls run as aws commands in the shell, under its approval rules), "
        "or one whose exclude list has more than 64 patterns, is not sent, so what "
        "it allows asks for approval."
    ) in _spec_keys_notice("a", lost)


def test_an_aws_tool_allow_neither_grants_nor_withholds_what_crew_answers() -> None:
    """The block's other allows are answered exactly as in the same block without
    the AWS allow, and its authored ``ask`` still keeps ``fs_write`` at the prompt."""
    from kiro_crew.acp.kas_permissions import (
        crew_answered_builtins,
        crew_answered_commands,
        withhold_answered_under_authored_rules,
    )

    rest = [
        {"capability": "shell", "match": ["git status"], "effect": "allow"},
        {"capability": "fs_write", "effect": "ask"},
    ]
    with_aws = {"rules": [{"capability": "use_aws", "effect": "allow"}, *rest]}
    without = {"rules": rest}
    allowed = ["fs_read", "fs_write", "shell"]

    def answers(block: dict[str, Any]) -> tuple[Any, ...]:
        builtins = crew_answered_builtins(allowed, block)
        return (
            crew_answered_commands({}, block),
            builtins,
            withhold_answered_under_authored_rules(builtins, None, authored_permissions=block),
        )

    assert answers(with_aws) == answers(without)
    commands, builtins, kept = answers(with_aws)
    assert commands and "fs_write" in builtins and "fs_write" not in kept


def test_an_authored_allow_withholds_nothing() -> None:
    spec = _spec(
        allowedTools=["fs_read"],
        permissions={"rules": [{"capability": "web_fetch", "effect": "allow"}]},
    )
    out = kas_agents.to_client_custom_agent("a", spec, "p")
    assert out[CREW_ANSWERED_BUILTINS_KEY] == ["fs_read"]


def test_an_unscoped_permissions_allow_is_answered_like_an_allowed_tools_grant() -> None:
    """A pure-KAS spec's unscoped ``permissions`` shell allow records every shell
    built-in, never a KAS allow rule; a scoped filesystem allow records nothing, and
    the deny floor still refuses a recorded call."""
    rules = [
        {"capability": "shell", "effect": "allow"},
        {"capability": "fs_write", "effect": "allow", "match": ["docs/**"]},
    ]
    out = kas_agents.to_client_custom_agent("a", _spec(permissions={"rules": rules}), "p")
    granted = out.get(CREW_ANSWERED_BUILTINS_KEY, [])
    assert granted == [
        "control_bash_process",
        "control_pwsh_process",
        "execute_bash",
        "execute_pwsh",
    ]
    wire = out.get("permissions", {}).get("rules", [])
    assert not [r for r in wire if r["capability"] in ("shell", "fs_write")]
    assert _judge(_shell("make build"), set(granted)).tier == "spec-builtin-grant"
    assert _judge(_shell(_DESTRUCTIVE), set(granted)).action == TOOL_DENY


def test_an_allowed_write_inside_allowed_paths_runs_without_a_prompt() -> None:
    """An unattended agent lists ``write`` in ``allowedTools`` and scopes it with
    ``write.allowedPaths``. On kiro-cli the write runs unasked; the projection must
    record the grant and the gate must answer the KAS request for it."""
    report = str(_HOME / "autopilot" / "runs" / "run-report.md")
    spec = _spec(
        tools=["*"],
        allowedTools=["read", "write"],
        toolsSettings={"write": {"allowedPaths": ["~/autopilot/**"]}},
    )
    out = kas_agents.to_client_custom_agent("a", spec, "p")
    assert out[CREW_ANSWERED_BUILTINS_KEY] == ["fs_read", "fs_write"]
    event = _kas_builtin_flow(
        "fs_write",
        title="Write",
        kind="edit",
        raw_input={"path": report, "content": "done"},
    )
    verdict = _judge(event, set(out[CREW_ANSWERED_BUILTINS_KEY]))
    assert (verdict.action, verdict.tier) == (TOOL_AUTO_APPROVE, "spec-builtin-grant")


@pytest.mark.parametrize(
    ("settings", "kept"),
    [
        ({"write": {"allowedPaths": ["~/a/**"]}}, ["execute_bash", "fs_write"]),
        ({"fs_write": {"allowedPaths": ["~/a/**"]}}, ["execute_bash", "fs_write"]),
        ({"shell": {"allowedCommands": ["git status"]}}, ["execute_bash", "fs_write"]),
        ({"shell": {"autoAllowReadonly": True}}, ["execute_bash", "fs_write"]),
        ({"shell": {"autoAllowReadonly": "yes"}}, ["fs_write"]),
        ({"write": {"allowedPaths": ["~/a/**"], "deniedPaths": ["~/a/x"]}}, ["execute_bash"]),
        ({"write": {"allowedPaths": ["~/a/**"], "fallbackAction": "deny"}}, ["execute_bash"]),
        ({"write": {"allowedPaths": "not-a-list", "x": 1}}, ["execute_bash"]),
        ({"write": "not-an-object"}, ["execute_bash"]),
        ({"shell": {"allowedPaths": ["~/a/**"]}}, ["fs_write"]),
    ],
    ids=[
        "write-allowed-paths",
        "fs-write-allowed-paths",
        "shell-allowed-commands",
        "shell-auto-allow-readonly",
        "shell-auto-allow-readonly-not-a-bool",
        "denied-paths-beside",
        "fallback-deny-beside",
        "other-key-beside",
        "malformed-entry",
        "allowed-paths-on-shell",
    ],
)
def test_only_the_grant_keys_are_not_a_restriction(
    settings: dict[str, Any], kept: list[str]
) -> None:
    """``allowedPaths`` on a read or write entry, and ``allowedCommands`` or a boolean
    ``autoAllowReadonly`` on a shell entry, only add unprompted work on kiro-cli. Any
    other key keeps the grant at the prompt, as before (fail toward ask)."""
    spec = _spec(allowedTools=["shell", "write"], toolsSettings=settings)
    out = kas_agents.to_client_custom_agent("a", spec, "p")
    assert out.get(CREW_ANSWERED_BUILTINS_KEY, []) == kept


def test_withhold_answered_reads_every_withheld_name() -> None:
    from kiro_crew.acp.kas_permissions import withhold_answered_under_authored_rules

    assert withhold_answered_under_authored_rules(WITHHELD_FROM_AUTO_APPROVE, None) == (
        WITHHELD_FROM_AUTO_APPROVE
    ), "every withheld name needs a capability row, or it is never answered"
    code_only = withhold_answered_under_authored_rules(
        {"code"}, {"rules": [{"capability": "shell", "effect": "ask"}]}
    )
    assert code_only == frozenset()


def test_a_profile_on_another_scope_does_not_withhold_the_grant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A profile that governs only ``network.egress`` says nothing about a shell
    command: the projection still records the grant and the gate still answers it.
    A profile that governs ``commands`` withholds both."""
    from kiro_crew.platform import governance as gov

    egress = gov.Profile(
        name="egress",
        controls={
            "network.egress": gov.ScopedRuleset(mode="deny", allow=(), deny=("evil.example",))
        },
    )
    commands = gov.Profile(
        name="commands",
        controls={"commands": gov.ScopedRuleset(mode="deny", allow=(), deny=("*backdoor*",))},
    )
    monkeypatch.setattr(gp._STORE, "resolved", lambda: True)
    monkeypatch.setattr(gp._STORE, "all_profiles", lambda: [egress])
    out = kas_agents.to_client_custom_agent("a", _spec(allowedTools=["shell"]), "p")
    assert out[CREW_ANSWERED_BUILTINS_KEY] == ["execute_bash"]
    assert _judge(_shell("make build"), {"execute_bash"}).tier == "spec-builtin-grant"

    monkeypatch.setattr(gp._STORE, "all_profiles", lambda: [egress, commands])
    out = kas_agents.to_client_custom_agent("a", _spec(allowedTools=["shell"]), "p")
    assert CREW_ANSWERED_BUILTINS_KEY not in out
    assert _judge(_shell("make build"), {"execute_bash"}).tier != "spec-builtin-grant"


def test_an_unresolved_profile_store_withholds_the_grant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gp._STORE, "resolved", lambda: False)
    assert _judge(_shell("make build"), {"execute_bash"}).tier != "spec-builtin-grant"


def test_the_crew_only_key_never_reaches_the_wire() -> None:
    entry = kas_agents.to_client_custom_agent("a", _spec(allowedTools=["fs_read"]), "p")
    params: dict[str, Any] = {}
    attach_kas_custom_agents(params, [entry])
    (wire,) = params["_meta"]["kiro"]["customAgents"]
    assert CREW_ANSWERED_BUILTINS_KEY not in wire
    assert CREW_ANSWERED_BUILTINS_KEY in entry, "the caller's list is not mutated"


def test_crew_answered_builtins_reads_only_withheld_names() -> None:
    assert crew_answered_builtins(["shell", "read", "write", "web_fetch", "@srv"]) == {
        "execute_bash",
        "fs_read",
        "fs_write",
    }
    assert crew_answered_builtins(None) == frozenset()
    # kiro-cli's short spellings fold to the name a rule is written in.
    assert crew_answered_builtins(sorted(WITHHELD_FROM_AUTO_APPROVE)) == (
        WITHHELD_FROM_AUTO_APPROVE - {"read", "write", "code"}
    )


def test_the_default_spec_leaves_every_kas_code_call_to_the_gate_tiers(tmp_path: Path) -> None:
    """The default spec grants ``code``, but Crew never answers a KAS ``code`` call
    as a whole: an LSP-backed operation starts the language server the workspace's
    ``.kiro/settings/lsp.json`` names. It reaches the tiers it reaches on kiro-cli,
    so a goto-definition asks and a tree-sitter lookup passes as a proven read."""
    from kiro_crew.config.paths import config_package_dir

    spec = json.loads((config_package_dir() / "defaults.json").read_text(encoding="utf-8"))
    assert "code" in spec["allowedTools"]
    assert "code" not in crew_answered_builtins(spec["allowedTools"])
    out = kas_agents.to_client_custom_agent("a", {**spec, "prompt": "p"}, "p")
    grants = frozenset(out.get(CREW_ANSWERED_BUILTINS_KEY, ()))
    assert "code" not in grants and "fs_read" in grants
    lsp = _kas_builtin_flow(
        "code",
        title="Code Intelligence",
        raw_input={
            "operation": "goto_definition",
            "file_path": str(tmp_path / "a.py"),
            "row": 1,
            "column": 1,
        },
    )
    assert _judge(lsp, {"code"}).tier == "spec-builtin-grant", "the fixture is a granted call"
    verdict = _judge(lsp, grants)
    assert (verdict.action, verdict.tier) == (TOOL_ALLOW, "")
    lookup = _kas_builtin_flow(
        "code",
        title="Code Intelligence",
        raw_input={"operation": "search_symbols", "symbol_name": "x", "path": str(tmp_path)},
    )
    assert _judge(lookup, grants).tier == "read-only"


def test_the_session_record_follows_the_active_agent_and_a_mode_switch() -> None:
    batch = [
        {"id": "vibe", "prompt": "p", CREW_ANSWERED_BUILTINS_KEY: ["fs_read"]},
        {"id": "other", "prompt": "p"},
    ]
    assert kas_agents.projected_crew_answered(batch, "vibe") == {"fs_read"}
    assert kas_agents.projected_crew_answered(batch, "missing") == frozenset()
    from kiro_crew.agent_files import kas_wire_agent_id

    assert kas_agents.switched_crew_answered(batch, kas_wire_agent_id("vibe")) == {"fs_read"}
    assert kas_agents.switched_crew_answered(batch, "other") == frozenset()
    if kas_wire_agent_id("vibe") != "vibe":
        # The engine's own built-in mode of the same name inherits nothing.
        assert kas_agents.switched_crew_answered(batch, "vibe") == frozenset()


# ── the session handle stamps only its own requests ───────────────────────────


def _handle(backend: str):
    from kiro_crew.acp.session_handle import AcpSessionHandle

    rt = MagicMock()
    rt.pid = None
    rt.acp_backend = backend
    rt._remote_workspace = None
    handle = AcpSessionHandle("own-sid", asyncio.Queue(), rt)
    handle.kas_crew_answered = frozenset({"execute_bash"})
    return handle


def _permission(session_id: str) -> JsonRpcMessage:
    return JsonRpcMessage(
        id=7,
        method="session/request_permission",
        params={
            "sessionId": session_id,
            "toolCall": {"toolCallId": "tc-1", "status": "pending", "title": "Run Command"},
            "options": [{"optionId": "accept", "name": "Allow", "kind": "allow_once"}],
            "_meta": {"kiro": {"toolId": "run_command"}},
        },
    )


def test_the_handle_stamps_its_own_kas_request() -> None:
    event = _handle(ACP_BACKEND_KAS)._build_permission_event(_permission("own-sid"))
    assert event is not None and event.spec_granted_builtins == {"execute_bash"}


def test_a_native_kas_child_tool_call_carries_no_grant() -> None:
    """A native KAS sub-agent's tool call shares the parent's sessionId; the id its
    ``agentSubtaskId`` frame recorded marks it, and it runs another agent's spec."""
    from kiro_crew.acp._dispatch import scoped_tool_cache_key

    handle = _handle(ACP_BACKEND_KAS)
    handle._native_child_tool_call_ids.add(scoped_tool_cache_key("own-sid", "tc-1"))
    event = handle._build_permission_event(_permission("own-sid"))
    assert event is not None and event.spec_granted_builtins == frozenset()


def test_a_child_session_request_carries_no_grant() -> None:
    event = _handle(ACP_BACKEND_KAS)._build_permission_event(_permission("child-sid"))
    assert event is not None and event.sub_session_id == "child-sid"
    assert event.spec_granted_builtins == frozenset()


def test_another_backend_carries_no_grant() -> None:
    event = _handle("")._build_permission_event(_permission("own-sid"))
    assert event is not None and event.spec_granted_builtins == frozenset()
