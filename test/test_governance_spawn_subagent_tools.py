"""A backend's own sub-agent tool meets ``capabilities.spawn`` at the shared gate.

The engine or adapter names the call its backend's sub-agent tool, so the spawn
policy judges it with or without a stated target. The KAS spawn with a target is
in ``test_governance_chokepoints_scope_gates.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from governance_chokepoints_helpers import _isolate  # noqa: F401
from governance_chokepoints_helpers import _install
from named_cases_helpers import named_cases

from kiro_crew.platform import governance_profiles as gp

_SPAWN_OFF = {
    "version": 1,
    "boot": {"fail_closed": True},
    "capabilities": {"spawn": {"enabled": False}},
}
_SPAWN_ON = {
    "version": 1,
    "boot": {"fail_closed": True},
    "capabilities": {"spawn": {"enabled": True}},
}
_SPAWN_ANY_AGENT = {
    "version": 1,
    "boot": {"fail_closed": True},
    "capabilities": {
        "spawn": {"enabled": True, "scopes": {"agents": {"mode": "allow", "allow": ["*"]}}}
    },
}
_SPAWN_NOT_WORKER = {
    "version": 1,
    "boot": {"fail_closed": True},
    "capabilities": {
        "spawn": {"enabled": True, "scopes": {"agents": {"mode": "deny", "deny": ["worker"]}}}
    },
}
_SPAWN_DENY_NONE = {
    "version": 1,
    "boot": {"fail_closed": True},
    "capabilities": {"spawn": {"enabled": True, "scopes": {"agents": {"mode": "deny"}}}},
}
_SPAWN_RESEARCHER_OR_ANY = {
    "version": 1,
    "boot": {"fail_closed": True},
    "capabilities": {
        "spawn": {
            "enabled": True,
            "scopes": {"agents": {"mode": "allow", "allow": ["researcher", "*"]}},
        }
    },
}
_SPAWN_CWD_ONLY = {
    "version": 1,
    "boot": {"fail_closed": True},
    "capabilities": {
        "spawn": {"enabled": True, "scopes": {"cwd_roots": {"mode": "allow", "allow": ["*"]}}}
    },
}
_SPAWN_RESEARCHER_ONLY = {
    "version": 1,
    "boot": {"fail_closed": True},
    "capabilities": {
        "spawn": {
            "enabled": True,
            "scopes": {"agents": {"mode": "allow", "allow": ["researcher"]}},
        }
    },
}


def _gate(event):
    from kiro_crew.hooks import HookManager, hook_gate_kwargs

    return HookManager().on_tool_call(
        event.title, session_key="cli_chat", **hook_gate_kwargs(event)
    )


def _parsed_request(tool_call_id: str, title: str, meta: dict | None = None, **caches):
    """The permission event the real parser builds from one request frame."""
    from kiro_crew.acp._dispatch import build_permission_event
    from kiro_crew.acp.types import JsonRpcMessage

    params: dict = {
        "sessionId": "s1",
        "toolCall": {"toolCallId": tool_call_id, "title": title},
        "options": [{"optionId": "allow_once", "name": "Allow", "kind": "allow_once"}],
    }
    if meta is not None:
        params["_meta"] = meta
    caches.setdefault("shell_cache", {})
    event, _ = build_permission_event(
        JsonRpcMessage(id=1, method="session/request_permission", params=params), **caches
    )
    return event


_KIRO_CLI_LIVE = (
    Path(__file__).parent / "fixtures" / "acp_frames" / "kiro" / "tool-classes-b-live.jsonl"
)


def _kiro_cli_recorded_subagent_request():
    """kiro-cli 3.1.0's recorded sub-agent call: its ``tool_call`` frame, then its
    request, through the real parsers with the caches a kiro-cli session keeps."""
    from kiro_crew.acp._dispatch import build_permission_event, parse_session_update
    from kiro_crew.acp.types import JsonRpcMessage

    frames = [json.loads(line) for line in _KIRO_CLI_LIVE.read_text(encoding="utf-8").splitlines()]
    call = next(
        f["params"]
        for f in frames
        if (f.get("params") or {}).get("update", {}).get("sessionUpdate") == "tool_call"
        and f["params"]["update"].get("_meta", {}).get("kiro", {}).get("toolName") == "subagent"
    )
    request = next(
        f
        for f in frames
        if f.get("method") == "session/request_permission"
        and f["params"]["toolCall"]["toolCallId"] == call["update"]["toolCallId"]
    )
    caches: dict = {
        name: {}
        for name in (
            "tool_input_cache",
            "tool_input_redacted_cache",
            "shell_cache",
            "raw_params_cache",
            "diff_path_cache",
            "mcp_server_name_cache",
            "tool_name_cache",
            "harness_tool_name_cache",
        )
    }
    scope = {"cache_scope": call["sessionId"], "harness_backend": "kiro"}
    parse_session_update(call["update"], **caches, **scope)
    event, _ = build_permission_event(
        JsonRpcMessage(id=request["id"], method=request["method"], params=request["params"]),
        **caches,
        **scope,
    )
    return event


def _kas_untargeted(tool_id: str, resource: object) -> dict:
    consent: dict = {"capability": "subagent", "askType": "implicit"}
    if resource is not None:
        consent["resource"] = resource
    return {"kiro": {"toolId": tool_id, "consent": consent}}


#: Each backend's own sub-agent request, as its parser builds it with no target.
_UNTARGETED_SUBAGENT_REQUESTS = {
    "kiro-cli subagent": _kiro_cli_recorded_subagent_request,
    "mimocode actor": lambda: _parsed_request(
        "m1", "actor", harness_backend="mimocode", harness_tool_name_cache={"m1": "actor"}
    ),
    "KAS no target": lambda: _parsed_request(
        "invoke_subagent_t1",
        "Sub-agent: worker",
        _kas_untargeted("invoke_sub_agent", None),
        kas_consent_meta=True,
        identity_unreadable_cache={},
    ),
    "KAS blank target": lambda: _parsed_request(
        "invoke_subagent_t2",
        "Sub-agent: worker",
        _kas_untargeted("invoke_sub_agent", "  "),
        kas_consent_meta=True,
        identity_unreadable_cache={},
    ),
    "KAS per-agent tool": lambda: _parsed_request(
        "invoke_subagent_t3",
        "Sub-agent: worker",
        _kas_untargeted("subagent_worker", "worker"),
        kas_consent_meta=True,
        identity_unreadable_cache={},
    ),
}


class TestEveryBackendsSubAgentToolMeetsTheSpawnPolicy:
    """A backend's own sub-agent tool, named by its engine or adapter, is a spawn
    even when the request states no target: spawning off refuses it on every path."""

    @pytest.mark.parametrize("shape", sorted(_UNTARGETED_SUBAGENT_REQUESTS))
    def test_a_disabled_spawn_capability_denies_it(self, shape):
        from kiro_crew.hooks import TOOL_DENY, HookManager, HooksConfig, hook_gate_kwargs

        _install(_SPAWN_OFF)
        event = _UNTARGETED_SUBAGENT_REQUESTS[shape]()
        assert event.spawn_target == ""
        for gate in (HookManager(), HookManager(HooksConfig(auto_approve_tools=["*"]))):
            result = gate.on_tool_call(
                event.title, session_key="cli_chat", **hook_gate_kwargs(event)
            )
            assert result.action == TOOL_DENY
            assert "spawn policy" in (result.reason or "")

    @pytest.mark.parametrize(
        "policy",
        [_SPAWN_RESEARCHER_ONLY, _SPAWN_NOT_WORKER],
        ids=["allow-scope", "deny-scope"],
    )
    @pytest.mark.parametrize("shape", sorted(_UNTARGETED_SUBAGENT_REQUESTS))
    def test_an_agents_scope_that_refuses_an_agent_denies_it(self, shape, policy):
        """No scope can check an agent the request does not name, the KAS per-agent
        tool's included: its target is not read."""
        from kiro_crew.hooks import TOOL_DENY

        _install(policy)
        result = _gate(_UNTARGETED_SUBAGENT_REQUESTS[shape]())
        assert result.action == TOOL_DENY
        assert "names no agent" in (result.reason or "")

    _ADMITS_EVERY_AGENT = named_cases(
        "test_an_agents_scope_that_admits_every_agent_does_not_deny_it",
        "policy",
        [_SPAWN_ANY_AGENT, _SPAWN_DENY_NONE, _SPAWN_RESEARCHER_OR_ANY],
        ids=["allow-any", "deny-none", "allow-list-with-any"],
    )

    @pytest.mark.parametrize(
        ("subordinate", "denied"),
        [(_SPAWN_ANY_AGENT, False), (_SPAWN_RESEARCHER_ONLY, True)],
        ids=["both-admit-any", "one-half-refuses"],
    )
    def test_a_fold_of_two_policy_tiers_denies_it_when_one_half_can(self, subordinate, denied):
        import dataclasses

        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.hooks import TOOL_DENY
        from kiro_crew.platform import context as ctx_mod
        from kiro_crew.platform import governance
        from kiro_crew.platform.bootstrap import build_default_context

        ceiling = governance._intersect_ceilings(
            governance.parse_policy(_SPAWN_ANY_AGENT), governance.parse_policy(subordinate)
        )
        base = build_default_context(KiroCrewConfig.load())
        ctx_mod.set_context(dataclasses.replace(base, governance=ceiling))
        result = _gate(_UNTARGETED_SUBAGENT_REQUESTS["kiro-cli subagent"]())
        assert (result.action == TOOL_DENY) is denied

    @pytest.mark.parametrize(
        ("allow", "denied"), [(["helper"], True), (["*"], False)], ids=["allow-scope", "allow-any"]
    )
    def test_an_agents_scope_on_the_callers_profile(self, allow, denied):
        import json

        from kiro_crew.hooks import TOOL_DENY, HookManager, hook_gate_kwargs

        _install(None)
        (gp._PROFILES_DIR / "researcher.json").write_text(
            json.dumps(
                {
                    "name": "researcher",
                    "bind": {"type": "task", "id": "researcher"},
                    "capabilities": {
                        "spawn": {
                            "enabled": True,
                            "scopes": {"agents": {"mode": "allow", "allow": allow}},
                        }
                    },
                }
            )
        )
        gp.reset_store()
        event = _kiro_cli_recorded_subagent_request()
        gate = HookManager()
        result = gate.on_tool_call(
            event.title, session_key="cli_chat", agent="researcher", **hook_gate_kwargs(event)
        )
        assert (result.action == TOOL_DENY) is denied
        assert ("names no agent" in (result.reason or "")) is denied
        other = gate.on_tool_call(
            event.title, session_key="cli_chat", agent="writer", **hook_gate_kwargs(event)
        )
        assert other.action != TOOL_DENY

    def test_the_refusal_is_audited_as_a_spawn_denial(self, monkeypatch):
        from types import SimpleNamespace

        import kiro_crew.sel as sel_mod

        rows: list[dict] = []
        monkeypatch.setattr(
            sel_mod,
            "sel",
            lambda: SimpleNamespace(log_governance_decision=lambda **kw: rows.append(kw)),
        )
        _install(_SPAWN_RESEARCHER_ONLY)
        _gate(_UNTARGETED_SUBAGENT_REQUESTS["kiro-cli subagent"]())
        assert [(r["tool_name"], r["outcome"], r["layer"]) for r in rows] == [
            ("use_subagent", "denied", "policy")
        ]
        assert "names no agent" in rows[0]["reason"]

    @pytest.mark.parametrize(
        "policy",
        [
            *_ADMITS_EVERY_AGENT,
            *named_cases(
                "test_spawning_on_with_no_agents_scope_does_not_deny_it",
                "policy",
                [None, _SPAWN_ON, _SPAWN_CWD_ONLY],
                ids=["ungoverned", "spawning-on", "cwd-scope-only"],
            ),
        ],
    )
    @pytest.mark.parametrize("shape", sorted(_UNTARGETED_SUBAGENT_REQUESTS))
    def test_a_scope_that_admits_every_agent_or_names_none_does_not_deny_it(self, shape, policy):
        from kiro_crew.hooks import TOOL_DENY

        _install(policy)
        assert _gate(_UNTARGETED_SUBAGENT_REQUESTS[shape]()).action != TOOL_DENY

    def test_another_tool_of_the_same_backend_is_not_spawn_vetted(self):
        from kiro_crew.hooks import TOOL_DENY

        _install(_SPAWN_OFF)
        event = _parsed_request(
            "m2", "read", harness_backend="mimocode", harness_tool_name_cache={"m2": "read"}
        )
        assert _gate(event).action != TOOL_DENY
