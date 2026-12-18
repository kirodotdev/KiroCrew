"""A KAS spec limit that only Crew's gate enforces must hold the call at ``ask``.

``toolsSettings.write.fallbackAction: "deny"`` and ``toolsSettings.shell.denyByDefault``
have no KAS rule: the gate's ``spec-write-allowlist`` / ``spec-shell-allowlist`` rows
refuse on the call's ``session/request_permission``. A call with no rule is not always
asked, though: an ``effect: allow`` rule in the user's ``~/.kiro/settings/permissions.yaml``
decides it inside KAS, and Crew's gate never sees it. Live on kiro-cli 3.12.1: with that
file holding ``fs_write`` allow, a write outside ``allowedPaths`` ran with no request; with
an ``ask`` on ``fs_write`` in the agent entry, both writes came back as requests.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.acp import kas_agents
from kiro_crew.acp._dispatch import attach_kas_custom_agents
from kiro_crew.acp.kas_parent_limits import _UNREAD_KEY, CREW_PARENT_LIMITS_KEY
from kiro_crew.acp.kas_permissions import (
    CREW_SHELL_ALLOWLIST_KEY,
    CREW_SPEC_DENIES_KEY,
    CREW_UNJUDGED_DENIES_KEY,
    CREW_WRITE_ALLOWLIST_KEY,
    UNPARSEABLE_SHELL_GUARD,
)
from kiro_crew.acp.kas_spec_grants import CREW_SHELL_READONLY_KEY


def _wire(spec: dict[str, Any]) -> dict[str, Any]:
    entry = kas_agents.to_client_custom_agent("probe", spec, "p")
    params: dict[str, Any] = {}
    attach_kas_custom_agents(params, [entry])
    (wire,) = params["_meta"]["kiro"]["customAgents"]
    return wire


def _asks(wire: dict[str, Any], capability: str) -> bool:
    rules = (wire.get("permissions") or {}).get("rules") or []
    return any(
        r.get("capability") == capability and r.get("effect") == "ask" and not r.get("match")
        for r in rules
    )


def test_a_write_fallback_deny_spec_holds_every_write_at_ask() -> None:
    spec = {
        "name": "probe",
        "tools": ["fs_read", "fs_write"],
        "toolsSettings": {"write": {"allowedPaths": ["/staging/**"], "fallbackAction": "deny"}},
    }
    assert _asks(_wire(spec), "fs_write")


def test_a_shell_deny_by_default_spec_holds_every_command_at_ask() -> None:
    spec = {
        "name": "probe",
        "tools": ["execute_bash"],
        "toolsSettings": {"shell": {"allowedCommands": ["ls"], "denyByDefault": True}},
    }
    assert _asks(_wire(spec), "shell")


def test_the_shell_ask_keeps_an_unparseable_command_refused() -> None:
    spec = {
        "name": "probe",
        "tools": ["execute_bash"],
        "toolsSettings": {"shell": {"allowedCommands": ["ls"], "denyByDefault": True}},
    }
    rules = _wire(spec)["permissions"]["rules"]
    assert {"capability": "shell", "match": [UNPARSEABLE_SHELL_GUARD], "effect": "deny"} in rules


def _wired(*entries: dict[str, Any]) -> list[dict[str, Any]]:
    params: dict[str, Any] = {}
    attach_kas_custom_agents(params, list(entries))
    return params["_meta"]["kiro"]["customAgents"]


@pytest.mark.parametrize(
    ("record", "capability"),
    [
        ({CREW_SPEC_DENIES_KEY: {"deniedCommands": ["rm .*"], "deniedPaths": []}}, "shell"),
        ({CREW_SPEC_DENIES_KEY: {"deniedCommands": [], "deniedPaths": ["/x/**"]}}, "fs_write"),
        ({CREW_UNJUDGED_DENIES_KEY: ["git push.*"]}, "shell"),
        ({CREW_SHELL_ALLOWLIST_KEY: ["ls"]}, "shell"),
        ({CREW_WRITE_ALLOWLIST_KEY: []}, "fs_write"),
    ],
)
def test_each_gate_only_limit_holds_its_capability_at_ask(
    record: dict[str, Any], capability: str
) -> None:
    (wire,) = _wired({"id": "probe", **record})
    assert _asks(wire, capability)
    assert not set(record) & set(wire)


@pytest.mark.parametrize(
    ("limits", "capability"),
    [
        ({CREW_WRITE_ALLOWLIST_KEY: ["/staging/**"]}, "fs_write"),
        ({CREW_SHELL_ALLOWLIST_KEY: ["ls"]}, "shell"),
        ({_UNREAD_KEY: ["web_fetch"]}, "web_fetch"),
        ({_UNREAD_KEY: "not a list"}, "fs_write"),
    ],
)
def test_a_sub_agent_run_asks_for_the_limits_of_the_agents_above_it(
    limits: dict[str, Any], capability: str
) -> None:
    carried = [{"agent": "parent", "cwd": "/w", "limits": limits}]
    (wire,) = _wired({"id": "run", CREW_PARENT_LIMITS_KEY: carried})
    assert _asks(wire, capability)
    assert CREW_PARENT_LIMITS_KEY not in wire


def test_a_native_sub_agent_target_asks_for_the_session_agents_limits() -> None:
    session, target = _wired(
        {"id": "probe", CREW_WRITE_ALLOWLIST_KEY: ["/staging/**"]}, {"id": "helper"}
    )
    assert _asks(session, "fs_write")
    assert _asks(target, "fs_write")


#: Every limit that makes Crew add an ask, with the capability asked. The gate
#: stamps the session agent's copy on its own requests and on its native children's
#: (``session_handle_permissions._stamp_session_limits``, ``_denies_only``), never a
#: child's own copy, so each row asks on every entry when the session agent has it
#: and on none when only a child has it.
_ROWS = [
    pytest.param({CREW_WRITE_ALLOWLIST_KEY: ["/s/**"]}, "fs_write", id="write-allowlist"),
    pytest.param({CREW_SHELL_ALLOWLIST_KEY: ["ls"]}, "shell", id="shell-allowlist"),
    pytest.param({CREW_SHELL_READONLY_KEY: True}, "shell", id="shell-readonly"),
    pytest.param(
        {CREW_SPEC_DENIES_KEY: {"deniedCommands": ["rm .*"], "deniedPaths": []}},
        "shell",
        id="denied-commands",
    ),
    pytest.param(
        {CREW_SPEC_DENIES_KEY: {"deniedCommands": [], "deniedPaths": ["/x/**"]}},
        "fs_write",
        id="denied-paths",
    ),
    pytest.param({CREW_UNJUDGED_DENIES_KEY: ["git push.*"]}, "shell", id="unjudged-denies"),
    pytest.param(
        {
            CREW_PARENT_LIMITS_KEY: [
                {"agent": "p", "cwd": "/w", "limits": {_UNREAD_KEY: ["web_fetch"]}}
            ]
        },
        "web_fetch",
        id="parent-limits",
    ),
]


@pytest.mark.parametrize(("record", "capability"), _ROWS)
def test_a_session_agents_limit_asks_on_every_entry(record: dict[str, Any], capability: str):
    session, target = _wired({"id": "probe", **record}, {"id": "helper"})
    assert _asks(session, capability) and _asks(target, capability)


@pytest.mark.parametrize(("record", "capability"), _ROWS)
def test_a_childs_own_limit_asks_nowhere(record: dict[str, Any], capability: str):
    session, target = _wired({"id": "probe"}, {"id": "helper", **record})
    assert not _asks(session, capability) and not _asks(target, capability)


def test_a_native_targets_own_limit_adds_no_ask() -> None:
    """The gate stamps only the session agent's limits on a native child's request,
    so a child's own record adds no ask that its parent's grants would then not lift."""
    record = {CREW_SPEC_DENIES_KEY: {"deniedCommands": ["mkdir .*"], "deniedPaths": []}}
    session, target = _wired({"id": "probe"}, {"id": "helper", **record})
    assert not _asks(session, "shell")
    assert not _asks(target, "shell")


def test_an_own_rule_is_kept_and_not_added_twice() -> None:
    own = {"capability": "fs_write", "effect": "ask"}
    deny = {"capability": "fs_write", "match": ["/etc/**"], "effect": "deny"}
    (wire,) = _wired(
        {"id": "probe", CREW_WRITE_ALLOWLIST_KEY: [], "permissions": {"rules": [deny, own]}}
    )
    assert wire["permissions"]["rules"] == [deny, own]


def test_a_spec_without_those_limits_gets_no_extra_ask() -> None:
    spec = {"name": "probe", "tools": ["fs_read", "fs_write", "execute_bash"]}
    wire = _wire(spec)
    assert not _asks(wire, "fs_write")
    assert not _asks(wire, "shell")
