"""Who may use ``kirocrew-watch`` through MCP events (``dashboard.mcp_owned_watch``).

Only a chat that may start a pull request watch today, judged on the agent batch its live
start registered (``agent_sdk.kas_tool_view.kas_session_has_mcp_tool``): which server its
connection is, whether its slot may host a loop, the monitor tools its start has (or, with
no live start, the tools stamped on an existing row at subscribe time), and the governance
ceiling, asked live. Asked only for a name this gateway offers; any other keeps the
server's answer.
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
CORE = "kirocrew-core"
KEY = "dash:k1"


class _Sessions:
    """The gateway's sessions: one provider per key, alive while a test says so."""

    def __init__(self) -> None:
        self.providers: dict[str, Any] = {}
        self.alive = True

    def get_provider(self, key: str) -> Any:
        return self.providers.get(key)

    async def is_provider_alive(self, key: str) -> bool:
        return self.alive


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """Which server, the slot, the sessions and the ceiling, each settable by a test."""
    import kiro_crew.channel_host.auto_boot as auto_boot
    import kiro_crew.channel_host.deliver as deliver

    knobs: dict[str, Any] = {
        "owned": True,
        "slot": SimpleNamespace(key=KEY, memory_mode="persistent"),
        "ceiling": {f"{CORE}/monitor_watch": True, f"{CORE}/monitor_start": True},
        "asked": [],
        "sessions": _Sessions(),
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


def _start(
    knobs: dict[str, Any], entry: dict[str, Any] | None, *, mode_id: str = "", agent: str = "a"
) -> None:
    """A live start of the chat whose provider holds the batch ``[{"id": "a", **entry}]``
    (None: a harness that registers no batch)."""
    knobs["sessions"].providers[KEY] = SimpleNamespace(
        kas_registered_agents=[] if entry is None else [{"id": "a", **entry}],
        kas_projected_agent="" if entry is None else agent,
        kas_active_mode_id=mode_id,
    )


def _ask(knobs: dict[str, Any], row: Any = None, audit: bool = False) -> Any:
    state = SimpleNamespace(sessions=knobs["sessions"])
    return asyncio.run(
        mcp_owned_watch.owned_watch_permitted(
            state, KEY, WATCH, "slot-name", "", audit=audit, row=row
        )
    )


def _row(tools: Any) -> dict[str, Any]:
    source: dict[str, Any] = {"server": WATCH}
    if tools is not None:
        source["stamp"] = {mcp_owned_watch.STAMP_KEY: tools}
    return {"id": "evs_1", "source": source}


def test_a_chat_that_may_watch_a_pull_request_may_use_it(wired: dict[str, Any]) -> None:
    _start(wired, {"tools": ["@kirocrew-core/monitor_watch"]})
    assert _ask(wired, audit=True) is True
    assert wired["asked"] == [(f"{CORE}/monitor_watch", True)]


def test_the_users_own_server_of_that_name_keeps_its_answer(wired: dict[str, Any]) -> None:
    wired["owned"] = False
    assert _ask(wired) is True
    assert wired["asked"] == []


def test_an_unread_connection_sends_nothing_and_asks_again(wired: dict[str, Any]) -> None:
    wired["owned"] = None
    assert _ask(wired) is None


def test_a_chat_that_cannot_host_a_loop_is_refused(wired: dict[str, Any]) -> None:
    _start(wired, {"tools": "*"})
    wired["slot"] = SimpleNamespace(key=KEY, memory_mode="incognito")
    assert _ask(wired) is False
    assert wired["asked"] == []


def test_an_unread_slot_sends_nothing_and_asks_again(wired: dict[str, Any]) -> None:
    wired["slot"] = None
    assert _ask(wired) is None


def test_f1_a_live_start_on_a_harness_with_no_batch_is_refused(wired: dict[str, Any]) -> None:
    # A row stamped on KAS, the chat now on kiro-cli, Claude or Codex: no stamp fallback.
    _start(wired, None)
    assert _ask(wired) is False
    assert _ask(wired, row=_row(["monitor_watch"])) is False


def test_f2_a_kas_built_in_mode_has_no_crewmate_entry(wired: dict[str, Any]) -> None:
    _start(wired, {"tools": "*"}, mode_id="kiro_default")
    assert _ask(wired) is False
    _start(wired, {"tools": "*"}, mode_id="a")
    assert _ask(wired) is True


def test_f3_the_mcp_json_exclusions_the_wire_entry_gets_refuse(wired: dict[str, Any]) -> None:
    from kiro_crew.acp.kas_settings_mcp import CREW_SETTINGS_MCP_KEY

    stamp = {"timeout": 60, "fileServers": {CORE: ["monitor_*"]}}
    _start(wired, {"tools": [f"@{CORE}"], CREW_SETTINGS_MCP_KEY: stamp})
    assert _ask(wired) is False


def test_f4_the_strict_grant_reading(wired: dict[str, Any]) -> None:
    # A server-part glob grants nothing; a tag or glob exclusion takes the tool away.
    _start(wired, {"tools": ["@*"]})
    assert _ask(wired) is False
    _start(wired, {"tools": [f"@{CORE}/monitor_*"]})
    assert _ask(wired) is True
    _start(wired, {"tools": "*", "excludedTools": ["@mcp"]})
    assert _ask(wired) is False
    _start(wired, {"tools": "*", "excludedTools": [f"@{CORE}"]})  # the server muted
    assert _ask(wired) is False


def test_f5_a_deny_rule_and_its_exclude(wired: dict[str, Any]) -> None:
    rule = {"capability": "mcp", "effect": "deny", "match": [f"{CORE}/*"]}
    _start(wired, {"tools": "*", "permissions": {"rules": [rule]}})
    assert _ask(wired) is False
    spared = {**rule, "exclude": [f"{CORE}/monitor_watch"]}
    _start(wired, {"tools": "*", "permissions": {"rules": [spared]}})
    assert _ask(wired) is True
    assert wired["asked"][-1] == (f"{CORE}/monitor_watch", False)


def test_f6_the_record_is_the_sessions_own_provider(wired: dict[str, Any]) -> None:
    # A warm-pool claim moves the provider, batch and all, to the chat's key.
    _start(wired, {"tools": [f"@{CORE}/monitor_start"]})
    wired["sessions"].providers = {KEY: wired["sessions"].providers.pop(KEY)}
    assert _ask(wired) is True


def test_the_ceiling_decides_for_the_watch_tool(wired: dict[str, Any]) -> None:
    _start(wired, {"tools": [f"@{CORE}"]})
    wired["ceiling"] = {f"{CORE}/monitor_watch": False, f"{CORE}/monitor_start": True}
    assert _ask(wired) is True  # monitor_start also watches a pull request
    wired["ceiling"] = {}
    assert _ask(wired) is False


def test_after_a_restart_a_row_keeps_its_stamp_until_the_next_start(
    wired: dict[str, Any],
) -> None:
    # No live start since the gateway started: a new subscription is refused...
    assert _ask(wired) is False
    # ...a row stamped at subscribe time keeps that answer, the ceiling still asked live...
    assert _ask(wired, row=_row(["monitor_watch"])) is True
    assert wired["asked"] == [(f"{CORE}/monitor_watch", False)]
    wired["ceiling"] = {}
    assert _ask(wired, row=_row(["monitor_watch"])) is False
    wired["ceiling"] = {f"{CORE}/monitor_watch": True}
    # ...a row with no stamp, or a stamp naming no monitor tool, never passes...
    assert _ask(wired, row=_row(None)) is False
    assert _ask(wired, row=_row(["skill_search"])) is False
    # ...a provider that is not alive is no live start...
    _start(wired, {"tools": [f"@{CORE}/skill_search"]})
    wired["sessions"].alive = False
    assert _ask(wired, row=_row(["monitor_watch"])) is True
    # ...and once the chat starts again it is judged on that start: a no ends it.
    wired["sessions"].alive = True
    assert _ask(wired, row=_row(["monitor_watch"])) is False


@pytest.mark.asyncio
async def test_a_new_row_is_stamped_from_the_live_start(wired: dict[str, Any]) -> None:
    state = SimpleNamespace(sessions=wired["sessions"])
    assert await mcp_owned_watch.stamp_for(state, KEY) is None
    _start(wired, {"tools": [f"@{CORE}/monitor_start"]})
    stamp = await mcp_owned_watch.stamp_for(state, KEY)
    assert stamp == {mcp_owned_watch.STAMP_KEY: ["monitor_start"]}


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
