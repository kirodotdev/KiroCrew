"""A KAS process spawned for a tool-less agent switches its MCP servers off.

KAS starts every ``mcp.json`` server for each process even when the agent sets
``includeMcpJson: false``, so each ``kirocrew-lite`` helper started a new copy of
the user's servers. The runtime now sends ``_kiro/mcp/toggle {enabled: false}``
before any session exists, and only for a spec that mounts nothing.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.acp import runtime_spawn_launch as launch
from kiro_crew.acp.types import ACP_BACKEND_KAS, ACP_BACKEND_KIRO

LITE = {"name": "kirocrew-lite", "tools": [], "mcpServers": {}, "includeMcpJson": False}


def _runtime(spec: Any, backend: str = ACP_BACKEND_KAS, *, send_fails: bool = False):
    sent: list[tuple[str, dict]] = []

    def projected() -> Any:
        if isinstance(spec, Exception):
            raise spec
        return spec

    async def send_notification(method: str, params: dict) -> None:
        if send_fails:
            raise BrokenPipeError("gone")
        sent.append((method, params))

    rt = SimpleNamespace(
        _acp_backend=backend,
        _agent="kirocrew-lite",
        _projected_spawn_spec=projected,
        send_notification=send_notification,
    )
    return rt, sent


def test_toolless_kas_spawn_switches_mcp_off() -> None:
    rt, sent = _runtime(dict(LITE))
    asyncio.run(launch._switch_off_mcp_for_toolless_spawn(rt))
    assert sent == [("_kiro/mcp/toggle", {"enabled": False})]
    assert rt._mcp_switched_off is True


@pytest.mark.parametrize(
    "spec",
    [
        {**LITE, "tools": ["read"]},
        {**LITE, "mcpServers": {"oauth-server": {"command": "srv"}}},
        {**LITE, "includeMcpJson": True},
        {k: v for k, v in LITE.items() if k != "includeMcpJson"},
        None,
    ],
    ids=["tools", "mcp-server", "include-mcp-json", "include-unset", "no-spec"],
)
def test_an_agent_that_can_use_mcp_keeps_it(spec: Any) -> None:
    rt, sent = _runtime(spec)
    rt._mcp_switched_off = True  # an earlier spawn's process switched it off
    asyncio.run(launch._switch_off_mcp_for_toolless_spawn(rt))
    assert sent == []
    assert rt._mcp_switched_off is False


def test_other_backends_are_untouched() -> None:
    rt, sent = _runtime(dict(LITE), backend=ACP_BACKEND_KIRO)
    asyncio.run(launch._switch_off_mcp_for_toolless_spawn(rt))
    assert sent == []


def test_the_spec_the_handshake_judged_is_not_read_again() -> None:
    rt, sent = _runtime(AssertionError("the handshake's read is the one judged"))
    rt._spawn_spec = dict(LITE)
    asyncio.run(launch._switch_off_mcp_for_toolless_spawn(rt))
    assert sent == [("_kiro/mcp/toggle", {"enabled": False})]


def test_a_handshake_that_read_no_spec_leaves_the_read_here() -> None:
    rt, sent = _runtime(dict(LITE))
    rt._spawn_spec = None
    asyncio.run(launch._switch_off_mcp_for_toolless_spawn(rt))
    assert sent == [("_kiro/mcp/toggle", {"enabled": False})]


#: Agent names no other test starts, so a runtime another test left running cannot add a record.
_LOG_AGENTS = ("b122-lite", "b122-helper")


def _start_as(agent: str, spec: Any = None) -> None:
    rt, _ = _runtime(dict(LITE) if spec is None else spec)
    rt._agent = agent
    asyncio.run(launch._switch_off_mcp_for_toolless_spawn(rt))


def _off_levels(caplog) -> list[tuple[str, str]]:
    return [
        (r.levelname, agent)
        for r in caplog.records
        for agent in _LOG_AGENTS
        if r.name == launch.logger.name
        and r.getMessage().startswith(f"AcpRuntime: agent={agent} mounts no tool")
    ]


def test_a_repeated_start_says_mcp_off_at_info_once(caplog) -> None:
    """Each ``kirocrew-lite`` start said it at INFO: 96 lines in 8 hours on one install."""
    caplog.set_level(logging.DEBUG, logger=launch.logger.name)
    _start_as("b122-lite")
    _start_as("b122-lite")
    assert _off_levels(caplog) == [("INFO", "b122-lite"), ("DEBUG", "b122-lite")]


def test_another_agent_or_a_start_that_leaves_mcp_on_says_it_again(caplog) -> None:
    caplog.set_level(logging.DEBUG, logger=launch.logger.name)
    _start_as("b122-lite")
    _start_as("b122-helper")
    _start_as("b122-lite", {**LITE, "tools": ["read"]})
    _start_as("b122-lite")
    _start_as("b122-lite", OSError("unreadable"))
    _start_as("b122-lite")
    assert _off_levels(caplog) == [
        ("INFO", "b122-lite"),
        ("INFO", "b122-helper"),
        ("INFO", "b122-lite"),
        ("INFO", "b122-lite"),
    ]


def test_unreadable_spec_or_failed_send_does_not_raise() -> None:
    rt, sent = _runtime(OSError("unreadable"))
    asyncio.run(launch._switch_off_mcp_for_toolless_spawn(rt))
    assert sent == []
    rt, _ = _runtime(dict(LITE), send_fails=True)
    asyncio.run(launch._switch_off_mcp_for_toolless_spawn(rt))
    assert rt._mcp_switched_off is False


def test_a_runtime_kept_on_for_the_organization_sign_in_keeps_mcp() -> None:
    # The engine reads the identityProvider block only while MCP is on.
    rt, sent = _runtime(dict(LITE))
    rt._mcp_kept_on = True
    asyncio.run(launch._switch_off_mcp_for_toolless_spawn(rt))
    assert sent == []
    assert rt._mcp_switched_off is False
