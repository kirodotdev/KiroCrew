"""Who may use ``kirocrew-watch`` through MCP events (``dashboard.mcp_owned_watch``).

Only a chat that may start a pull request watch today, judged on what the session runs:
which server its connection is (the owned one or the user's own), whether its slot may
host a loop, the tools the spec KAS is handed leaves it, and the governance ceiling for
that tool. Asked only for a name this gateway offers; any other keeps the server's answer.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.dashboard import mcp_owned_watch
from kiro_crew.dashboard.mcp_owned_watch import tool_granted
from kiro_crew.mcp_gateway import owned_targets

WATCH = "kirocrew-watch"
CORE = "kirocrew-core"


@pytest.mark.parametrize(
    "tools, excluded, granted",
    [
        ("*", [], True),
        (["@kirocrew-core"], [], True),
        (["@kirocrew-core/monitor_watch"], [], True),
        (["@kirocrew-core/monitor_*"], [], True),
        (["@kirocrew-core/skill_search"], [], False),
        (["@other"], [], False),
        ([], [], False),
        ("nothing", [], False),
        ("*", ["@kirocrew-core/monitor_watch"], False),
        ("*", ["@kirocrew-core"], False),
        ("*", ["@kirocrew-core/monitor_*"], False),
        ("*", ["mcp_kirocrew_core_monitor_watch"], False),
        ("*", ["mcp_kirocrew-core_monitor_watch"], False),
        ("*", ["mcp_*"], False),
        ("*", ["@mcp"], False),
        ("*", ["*"], False),
        ("*", ["monitor_watch"], False),
        ("*", ["@kirocrew-core/skill_search"], True),
        ("*", ["mcp_kirocrew_core_skill_search"], True),
        ("*", ["@other/monitor_*"], True),
    ],
)
def test_the_projected_tools_leave_the_watch_tool(
    tools: Any, excluded: list[str], granted: bool
) -> None:
    assert tool_granted(tools, excluded, CORE, "monitor_watch") is granted


def test_a_servers_disabled_tools_take_the_watch_away(monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.acp.harness.kas_spec_projection as projection

    spec = {
        "name": "a",
        "tools": ["*"],
        "mcpServers": {
            CORE: {"command": "kirocrew", "disabledTools": ["monitor_watch", "monitor_start"]}
        },
    }
    asked: list[Any] = []

    def resolve(agents_dir: Path, agent: str, work_dir: Any, **kw: Any) -> Any:
        asked.append((agent, work_dir))
        return spec, agents_dir

    monkeypatch.setattr(projection, "resolve_projected_spec", resolve)
    limits = mcp_owned_watch._session_tool_limits("a", "/work")
    assert limits is not None
    tools, excluded, denied = limits
    assert asked == [("a", "/work")]
    assert not denied
    assert not tool_granted(tools, excluded, CORE, "monitor_watch")
    assert not tool_granted(tools, excluded, CORE, "monitor_start")


def test_a_spec_the_session_cannot_resolve_grants_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.acp.harness.kas_spec_projection as projection

    def refuse(*args: Any, **kw: Any) -> Any:
        raise ValueError("two specs declare 'a' and no pin chooses")

    monkeypatch.setattr(projection, "resolve_projected_spec", refuse)
    assert mcp_owned_watch._session_tool_limits("a", None) is None


def test_a_deny_rule_on_the_server_takes_it_away(monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.acp.harness.kas_spec_projection as projection

    spec = {"tools": ["*"], "permissions": {"rules": [{"effect": "deny", "capability": "mcp"}]}}
    monkeypatch.setattr(projection, "resolve_projected_spec", lambda *a, **k: (spec, Path()))
    limits = mcp_owned_watch._session_tool_limits("a", None)
    assert limits is not None and limits[2] is True


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Which server, the slot, the tool limits and the ceiling, each settable by a test."""
    import kiro_crew.channel_host.auto_boot as auto_boot
    import kiro_crew.channel_host.deliver as deliver

    knobs: dict[str, Any] = {
        "owned": True,
        "slot": SimpleNamespace(key="dash:k1", memory_mode="persistent", project=""),
        "limits": (["@kirocrew-core/monitor_watch"], [], False),
        "ceiling": {f"{CORE}/monitor_watch": True, f"{CORE}/monitor_start": True},
        "asked": [],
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
    monkeypatch.setattr(mcp_owned_watch, "_session_tool_limits", lambda a, w: knobs["limits"])
    return knobs


def _ask(audit: bool = False) -> Any:
    return asyncio.run(
        mcp_owned_watch.owned_watch_permitted(
            SimpleNamespace(), "dash:k1", WATCH, "agent", "", audit=audit
        )
    )


def test_a_chat_that_may_watch_a_pull_request_may_use_it(wired: dict[str, Any]) -> None:
    assert _ask(audit=True) is True
    assert wired["asked"] == [(f"{CORE}/monitor_watch", True)]


def test_the_users_own_server_of_that_name_keeps_its_answer(wired: dict[str, Any]) -> None:
    wired["owned"] = False
    wired["limits"] = None  # would refuse, but is never asked
    assert _ask() is True
    assert wired["asked"] == []


def test_an_unread_connection_sends_nothing_and_asks_again(wired: dict[str, Any]) -> None:
    wired["owned"] = None
    assert _ask() is None


def test_a_chat_that_cannot_host_a_loop_is_refused(wired: dict[str, Any]) -> None:
    wired["slot"] = SimpleNamespace(key="dash:k1", memory_mode="incognito", project="")
    assert _ask() is False
    assert wired["asked"] == []


def test_an_unread_slot_sends_nothing_and_asks_again(wired: dict[str, Any]) -> None:
    wired["slot"] = None
    assert _ask() is None


def test_tools_that_leave_the_watch_out_are_refused(wired: dict[str, Any]) -> None:
    wired["limits"] = (["@kirocrew-core/skill_search"], [], False)
    assert _ask() is False
    wired["limits"] = None
    assert _ask() is False
    wired["limits"] = ("*", [], True)
    assert _ask() is False


def test_the_ceiling_decides_for_the_watch_tool(wired: dict[str, Any]) -> None:
    wired["limits"] = (["@kirocrew-core"], [], False)
    wired["ceiling"] = {f"{CORE}/monitor_watch": False, f"{CORE}/monitor_start": True}
    assert _ask() is True  # monitor_start also watches a pull request
    wired["ceiling"] = {}
    assert _ask() is False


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
