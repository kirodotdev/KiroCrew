"""Who may keep a ``kirocrew-watch`` row through MCP events (``dashboard.mcp_owned_watch``),
and the generic calls that never reach it (``dashboard.mcp_event_sink``).

A row comes only from the chat's own ``monitor_watch`` call with ``deliver: "events"``.
Each request for a row then asks which server it is, whether the slot may host a loop,
and the live ceiling for ``kirocrew-core/monitor_watch``. Asked only for a name this
gateway offers; any other keeps the server's answer.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from kiro_crew.dashboard import mcp_owned_watch
from kiro_crew.mcp_gateway import owned_targets

WATCH = "kirocrew-watch"
KEY = "dash:k1"


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """Which server, the slot and the ceiling, each settable by a test."""
    import kiro_crew.channel_host.auto_boot as auto_boot
    import kiro_crew.channel_host.deliver as deliver

    knobs: dict[str, Any] = {
        "owned": True,
        "slot": SimpleNamespace(key=KEY, memory_mode="persistent"),
        "ceiling": True,
        "asked": [],
    }

    async def registers(state: Any, session_key: str, server: str) -> Any:
        return knobs["owned"]

    async def resolve(state: Any, session_key: str) -> Any:
        return knobs["slot"]

    def ceiling(session_key: str, agent: str, server: str, **kw: Any) -> bool:
        knobs["asked"].append((server, kw.get("audit")))
        return bool(knobs["ceiling"])

    monkeypatch.setattr(mcp_owned_watch, "registers_owned", registers)
    monkeypatch.setattr(deliver, "_resolve_slot", resolve)
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", ceiling)
    yield knobs


def _ask(audit: bool = False) -> Any:
    return asyncio.run(
        mcp_owned_watch.owned_watch_permitted(
            SimpleNamespace(), KEY, WATCH, "slot-name", "", audit=audit
        )
    )


def test_a_row_stays_while_the_ceiling_permits_monitor_watch(wired: dict[str, Any]) -> None:
    assert _ask(audit=True) is True
    assert wired["asked"] == [("kirocrew-core/monitor_watch", True)]
    wired["ceiling"] = False
    assert _ask() is False


def test_the_users_own_server_of_that_name_keeps_its_answer(wired: dict[str, Any]) -> None:
    wired["owned"] = False
    assert _ask() is True
    assert wired["asked"] == []


def test_an_unread_connection_sends_nothing_and_asks_again(wired: dict[str, Any]) -> None:
    wired["owned"] = None
    assert _ask() is None


def test_a_chat_that_cannot_host_a_loop_is_refused(wired: dict[str, Any]) -> None:
    wired["slot"] = SimpleNamespace(key=KEY, memory_mode="incognito")
    assert _ask() is False
    assert wired["asked"] == []


def test_an_unread_slot_sends_nothing_and_asks_again(wired: dict[str, Any]) -> None:
    wired["slot"] = None
    assert _ask() is None


def test_a_row_is_judged_on_the_tab_it_sends_to(
    wired: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.channel_host.deliver as deliver
    from kiro_crew.scheduling.chat_wakes import Conversation

    tabs = {
        "own": SimpleNamespace(key="own", memory_mode="persistent"),
        "temp": SimpleNamespace(key="temp", memory_mode="incognito"),
    }

    async def resolve_tab(state: Any, key: str) -> Any:
        return tabs.get(key)

    monkeypatch.setattr(deliver, "_resolve_tab", resolve_tab)
    # The session's preferred tab is temporary; the row sends to its persistent own tab.
    wired["slot"] = tabs["temp"]

    def ask(to: str) -> Any:
        return asyncio.run(
            mcp_owned_watch.owned_watch_permitted(SimpleNamespace(), KEY, WATCH, "a", "", to=to)
        )

    assert ask(Conversation("own", "h", "b").inbox) is True
    assert ask(Conversation("temp", "h", "b").inbox) is False
    assert ask("not-an-inbox") is False


def _found(calls: list[Any]) -> Any:
    async def sources(session_key: str, servers: frozenset[str], *a: Any, **kw: Any) -> Any:
        calls.append(("sources", sorted(servers)))
        return {"servers": [], "next": None}

    async def subscribe(*args: Any, **kw: Any) -> Any:
        calls.append(("subscribe", args[2]))
        return {"id": "evs_1", "started": True}

    async def describe(*args: Any, **kw: Any) -> Any:
        calls.append(("describe", args[1]))
        return {}

    return SimpleNamespace(
        source=SimpleNamespace(sources=sources, subscribe=subscribe, describe=describe),
        servers=lambda: frozenset({WATCH, "eventsfake"}),
        owned=frozenset({WATCH}),
    )


@pytest.mark.parametrize("own", [None, True])
def test_the_generic_calls_never_reach_the_gateways_server(
    monkeypatch: pytest.MonkeyPatch, own: Any
) -> None:
    from kiro_crew.dashboard import mcp_event_sink

    async def registers(state: Any, session_key: str, server: str) -> Any:
        return own

    monkeypatch.setattr(mcp_owned_watch, "registers_owned", registers)
    calls: list[Any] = []
    state = SimpleNamespace(_mcp_events=_found(calls))
    chat: Any = SimpleNamespace(inbox="inbox:1")

    def ask(body: dict[str, Any]) -> str:
        return asyncio.run(mcp_event_sink.answer(state, KEY, chat, body, binding=("agent", "")))

    said = ask({"op": "subscribe", "server": WATCH, "event": "pull_request.changed", "text": "x"})
    assert said.startswith("Refused (use_monitor_watch)") and "monitor_watch" in said
    assert ask({"op": "list", "kind": "event", "server": WATCH, "event": "x"}).startswith(
        "Refused (use_monitor_watch)"
    )
    ask({"op": "list", "kind": "sources"})
    ask({"op": "list", "kind": "sources", "server": WATCH})
    assert calls == [("sources", ["eventsfake"]), ("sources", [])]


def test_the_users_own_server_of_that_name_is_subscribable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard import mcp_event_sink

    async def registers(state: Any, session_key: str, server: str) -> Any:
        return False

    monkeypatch.setattr(mcp_owned_watch, "registers_owned", registers)
    calls: list[Any] = []
    state = SimpleNamespace(_mcp_events=_found(calls))
    body = {"op": "subscribe", "server": WATCH, "event": "pull_request.changed", "text": "x"}
    chat: Any = SimpleNamespace(inbox="inbox:1")
    said = asyncio.run(mcp_event_sink.answer(state, KEY, chat, body, binding=("agent", "")))
    assert said.startswith("Subscribed")
    assert calls == [("subscribe", WATCH)]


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
    answer = asyncio.run(mcp_owned_watch.registers_owned(_holders(holder), "dash:k1", WATCH))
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
    ask = mcp_owned_watch.registers_owned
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
