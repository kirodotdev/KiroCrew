"""Claude Code's own sub-agent tool asks Crew while the spawn policy would refuse it.

Claude Code starts a sub-agent for its ``Agent`` (``Task``) tool without a
``session/request_permission``, so the gate's spawn check never saw one. While the
policy or the session's profile would refuse a sub-agent that names no agent, every
settings payload Crew renders asks for ``Agent`` and ``Task``, and the request the
call then raises is refused at the gate. A policy that lets every sub-agent start
changes nothing.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_seed_provenance_helpers import _empty_claude_settings_tiers  # noqa: F401
from acp_seed_provenance_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_seed_provenance_helpers import isolated_records  # noqa: F401
from acp_seed_provenance_helpers import _client, _seed, _settings
from governance_chokepoints_helpers import _isolate  # noqa: F401
from governance_chokepoints_helpers import _install

from kiro_crew import model_registry as mr
from kiro_crew.acp import client_claude_seed
from kiro_crew.platform import governance_profiles as gp

_SCHEDULER_ASKS = ["CronCreate", "CronDelete", "ScheduleWakeup"]
_SPAWN_ASKS = ["Task", "Agent"]
_GATE_ASKS = ["Bash", "Edit", "MultiEdit", "NotebookEdit", "Write", "WebFetch"]


def _spawn(enabled: bool, agents: dict | None = None) -> dict:
    spawn: dict = {"enabled": enabled}
    if agents is not None:
        spawn["scopes"] = {"agents": agents}
    return {"version": 1, "boot": {"fail_closed": True}, "capabilities": {"spawn": spawn}}


_SPAWN_OFF = _spawn(False)
_SPAWN_RESEARCHER_ONLY = _spawn(True, {"mode": "allow", "allow": ["researcher"]})
_SPAWN_ANY_AGENT = _spawn(True, {"mode": "allow", "allow": ["*"]})


@pytest.fixture(autouse=True)
def _cold_cache(_floor_monkeypatch) -> None:
    """No advertised models, so the payload carries only the permission keys."""
    _floor_monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
    _floor_monkeypatch.setattr(
        client_claude_seed, "other_sources_define_available_models", lambda *a, **k: False
    )


def _bind_spawn_profile(name: str, bind: dict, *, spawn: bool) -> None:
    """A profile bound by *bind* that turns spawning on or off."""
    (gp._PROFILES_DIR / f"{name}.json").write_text(
        json.dumps({"name": name, "bind": bind, "capabilities": {"spawn": {"enabled": spawn}}}),
        encoding="utf-8",
    )
    gp.reset_store()


def _bind_no_spawn_profile(key: str) -> None:
    """A profile bound to *key*'s surface that turns spawning off."""
    _bind_spawn_profile("no-spawn", {"type": "surface", "id": gp._infer_surface(key)}, spawn=False)


def _seeded_asks(tmp_path) -> list[str]:
    client = _client(tmp_path)
    client._write_claude_local_settings()
    assert client._claude_settings_authored is True
    return _seed(tmp_path)["permissions"]["ask"]


class TestClaudesSubAgentToolAsksWhileTheSpawnPolicyRefusesIt:
    @pytest.mark.parametrize("policy", [_SPAWN_OFF, _SPAWN_RESEARCHER_ONLY])
    def test_the_seed_asks_for_it(self, tmp_path, policy):
        _install(policy)
        assert _seeded_asks(tmp_path) == [*_SCHEDULER_ASKS, *_SPAWN_ASKS, *_GATE_ASKS]

    def test_a_profile_that_turns_spawning_off_asks_through_the_envelope_only(self, tmp_path):
        """The seed stays the policy's, so sessions sharing a folder share it."""
        _install(None)
        key = "dashboard:chat-1"
        _bind_no_spawn_profile(key)
        client = _client(tmp_path, session_key=key)
        client._write_claude_local_settings()
        assert _seed(tmp_path)["permissions"]["ask"] == [*_SCHEDULER_ASKS, *_GATE_ASKS]
        options = client._claude_session_meta()["claudeCode"]["options"]
        assert options["settings"]["permissions"]["ask"] == [
            *_SCHEDULER_ASKS,
            *_SPAWN_ASKS,
            *_GATE_ASKS,
        ]

    @pytest.mark.parametrize("policy", [None, _spawn(True), _SPAWN_ANY_AGENT])
    def test_a_policy_that_lets_every_sub_agent_start_changes_nothing(self, tmp_path, policy):
        _install(policy)
        assert _seeded_asks(tmp_path) == [*_SCHEDULER_ASKS, *_GATE_ASKS]

    def test_a_policy_that_cannot_be_read_asks_for_it(self, tmp_path, monkeypatch):
        from kiro_crew import hooks

        _install(_SPAWN_ANY_AGENT)

        def _raises(*_a, **_k):
            raise RuntimeError("unreadable")

        monkeypatch.setattr(hooks, "_spawn_policy_denial", _raises)
        assert _seeded_asks(tmp_path) == [*_SCHEDULER_ASKS, *_SPAWN_ASKS, *_GATE_ASKS]

    def test_a_session_without_the_seed_asks_through_its_envelope(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod

        _install(_SPAWN_OFF)
        monkeypatch.setattr(client_mod, "_claude_settings_usable", lambda _p: False)
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.83.0"
        client._write_claude_local_settings()

        assert client._claude_settings_authored is False
        assert not _settings(tmp_path).exists()
        options = client._claude_session_meta()["claudeCode"]["options"]
        assert options["settings"]["permissions"]["ask"] == [
            *_SCHEDULER_ASKS,
            *_SPAWN_ASKS,
            *_GATE_ASKS,
        ]

    def test_no_audit_row_is_written_while_the_seed_asks(self, tmp_path, monkeypatch):
        import importlib

        from kiro_crew import hooks
        from kiro_crew.platform.context import current_context

        recorder = MagicMock()
        monkeypatch.setattr(importlib.import_module("kiro_crew.sel"), "sel", lambda: recorder)
        _install(_SPAWN_OFF)
        assert _seeded_asks(tmp_path)[3:5] == _SPAWN_ASKS
        assert recorder.log_governance_decision.call_count == 0
        # The same question asked as the gate asks it writes one.
        assert hooks._spawn_policy_denial(current_context().governance, None, "", "k", "a")
        assert recorder.log_governance_decision.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("refusing_bind, app", [(None, ""), ("surface", ""), ("app", "notes")])
async def test_a_chat_whose_profile_adds_the_asks_skips_the_warm_pool(refusing_bind, app):
    """A pooled process built its envelope for no session, so it lacks this chat's asks,
    the asks of the profile of the app the chat runs under included."""
    from test_aws_project_profiles import _cfg, _recording_factory

    from kiro_crew.session import SessionManager

    _install(None)
    key = "dashboard:chat-1"
    if refusing_bind == "surface":
        _bind_no_spawn_profile(key)
    elif refusing_bind == "app":
        _bind_spawn_profile("notes-no-spawn", {"type": "app", "id": "notes"}, spawn=False)
    cfg = _cfg({}, pool_size=2)
    cfg.agent.acp_backend = "claude"
    manager = SessionManager(cfg, provider_factory=_recording_factory([]))
    claim = AsyncMock(return_value=None)
    manager._drain_and_claim = claim
    manager._schedule_replenish = MagicMock()
    decisions: list[str] = []
    manager._record_pool_decision = lambda decision, _key: decisions.append(decision)
    try:
        await manager.get_or_create(key, owning_app=app)
    finally:
        await manager.close_all()

    assert decisions == ["bypass_spawn_policy" if refusing_bind else "miss_empty"]
    assert claim.await_count == (0 if refusing_bind else 1)


@pytest.mark.asyncio
async def test_a_claimed_process_asks_the_profile_of_the_app_its_chat_runs_under():
    """A claimed process can start its session again, and that session's envelope must ask
    the profile the gate resolves for the app the chat runs under, as a cold start's does."""
    from session_pool_helpers import _make_manager, _make_provider

    from kiro_crew.providers.acp import AcpProvider

    manager, _factory = _make_manager()
    pooled = _make_provider()
    pooled.__class__ = AcpProvider
    pooled.client = MagicMock()
    pooled.client.resumed = False
    pooled.client._session_id = "fake-sid"
    pooled.client.backend = ""
    manager._drain_and_claim = AsyncMock(return_value=pooled)
    manager._schedule_replenish = MagicMock()

    provider, _is_new, _resumed = await manager.get_or_create("test-key", owning_app="notes")

    assert provider is pooled
    assert pooled.client._governance_app == "notes"


@pytest.mark.asyncio
@pytest.mark.parametrize("app_refuses", [True, False])
async def test_the_envelope_asks_the_profile_of_the_app_the_chat_runs_under(
    tmp_path, monkeypatch, app_refuses
):
    """The gate resolves the profile bound to the chat's app before its surface's, so the
    envelope a started claude chat sends asks that profile too: an app profile that turns
    spawning off adds the asks where the surface's lets sub-agents start. One that lets them
    start keeps the surface's asks, since a turn the gate judges without the app meets it."""
    from kiro_crew.providers import acp_lifecycle
    from kiro_crew.providers.acp import AcpProvider

    _install(None)
    key = "dashboard:chat-1"
    _bind_spawn_profile("notes", {"type": "app", "id": "notes"}, spawn=not app_refuses)
    surface = {"type": "surface", "id": gp._infer_surface(key)}
    _bind_spawn_profile("chat", surface, spawn=app_refuses)
    provider = AcpProvider(work_dir=tmp_path, acp_backend="claude", session_key=key)
    provider.memory_mode = "persistent"
    provider.owning_app = "notes"
    monkeypatch.setattr(acp_lifecycle, "_chat_takes_shared_runtime", AsyncMock(return_value=False))
    monkeypatch.setattr(acp_lifecycle, "_bound_remotely", lambda _key: False)
    monkeypatch.setattr(provider, "_apply_effort_overlay", lambda: None)
    monkeypatch.setattr(provider, "_apply_tool_search_overlay", lambda: None)
    monkeypatch.setattr(provider, "_apply_initial_effort", AsyncMock())
    asks: list[str] = []

    async def _start_session() -> None:
        client = provider._client
        client._write_claude_local_settings()
        options = client._claude_session_meta()["claudeCode"]["options"]
        asks.extend(options["settings"]["permissions"]["ask"])

    provider._client.ensure_ready = _start_session
    await provider.start()

    assert [rule for rule in asks if rule in _SPAWN_ASKS] == _SPAWN_ASKS


def test_the_request_the_ask_raises_is_refused_at_the_gate():
    """claude-agent-acp's ``tool_call`` frame names the tool ``Agent``; the request
    for it then meets the spawn policy as the backend's own sub-agent tool.

    A pin of the gate half the ask relies on, which passes without this change too."""
    from kiro_crew.acp._dispatch import build_permission_event, parse_session_update
    from kiro_crew.acp.types import JsonRpcMessage
    from kiro_crew.hooks import HookManager, hook_gate_kwargs

    _install(_SPAWN_OFF)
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
    scope = {"cache_scope": "s1", "harness_backend": "claude"}
    parse_session_update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "toolu_1",
            "title": "Task",
            "kind": "think",
            "status": "pending",
            "rawInput": {},
            "_meta": {"claudeCode": {"toolName": "Agent"}},
        },
        **caches,
        **scope,
    )
    event, _ = build_permission_event(
        JsonRpcMessage(
            id=7,
            method="session/request_permission",
            params={
                "sessionId": "s1",
                "toolCall": {"toolCallId": "toolu_1", "title": "Task"},
                "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"}],
            },
        ),
        **caches,
        **scope,
    )
    result = HookManager().on_tool_call(
        event.title, session_key="cli_chat", **hook_gate_kwargs(event)
    )
    assert result.action == "deny"
    assert "Blocked by spawn policy" in (result.reason or "")
