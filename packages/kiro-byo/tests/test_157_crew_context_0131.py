"""Regressions for the Crew 0.13.1 prompt and MCP contracts."""

import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from kiro_byo.acp.acp_content import prompt_message
from kiro_byo.cardinal.context_budget import project_context
from kiro_byo.host.crew_context_probe import _routing_user_text, crew_section_flags, without_crew_memory
from kiro_byo.host.backend_patch import inspect, patch_text
from kiro_byo.runtime.mcp_client import McpManager, ToolBinding


PROFILE = "[USER PROFILE]\nThe user works with circuits.\n[End of user profile]\n"
MEMORY = "[Memory -- stable user profile.\nReference only.]\nPreferred name: Crew-fixture.\n[End of memory]\n"
STEERING = "[Steering resources]\nPreserve the user's steering.\n[End of steering resources]\n"
SKILL = "[Skill: example]\nReturn the answer as a table.\n[End of skill]\n"


def crew_message(*sections):
    return {"role": "user", "content": (
        "[SESSION CONTEXT — background reference only, NOT a task to act on.\n"
        "Use it to stay consistent. CURRENT USER REQUEST below.]\n"
        + "".join(sections)
        + "[END OF SESSION CONTEXT]\n\n[CURRENT USER REQUEST — respond to this]\n你好"
    )}


def test_private_projection_preserves_steering_and_skills_after_closed_memory():
    message = crew_message(PROFILE, STEERING, MEMORY, SKILL)
    filtered = without_crew_memory(message)
    assert filtered == crew_message(STEERING, SKILL)
    assert crew_section_flags([filtered])["skill_body"]


def test_old_opening_keeps_small_complete_profile_under_context_pressure():
    opening = crew_message(PROFILE, MEMORY, "old workspace activity " * 3000 + "\n")
    question = {"role": "user", "content": "我是谁？"}
    projected = project_context(
        [opening, question], [], context_window=1600, max_output_tokens=180,
        active_from=1, retain_crew_session_context=True,
    )
    assert projected.messages[-1] == question
    reference = projected.messages[0]
    assert reference["role"] == "user"
    assert PROFILE in reference["content"] and MEMORY in reference["content"]
    assert "old workspace activity" not in reference["content"]
    assert len(opening["content"]) > 32000


def test_explicit_dollar_skill_stays_on_wire_without_driving_type_routing():
    prompt = crew_message(PROFILE)["content"] + "\n\n[Skill: sample]\n\nUse the shell and delegate work."
    assert _routing_user_text(prompt) == ("你好", True)
    wire, _ = prompt_message({"prompt": [{"type": "text", "text": prompt}]})
    assert wire["content"] == prompt
    assert crew_section_flags([wire])["skill_body"]


def test_steering_membership_upgrades_only_the_exact_owned_routing_change():
    owner = "src/kiro_crew/agent_sdk/backends_routing.py"
    prior = """from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO_BYO
from enum import Enum
ACP_BACKENDS_SIDE_READONLY = frozenset({ACP_BACKEND_CLAUDE, ACP_BACKEND_KIRO_BYO})
ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS = frozenset({ACP_BACKEND_CODEX, ACP_BACKEND_KIRO_BYO})
ACP_BACKENDS_CREW_LOADS_SPEC_STEERING = frozenset(
    {ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX}
)
class Routing(str, Enum):
    ACP_PERMISSION_GATE = "acp_permission_gate"
    UNVERIFIED = "unverified"
ACP_BACKEND_ROUTING = {ACP_BACKEND_KIRO_BYO: Routing.ACP_PERMISSION_GATE}
"""
    assert inspect(owner, prior).state == "upgradeable"
    updated = patch_text(owner, prior)
    assert updated == prior.replace(
        "{ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX}",
        "{ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_KIRO_BYO}",
    )
    assert inspect(owner, updated).state == "patched"
    assert inspect(owner, prior.replace(", ACP_BACKEND_KIRO_BYO}", "}", 1)).state == "incompatible"


def test_only_live_visible_crew_mcp_instructions_can_enter_model_context():
    host = ModuleType("kiro_crew.mcp_instructions")
    host.BY_SERVER = {"kirocrew-cron": "Use the Crew cron tool.",
                      "kirocrew-guide": "Use the Crew guide tool."}
    manager = McpManager([], share_catalog=False)
    manager.servers = {
        "kirocrew-cron": SimpleNamespace(instructions=host.BY_SERVER["kirocrew-cron"]),
        "kirocrew-guide": SimpleNamespace(instructions="Unrecognized server text."),
    }
    for server, tool in (("kirocrew-cron", "cron_list"), ("kirocrew-guide", "find_ui")):
        public = f"mcp__{server}__{tool}"
        manager.bindings[public] = ToolBinding(public, server, tool, "", {})
    manager._live_verified_servers.update(manager.servers)
    approved = lambda binding: binding.server_name == "kirocrew-cron"
    with patch.dict(sys.modules, {host.__name__: host}):
        assert manager.crew_server_instructions(allowed=approved) == (
            ("kirocrew-cron", host.BY_SERVER["kirocrew-cron"]),
        )
        assert manager.crew_server_instructions(allowed=lambda binding: False) == ()
        assert len(manager.crew_server_instructions(allowed=lambda binding: True)) == 1
        manager._live_verified_servers.clear()
        assert manager.crew_server_instructions(allowed=approved) == ()


def test_first_provider_request_keeps_crew_text_and_tool_guidance():
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.config import ModelSpec, ProviderSpec
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    from kiro_byo.providers import xiaomi_mimo, zhipu_chat
    from kiro_byo.providers.base import ChatTurn
    from kiro_byo.session.session_events import append_message

    events = []

    class Round(AcpServer):
        def __init__(self):
            pass

        def _runtime_event(self, event, session, *, data=None, **kwargs):
            events.append({"event": event, "data": data or {}})

    host = ModuleType("kiro_crew.mcp_instructions")
    host.BY_SERVER = {"kirocrew-cron": "Look up owned schedules with cron_list."}
    manager = McpManager([], share_catalog=False)
    for server, tool in (("kirocrew-cron", "cron_list"),
                         ("kirocrew-core", "memory_recall"), ("kirocrew-core", "skill_search")):
        manager.servers[server] = SimpleNamespace(instructions=host.BY_SERVER.get(server, ""))
        name = f"mcp__{server}__{tool}"
        manager.bindings[name] = ToolBinding(name, server, tool, "", {})
    manager._live_verified_servers.update(manager.servers)

    opening = crew_message(PROFILE, MEMORY, STEERING, SKILL)
    session = Session("fixture", ".", "fixture", mcp=manager,
                      host_options=CrewSessionOptions(crew_managed=True, confirmed=True,
                                                      permission_mode="normal"))
    append_message(session, opening)
    tools = [
        {"type": "function", "function": {"name": name, "parameters": {}}}
        for name in manager.bindings
    ]
    model = ModelSpec(provider_id="p", provider_name="Fixture", model_id="m", name="Model")
    provider = ProviderSpec(id="p", name="Fixture", type="openai-compatible",
                            base_url="https://fixture.invalid/v1", api_key="", models=(model,),
                            connection_revision="0123456789abcdef01234567")
    captured = []

    def capture(provider, model_id, messages, on_text, **kwargs):
        for adapter in (xiaomi_mimo, zhipu_chat):
            captured.append(adapter._body(provider, model_id, messages, reasoning_effort=None,
                                          thinking_mode="", model=model, tools=kwargs["tools"]))
        return ChatTurn(text="fixture reply")

    with patch.dict(sys.modules, {host.__name__: host}), patch(
        "kiro_byo.runtime.turn_runner.chat_completion_turn", capture
    ):
        Round()._invoke_provider_round_impl(
            session, step=0, round_role="lead", round_stage="main", round_provider=provider,
            round_model=model, round_effort="", round_thinking="", round_reasoning_signals=None,
            tools=tools, runtime_mode_context="", pending_replan_notice="",
            on_text=lambda _: None, on_reasoning=lambda _: None,
        )
    assert len(captured) == 2
    for body in captured:
        assert body["messages"][-1] == opening
        system = body["messages"][0]["content"]
        assert host.BY_SERVER["kirocrew-cron"] in system
        assert "preferred name, or nickname" in system
        assert "skill_search with action=read" in system
        assert body["tools"] == tools
    assert session.host_tool_approval_required is True

    # Capture actual emitted runtime records, not constructed fixture rows.
    from kiro_byo.models.deployment_binding import execution_binding
    from kiro_byo.models.model_runtime_evidence import model_runtime_evidence
    evidence = model_runtime_evidence(events, provider_id="p", model_id="m",
        trace_mode="metadata", deployment_binding=execution_binding(provider, model))
    assert evidence["counts"]["started"] == 1
    assert evidence["counts"]["completed"] == 1
    assert evidence["historical_excluded"] == 0
