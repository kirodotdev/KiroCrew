"""The gateway's start goes on to Slack and its sessions beside the MCP handshake.

With the fabric on, a person's first word can hold that round, and the page's own task
runs it (``cautious_boot_fabric``). A start whose chats need the round's answers goes behind
it. ``run`` is real here; its services are doubles.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, patch

import pytest
from slack_gateway_helpers import _mock_sessions
from test_ready_before_every_chat import _booting, _make_state, _run_doubles, _RunEnded

import kiro_crew
from kiro_crew.agent_sdk.backends import ACP_BACKEND_ANTIGRAVITY
from kiro_crew.config.loader import config_path
from kiro_crew.hooks import ScriptHookStore
from kiro_crew.mcp_gateway.live_manager import release_boot_apply_hold
from kiro_crew.mcp_tool_names_store import record_tool_names
from kiro_crew.testing.wait import async_wait_until, await_until


class _Gateway:
    """A start that gets as far as the test lets its handshake and its share pass end."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, state: object) -> None:
        #: ``run`` itself asked for the handshake round.
        self.asked = asyncio.Event()
        self.round_over = asyncio.Event()
        #: The shared tool servers are in.
        self.shared = asyncio.Event()
        self.slack = asyncio.Event()

        def _serves(orch):
            async def _init_dashboard() -> None:
                orch.dashboard_state = state

            return _init_dashboard

        self.orch, _started = _booting(monkeypatch, _serves)
        del self.orch._start_announcement  # the real one: ``run`` waits for its task
        self.orch._announce_dashboard = AsyncMock()
        self.orch.sessions = self.sessions = _mock_sessions()
        self.orch._auto_share_mcp_servers = self._share
        self.orch._connect_slack = self._connect
        self.orch._shutdown = AsyncMock()

    def serve_no_page(self) -> None:
        self.orch._no_dashboard = True
        self.orch._init_api_server = self.orch._init_dashboard

    async def _round(self, _state: object) -> None:
        self.asked.set()
        await self.round_over.wait()

    async def _share(self) -> None:
        try:
            await self.shared.wait()
        finally:
            release_boot_apply_hold()

    async def _connect(self) -> bool:
        self.slack.set()
        return False

    def session_start(self) -> asyncio.Task[None]:
        """The task that starts the background session and the warm ones."""
        (task,) = (
            t
            for t in self.orch._background_tasks
            if t.get_coro().__qualname__.endswith("_start_bg_session")
        )
        return task

    @contextlib.asynccontextmanager
    async def started(self) -> AsyncIterator[None]:
        with _run_doubles([]), patch("kiro_crew.dashboard.handlers._bg_mcp_probe", self._round):
            running = asyncio.create_task(self.orch.run())
            try:
                yield
                kiro_crew.shutdown_event.set()
                with pytest.raises(_RunEnded):
                    await await_until(running, what="the stopped gateway")
            finally:
                running.cancel()
                self.shared.set()
                kiro_crew.shutdown_event.clear()


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch, tmp_path) -> _Gateway:
    return _Gateway(monkeypatch, _make_state(tmp_path))


@pytest.mark.asyncio
async def test_slack_connects_without_waiting_for_the_round(
    gateway: _Gateway, runtime_fabric_on: None
) -> None:
    async with gateway.started():
        await async_wait_until(lambda: gateway.slack.is_set() or gateway.asked.is_set())
        assert gateway.slack.is_set() and not gateway.asked.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("page", [True, False], ids=["fabric_off", "no_page"])
async def test_a_start_that_asks_for_the_round_itself_waits_for_it(
    gateway: _Gateway, request: pytest.FixtureRequest, page: bool
) -> None:
    """Off is main's order. Without a page, ``run`` is the only one that runs the round."""
    request.getfixturevalue("runtime_fabric_off" if page else "runtime_fabric_on")
    if not page:
        gateway.serve_no_page()
    async with gateway.started():
        await await_until(gateway.asked, what="the handshake round")
        assert not gateway.slack.is_set()
        gateway.sessions.start_pool.assert_not_awaited()
        gateway.round_over.set()
        await await_until(gateway.slack, what="the Slack connection")
        await async_wait_until(lambda: gateway.sessions.start_pool.await_count == 1)


def _a_hook_on_one_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    """A thread begun before the hook's server answered would ask for all of its tools."""
    record_tool_names("docs", ["search", "lookup"])
    store = ScriptHookStore()
    monkeypatch.setattr(kiro_crew.hooks, "_global_script_hook_store", store)
    store.create(
        {"name": "guard", "event": "PreToolUse", "matcher": "@docs/search", "command": "true"}
    )


def _another_harness(_monkeypatch: pytest.MonkeyPatch) -> None:
    """A Bot's thread on it mounts each server by what the last check since this start said."""
    roles = {"agent": {"member_acp_backend": ACP_BACKEND_ANTIGRAVITY}}
    config_path().write_text(json.dumps(roles), encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize("why", [_a_hook_on_one_tool, _another_harness])
async def test_slack_waits_for_the_round_where_a_chat_needs_its_answers(
    gateway: _Gateway, runtime_fabric_on: None, monkeypatch, why
) -> None:
    why(monkeypatch)
    async with gateway.started():
        await async_wait_until(lambda: gateway.slack.is_set() or gateway.asked.is_set())
        assert gateway.asked.is_set() and not gateway.slack.is_set()
        gateway.round_over.set()
        await await_until(gateway.slack, what="the Slack connection")


@pytest.mark.asyncio
async def test_the_background_session_waits_for_the_shared_servers(
    gateway: _Gateway, runtime_fabric_on: None
) -> None:
    """A session started before them would run a copy of its own of every server."""
    async with gateway.started():
        await await_until(gateway.slack, what="the Slack connection")
        starting = gateway.session_start()
        gateway.sessions.start_pool.assert_not_awaited()
        gateway.shared.set()
        await await_until(starting, what="the background session")
        gateway.sessions.start_pool.assert_awaited_once_with(blocking=False)


@pytest.mark.asyncio
async def test_a_stop_before_the_shared_servers_are_in_starts_no_session(
    gateway: _Gateway, runtime_fabric_on: None
) -> None:
    """The stop cancels the share pass, and that releases every start that waits for it."""
    async with gateway.started():
        await await_until(gateway.slack, what="the Slack connection")
        starting = gateway.session_start()
        kiro_crew.shutdown_event.set()
        gateway.shared.set()
        await await_until(starting, what="the background session's start")
        gateway.sessions.start_pool.assert_not_awaited()
