"""Who may use ``kirocrew-watch`` through MCP events (``dashboard.mcp_owned_watch``).

Only a chat that may start a pull request watch today, judged on what the session's live
start was handed (``agent_sdk.session_tool_record``): which server its connection is, whether
its slot may host a loop, the monitor tools its start has (or, with no live start, the tools
stamped on an existing row at subscribe time), and the governance ceiling, asked live.
Asked only for a name this gateway offers; any other keeps the server's answer.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from kiro_crew.agent_sdk.session_tool_record import record_session_tools
from kiro_crew.dashboard import mcp_owned_watch
from kiro_crew.mcp_gateway import owned_targets

WATCH = "kirocrew-watch"
CORE = "kirocrew-core"
KEY = "dash:k1"
WIRE = [{"name": CORE}]


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """Which server, the slot and the ceiling, each settable by a test."""
    import kiro_crew.channel_host.auto_boot as auto_boot
    import kiro_crew.channel_host.deliver as deliver

    knobs: dict[str, Any] = {
        "owned": True,
        "slot": SimpleNamespace(key=KEY, memory_mode="persistent"),
        "ceiling": {f"{CORE}/monitor_watch": True, f"{CORE}/monitor_start": True},
        "asked": [],
        "records": [],
    }

    async def registers(state: Any, session_key: str, server: str) -> Any:
        return knobs["owned"]

    async def resolve(state: Any, session_key: str) -> Any:
        return knobs["slot"]

    def ceiling(session_key: str, agent: str, server: str, **kw: Any) -> bool:
        knobs["asked"].append((server, kw.get("audit")))
        return bool(knobs["ceiling"].get(server, False))

    monkeypatch.setattr(mcp_owned_watch, "_registers_owned", registers)
    monkeypatch.setattr(deliver, "_resolve_slot", resolve)
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", ceiling)
    yield knobs
    record_session_tools(KEY, "a", None, ())


def _start(knobs: dict[str, Any], entry: dict[str, Any], wire: Any = WIRE) -> None:
    """A live start of the chat handed *entry*; kept alive as a session handle keeps it."""
    knobs["records"].append(record_session_tools(KEY, "a", [{"id": "a", **entry}], wire))


def _ask(row: Any = None, audit: bool = False) -> Any:
    return asyncio.run(
        mcp_owned_watch.owned_watch_permitted(
            SimpleNamespace(), KEY, WATCH, "slot-name", "", audit=audit, row=row
        )
    )


def _row(tools: Any) -> dict[str, Any]:
    source: dict[str, Any] = {"server": WATCH}
    if tools is not None:
        source["stamp"] = {mcp_owned_watch.STAMP_KEY: tools}
    return {"id": "evs_1", "source": source}


def test_a_chat_that_may_watch_a_pull_request_may_use_it(wired: dict[str, Any]) -> None:
    _start(wired, {"tools": ["@kirocrew-core/monitor_watch"]})
    assert _ask(audit=True) is True
    assert wired["asked"] == [(f"{CORE}/monitor_watch", True)]


def test_the_users_own_server_of_that_name_keeps_its_answer(wired: dict[str, Any]) -> None:
    wired["owned"] = False
    assert _ask() is True
    assert wired["asked"] == []


def test_an_unread_connection_sends_nothing_and_asks_again(wired: dict[str, Any]) -> None:
    wired["owned"] = None
    assert _ask() is None


def test_a_chat_that_cannot_host_a_loop_is_refused(wired: dict[str, Any]) -> None:
    _start(wired, {"tools": "*"})
    wired["slot"] = SimpleNamespace(key=KEY, memory_mode="incognito")
    assert _ask() is False
    assert wired["asked"] == []


def test_an_unread_slot_sends_nothing_and_asks_again(wired: dict[str, Any]) -> None:
    wired["slot"] = None
    assert _ask() is None


def test_f1_tools_star_with_the_core_server_muted_is_refused(wired: dict[str, Any]) -> None:
    _start(wired, {"tools": "*"}, wire=[{"name": "eventsfake"}])
    assert _ask() is False


def test_f2_the_switch_offs_the_start_was_handed_refuse(wired: dict[str, Any]) -> None:
    _start(
        wired,
        {"tools": "*", "excludedTools": [f"@{CORE}/monitor_watch", f"@{CORE}/monitor_start"]},
    )
    assert _ask() is False


def test_f3_the_agent_the_start_runs_decides_not_the_slot_name(wired: dict[str, Any]) -> None:
    # The slot binds "slot-name"; the start ran template "a", which has the tool.
    _start(wired, {"tools": [f"@{CORE}"]})
    assert _ask() is True


def test_f4_an_mcp_tag_grant_and_a_tag_glob_exclusion(wired: dict[str, Any]) -> None:
    _start(wired, {"tools": ["@mcp"]})
    assert _ask() is True
    _start(wired, {"tools": "*", "excludedTools": ["@mc?"]})
    assert _ask() is False


def test_the_ceiling_decides_for_the_watch_tool(wired: dict[str, Any]) -> None:
    _start(wired, {"tools": [f"@{CORE}"]})
    wired["ceiling"] = {f"{CORE}/monitor_watch": False, f"{CORE}/monitor_start": True}
    assert _ask() is True  # monitor_start also watches a pull request
    wired["ceiling"] = {}
    assert _ask() is False


def test_after_a_restart_a_row_keeps_its_stamp_until_the_next_start(
    wired: dict[str, Any],
) -> None:
    # No live start since the gateway started: a new subscription is refused...
    assert _ask() is False
    # ...a row stamped at subscribe time keeps that answer, the ceiling still asked live...
    assert _ask(row=_row(["monitor_watch"])) is True
    assert wired["asked"] == [(f"{CORE}/monitor_watch", False)]
    wired["ceiling"] = {}
    assert _ask(row=_row(["monitor_watch"])) is False
    wired["ceiling"] = {f"{CORE}/monitor_watch": True}
    # ...a row with no stamp, or a stamp naming no monitor tool, never passes...
    assert _ask(row=_row(None)) is False
    assert _ask(row=_row(["skill_search"])) is False
    # ...and once the chat starts again it is judged on that start: a no ends it.
    _start(wired, {"tools": [f"@{CORE}/skill_search"]})
    assert _ask(row=_row(["monitor_watch"])) is False


@pytest.mark.asyncio
async def test_a_new_row_is_stamped_from_the_live_start(wired: dict[str, Any]) -> None:
    assert await mcp_owned_watch.stamp_for(KEY) is None
    _start(wired, {"tools": [f"@{CORE}/monitor_start"]})
    assert await mcp_owned_watch.stamp_for(KEY) == {mcp_owned_watch.STAMP_KEY: ["monitor_start"]}


def _holders(holder: Any = None, path: Any = Path("gw.sock")) -> Any:
    return SimpleNamespace(
        _mcp_events=SimpleNamespace(
            holders=SimpleNamespace(holder=lambda s, n: holder, _socket_path=lambda: path)
        )
    )


def _register(owned: bool) -> dict[str, Any]:
    frame = owned_targets.owned_register(WATCH, "dash:k1", "")
    if not owned:
        frame["command_args_hash"] = "users-own-launch"
    return frame


@pytest.mark.parametrize("owned", [True, False])
def test_a_holders_register_says_which_server_it_is(owned: bool) -> None:
    holder = SimpleNamespace(spec=SimpleNamespace(register=_register(owned)))
    answer = asyncio.run(mcp_owned_watch._registers_owned(_holders(holder), "dash:k1", WATCH))
    assert answer is owned


def test_without_a_holder_the_daemon_is_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.mcp_gateway.resource_holder as resource_holder

    replies: list[dict[str, Any]] = [
        {"type": "session-described", "register": _register(True)},
        {"type": "session-described", "register": _register(False)},
        {"type": "session-undescribed", "reason": "x", "absent": True},
    ]

    async def describe(path: Path, session_key: str, server: str) -> dict[str, Any]:
        return replies.pop(0)

    monkeypatch.setattr(resource_holder, "describe_session", describe)
    state = _holders()
    ask = mcp_owned_watch._registers_owned
    assert asyncio.run(ask(state, "dash:k1", WATCH)) is True
    assert asyncio.run(ask(state, "dash:k1", WATCH)) is False
    assert asyncio.run(ask(state, "dash:k1", WATCH)) is None
    assert asyncio.run(ask(_holders(path=None), "dash:k1", WATCH)) is None
    assert asyncio.run(ask(SimpleNamespace(), "dash:k1", WATCH)) is None


def test_the_events_policy_adds_the_check_only_for_an_offered_name(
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
    assert asked == [WATCH]
    # A ceiling that refuses the server itself never reaches the owned check.
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: False)
    assert asyncio.run(permitted("dash:k1", WATCH, ("agent", ""))) is False
    assert asked == [WATCH]


def test_a_name_this_gateway_does_not_offer_keeps_the_servers_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import kiro_crew.channel_host.auto_boot as auto_boot
    from kiro_crew.dashboard import mcp_event_sink

    async def never(*args: Any, **kw: Any) -> bool:
        raise AssertionError("the owned check ran for a name not offered")

    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: True)
    monkeypatch.setattr(mcp_owned_watch, "owned_watch_permitted", never)
    permitted = mcp_event_sink._permitted_for(lambda: None)
    assert asyncio.run(permitted("dash:k1", WATCH, ("agent", ""))) is True
