"""Which arms ``channel_servers.watches_on_events`` sends to the Event service
(``dashboard.watch_route``): only the ones that run there as today's engine runs them, in a
chat that holds no other automation. Every other arm goes to today's engine."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import bot_inbox, wake_rights
from kiro_crew.dashboard import watch_route, watches_on_events

SLOT = "chat-1-abc"
TYPED = {"kind": "github_pull_request", "target": "https://github.com/a/b/pull/1"}
GATED = {"message": "Drive https://github.com/a/b/pull/1 to green."}


class _World:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.holds: Any = None
        self.key = True
        self.owned = frozenset({"kirocrew-watch"})
        self.permitted: Any = True
        self.bot: Any = None
        self.slot = SimpleNamespace(key=SLOT, mode="")
        monkeypatch.setattr(
            watches_on_events, "_facts", watches_on_events._Facts(switch=True, events_path=True)
        )
        monkeypatch.setattr(wake_rights, "key_readable", lambda: self.key)
        svc = SimpleNamespace(get_by_slot=self._get_by_slot, _bridges=[])
        monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: svc)
        monkeypatch.setattr("kiro_crew.autonudge_service.event_bridge.unread", lambda _svc: False)
        chat = SimpleNamespace(inbox="inbox:chat", tab=SLOT)
        monkeypatch.setattr("kiro_crew.scheduling.chat_wakes.conversation_of", lambda slot: chat)

        async def own_address(_state: Any, _tab: str) -> Any:
            return self.bot

        monkeypatch.setattr(bot_inbox, "own_address", own_address)

        async def owned(*_a: object) -> frozenset[str]:
            return self.owned

        monkeypatch.setattr("kiro_crew.dashboard.mcp_event_sink.gateway_owned", owned)
        monkeypatch.setattr("kiro_crew.dashboard.mcp_event_sink.binding_of", lambda _s: ("a", ""))

        async def permitted(*_a: object, **_k: object) -> Any:
            return self.permitted

        self.state = SimpleNamespace(
            _slots={}, _mcp_events=SimpleNamespace(source=SimpleNamespace(_permitted=permitted))
        )

    def _get_by_slot(self, key: str, *, events: bool = False) -> Any:
        return self.holds if events else None

    async def routes(self, args: dict[str, Any], *, gated: bool = False) -> bool:
        return await watch_route.routes_to_events(
            self.state, f"dashboard:{SLOT}", SLOT, args, slot=self.slot, gated=gated
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("gated", [False, True])
async def test_an_eligible_arm_goes_to_the_event_service(
    monkeypatch: pytest.MonkeyPatch, gated: bool
) -> None:
    world = _World(monkeypatch)
    assert await world.routes(GATED if gated else TYPED, gated=gated) is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "a watch on MCP events in the chat",
        "no readable key",
        "a Bot's own thread",
        "a crew chat",
        "watch server not offered",
        "the chat may not use the watch server",
        "the permission is not known",
        "deliver named",
        "also_wake_on",
    ],
)
async def test_each_other_typed_arm_goes_to_todays_engine(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    world = _World(monkeypatch)
    args = dict(TYPED)
    if change == "a watch on MCP events in the chat":
        world.holds = SimpleNamespace(id="evs_x")  # Even a stopped or paused one.
    elif change == "no readable key":
        world.key = False
    elif change == "a Bot's own thread":
        world.bot = "bot:one"
    elif change == "a crew chat":
        world.slot.mode = "crew"
    elif change == "watch server not offered":
        world.owned = frozenset()
    elif change == "the chat may not use the watch server":
        world.permitted = False
    elif change == "the permission is not known":
        world.permitted = None
    elif change == "deliver named":
        args["deliver"] = "events"
    else:
        args["also_wake_on"] = ["https://github.com/a/b/pull/2"]
    assert await world.routes(args) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message",
    [
        "Drive https://github.com/a/b/pull/1 to green, then touch {{STOP_FILE}}.",
        "Drive https://github.com/a/b/pull/1 to green. " + "x" * 7_500,
        "Drive PR a/b#1 to green.",
    ],
    ids=["stop file", "longer than a watch row holds", "no github.com url"],
)
async def test_a_gated_arm_the_event_service_cannot_run_goes_to_todays_engine(
    monkeypatch: pytest.MonkeyPatch, message: str
) -> None:
    world = _World(monkeypatch)
    assert await world.routes({"message": message}, gated=True) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("gated", [False, True])
@pytest.mark.parametrize("denied", [None, "kirocrew-core/monitor_start"])
async def test_the_route_asks_the_tool_the_rows_own_check_asks(
    monkeypatch: pytest.MonkeyPatch, gated: bool, denied: str | None
) -> None:
    """The route asks the real ceiling chain (``mcp_event_sink._permitted_for``) the same
    qualified tool the row's own check asks: a chat the ceiling lets arm watches routes,
    and one denied ``monitor_start`` keeps its gated arm on today's engine."""
    from kiro_crew.dashboard import mcp_event_sink, mcp_owned_watch

    world = _World(monkeypatch)
    asked: list[str] = []

    def ceiling(_key: str, _agent: str, name: str, **_kw: Any) -> bool:
        asked.append(name)
        return name != denied

    async def owned(*_a: object) -> bool:
        return True

    async def tab(_state: Any, _tab: str) -> Any:
        return world.slot

    monkeypatch.setattr("kiro_crew.channel_host.auto_boot.mcp_server_permitted", ceiling)
    monkeypatch.setattr(mcp_owned_watch, "registers_owned", owned)
    monkeypatch.setattr("kiro_crew.channel_host.deliver._resolve_tab", tab)
    monkeypatch.setattr("kiro_crew.autonudge_authz.loop_hosting_refusal", lambda _slot: None)
    monkeypatch.setattr(
        "kiro_crew.scheduling.chat_wakes.conversation_in",
        lambda _to: SimpleNamespace(tab=SLOT),
    )
    world.state._mcp_events.source._permitted = mcp_event_sink._permitted_for(
        lambda: world.state, frozenset({"kirocrew-watch"})
    )
    tool = "kirocrew-core/monitor_start" if gated else "kirocrew-core/monitor_watch"
    routed = await world.routes(GATED if gated else TYPED, gated=gated)
    assert asked == ["kirocrew-watch", tool]
    assert tool in mcp_owned_watch.WATCH_TOOLS
    assert routed is (denied is None or not gated)
