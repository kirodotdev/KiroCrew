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
