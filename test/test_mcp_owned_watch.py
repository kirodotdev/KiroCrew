"""Who may use ``kirocrew-watch`` through MCP events (``dashboard.mcp_owned_watch``).

Only a chat that may start a pull request watch today: its slot may host a loop, its
agent's spec reaches ``monitor_watch`` or ``monitor_start``, and the governance ceiling
permits that tool. Asked on every policy question the Event service puts for the server,
so a chat refused here gets no discovery and no request from a holder.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.dashboard import mcp_owned_watch
from kiro_crew.dashboard.mcp_owned_watch import spec_reaches_tool

WATCH = "kirocrew-watch"


@pytest.mark.parametrize(
    "spec, reaches",
    [
        ({"tools": ["*"]}, True),
        ({"tools": ["@kirocrew-core"]}, True),
        ({"tools": ["@kirocrew-core/monitor_watch"]}, True),
        ({"tools": ["@kirocrew-core/monitor_*"]}, True),
        ({"tools": ["@kirocrew-core/skill_search"]}, False),
        ({"tools": ["@kirocrew-core/skill_*"]}, False),
        ({"tools": ["@other"]}, False),
        ({}, False),
        ({"tools": "*"}, False),
        ({"tools": ["*"], "excludedTools": ["@kirocrew-core/monitor_watch"]}, False),
        ({"tools": ["*"], "excludedTools": ["@kirocrew-core"]}, False),
        ({"tools": ["*"], "excludedTools": ["@kirocrew-core/monitor_*"]}, False),
        ({"tools": ["*"], "excludedTools": ["mcp_*"]}, False),
        ({"tools": ["*"], "excludedTools": ["@mcp"]}, False),
        ({"tools": ["*"], "excludedTools": [{"odd": 1}]}, False),
        ({"tools": ["*"], "excludedTools": ["@other/x"]}, True),
        ({"tools": ["*"], "excludedTools": ["mcp_kirocrew_core_monitor_watch"]}, False),
        ({"tools": ["*"], "excludedTools": ["@KiroCrew-Core/monitor_watch"]}, False),
        ({"tools": ["*"], "excludedTools": ["@kirocrew_core/monitor_watch"]}, False),
        ({"tools": ["*"], "excludedTools": ["monitor_watch"]}, False),
        ({"tools": ["*"], "excludedTools": "monitor_watch"}, False),
        (
            {
                "tools": ["*"],
                "permissions": {
                    "rules": [
                        {"effect": "deny", "capability": "tool", "match": ["@kirocrew-core/*"]}
                    ]
                },
            },
            False,
        ),
        (
            {
                "tools": ["*"],
                "permissions": {
                    "rules": [{"effect": "deny", "capability": "mcp", "match": ["mcp_kirocrew_*"]}]
                },
            },
            False,
        ),
        (
            {
                "tools": ["*"],
                "permissions": {
                    "rules": [{"effect": "deny", "capability": "fs", "match": ["/etc/*"]}]
                },
            },
            True,
        ),
        (
            {"tools": ["*"], "permissions": {"rules": [{"effect": "deny", "capability": "mcp"}]}},
            False,
        ),
        (
            {
                "tools": ["*"],
                "permissions": {
                    "rules": [{"effect": "deny", "capability": "mcp", "match": ["kirocrew-*"]}]
                },
            },
            False,
        ),
        (
            {
                "tools": ["*"],
                "permissions": {
                    "rules": [{"effect": "deny", "capability": "mcp", "match": ["slack-mcp"]}]
                },
            },
            True,
        ),
    ],
)
def test_a_spec_reaches_the_watch_tool_only_when_nothing_takes_it_away(
    spec: dict[str, Any], reaches: bool
) -> None:
    assert spec_reaches_tool(spec, "kirocrew-core", "monitor_watch") is reaches


class _State:
    def __init__(self, slot: Any) -> None:
        self.slot = slot


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The slot, the spec and the ceiling, each settable by a test."""
    import kiro_crew.channel_host.auto_boot as auto_boot
    import kiro_crew.channel_host.deliver as deliver

    knobs: dict[str, Any] = {
        "slot": SimpleNamespace(key="dash:k1", memory_mode="persistent"),
        "spec": {"tools": ["@kirocrew-core/monitor_watch"]},
        "ceiling": {"kirocrew-core/monitor_watch": True, "kirocrew-core/monitor_start": True},
        "asked": [],
    }

    async def resolve(state: Any, session_key: str) -> Any:
        return knobs["slot"]

    def ceiling(session_key: str, agent: str, server: str, **kw: Any) -> bool:
        knobs["asked"].append((server, kw.get("audit")))
        return bool(knobs["ceiling"].get(server, False))

    monkeypatch.setattr(deliver, "_resolve_slot", resolve)
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", ceiling)
    monkeypatch.setattr(
        mcp_owned_watch,
        "_agent_specs",
        lambda agent: (
            knobs["spec"]
            if isinstance(knobs["spec"], list)
            else ([] if knobs["spec"] is None else [knobs["spec"]])
        ),
    )
    return knobs


def _ask(audit: bool = False, offered: bool = True) -> Any:
    return asyncio.run(
        mcp_owned_watch.owned_watch_permitted(
            _State(None), "dash:k1", WATCH, "agent", "", audit=audit, offered=offered
        )
    )


def test_a_chat_that_may_watch_a_pull_request_may_use_it(wired: dict[str, Any]) -> None:
    assert _ask(audit=True) is True
    assert wired["asked"] == [("kirocrew-core/monitor_watch", True)]


def test_a_chat_that_cannot_host_a_loop_is_refused(wired: dict[str, Any]) -> None:
    wired["slot"] = SimpleNamespace(key="dash:k1", memory_mode="incognito")
    assert _ask() is False
    assert wired["asked"] == []


def test_an_unread_slot_sends_nothing_and_asks_again(wired: dict[str, Any]) -> None:
    wired["slot"] = None
    assert _ask() is None


def test_an_agent_whose_tools_leave_the_watch_out_is_refused(wired: dict[str, Any]) -> None:
    wired["spec"] = {"tools": ["@kirocrew-core/skill_search"]}
    assert _ask() is False
    wired["spec"] = None  # unreadable
    assert _ask() is False


def test_the_ceiling_decides_for_the_watch_tool(wired: dict[str, Any]) -> None:
    wired["spec"] = {"tools": ["@kirocrew-core"]}
    wired["ceiling"] = {"kirocrew-core/monitor_watch": False, "kirocrew-core/monitor_start": True}
    assert _ask() is True  # monitor_start also watches a pull request
    wired["ceiling"] = {}
    assert _ask() is False


def test_an_agent_defining_its_own_server_of_that_name_is_refused(wired: dict[str, Any]) -> None:
    wired["spec"] = {"tools": ["*"], "mcpServers": {WATCH: {"command": "x"}}}
    assert _ask() is False


def test_every_spec_the_name_may_run_must_give_the_tool(wired: dict[str, Any]) -> None:
    wired["spec"] = [{"tools": ["*"]}, {"tools": ["@other"]}]
    assert _ask() is False
    wired["spec"] = [{"tools": ["*"]}, {"tools": ["@kirocrew-core"]}]
    assert _ask() is True


def test_a_name_not_offered_passes_only_for_the_users_own_server(wired: dict[str, Any]) -> None:
    wired["spec"] = {"tools": ["*"]}
    assert _ask(offered=False) is False  # the daemon may still serve the owned one
    wired["spec"] = {"tools": ["*"], "mcpServers": {WATCH: {"command": "mine"}}}
    assert _ask(offered=False) is True
    assert wired["asked"] == []  # the server's own ceiling was asked by the caller


def test_the_events_policy_adds_the_check_only_for_an_owned_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import kiro_crew.channel_host.auto_boot as auto_boot
    from kiro_crew.dashboard import mcp_event_sink

    asked: list[str] = []

    async def owned(*args: Any, **kw: Any) -> bool:
        asked.append(args[2])
        return False

    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: True)
    monkeypatch.setattr(mcp_owned_watch, "owned_watch_permitted", owned)
    permitted = mcp_event_sink._permitted_for(lambda: None, frozenset({WATCH}))
    assert asyncio.run(permitted("dash:k1", "eventsfake", ("agent", ""))) is True
    assert asyncio.run(permitted("dash:k1", WATCH, ("agent", ""))) is False
    assert asyncio.run(permitted("dash:k1", WATCH, ("agent", ""), audit=True)) is False
    assert asyncio.run(permitted("dash:k1", WATCH, ("agent", ""), audit=True)) is False
    assert asked == [WATCH, WATCH, WATCH]
    # A ceiling that refuses the server itself never reaches the owned check.
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: False)
    assert asyncio.run(permitted("dash:k1", WATCH, ("agent", ""))) is False
    assert asked == [WATCH, WATCH, WATCH]


def test_a_table_name_this_gateway_does_not_offer_is_still_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import kiro_crew.channel_host.auto_boot as auto_boot
    from kiro_crew.dashboard import mcp_event_sink

    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: True)
    offered: list[bool] = []

    async def owned(*args: Any, **kw: Any) -> bool:
        offered.append(kw["offered"])
        return False

    monkeypatch.setattr(mcp_owned_watch, "owned_watch_permitted", owned)
    permitted = mcp_event_sink._permitted_for(lambda: None)
    assert asyncio.run(permitted("dash:k1", WATCH, ("agent", ""))) is False
    assert asyncio.run(permitted("dash:k1", "eventsfake", ("agent", ""))) is True
    assert offered == [False]
