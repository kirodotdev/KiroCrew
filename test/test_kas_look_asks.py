"""Under Approve for me Kiro Agent asks for the two looks of Computer Use at once.

It judges every call no rule settles, which takes about one second. An exact ``ask`` for
``computer_get_state`` and ``computer_list_apps`` settles those two, so their request comes
with no verdict on it and Crew's gate alone answers it. Here: what Crew sends and when, and
what the gate does with such a look.
"""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest
from app_bridges_helpers import app_env_fixture  # noqa: F401 - a fixture
from app_bridges_helpers import _make_app_source
from test_acp_harness_wire_parity import _MCP_ROSTER
from test_kas_approve_for_me import _afm_turn, _reset_owner_check  # noqa: F401 - a fixture
from test_kas_workflows_off_switch_wire import (  # noqa: F401 - a fixture
    _fast_no_report_ceiling,
    _frames,
)

from kiro_crew.acp import kas_approve_for_me as afm
from kiro_crew.acp._dispatch import attach_kas_custom_agents
from kiro_crew.acp.kas_agents import to_client_custom_agent
from kiro_crew.acp.kas_skill_scope import rule_covers
from kiro_crew.acp.types import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.apps.bridges import _register_agents
from kiro_crew.apps.manager import APP_MANIFEST_FILENAME
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.computer_use.types_tools import ALL_TOOLS
from kiro_crew.platform.governance import CU_CLASS_OBSERVE, computer_use_action_classes

_LOOKS = ("computer_get_state", "computer_list_apps")
#: Written out as the engine must get it. A pattern would keep the tools that act from its
#: check too, and an ``allow`` would run a look Crew's gate never saw.
_RULE = {
    "capability": "mcp",
    "match": ["kirocrew-computer/computer_get_state", "kirocrew-computer/computer_list_apps"],
    "effect": "ask",
}
_COMPUTER = {"name": "kirocrew-computer", "command": "python", "args": [], "env": []}


# ── What Crew sends ──


def _rules(wire: dict[str, Any]) -> list[dict[str, Any]]:
    return (wire.get("permissions") or {}).get("rules") or []


def _sent(*entries: dict[str, Any], servers: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Each entry's rules as sent on a process started for Approve for me."""
    params: dict[str, Any] = {"mcpServers": servers}
    before = copy.deepcopy(entries)
    attach_kas_custom_agents(params, list(entries), approve_for_me=True)
    assert entries == before, "the registered batch is read again later"
    return [_rules(wire) for wire in params["_meta"]["kiro"]["customAgents"]]


def test_every_agent_of_the_session_asks_for_the_two_looks():
    """A mode switch runs another of them, and a native sub-agent runs one of them too."""
    own = {"capability": "shell", "effect": "ask"}
    session, other = _sent(
        {"id": "a", "permissions": {"rules": [own]}}, {"id": "b"}, servers=[_COMPUTER]
    )
    assert session == [own, _RULE]
    assert other == [_RULE]


def test_every_other_tool_stays_with_the_engines_check():
    ((rule,),) = _sent({"id": "a"}, servers=[_COMPUTER])
    others = ["kirocrew-core/spawn_run", "own/computer_get_state", "kirocrew-computer-2/a"]
    resources = [*(f"kirocrew-computer/{tool}" for tool in ALL_TOOLS), *others]
    asked = {name for name in resources if rule_covers(rule, "mcp", name)}
    assert asked == {f"kirocrew-computer/{tool}" for tool in _LOOKS}
    assert {computer_use_action_classes(tool) for tool in _LOOKS} == {(CU_CLASS_OBSERVE,)}


def test_only_an_agent_that_can_call_computer_use_gets_the_rule():
    """With Computer Use off no session has the server."""
    own = {"id": "b", "mcpServers": {"kirocrew-computer": {"command": "python"}}}
    assert _sent({"id": "a"}, own, servers=[]) == [[], [_RULE]]
    assert _sent({"id": "a"}, servers=_MCP_ROSTER) == [[]]


_ALL = ["kirocrew-computer/*"]
_ONE_LOOK = {**_RULE, "match": _RULE["match"][:1]}


@pytest.mark.parametrize(
    "own, added",
    [
        # Such a rule refuses the look, or already brings it to Crew's gate.
        ({"effect": "deny", "match": _ALL}, []),
        ({"effect": "ask"}, []),
        # The engine's star stands for a slash too, so the author's rule spares this look.
        ({"effect": "ask", "match": _ALL, "exclude": ["*get_state"]}, [_ONE_LOOK]),
        # An allow alone would run the look with no request, so the gate would not see it.
        ({"effect": "allow", "match": _ALL}, [_RULE]),
        ({"effect": "allow", "match": _RULE["match"]}, [_RULE]),
    ],
)
def test_an_agents_own_rule_about_a_look_stands(own, added):
    own = {"capability": "mcp", **own}
    entry = {"id": "a", "permissions": {"rules": [own]}}
    assert _sent(entry, servers=[_COMPUTER]) == [[own, *added]]


def test_a_look_in_an_agents_allowed_tools_still_comes_to_crews_gate(app_env, tmp_path):
    """The grant goes out as it is, for the tools that act. So does one an app ships."""
    spec = {"name": "my-agent", "allowedTools": ["@kirocrew-computer"]}
    app = _make_app_source(tmp_path)
    (app / "agents" / "my-agent.json").write_text(json.dumps(spec), encoding="utf-8")
    manifest = AppManifest.from_dict(json.loads((app / APP_MANIFEST_FILENAME).read_text()))
    _register_agents("test-app", manifest, app)
    of_the_app = json.loads((app_env["kiro_agents"] / "test-app--my-agent.json").read_text())

    entries = [to_client_custom_agent("a", own, "") for own in (spec, of_the_app)]
    granted = {"capability": "mcp", "match": _ALL, "effect": "allow"}
    assert _sent(*entries, servers=[_COMPUTER]) == [[granted, _RULE]] * 2


def test_the_rule_is_not_sent_twice():
    entry = {"id": "a", "permissions": {"rules": [_RULE]}}
    assert _sent(entry, servers=[_COMPUTER]) == [[_RULE]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "backend, on_the_mode, sent",
    [
        pytest.param(ACP_BACKEND_KAS, True, [_RULE], id="approve-for-me"),
        pytest.param(ACP_BACKEND_KAS, False, [], id="another-mode"),
        pytest.param(ACP_BACKEND_KIRO, True, [], id="another-engine"),
    ],
)
async def test_a_chat_starts_and_resumes_with_the_rule_on_approve_for_me_alone(
    monkeypatch, backend, on_the_mode, sent
):
    afm.register_owner_check(lambda _key: on_the_mode)
    env = afm.session_env("dashboard:chat-7", None)
    frames = await _frames(backend, monkeypatch, roster=[_COMPUTER], extra_env=env)
    for params in frames:
        agents = ((params.get("_meta") or {}).get("kiro") or {}).get("customAgents") or []
        assert [rule for wire in agents for rule in _rules(wire)] == sent


# ── What Crew's gate does with a look no check judged ──

_MODES: dict[str, dict[str, Any]] = {
    "normal": {"owner_ok": False},
    "approve-for-me": {"owner_ok": True},
    "trust": {"owner_ok": False, "trust": True},
    "yolo": {"owner_ok": False, "yolo": True},
}


@pytest.fixture
def look(monkeypatch, _floor_monkeypatch):
    """Run a chat's turn whose agent looks, with Computer Use on and no verdict on the call."""
    _floor_monkeypatch.setattr(
        "kiro_crew.computer_use.enable_state.is_enabled", lambda *_a, **_k: True
    )

    def _run(mode: str, tool: str = "computer_get_state", child: bool = False, **more: Any):
        identity = {"mcp_server_name": "kirocrew-computer", "mcp_identity_trusted": True}
        return _afm_turn(
            monkeypatch,
            by="",
            title=f"@kirocrew-computer/{tool}",
            tool_kind="",
            tool_name=tool,
            fields={**identity, "native_child_call": child},
            **_MODES[mode],
            **more,
        )

    return _run


@pytest.mark.parametrize("tool", _LOOKS)
@pytest.mark.parametrize("mode", list(_MODES))
def test_a_look_asks_nobody_in_any_mode_and_is_audited(look, mode, tool):
    record = look(mode, tool)
    assert record.approval_cards == []
    (row,) = record.audits(outcome="auto_approved")
    assert row["tool_name"] == f"@kirocrew-computer/{tool}"


@pytest.mark.parametrize("tool", _LOOKS)
def test_a_look_of_the_engines_own_sub_agent_asks_nobody(look, tool):
    assert look("approve-for-me", tool, child=True).approval_cards == []


def test_an_operators_confirm_pattern_still_asks_about_a_look(look):
    record = look("approve-for-me", confirm=("@kirocrew-computer/computer_get_state",))
    assert len(record.approval_cards) == 1
    assert record.audits(outcome="auto_approved") == []


def test_a_policys_refusal_still_refuses_a_look(look, monkeypatch):
    monkeypatch.setattr("kiro_crew.hooks._governance_denial", lambda *_a, **_k: "not here")
    record = look("approve-for-me")
    assert record.approval_cards == [] and record.audits(outcome="auto_approved") == []
    assert len(record.audits(outcome="denied")) == 1
