"""``monitor_watch`` with ``deliver: "events"``: the one way a chat gets a ``kirocrew-watch`` row.

The tool (``mcp_tools.control_parts.monitor``) keeps today's directive byte for byte without
``deliver``, carries the same arguments and defaults with it, refuses ``also_wake_on`` and
refuses while MCP event subscriptions are off. The applier
(``session_directive_apply_monitor._monitor_watch_events``) passes the arm authorization of a
monitor loop (``autonudge_authz.authorize_arm``) before it subscribes, so each refusal that
authorization gives a loop leaves no row either.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from kiro_crew import session_directive
from kiro_crew.mcp_tools import control

PR = "https://github.com/acme/widgets/pull/7"
KEY = "dashboard:chat-1-1"
SLOT = "chat-1-1"
BASE = {"kind": "github_pull_request", "target": PR, "objective": "review_ready"}


def _config(enabled: bool) -> Any:
    return SimpleNamespace(
        mcp_gateway=SimpleNamespace(event_subscriptions=SimpleNamespace(enabled=enabled)),
        dashboard=SimpleNamespace(gitlab_hosts=[]),
        monitoring=SimpleNamespace(max_runtime_secs=None),
    )


def _watch(args: dict[str, Any], *, enabled: bool = True) -> str:
    from kiro_crew.mcp_tools.control_parts import monitor

    with (
        patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value=KEY),
        patch.object(monitor.KiroCrewConfig, "load", return_value=_config(enabled)),
    ):
        return control.monitor_watch("monitor_watch", args)


def test_without_deliver_the_directive_is_todays(gateway_posts: Any) -> None:
    args = session_directive.decode(_watch(dict(BASE)), "monitor_watch")
    assert args is not None
    assert "deliver" not in args
    assert sorted(args) == [
        "cadence_secs",
        "kind",
        "max_agent_turns",
        "max_provider_errors",
        "max_runtime_secs",
        "max_tokens",
        "objective",
        "target",
        "wake_instructions",
        "wake_on_terminal",
    ]


def test_deliver_events_carries_todays_arguments_and_defaults(gateway_posts: Any) -> None:
    today = session_directive.decode(_watch(dict(BASE)), "monitor_watch")
    out = _watch({**BASE, "deliver": "events"})
    assert "Go on with other work the request still needs; with none left, reply with" in out
    assert session_directive.decode(out, "monitor_watch") == {**today, "deliver": "events"}
    given = {
        "interval_secs": 60,
        "wake_instructions": "go",
        "max_runtime_secs": 600,
        "max_agent_turns": 2,
        "max_tokens": 1000,
        "max_provider_errors": 4,
        "wake_on_terminal": True,
    }
    args = session_directive.decode(_watch({**BASE, "deliver": "events", **given}), "monitor_watch")
    assert args is not None
    assert args["cadence_secs"] == 60 and args["wake_on_terminal"] is True
    assert (args["max_agent_turns"], args["max_tokens"], args["max_provider_errors"]) == (
        2,
        1000,
        4,
    )


def test_also_wake_on_is_refused_with_why(gateway_posts: Any) -> None:
    extra = {"also_wake_on": ["https://github.com/acme/widgets/pull/8"]}
    out = _watch({**BASE, "deliver": "events", **extra})
    assert out.startswith("Error:") and "also_wake_on" in out and "without deliver" in out
    assert session_directive.decode(out, "monitor_watch") is None
    assert gateway_posts == []


def test_only_a_github_pull_request(gateway_posts: Any) -> None:
    out = _watch(
        {
            "kind": "bitbucket_pull_request",
            "target": "https://bitbucket.org/acme/widgets/pull-requests/10",
            "objective": "review_ready",
            "deliver": "events",
        }
    )
    assert out.startswith("Error:") and "GitHub pull requests only" in out
    assert session_directive.decode(out, "monitor_watch") is None


def test_with_the_switch_off_it_is_refused(gateway_posts: Any) -> None:
    out = _watch({**BASE, "deliver": "events"}, enabled=False)
    assert out.startswith("Error:") and "mcp_gateway.event_subscriptions.enabled" in out
    assert session_directive.decode(out, "monitor_watch") is None


# ── The applier ──


class _Source:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.kw: list[dict[str, Any]] = []
        self.answer: dict[str, Any] = {"id": "evs_1", "started": True}

    async def subscribe(self, *args: Any, **kw: Any) -> dict[str, Any]:
        self.calls.append(args)
        self.kw.append(kw)
        return dict(self.answer)


def _state(slot: Any) -> Any:
    source = _Source()
    return SimpleNamespace(
        _slots={SLOT: slot} if slot is not None else {},
        sessions=None,
        channel_transports={},
        _mcp_events=SimpleNamespace(source=source, owned=frozenset({"kirocrew-watch"})),
    )


def _NO_LOOP(key: str) -> Any:
    return None


def _slot(**kw: Any) -> Any:
    fields = {"key": SLOT, "mode": "", "memory_mode": "persistent", "is_closing": False}
    return SimpleNamespace(**{**fields, **kw})


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.autonudge as autonudge
    import kiro_crew.config.loader as loader
    import kiro_crew.dashboard.mcp_event_sink as sink
    import kiro_crew.scheduling.chat_wakes as chat_wakes

    async def owned(state: Any, found: Any, session_key: str) -> frozenset[str]:
        return frozenset(found.owned)

    monkeypatch.setattr(loader.KiroCrewConfig, "load", lambda *a, **k: _config(True))
    monkeypatch.setattr(autonudge, "get_instance", lambda: SimpleNamespace(get_by_slot=_NO_LOOP))
    monkeypatch.setattr(sink, "gateway_owned", owned)
    monkeypatch.setattr(sink, "binding_of", lambda slot: ("agent", ""))
    monkeypatch.setattr(chat_wakes, "conversation_of", lambda slot: SimpleNamespace(inbox="i:1"))


def _apply(state: Any, args: dict[str, Any], *, self_arm_ok: bool = False) -> Any:
    from kiro_crew.dashboard.session_directive_apply_monitor import _monitor_watch_events

    return asyncio.run(_monitor_watch_events(state, KEY, args, slot=None, self_arm_ok=self_arm_ok))


EVENTS = {**BASE, "deliver": "events", "wake_instructions": ""}


def test_the_call_subscribes_the_chat_on_the_gateways_server(wired: None) -> None:
    state = _state(_slot())
    said = _apply(state, {**EVENTS, "interval_secs": 60})
    assert "evs_1" in said
    ((session_key, inbox, server, event, arguments, text),) = state._mcp_events.source.calls
    assert (session_key, inbox, server, event) == (
        KEY,
        "i:1",
        "kirocrew-watch",
        "pull_request.changed",
    )
    # The first poll asks for the current state; the gateway reads nothing itself.
    assert arguments == {"url": PR, "interval_secs": 60, "start": "current"}
    assert text == ""
    # A watch row, holding the watch's own state and the slot it reports to.
    kw = state._mcp_events.source.kw[0]
    assert kw["kind"] == "watch"
    assert "observed" not in kw["state"]
    assert kw["state"]["slot"] == SLOT
    assert kw["state"]["watch"]["cadence_secs"] == 60
    # The arm's admission check goes with the row, asked again as it is saved.
    assert callable(state._mcp_events.source.kw[0]["admit"])


def test_the_directives_cadence_is_the_servers_interval(wired: None) -> None:
    state = _state(_slot())
    _apply(state, {**EVENTS, "cadence_secs": 45})
    assert state._mcp_events.source.calls[0][4]["interval_secs"] == 45


def test_the_default_interval_is_spelled_out(wired: None) -> None:
    state = _state(_slot())
    _apply(state, EVENTS)
    assert state._mcp_events.source.calls[0][4] == {
        "url": PR,
        "interval_secs": 300,
        "start": "current",
    }


@pytest.mark.parametrize(
    "answer, says",
    [
        ({"id": "evs_1", "started": False}, "waiting for its first read"),
        ({"id": "evs_1", "started": True, "paused": "until tomorrow"}, "paused until tomorrow"),
        (
            {"id": "evs_1", "started": True, "finished": "review_ready"},
            "stopped on its first reading: review_ready",
        ),
    ],
)
def test_a_row_not_yet_live_says_so(wired: None, answer: dict[str, Any], says: str) -> None:
    state = _state(_slot())
    state._mcp_events.source.answer = answer
    said = _apply(state, EVENTS)
    assert says in said


def test_a_stop_kept_as_evidence_leaves_no_row(
    wired: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.autonudge as autonudge
    from kiro_crew.dashboard.session_directive_apply_outcome import _DirectiveDenied

    stopped = SimpleNamespace(active=False, stopped_reason="user_stop", monitor=None)
    svc = SimpleNamespace(get_by_slot=lambda key: stopped if key == SLOT else None)
    monkeypatch.setattr(autonudge, "get_instance", lambda: svc)
    state = _state(_slot())
    with pytest.raises(_DirectiveDenied) as denied:
        _apply(state, EVENTS)
    assert "retained as evidence" in str(denied.value)
    assert state._mcp_events.source.calls == []


@pytest.mark.parametrize("by", ["user_stop", "agent_stop"])
def test_a_watch_a_person_stopped_holds_the_chat_as_a_loop_does(
    wired: None, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    """A watch on MCP events holds no place in the chat, but a person's stop of it is
    still kept: the agent cannot arm over it by itself. Its own stop does not hold it."""
    import kiro_crew.autonudge as autonudge
    from kiro_crew.autonudge_service import event_bridge
    from kiro_crew.dashboard.session_directive_apply_outcome import _DirectiveDenied
    from kiro_crew.monitoring.models import MonitorOutcome

    monitor = SimpleNamespace(outcome=MonitorOutcome.USER_STOP, stopped_reason=by)
    watch = SimpleNamespace(id="evs_9", active=False, stopped_reason=by, monitor=monitor)
    svc = SimpleNamespace(get_by_slot=lambda key: None)
    monkeypatch.setattr(autonudge, "get_instance", lambda: svc)
    monkeypatch.setattr(
        event_bridge,
        "person_stopped",
        lambda _svc, key: watch if key == SLOT and by == "user_stop" else None,
    )
    state = _state(_slot())
    if by == "user_stop":
        with pytest.raises(_DirectiveDenied) as denied:
            _apply(state, EVENTS)
        assert "retained as evidence" in str(denied.value)
        assert state._mcp_events.source.calls == []
    else:
        _apply(state, EVENTS)
        assert len(state._mcp_events.source.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "beside", ["nothing", "a live watch", "an own loop", "an own stopped loop", "a newer stop"]
)
async def test_the_agent_cannot_arm_over_a_watch_its_owner_stopped(
    wired: None, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, beside: str
) -> None:
    """Real watch rows, a real bridge: after the owner's Stop the agent's arm is refused,
    alone in the chat, beside a watch still running there, beside the chat's own running
    loop or its own loop a person stopped, or beside a newer watch the owner stopped too;
    the owner's Restart of that very watch still arms it."""
    from test_events_watch_turn_limits import _World

    import kiro_crew.autonudge as autonudge
    from kiro_crew.autonudge import AutoNudgeService
    from kiro_crew.autonudge_service import event_bridge
    from kiro_crew.dashboard.session_directive_apply_monitor import (
        _monitor_watch_events,
        restart_events_watch,
    )
    from kiro_crew.dashboard.session_directive_apply_outcome import _DirectiveDenied

    world = _World(tmp_path / "events")
    ids = [await world.arm_typed(60)]
    if beside in ("a live watch", "a newer stop"):
        ids.append(await world.arm_typed(120))
    for n, row_id in enumerate(ids):
        kept = dict(world.row(row_id)["state"])
        kept["watch"] = {**kept["watch"], "created_ts": kept["watch"]["created_ts"] + n}
        world.source._events.set_state(row_id, {**kept, "slot": SLOT})  # The second is newer.
    svc = AutoNudgeService(base_dir=tmp_path / "nudges")
    monkeypatch.setattr(autonudge, "get_instance", lambda: svc)
    try:
        bridge = await event_bridge.bind(svc, world.source)
        assert bridge is not None
        bridge._find = lambda: world.source
        stopped = ids[0]
        for row_id in ids if beside == "a newer stop" else [stopped]:
            assert await bridge.stop_monitor(row_id, by_agent=False) is not None
            bridge.changed(world.row(row_id))
        if beside == "a live watch":
            assert event_bridge.slot_or_watch(svc, SLOT).id == ids[1], "the live one shows"
        if beside == "an own loop":
            own = await svc.add(slot_key=SLOT, message="check the build", idle_secs=3600)
            assert svc.get_by_slot(SLOT).id == own.id and own.active
        if beside == "an own stopped loop":
            own = await svc.add(slot_key=SLOT, message="check the build", idle_secs=3600)
            own.active, own.stopped_reason = False, "manual"  # A person's pause, kept.
            assert svc.get_by_slot(SLOT).id == own.id
        state = _state(_slot())
        with pytest.raises(_DirectiveDenied, match="retained as evidence"):
            await _monitor_watch_events(state, KEY, EVENTS, slot=None, self_arm_ok=False)
        assert state._mcp_events.source.calls == [], "no row armed again"
        view = bridge.by_id(stopped)
        assert view is not None and view.monitor is not None
        await restart_events_watch(state, KEY, view.monitor, stopped, 60)
        assert len(state._mcp_events.source.calls) == 1, "the owner's Restart arms it"
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_the_agents_arm_is_held_while_the_watches_are_not_read(
    wired: None, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the switch on and the watch rows not read (their source not running, or
    still being read), a stop a person kept cannot be seen: the agent's arm is held with
    the same plain answer the stop tools give, and no row is armed."""
    import kiro_crew.autonudge as autonudge
    from kiro_crew.autonudge import AutoNudgeService
    from kiro_crew.autonudge_service import event_bridge
    from kiro_crew.dashboard import mcp_wake_held
    from kiro_crew.dashboard.session_directive_apply_monitor import _monitor_watch_events
    from kiro_crew.dashboard.session_directive_apply_outcome import _DirectiveDenied

    monkeypatch.setattr(mcp_wake_held, "_events_on", lambda: True)
    svc = AutoNudgeService(base_dir=tmp_path / "nudges")
    monkeypatch.setattr(autonudge, "get_instance", lambda: svc)
    try:
        state = _state(_slot())
        with pytest.raises(_DirectiveDenied) as held:
            await _monitor_watch_events(state, KEY, EVENTS, slot=None, self_arm_ok=False)
        assert event_bridge.NOT_RUNNING_NOTE in str(held.value)
        bridge = event_bridge.EventBridge(svc)
        svc._bridges.append(bridge)
        bridge.binding = object()  # Bound, its rows still being read.
        with pytest.raises(_DirectiveDenied) as loading:
            await _monitor_watch_events(state, KEY, EVENTS, slot=None, self_arm_ok=False)
        assert event_bridge.LOADING_NOTE in str(loading.value)
        assert state._mcp_events.source.calls == []
        bridge.seed([])
        await _monitor_watch_events(state, KEY, EVENTS, slot=None, self_arm_ok=False)
        assert len(state._mcp_events.source.calls) == 1, "read, and none stopped: it arms"
    finally:
        svc.stop()


def test_an_arm_that_cannot_be_audited_leaves_no_row(
    wired: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.autonudge_authz as authz
    from kiro_crew.dashboard.session_directive_apply_outcome import _DirectiveDenied

    class _Sel:
        def log_tool_invocation(self, **kw: Any) -> None:
            if kw.get("critical"):
                raise OSError("audit log unwritable")

    monkeypatch.setattr(authz, "sel", lambda: _Sel())
    state = _state(_slot())
    with pytest.raises(_DirectiveDenied) as denied:
        _apply(state, EVENTS)
    assert "audit log unavailable" in str(denied.value)
    assert state._mcp_events.source.calls == []


@pytest.mark.parametrize(
    "slot",
    [
        None,  # no such slot: 404
        _slot(mode="member"),  # an outside arm on a member slot: 409
        _slot(mode="crew"),
        _slot(memory_mode="incognito"),  # no loop on an incognito slot: 403
    ],
)
def test_each_refusal_a_loop_gets_leaves_no_row(wired: None, slot: Any) -> None:
    from kiro_crew.autonudge_authz import authorize_and_add_nudge
    from kiro_crew.dashboard.session_directive_apply_outcome import _DirectiveDenied

    state = _state(slot)
    _loop, loop_error, loop_status = asyncio.run(
        authorize_and_add_nudge(
            svc=SimpleNamespace(accepting_mutations=True),
            state=state,
            slot_key=SLOT,
            message="m",
            source="mcp-directive",
        )
    )
    assert loop_error is not None
    with pytest.raises(_DirectiveDenied) as denied:
        _apply(state, EVENTS)
    assert f"{loop_error} [status {loop_status}]" in str(denied.value)
    assert state._mcp_events.source.calls == []


def test_a_member_slot_admits_its_own_turn(wired: None) -> None:
    state = _state(_slot(mode="member"))
    _apply(state, EVENTS, self_arm_ok=True)
    assert len(state._mcp_events.source.calls) == 1


def test_with_the_switch_off_no_row(wired: None, monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.config.loader as loader
    from kiro_crew.dashboard.session_directive_apply_outcome import _DirectiveDenied

    monkeypatch.setattr(loader.KiroCrewConfig, "load", lambda *a, **k: _config(False))
    state = _state(_slot())
    with pytest.raises(_DirectiveDenied):
        _apply(state, EVENTS)
    assert state._mcp_events.source.calls == []


def test_a_server_of_the_users_own_name_gets_no_row(
    wired: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.dashboard.mcp_event_sink as sink
    from kiro_crew.dashboard.session_directive_apply_outcome import _DirectiveDenied

    async def none(state: Any, found: Any, session_key: str) -> frozenset[str]:
        return frozenset()

    monkeypatch.setattr(sink, "gateway_owned", none)
    state = _state(_slot())
    with pytest.raises(_DirectiveDenied):
        _apply(state, EVENTS)
    assert state._mcp_events.source.calls == []


def test_without_the_auto_nudge_service_no_row(
    wired: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.autonudge as autonudge
    from kiro_crew.dashboard.session_directive_apply_outcome import _DirectiveDenied

    monkeypatch.setattr(autonudge, "get_instance", lambda: None)
    state = _state(_slot())
    with pytest.raises(_DirectiveDenied):
        _apply(state, EVENTS)
    assert state._mcp_events.source.calls == []


def test_a_stop_kept_while_it_is_set_up_is_asked_at_the_save(
    wired: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.autonudge as autonudge

    rows: dict[str, Any] = {}
    svc = SimpleNamespace(get_by_slot=lambda key: rows.get(key))
    monkeypatch.setattr(autonudge, "get_instance", lambda: svc)
    state = _state(_slot())
    _apply(state, EVENTS)
    admit = state._mcp_events.source.kw[0]["admit"]
    assert admit() is True
    rows[SLOT] = SimpleNamespace(active=False, stopped_reason="user_stop", monitor=None)
    assert admit() is False


# ── Under channel_servers.watches_on_events ──


@pytest.mark.parametrize("follows", [True, False])
def test_an_arm_under_the_switch_marks_its_row_and_whether_it_follows(
    wired: None, monkeypatch: pytest.MonkeyPatch, follows: bool
) -> None:
    """The row says it was armed under the switch, and whether the turn that armed it
    followed the chat's mode; an opt-in ``deliver: "events"`` row says neither."""
    from kiro_crew.channel_host import wake_rights
    from kiro_crew.dashboard.session_directive_apply_monitor import _monitor_watch_events

    monkeypatch.setattr(wake_rights, "setter_follows", lambda slot: follows)
    state = _state(_slot())
    plain = {k: v for k, v in EVENTS.items() if k != "deliver"}
    asyncio.run(
        _monitor_watch_events(state, KEY, plain, slot=None, self_arm_ok=False, under_switch=True)
    )
    armed = state._mcp_events.source.kw[0]["state"]
    assert armed["under_switch"] is True and armed["chat_mode"] is follows
    opt_in = _state(_slot())
    _apply(opt_in, EVENTS)
    assert "under_switch" not in opt_in._mcp_events.source.kw[0]["state"]


def test_a_restart_keeps_what_the_stopped_row_said_of_the_switch(wired: None) -> None:
    """The owner's Restart of a watch armed under the switch arms it under the switch again,
    with the rights its wake had, so it still goes back when the switch is off."""
    from kiro_crew.dashboard.session_directive_apply_monitor import _monitor_watch_events

    state = _state(_slot())
    plain = {k: v for k, v in EVENTS.items() if k != "deliver"}
    kept = {"under_switch": True, "chat_mode": True}
    asyncio.run(
        _monitor_watch_events(
            state, KEY, plain, slot=None, self_arm_ok=False, replacing="evs_1", switch_keys=kept
        )
    )
    armed = state._mcp_events.source.kw[0]["state"]
    assert (armed["under_switch"], armed["chat_mode"]) == (True, True)


@pytest.mark.parametrize("tool", ["monitor_watch", "monitor_start"])
@pytest.mark.parametrize("routed", [False, True])
def test_the_switch_decides_the_engine_of_an_arm_without_deliver(
    monkeypatch: pytest.MonkeyPatch, tool: str, routed: bool
) -> None:
    """Off (or not eligible): today's path, untouched. On and eligible: the events arm,
    under the switch. ``deliver: "events"`` stays the opt-in whatever the switch says."""
    from kiro_crew.dashboard import session_directive_apply_monitor as applier
    from kiro_crew.dashboard import watch_route

    seen: list[dict[str, Any]] = []

    async def events_arm(*_a: Any, **kw: Any) -> str:
        seen.append(kw)
        return "events"

    async def route(*_a: Any, **_k: Any) -> bool:
        return routed

    monkeypatch.setattr(applier, "_monitor_watch_events", events_arm)
    monkeypatch.setattr(watch_route, "routes_to_events", route)
    import kiro_crew.autonudge as autonudge

    monkeypatch.setattr(autonudge, "get_instance", lambda: None)
    run = applier._monitor_watch if tool == "monitor_watch" else applier._monitor_start
    args = dict(BASE) if tool == "monitor_watch" else {"message": f"Watch {PR}"}
    if routed:
        assert asyncio.run(run(object(), KEY, args, producer_is_channel=False)) == "events"
        assert seen[-1]["under_switch"] is True
    else:
        with pytest.raises(Exception, match="auto-nudge is disabled"):
            asyncio.run(run(object(), KEY, args, producer_is_channel=False))
        assert seen == [], "today's path"
    asyncio.run(run(object(), KEY, {**args, "deliver": "events"}, producer_is_channel=False))
    assert seen[-1]["under_switch"] is False, "the opt-in stays one"
