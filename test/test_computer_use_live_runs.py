"""A sub-agent's window shows in the chat that shows the sub-agent, and in no other.

The gateway ties a run's live view to the tab its other activity is drawn in: the session
its spawn tree started from. A card asks for it through that tab and names the run, and
the routes answer 404 ``unknown_run`` for every other pairing, before the hub hears of it.
The table below is caller by session kind. The routes run with the stand-in identity
middleware and the real owner predicate of ``test_computer_use_live_routes``.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from computer_use_api_helpers import (  # noqa: F401 -- fixtures are requested by name
    _VALID_FRAME,
    _frame_app,
    _make_app,
    home_fixture,
    mock_sel_fixture,
    no_agent_spec_rewrite,
    no_real_probe,
)
from teammate_caller import enable_teammates
from test_computer_use_live_routes import (  # noqa: F401 -- fixtures are requested by name
    ACK,
    APP,
    BUDGET,
    OWNER,
    VISIBILITY,
    _claims,
    _quiet_audit,
    facts_fixture,
    hub_fixture,
)

# Import cycle workaround: see test_subagent_snapshot_idle_secs.py for rationale.
import kiro_crew.dashboard.handlers  # noqa: F401
from kiro_crew import session_surface
from kiro_crew.computer_use import live_source as ls
from kiro_crew.computer_use import screencast
from kiro_crew.dashboard import computer_use_live_runs as runs
from kiro_crew.dashboard import ws_event_scope
from kiro_crew.dashboard.handlers import computer_use_live as mod
from kiro_crew.dashboard.ws import build_subagent_snapshot
from kiro_crew.subagent import SubagentInfo

#: Tab name -> the session its turns run on.
TABS = {
    "chat-1": "dashboard:chat-1",
    "chat-2": "dashboard:chat-2",
    "member-ana": "dashboard:member-ana",
    "incognito-1": "dashboard:incognito-1",
    "app-chat": "dashboard:app-chat",
    "slack_1785370133.085469": "slack:1785370133.085469",
    "cron-0a1b2c3d": "cron:0a1b2c3d",
}


def _run(run_id: str, parent: str, root: str = "", **over: Any) -> SubagentInfo:
    return SubagentInfo(
        id=run_id, task="t", started=100.0, parent_session_key=parent, root_session_key=root, **over
    )


RUNS = {
    r.id: r
    for r in (
        _run("a1", "dashboard:chat-1", "dashboard:chat-1"),
        _run("a2", "subagent:a1", "dashboard:chat-1"),
        _run("a3", "subagent:a2", "dashboard:chat-1"),
        _run("b1", "dashboard:chat-2", "dashboard:chat-2"),
        _run("m1", "dashboard:member-ana", "dashboard:member-ana"),
        _run("i1", "dashboard:incognito-1", "dashboard:incognito-1", memory_mode="incognito"),
        _run("p1", "dashboard:app-chat", "dashboard:app-chat", app="some-app"),
        _run("s1", "slack:1785370133.085469", "slack:1785370133.085469"),
        _run("c1", "cron:0a1b2c3d", "cron:0a1b2c3d"),
        _run("w1", "wf:run9:step", "wf:run9:step"),
        _run("n1", "", ""),
        _run("d1", "dashboard:chat-1", "dashboard:chat-1", done=True),
        # A follow-up runs on its first run's session, under an id of its own.
        _run("f1", "dashboard:chat-1", "dashboard:chat-1", conversation_key="subagent:d1"),
    )
}

#: The one tab each run's card may use, "" for none.
HOME = {
    "a1": "chat-1",
    "a2": "chat-1",
    "a3": "chat-1",
    "b1": "chat-2",
    "m1": "member-ana",
    "i1": "incognito-1",
    "p1": "app-chat",
    "s1": "slack_1785370133.085469",
    "c1": "cron-0a1b2c3d",
    "w1": "",
    "n1": "",
    "d1": "",
    "f1": "chat-1",
}


class Manager:
    @property
    def running(self) -> list[SubagentInfo]:
        return [r for r in RUNS.values() if not r.done]

    @property
    def all_agents(self) -> list[SubagentInfo]:
        return list(RUNS.values())

    def get(self, run_id: str) -> SubagentInfo | None:
        return RUNS.get(run_id)


@pytest.fixture
def state(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    monkeypatch.setattr(session_surface, "_dashboard_surfaced", frozenset(TABS.values()))
    monkeypatch.setattr(
        session_surface, "_dashboard_tabs", frozenset((s, t) for t, s in TABS.items())
    )
    for run in RUNS.values():
        monkeypatch.setattr(run, "computer_use_since", 0.0)
        monkeypatch.setattr(run, "computer_use_row", ())
        monkeypatch.setattr(run, "computer_use_top", "")
    sent: list[tuple[str, dict[str, Any]]] = []
    slots = {
        tab: SimpleNamespace(
            key=tab,
            linked_session_key="" if s.startswith("dashboard:") else s,
            _app="",
            _origin="",
            _queue=[],
        )
        for tab, s in TABS.items()
    }
    slots["app-chat"]._app = "some-app"
    return SimpleNamespace(
        owner_id=OWNER,
        _slots=slots,
        subagents=Manager(),
        broadcast_ws=lambda event, data: sent.append((event, data)),
        sent=sent,
        get_slot=slots.get,
    )


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> ls.DrivingRegistry:
    fresh = ls.DrivingRegistry(clock=lambda: 500.0)
    fresh.set_key_fold(runs.live_key)
    monkeypatch.setattr(ls, "_shared_driving", fresh)
    return fresh


def _drive(registry: ls.DrivingRegistry, session: str, *, window: bool = True) -> None:
    registry.dispatch_started(session)
    if window:
        registry.target_published(session, APP, BUDGET, had_image=True)
    registry.dispatch_ended(session)


def _call(state: Any, registry: Any, session: str, since: float, *, window: bool = True) -> None:
    """One call of *session*, as ``api_computer_use_invoke`` brackets it."""
    _drive(registry, session, window=window)
    runs.note_driven(state, session, runs.active_run(state, session), since)


async def _post(state: Any, who: str, path: str, body: Any) -> tuple[int, dict[str, Any]]:
    @web.middleware
    async def identity(request: web.Request, handler: Any) -> web.StreamResponse:
        _claims(request, who)
        return await handler(request)

    app = web.Application(middlewares=[identity])
    app["state"] = state
    app.router.add_post(VISIBILITY, mod.api_computer_use_live_visibility)
    app.router.add_post(ACK, mod.api_computer_use_live_ack)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(path, json=body)
        return resp.status, await resp.json()


# ── the table: caller x session kind ──


@pytest.mark.asyncio
@pytest.mark.parametrize("run_id", sorted(RUNS))
async def test_a_runs_window_is_watched_through_its_own_tab_alone(hub, state, run_id) -> None:
    for tab in TABS:
        body = {"session_key": tab, "visible": True, "client": "c", "run": run_id}
        status, answer = await _post(state, "owner", VISIBILITY, body)
        if tab == HOME[run_id]:
            assert (status, answer["session_key"]) == (200, runs.run_session(RUNS[run_id])), tab
            assert hub.source._is_watched(runs.run_session(RUNS[run_id]), hub._clock())
        else:
            assert (status, answer["code"]) == (404, "unknown_run"), tab


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [VISIBILITY, ACK])
@pytest.mark.parametrize("run_id", ["a1", "m1", "i1", "p1", "s1"])
@pytest.mark.parametrize(
    "who,code",
    [
        ("teammate", "owner_only"),
        ("app", "owner_only"),
        ("other-session", "owner_only"),
        ("anonymous", "owner_only"),
        ("internal", "internal_secret_required"),
    ],
)
async def test_nobody_but_the_machine_owner_watches_a_runs_window(
    hub, state, monkeypatch, who, code, run_id, path
) -> None:
    enable_teammates(monkeypatch)
    fields = {"visible": True} if path == VISIBILITY else {"stream": "s", "seq": 1}
    body = {"session_key": HOME[run_id], "run": run_id, **fields}
    status, answer = await _post(state, who, path, body)
    assert (status, answer["code"]) == (403, code)
    assert hub.source.idle()


@pytest.mark.asyncio
@pytest.mark.parametrize("run_id", ["missing", "a1 ", "subagent:a1"])
async def test_a_run_the_gateway_does_not_know_is_refused(hub, state, run_id) -> None:
    body = {"session_key": "chat-1", "visible": True, "run": run_id}
    assert await _post(state, "owner", VISIBILITY, body) == (
        404,
        {"error": "run does not name a sub-agent of this session", "code": "unknown_run"},
    )
    assert hub.source.idle()


@pytest.mark.asyncio
@pytest.mark.parametrize("run", [7, None, ["a1"], "r" * 65])
async def test_the_run_must_be_a_short_string(hub, state, run) -> None:
    body = {"session_key": "chat-1", "visible": True, "run": run}
    status, answer = await _post(state, "owner", VISIBILITY, body)
    assert (status, answer["code"]) == (400, "invalid_run")
    assert hub.source.idle()


@pytest.mark.asyncio
async def test_a_card_can_leave_once_its_run_ended(hub, state, monkeypatch) -> None:
    body = {"session_key": "chat-1", "visible": True, "client": "c", "run": "a1"}
    assert (await _post(state, "owner", VISIBILITY, body))[0] == 200
    monkeypatch.setattr(RUNS["a1"], "done", True)
    assert (await _post(state, "owner", VISIBILITY, body))[1]["code"] == "unknown_run"
    assert not hub.source.idle()
    assert (await _post(state, "owner", VISIBILITY, {**body, "visible": False}))[0] == 200
    assert hub.source.idle()


# ── the keys ──


def test_a_run_keeps_its_own_key_beside_a_chat_named_like_it() -> None:
    assert runs.live_key("dashboard:subagent_a1") == "subagent_a1"
    assert runs.live_key("subagent:a1") == "subagent:a1"
    assert runs.live_key("dashboard:chat-1") == runs.live_key("chat-1") == "chat-1"


def test_two_runs_and_their_chat_hold_three_streams_and_a_fourth_waits(monkeypatch) -> None:
    clock = SimpleNamespace(now=10.0)
    registry = ls.DrivingRegistry(clock=lambda: clock.now)
    registry.set_key_fold(runs.live_key)
    states: list[tuple[str, str, str]] = []
    sink = SimpleNamespace(
        frame=lambda out: None,
        state=lambda key, _stream, state, reason: states.append((key, state, reason)),
        audit=lambda *_a: None,
    )
    source = ls.LiveSource(
        sink=sink,
        facts=lambda: ls.LiveFacts(True, True, 5, True, True),
        registry=registry,
        clock=lambda: clock.now,
    )
    for session in ("dashboard:chat-1", "subagent:a1", "subagent:a2", "dashboard:chat-2"):
        _drive(registry, session)
        source.set_visible(runs.live_key(session), True, "c")
        clock.now += 0.01
    source.step()
    assert states == [
        ("chat-1", "live", ""),
        ("subagent:a1", "live", ""),
        ("subagent:a2", "live", ""),
        ("chat-2", "ended", "busy"),
    ]


# ── the announcement ──


@pytest.mark.parametrize("run_id", ["a1", "a3", "s1", "c1"])
def test_the_first_call_that_reaches_a_window_tells_the_runs_chat_once(
    state, registry, run_id
) -> None:
    session = runs.run_session(RUNS[run_id])
    _call(state, registry, session, 101.5, window=False)
    assert state.sent == []
    _call(state, registry, session, 102.5)
    _call(state, registry, session, 103.5)
    stamp = {"computer_use": {"since": 102.5, "started": 100.0}}
    frame = {"id": run_id, "slot": HOME[run_id], "child_session": session, **stamp}
    assert state.sent == [("subagent_computer_use", frame)]
    assert build_subagent_snapshot(RUNS[run_id])["computer_use"] == stamp["computer_use"]


def test_a_run_with_no_known_chat_is_announced_to_nobody(state, registry) -> None:
    _call(state, registry, "subagent:n1", 102.5)
    assert state.sent == []


def test_a_chats_own_call_and_an_unknown_run_announce_nothing(state, registry) -> None:
    for session in ("dashboard:chat-1", "subagent:gone", "subagent:d1x", "unresolved:9"):
        _call(state, registry, session, 102.5)
    assert state.sent == []


def test_a_follow_up_is_announced_under_its_own_id(state, registry) -> None:
    _call(state, registry, "subagent:d1", 102.5)
    assert [(e, d["id"]) for e, d in state.sent] == [("subagent_computer_use", "f1")]


def test_a_failing_registry_never_reaches_the_tool_call(state, monkeypatch) -> None:
    def broken() -> None:
        raise RuntimeError("registry")

    monkeypatch.setattr(ls, "driving", broken)
    runs.note_driven(state, "subagent:a1", "a1", 102.5)
    runs.run_ended(state, RUNS["a1"])
    assert state.sent == []


def test_a_run_that_drove_nothing_replays_no_stamp(state) -> None:
    assert "computer_use" not in build_subagent_snapshot(RUNS["a1"])


def test_the_runs_end_ends_its_stream(hub, state, registry, monkeypatch) -> None:
    _drive(registry, "subagent:a1")
    assert registry.view("subagent:a1").driving(500.0)
    waits = registry.turn_of("subagent:a1")
    monkeypatch.setattr(RUNS["a1"], "done", True)
    runs.run_ended(state, RUNS["a1"])
    assert not registry.view("subagent:a1").driving(500.0)
    # A call that was accepted before the end, and got its worker after it.
    registry.dispatch_started("subagent:a1", turn=waits)
    registry.target_published("subagent:a1", APP, BUDGET, had_image=True, turn=waits)
    assert not registry.view("subagent:a1").driving(500.0)


@pytest.mark.asyncio
async def test_a_run_takes_its_watches_with_it_and_leaves_the_follow_ups(
    hub, state, registry, monkeypatch
) -> None:
    """A tab that went away never said so: its beat must not watch the run that comes next."""
    session = "subagent:d1"
    monkeypatch.setattr(RUNS["d1"], "done", False)
    monkeypatch.setattr(RUNS["f1"], "done", True)
    monkeypatch.setattr(RUNS["d1"], "root_session_key", "dashboard:chat-1")
    monkeypatch.setattr(RUNS["d1"], "parent_session_key", "dashboard:chat-1")
    body = {"session_key": "chat-1", "visible": True, "client": "gone", "run": "d1"}
    assert (await _post(state, "owner", VISIBILITY, body))[0] == 200
    assert hub.source._is_watched(session, hub._clock())
    # The follow-up starts, and drives, before the first run's end is told.
    monkeypatch.setattr(RUNS["d1"], "done", True)
    monkeypatch.setattr(RUNS["f1"], "done", False)
    _drive(registry, session)
    runs.run_ended(state, RUNS["d1"])
    assert not hub.source._is_watched(session, hub._clock())
    assert registry.view(session).driving(500.0)
    body = {**body, "client": "here", "run": "f1"}
    assert (await _post(state, "owner", VISIBILITY, body))[0] == 200
    runs.run_ended(state, RUNS["d1"])
    assert hub.source._is_watched(session, hub._clock())


@pytest.mark.asyncio
async def test_a_follow_up_that_starts_before_the_last_runs_end_is_told_has_no_watch(
    hub, state, monkeypatch
) -> None:
    monkeypatch.setattr(RUNS["d1"], "done", False)
    monkeypatch.setattr(RUNS["d1"], "root_session_key", "dashboard:chat-1")
    body = {"session_key": "chat-1", "visible": True, "client": "gone", "run": "d1"}
    assert (await _post(state, "owner", VISIBILITY, body))[0] == 200
    monkeypatch.setattr(RUNS["d1"], "done", True)
    runs.run_started(state, RUNS["a1"])
    assert hub.source._is_watched("subagent:d1", hub._clock())
    runs.run_started(state, RUNS["f1"])
    assert not hub.source._is_watched("subagent:d1", hub._clock())


@pytest.mark.asyncio
async def test_a_run_that_ends_while_the_settings_are_read_is_not_watched(
    hub, state, monkeypatch
) -> None:
    read = hub.current_facts

    def ends(*args: Any, **kwargs: Any) -> Any:
        RUNS["a1"].done = True
        return read(*args, **kwargs)

    monkeypatch.setattr(RUNS["a1"], "done", False)
    monkeypatch.setattr(hub, "current_facts", ends)
    body = {"session_key": "chat-1", "visible": True, "client": "c", "run": "a1"}
    status, answer = await _post(state, "owner", VISIBILITY, body)
    assert (status, answer["code"]) == (404, "unknown_run")
    assert hub.source.idle()


@pytest.mark.parametrize("ended", [True, False], ids=["end-told", "end-not-told"])
@pytest.mark.parametrize("clock", [102.5, 99.0], ids=["clock goes on", "clock stepped back"])
def test_a_call_is_its_own_runs_whatever_the_clock_says(
    state, registry, monkeypatch, clock, ended
) -> None:
    """``f1`` continues ``d1``, whose last call returns only once ``f1`` runs."""
    session = "subagent:d1"
    monkeypatch.setattr(RUNS["f1"], "done", True)
    monkeypatch.setattr(RUNS["d1"], "done", False)
    accepted = runs.active_run(state, session)
    monkeypatch.setattr(RUNS["d1"], "done", ended)
    monkeypatch.setattr(RUNS["f1"], "done", False)
    monkeypatch.setattr(RUNS["f1"], "started", clock - 2 if clock > 100 else 97.0)
    _drive(registry, session)
    runs.note_driven(state, session, accepted, clock)
    assert (accepted, state.sent) == ("d1", [])
    monkeypatch.setattr(RUNS["f1"], "started", 100.0)
    _call(state, registry, session, clock)
    assert [d["id"] for _e, d in state.sent] == ["f1"]


def test_a_chats_own_call_names_no_run(state) -> None:
    assert runs.active_run(state, "dashboard:chat-1") == ""
    assert runs.active_run(state, "subagent:gone") == ""
    assert runs.active_run(SimpleNamespace(subagents=None), "subagent:a1") == ""


# ── the row a run's card stands under ──


def _row(role: str, mid: str, **meta: Any) -> dict[str, Any]:
    return {"role": role, "ts": f"ts-{mid}", "meta": {"mid": mid, **meta}}


def _accept(state: Any, run_id: str) -> None:
    """The gate's read as the spawn is accepted, on the record it makes."""
    info = RUNS[run_id]
    mid, ts, top = runs.spawn_place(state, info.parent_session_key, info.root_session_key)
    info.computer_use_row = (mid, ts) if mid or ts else ()
    info.computer_use_top = top


def _place(state: Any, registry: Any, run_id: str) -> dict[str, Any]:
    """What the announcement says of the place, once *run_id* started and reached a window."""
    _accept(state, run_id)
    runs.run_started(state, RUNS[run_id])
    since = RUNS[run_id].started + 2
    _call(state, registry, runs.run_session(RUNS[run_id]), since)
    said = state.sent[-1][1]["computer_use"]
    assert build_subagent_snapshot(RUNS[run_id])["computer_use"] == said
    return {k: v for k, v in said.items() if k in ("row", "top")}


@pytest.mark.parametrize(
    "rows,mid",
    [
        # The call that starts it is the newest row while it does.
        ([_row("user", "m1"), _row("tool", "m2")], "m2"),
        # Neither what is on screen for a moment nor the next turn's message is its place.
        (
            [
                _row("user", "m1"),
                _row("tool", "m2"),
                _row("permission", "m3"),
                _row("queued", "m4"),
                _row("user", "m5", queuedEntryId="q1"),
            ],
            "m2",
        ),
        ([_row("thinking", "m1")], None),
        ([], None),
    ],
)
def test_a_run_stands_under_the_newest_row_its_chat_keeps(state, registry, rows, mid) -> None:
    state._slots["chat-1"].messages = rows
    state._slots["chat-1"]._queue = [{"id": "q1", "content": "next"}]
    assert _place(state, registry, "a1") == (
        {"row": {"mid": mid, "ts": f"ts-{mid}"}} if mid else {}
    )


def test_a_prompt_that_waited_is_a_place_once_its_turn_took_it(state) -> None:
    """In the order the gateway writes them: a prompt that waits, its entry, its first call."""
    slot = state._slots["chat-1"]
    slot.messages = [_row("user", "m1"), _row("tool", "m2")]

    def place() -> str:
        return runs.spawn_place(state, "dashboard:chat-1", "")[0]

    slot._queue.append({"id": "q1", "content": "next"})
    slot.messages.append(_row("user", "m3", queuedEntryId="q1"))
    assert place() == "m2"
    # Its turn takes the entry. The row keeps the entry's name.
    slot._queue.pop(0)
    assert place() == "m3"
    slot._queue.append({"id": "q2", "content": "later"})
    slot.messages.append(_row("user", "m4", queuedEntryId="q2"))
    assert place() == "m3"
    slot.messages.append(_row("tool", "m5"))
    assert place() == "m5"


@pytest.mark.asyncio
@pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")
async def test_a_run_that_waited_in_the_queue_keeps_the_row_it_was_spawned_from(state) -> None:
    """Through the real gate: the row travels with the spawn, and the drain reads none."""
    from subagent_helpers import _mock_ctx_builder_auto_spawn, _mock_sessions

    from kiro_crew.subagent import SubagentManager

    manager = SubagentManager(sessions=_mock_sessions(), ctx_builder=_mock_ctx_builder_auto_spawn())
    manager.spawn_place = lambda parent, root: runs.spawn_place(state, parent, root)
    rows = state._slots["chat-1"].messages = [_row("user", "m1"), _row("tool", "m2")]
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        prepared = manager.prepare_spawn("budget", parent_session_key="dashboard:chat-1")
        assert json.loads(json.dumps(prepared.record.params))["_live_place"] == ["m2", "ts-m2", ""]
        rows += [_row("user", "m3"), _row("assistant", "m4")]
        params = {k: v for k, v in prepared.params.items() if k != "task"}
        info = manager.spawn(prepared.params["task"], **params, _from_queue=True)
        assert (info.computer_use_row, info.computer_use_top) == (("m2", "ts-m2"), "")
        # A row that an earlier gateway queued names none, and none is guessed.
        params = {**params, "_live_place": None, "_preassigned_id": "bb22cc33"}
        old = manager.spawn("older", **params, _from_queue=True)
        assert old.computer_use_row == ()
        later = manager.prepare_spawn("now", parent_session_key="dashboard:chat-1")
        assert later.params["_live_place"] == ["m4", "ts-m4", ""]
        await manager.cancel_all()


def test_a_nested_run_stands_where_the_one_above_it_does(state, registry, monkeypatch) -> None:
    state._slots["chat-1"].messages = [_row("tool", "m1")]
    _accept(state, "a1")
    state._slots["chat-1"].messages = [_row("tool", "m1"), _row("user", "m2")]
    _accept(state, "a2")
    place = {"row": {"mid": "m1", "ts": "ts-m1"}, "top": "a1"}
    assert _place(state, registry, "a3") == place
    # A follow-up spawns under the session of its first run: it is the one above.
    _accept(state, "f1")
    monkeypatch.setattr(RUNS["d1"], "started", 10.0)
    monkeypatch.setitem(RUNS, "g1", _run("g1", "subagent:d1", "dashboard:chat-1"))
    assert _place(state, registry, "g1") == {"row": {"mid": "m2", "ts": "ts-m2"}, "top": "f1"}
    # One whose record is gone is still named, for the row that launched it.
    monkeypatch.setitem(RUNS, "g2", _run("g2", "subagent:zz", "dashboard:chat-1"))
    assert _place(state, registry, "g2") == {"top": "zz"}


def test_a_restored_tabs_rows_are_not_read_as_a_run_starts(state, registry) -> None:
    class Restored:
        key, turn_running, window_pending = "chat-1", True, True

        @property
        def messages(self) -> list[Any]:
            reads.append("from disk, on the loop")
            return []

    reads: list[str] = []
    state._slots["chat-1"] = Restored()
    assert (_place(state, registry, "a1"), reads) == ({}, [])


@pytest.mark.parametrize("running", [True, False])
def test_a_scheduled_run_stamps_no_row_of_an_earlier_turn(state, registry, running) -> None:
    slot = state._slots["cron-0a1b2c3d"]
    slot.messages, slot.turn_running = [_row("tool", "m1")], running
    placed = {"row": {"mid": "m1", "ts": "ts-m1"}} if running else {}
    assert _place(state, registry, "c1") == placed


def test_a_scheduled_step_takes_no_row_of_a_turn_on_another_session(state) -> None:
    """A person chats in the job's tab, on the job's own session, while a step of its
    sequence runs on one of its own. Both sessions have that one tab."""
    slot = state._slots["cron-0a1b2c3d"]
    slot.messages, slot.turn_running = [_row("user", "m1")], True
    job = "cron:0a1b2c3d"
    assert runs.spawn_place(state, f"{job}:reviewer", "") == ["", "", ""]
    assert runs.spawn_place(state, job, "") == ["m1", "ts-m1", ""]


def test_a_place_that_cannot_be_read_never_stops_the_run(state) -> None:
    runs.run_started(SimpleNamespace(), RUNS["a1"])
    runs.run_started(state, SimpleNamespace())
    nowhere = ["", "", ""]
    assert runs.spawn_place(SimpleNamespace(), "dashboard:chat-1", "") == nowhere
    assert runs.spawn_place(None, "subagent:a1", "") == nowhere


def test_the_announcement_follows_the_scope_of_the_runs_other_frames(state, monkeypatch) -> None:
    """An app reads its own chat's run and no other, as for ``subagent_spawn``."""
    monkeypatch.setattr(ws_event_scope, "app_events_revoked", lambda _app: False)
    assert "subagent_computer_use" in ws_event_scope._SLOT_SCOPED_EVENTS
    assert "subagent_computer_use" in ws_event_scope._SUBAGENT_EVENTS
    for run_id, tab in HOME.items():
        if not tab:
            continue
        for event in ("subagent_spawn", "subagent_computer_use"):
            seen = ws_event_scope.ws_event_allowed(
                event,
                {"id": run_id, "slot": tab},
                app="some-app",
                allowed_events=frozenset(),
                state=state,
            )
            assert seen is (tab == "app-chat"), (event, run_id)


# ── the two routes that feed it ──


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", [True, False], ids=["end-recorded", "end-missed"])
@pytest.mark.parametrize("call", ["computer_list_apps", "computer_click", "computer_get_state"])
async def test_a_continued_run_shows_only_a_window_it_reached_itself(
    home, state, registry, monkeypatch, call, ended
) -> None:
    """``f1`` continues ``d1`` on its session, where ``d1`` drove a window before it ended."""
    session = "subagent:d1"
    _drive(registry, session)
    if ended:
        runs.run_ended(state, RUNS["d1"])
    runs.run_started(state, RUNS["f1"])
    ls.prompt_began(session)

    def dispatch(tool: str, _args: Any, *, session_key: str, **_: Any) -> str:
        registry.dispatch_started(session_key)
        if tool == "computer_get_state":
            registry.target_published(session_key, APP, BUDGET, had_image=True)
        registry.dispatch_ended(session_key)
        return "refused" if tool == "computer_click" else "ok"

    monkeypatch.setattr("kiro_crew.computer_use.tools.dispatch_tool", dispatch)
    app = _make_app()
    app["state"] = state
    async with TestClient(TestServer(app)) as client:
        body = {"tool": call, "args": {}, "session_key": session}
        headers = {"X-Session-Key": session}
        resp = await client.post("/api/computer-use/invoke", json=body, headers=headers)
        assert resp.status == 200
    reached = call == "computer_get_state"
    assert [d["id"] for _e, d in state.sent] == (["f1"] if reached else [])
    assert registry.view(session).driving(500.0) is reached


@pytest.mark.asyncio
@pytest.mark.parametrize("reached", [True, False])
async def test_a_tool_call_that_reached_a_window_announces_the_run(
    home, state, registry, monkeypatch, reached
) -> None:
    # The clock stepped back an hour after the run started.
    monkeypatch.setattr(RUNS["a2"], "started", time.time() + 3600)
    named: list[str] = []

    def dispatch(_tool: str, _args: Any, *, session_key: str, **_: Any) -> str:
        named.append(screencast.active_scope().run)
        if reached:
            registry.target_published(session_key, APP, BUDGET, had_image=True)
        return "ok"

    monkeypatch.setattr("kiro_crew.computer_use.tools.dispatch_tool", dispatch)
    app = _make_app()
    app["state"] = state
    began = time.time()
    call = {"tool": "computer_get_state", "args": {}, "session_key": "subagent:a2"}
    async with TestClient(TestServer(app)) as client:
        headers = {"X-Session-Key": "subagent:a2"}
        resp = await client.post("/api/computer-use/invoke", json=call, headers=headers)
        assert (resp.status, await resp.json()) == (200, {"text": "ok"})
    assert named == ["a2"], "its screenshots name the run"
    assert registry.view("subagent:a2").run == "a2", "and so does its stream"
    assert [(e, d["slot"]) for e, d in state.sent] == (
        [("subagent_computer_use", "chat-1")] if reached else []
    )
    if reached:
        assert began <= RUNS["a2"].computer_use_since <= time.time()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "session",
    ["dashboard:chat-1", "cron:0a1b2c3d", "cron:0a1b2c3d:reviewer", "subagent:a1"],
)
async def test_a_relayed_screenshot_names_its_own_session_and_no_tab(
    home, mock_sel, state, registry, monkeypatch, session
) -> None:
    """Several sessions can share a tab (each step of a scheduled sequence, a chat's
    sub-agents), so a screenshot is never handed to a tab: a card asks by session."""
    monkeypatch.setattr("kiro_crew.dashboard.origin.is_loopback", lambda _remote: True)
    seen: list[dict[str, Any]] = []

    async def deliver(_event: str, payload: dict[str, Any]) -> int:
        seen.append(payload)
        return 1

    app = _frame_app()
    app["state"].deliver_ws_owners = deliver
    async with TestClient(TestServer(app)) as client:
        body = {**_VALID_FRAME, "session_key": session, "run": "a1"}
        assert (await client.post("/api/computer-use/frame", json=body)).status == 200
        assert (seen[0]["session_key"], "slot" in seen[0]) == (session, False)
        assert seen[0]["run"] == "a1"
        for unnamed in ("", "a b", 7, None):
            sent = {**body, "run": unnamed}
            assert (await client.post("/api/computer-use/frame", json=sent)).status == 200
            assert "run" not in seen[-1]
