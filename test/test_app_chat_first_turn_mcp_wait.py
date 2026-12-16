"""The turn that starts an app chat's session waits for the app agent's MCP servers.

The eager spawn skips an app-bound slot, so its process, its MCP servers and its first
prompt all start in one turn. Without a wait, the prompt goes out before a slow server
reports, and the model's tool list for that turn lacks it. The turn that started the
session holds its prompt, bounded, until the agent spec's servers report; a turn on a
session that is already live, and a turn that is not the app's, do not wait.
"""

from __future__ import annotations

import json

import pytest
from test_app_command_agent_guard import _bind_to_default_agent, _KasProvider, _KiroProvider
from turn_harness import ScriptedProvider, SlotSpec, TurnScript, run_turn

from kiro_crew.agent_sdk.mcp_problems import UNATTENDED_MCP_WAIT_SECS
from kiro_crew.apps import bridges, manager
from kiro_crew.config.loader import KiroCrewConfig


class _WaitingKiro(_KiroProvider):
    async def wait_for_declared_mcp(self, timeout: float, skip: tuple[str, ...] = ()):
        self.record("wait_for_declared_mcp", timeout)
        return ()


class _WaitingKas(_KasProvider):
    async def wait_for_declared_mcp(self, timeout: float, skip: tuple[str, ...] = ()):
        self.record("wait_for_declared_mcp", timeout)
        return ()


class _WaitingAny(ScriptedProvider):
    async def wait_for_declared_mcp(self, timeout: float, skip: tuple[str, ...] = ()):
        self.record("wait_for_declared_mcp", timeout)
        return ()


def _registered_spec(tmp_path, monkeypatch) -> None:
    """The app's registered spec for the default agent, the only one declaring it."""
    agent = KiroCrewConfig.load().default_agent
    agents_dir = tmp_path / "kiro-agents"
    agents_dir.mkdir()
    (agents_dir / f"pr-bulk-ops--{agent}.json").write_text(json.dumps({"name": agent}))
    monkeypatch.setattr(bridges, "KIRO_AGENTS_DIR", agents_dir)
    monkeypatch.setattr(manager, "app_command_agent_refusal", lambda *a: None)


def _backend_config(provider) -> dict:
    """The configured backend a turn on *provider* is selected for."""
    return {"agent": {"acp_backend": "kiro" if issubclass(provider, _KiroProvider) else "kas"}}


def _names(record) -> list[str]:
    return [call.name for call in record.provider_calls]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [_WaitingKiro, _WaitingKas], ids=["kiro", "kas"])
async def test_the_turn_that_starts_an_app_chat_waits_for_its_servers_first(
    tmp_path, monkeypatch, provider
):
    _registered_spec(tmp_path, monkeypatch)
    record = await run_turn(
        TurnScript(message="triage it", setup=_bind_to_default_agent, provider=provider),
        slot=SlotSpec(),
        config=_backend_config(provider),
    )
    names = _names(record)
    assert "stream" in names
    waits = [call for call in record.provider_calls if call.name == "wait_for_declared_mcp"]
    assert len(waits) == 1
    # Bounded, and never longer than a run nobody watches.
    assert 0 < waits[0].args[0] <= UNATTENDED_MCP_WAIT_SECS
    assert names.index("wait_for_declared_mcp") < names.index("stream")


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [_WaitingKiro, _WaitingKas], ids=["kiro", "kas"])
async def test_an_app_chat_turn_on_a_live_session_does_not_wait(tmp_path, monkeypatch, provider):
    _registered_spec(tmp_path, monkeypatch)

    def bind_to_a_live_session(ctx):
        _bind_to_default_agent(ctx)
        allocate = ctx.state.sessions.get_or_create.side_effect

        async def live(*args, **kwargs):
            client, _is_new, resumed = await allocate(*args, **kwargs)
            return client, False, resumed

        ctx.state.sessions.get_or_create.side_effect = live

    record = await run_turn(
        TurnScript(message="triage it", setup=bind_to_a_live_session, provider=provider),
        slot=SlotSpec(),
        config=_backend_config(provider),
    )
    assert "stream" in _names(record)
    assert "wait_for_declared_mcp" not in _names(record)


@pytest.mark.asyncio
async def test_a_new_session_of_a_chat_that_is_not_an_app_s_does_not_wait():
    # A plain chat starts its process when the slot is made (the eager spawn), and a
    # person sees a server that is still starting, so its turn does not wait.
    record = await run_turn(TurnScript(message="hi", provider=_WaitingAny), slot=SlotSpec())
    assert "stream" in _names(record)
    assert "wait_for_declared_mcp" not in _names(record)
