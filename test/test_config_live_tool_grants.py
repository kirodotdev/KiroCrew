"""``hooks.confirm_tools`` and ``mcp.honour_auto_approve`` apply with no restart.

The gate reads both live, but the static grants the agent specs carry (an
``allowedTools`` entry a confirm pattern withholds, an ``autoApprove`` verb the
opt-in keeps) are written at a spec rebuild. The dashboard's applier rebuilds the
specs on a change, then marks the open chats when every one applies an MCP change
at its next turn and resets them otherwise, so a saved change is in force in every
chat without a restart. Driven the way the watcher drives a subscriber, with a
hand-built ``ConfigChange``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew.config.live import ConfigChange
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.schema import requires_restart
from kiro_crew.testing.wait import default_timeout

_NAME = "agent.tool_grants"


def _register(state) -> dict[str, Any]:
    from aiohttp import web

    from kiro_crew.dashboard.server import _register_config_watch

    app = web.Application()
    state.set_dynamic_cards_enabled = MagicMock()
    _register_config_watch(app, state, None)
    return {s.name: s for s in app["config_watch_subscriptions"]}


@pytest.fixture
def applier(monkeypatch):
    """The registered applier, with the spec rebuild, the marking and the reset recorded.

    ``seen["providers"]`` is what the open chats run on; empty by default, which the
    gate answers as every chat applying the change live.
    """
    import kiro_crew.agent as agent
    import kiro_crew.dashboard.handlers.sessions as sessions_handlers
    import kiro_crew.mcp_hot_reload as hot_reload

    seen: dict[str, Any] = {"rebuilds": 0, "marked": [], "resets": [], "wrote": True}
    seen["providers"] = []

    def _rebuild():
        seen["rebuilds"] += 1
        return None, seen["wrote"]

    async def _reset(state, *, wait=False):
        seen["resets"].append(state)
        return 0

    monkeypatch.setattr(agent, "rebuild_agent_config_reporting", _rebuild)
    monkeypatch.setattr(agent, "_decline_shared_agent_home", lambda audit=True: None)
    monkeypatch.setattr(
        hot_reload, "mark_sessions_for_mcp_change", lambda sessions: seen["marked"].append(sessions)
    )
    monkeypatch.setattr(sessions_handlers, "reset_sessions", _reset)
    sessions = SimpleNamespace(
        active_providers=lambda: list(seen["providers"]), warm_providers=lambda: []
    )
    state = SimpleNamespace(
        workflow_service=None, channel_manager=None, sessions=sessions, _background_tasks=set()
    )
    callback = _register(state)[_NAME].callback()
    assert callback is not None
    seen["sessions"] = sessions
    seen["state"] = state
    return callback, seen


async def _settled(state) -> None:
    """Wait, bounded, for the reset the applier scheduled off its own cycle."""
    pending = set(state._background_tasks)
    if pending:
        await asyncio.wait_for(asyncio.gather(*pending), timeout=default_timeout())


def _change(path: str) -> ConfigChange:
    old = KiroCrewConfig()
    new = KiroCrewConfig()
    if path == "hooks.confirm_tools":
        new.hooks = {"confirm_tools": ["@github/create_*"]}
    else:
        new.mcp.honour_auto_approve = not old.mcp.honour_auto_approve
    return ConfigChange(old=old, new=new, changed=frozenset({path}))


@pytest.mark.asyncio
async def test_hooks_confirm_tools_applies_without_restart(applier) -> None:
    callback, seen = applier
    assert not requires_restart("hooks.confirm_tools")

    await callback(_change("hooks.confirm_tools"))

    # The specs are rewritten with the withheld grant, and every open chat that
    # applies an MCP change at its next turn is marked to take them.
    assert seen["rebuilds"] == 1
    assert seen["marked"] == [seen["sessions"]]


@pytest.mark.asyncio
async def test_mcp_honour_auto_approve_applies_without_restart(applier) -> None:
    callback, seen = applier
    assert not requires_restart("mcp.honour_auto_approve")

    await callback(_change("mcp.honour_auto_approve"))

    assert seen["rebuilds"] == 1
    assert seen["marked"] == [seen["sessions"]]


@pytest.mark.asyncio
async def test_a_rebuild_that_did_not_write_raises_so_the_watcher_retries(applier) -> None:
    callback, seen = applier
    seen["wrote"] = False

    with pytest.raises(RuntimeError):
        await callback(_change("hooks.confirm_tools"))

    assert seen["marked"] == []


@pytest.mark.asyncio
async def test_another_key_rebuilds_nothing(applier) -> None:
    callback, seen = applier
    cfg = KiroCrewConfig()

    await callback(ConfigChange(old=cfg, new=cfg, changed=frozenset({"hooks.auto_approve_tools"})))

    assert seen["rebuilds"] == 0 and seen["marked"] == []


@pytest.mark.asyncio
async def test_a_chat_that_cannot_apply_it_live_is_reset_so_a_withdrawn_grant_reaches_it(
    applier,
) -> None:
    # A backend that neither watches its spec nor takes it at its next turn keeps
    # the grants it started with, so the chats are reset. The marks still go out:
    # the reset leaves alone a chat whose turn or background job still runs.
    callback, seen = applier
    seen["providers"] = [SimpleNamespace(mcp_config_hot_reload=False)]

    await callback(_change("mcp.honour_auto_approve"))
    await _settled(seen["state"])

    assert seen["rebuilds"] == 1
    assert seen["marked"] == [seen["sessions"]]
    assert seen["resets"] == [seen["state"]]


@pytest.mark.asyncio
async def test_every_chat_taking_it_live_is_marked_and_none_is_reset(applier) -> None:
    callback, seen = applier
    seen["providers"] = [SimpleNamespace(mcp_config_hot_reload=True)]

    await callback(_change("hooks.confirm_tools"))
    await _settled(seen["state"])

    assert seen["marked"] == [seen["sessions"]]
    assert seen["resets"] == []


@pytest.mark.asyncio
async def test_a_gate_that_cannot_read_the_chats_resets_them(applier) -> None:
    # Fails closed, as the MCP writers' gate does: a skipped reset is the outcome
    # nobody can see.
    callback, seen = applier

    def _broken():
        raise RuntimeError("registry unreadable")

    seen["sessions"].active_providers = _broken

    await callback(_change("hooks.confirm_tools"))
    await _settled(seen["state"])

    assert seen["marked"] == []
    assert seen["resets"] == [seen["state"]]
