"""A Kiro Agent run first seen during a Dashboard card's turn is stopped, and its steps refused.

A card's turn may not hand work to another session or job, and Kiro Agent asks no
permission for ``run_workflow``, so the router stops such a run when its first
notification arrives, while the card's turn still runs (``card_send.card_turn``),
refuses every request of its steps, and writes one row for its end that says why.
"""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from kas_workflow_helpers import FakeRuntime, listed_run, make_router, name_chat_session
from test_kas_workflows_step_gate import PERM, _sent, _shell

from kiro_crew.dashboard import card_send
from kiro_crew.dashboard.chat_runner import _kas_card_turn_reader
from kiro_crew.kas_workflows import asks, mirror, policy, wire
from kiro_crew.kas_workflows.router import MAX_ROUTED_RUNS
from kiro_crew.kas_workflows.router_base import DashboardHooks
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.asyncio

_RUN_START = {"workflowId": "w0", "parentSessionId": "acp-parent", "workflowName": "count-notes"}
_STEP_START = {
    "workflowId": "w0",
    "nodeId": "a",
    "type": "step",
    "sessionId": "s0",
    "parentSessionId": "acp-parent",
}


async def _gate_passes(_event, _key, **_kw):
    return policy.StepGate()


async def _no_name_refusal(_command):
    return None


def _chat(router, slot: str, session: str) -> None:
    """Chat *slot* on *session* under Trust, named by a turn with the dashboard's card reader."""
    name_chat_session(router, slot, session)
    router.note_chat_session(
        slot,
        None,
        lambda _from_channel: ("trust", "trust"),
        identity=lambda: ("", "", f"dashboard:{slot}"),
        card_turn=_kas_card_turn_reader(SimpleNamespace(key=slot, linked_session_key="")),
    )


def _router(rows: list):
    """Chat ``chat-1`` on ``acp-parent`` (:func:`_chat`), its run end rows kept in *rows*."""
    router = make_router(gate=_gate_passes, name_grant=_no_name_refusal, audit=lambda **_kw: None)
    _chat(router, "chat-1", "acp-parent")
    router.set_dashboard_hooks(
        DashboardHooks(append_marker=lambda _s, content, meta: bool(rows.append((content, meta))))
    )
    return router


def _cancels(rt: FakeRuntime) -> list[str]:
    return [m for m, _p in rt.calls if m == wire.METHOD_CANCEL]


def _run_workflow_called(sink, workflow_id: str = "w0") -> None:
    """Chat-1's ``run_workflow`` call completing, as Kiro Agent reports it before ``run_start``."""
    update = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "tc-run",
        "status": "completed",
        "title": "Run Workflow",
        "rawInput": {"inputs": {}, "workflowPath": "/notes/count-notes.workflow.json"},
        "rawOutput": {"status": "running", "workflowId": workflow_id},
    }
    sink.on_watched_notification("session/update", {"sessionId": "acp-parent", "update": update})


def _run_workflow_begun(sink, call_id: str = "tc-run", status: str = "in_progress") -> None:
    """The first frame of chat-1's ``run_workflow`` call, as Kiro Agent sends it."""
    update = {
        "sessionUpdate": "tool_call",
        "toolCallId": call_id,
        "status": status,
        "title": "Run Workflow",
        "rawInput": {"inputs": {}, "workflowPath": "/notes/count-notes.workflow.json"},
    }
    sink.on_watched_notification("session/update", {"sessionId": "acp-parent", "update": update})


async def _step_asks(router, rt: FakeRuntime, sink) -> None:
    """Run w0's step starts and asks for a shell call; waits for its answer."""
    sink.on_notification(wire.NOTIFY_NODE_START, dict(_STEP_START))
    sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: rt.responses and not router._tasks)


async def test_a_run_a_card_turn_starts_is_stopped_its_step_refused_and_one_row_says_why():
    # Given: chat-1 under Trust, with a Dashboard card's turn running on it
    rows: list = []
    router = _router(rows)
    rt = FakeRuntime()
    sink = router.sink_for(rt)

    # When: the turn's model starts a run, and its step asks before the stop lands
    with card_send.card_turn("dashboard:chat-1"):
        sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
        sink.on_notification(wire.NOTIFY_NODE_START, dict(_STEP_START))
        sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: rt.responses and _cancels(rt))
    done = {"workflowId": "w0", "status": "aborted", "finalState": {}}
    sink.on_notification(wire.NOTIFY_RUN_COMPLETE, done)
    sink.on_notification(wire.NOTIFY_RUN_COMPLETE, done)

    # Then: the run was stopped once, the step's request refused unasked, and the end
    # wrote one row naming the card's turn
    assert _cancels(rt) == [wire.METHOD_CANCEL]
    assert _sent(rt) == ["no"] and router.approvals() == []
    told = str(rt.responses[-1])
    assert "a Dashboard card cannot start a workflow" in told and "safety policy" not in told
    [(content, meta)] = rows
    assert content == (
        "Workflow count-notes was stopped because a Dashboard card or an app started it. "
        "To run it yourself, ask for it in this chat."
    )
    assert meta["kas_event"]["type"] == "card_turn_stopped"


@pytest.mark.parametrize("press", ["retry", "restart"])
@pytest.mark.parametrize("owners", [True, False], ids=["owner", "someone-else"])
async def test_a_stopped_card_run_goes_on_once_the_owner_runs_it_again(press, owners):
    # Given: a run stopped as a Dashboard card's, its step refused
    rows: list = []
    router = _router(rows)
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    with card_send.card_turn("dashboard:chat-1"):
        sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
        await _step_asks(router, rt, sink)
    done = {"workflowId": "w0", "status": "aborted", "finalState": {}}
    sink.on_notification(wire.NOTIFY_RUN_COMPLETE, done)
    assert _sent(rt) == ["no"]

    # When: somebody presses Retry or Run again, and its step asks again
    await getattr(router, press)("w0", owners=owners)
    sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    sink.on_notification(wire.NOTIFY_NODE_START, dict(_STEP_START))
    sink.on_step_request(2, "s0", PERM, _shell())
    await async_wait_until(lambda: router.approvals() or len(_sent(rt)) == 2)

    # Then: the owner's press leaves the call to a person, Trust included, and anyone
    # else's leaves the run refused; no second stop is sent
    assert _sent(rt) == (["no"] if owners else ["no", "no"])
    assert len(router.approvals()) == (1 if owners else 0)
    assert _cancels(rt) == [wire.METHOD_CANCEL]

    # And: its next stop is the owner's own, so the row does not name a card
    sink.on_notification(wire.NOTIFY_RUN_COMPLETE, done)
    told = [meta["kas_event"]["type"] for _content, meta in rows]
    assert told == ["card_turn_stopped", "outcome" if owners else "card_turn_stopped"]


async def test_a_run_a_persons_turn_starts_in_the_same_chat_runs():
    # Given: the same chat, with a person's turn running on it
    rows: list = []
    router = _router(rows)
    rt = FakeRuntime()
    sink = router.sink_for(rt)

    # When: the turn's model starts a run, and its step asks
    sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    sink.on_notification(wire.NOTIFY_NODE_START, dict(_STEP_START))
    sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: rt.responses)

    # Then: nothing stopped it, and the chat's Trust approved its step
    assert _cancels(rt) == [] and _sent(rt) == ["yes"] and rows == []


@pytest.mark.parametrize("called", [True, False], ids=["card-call", "person-run-resumed"])
async def test_a_run_a_runs_list_read_folded_in_before_its_run_start(called):
    # Given: a card's turn on chat-1, and run w0 in the mirror from a runs list read:
    # the card's run_workflow call started it, or it is a person's run Kiro Agent resumes
    router = _router([])
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    with card_send.card_turn("dashboard:chat-1"):
        if called:
            _run_workflow_called(sink)
        listed_run(router, "w0", "running" if called else "paused")

        # When: its run_start arrives and its step asks
        sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
        await _step_asks(router, rt, sink)

    # Then: only the card's run is stopped and its step refused
    assert (_cancels(rt), _sent(rt)) == (
        ([wire.METHOD_CANCEL], ["no"]) if called else ([], ["yes"])
    )


@pytest.mark.parametrize("card", [True, False], ids=["card-turn", "persons-turn"])
async def test_a_run_whose_run_start_is_read_after_its_turn_ended(card):
    # Given: chat-1's run_workflow call read during a card's turn, or during a person's
    router = _router([])
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    with card_send.card_turn("dashboard:chat-1") if card else nullcontext():
        _run_workflow_called(sink)

    # When: the turn has ended when the run's run_start is read, and its step asks
    sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    await _step_asks(router, rt, sink)

    # Then: only the card's run is stopped and its step refused
    assert (_cancels(rt), _sent(rt)) == (([wire.METHOD_CANCEL], ["no"]) if card else ([], ["yes"]))


@pytest.mark.parametrize(
    "read_in_card_turn",
    [{"completed", "run_start"}, {"run_start"}, {"begun", "completed", "run_start"}],
    ids=["persons-call-completed-late", "persons-run-start-late", "cards-call"],
)
async def test_a_call_is_the_turns_its_first_frame_is_read_in(read_in_card_turn):
    # Given: chat-1's run_workflow call, whose frames are read in order: its first
    # frame, its completion naming run w0, and w0's run_start
    router = _router([])
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    frames = {
        "begun": lambda: _run_workflow_begun(sink),
        "completed": lambda: _run_workflow_called(sink),
        "run_start": lambda: sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START)),
    }

    # When: the frames named are read during a card's turn, the ones before them during
    # a person's turn that ended first; then w0's step asks
    for name, read in frames.items():
        with (
            card_send.card_turn("dashboard:chat-1") if name in read_in_card_turn else nullcontext()
        ):
            read()
    await _step_asks(router, rt, sink)

    # Then: only a call whose first frame was read during the card's turn is the card's:
    # its run is stopped and its step refused
    card = "begun" in read_in_card_turn
    assert (_cancels(rt), _sent(rt)) == (([wire.METHOD_CANCEL], ["no"]) if card else ([], ["yes"]))


async def test_a_replay_of_a_past_call_during_a_card_turn_keeps_nothing():
    # Given: run w0, which a person's turn of chat-1 started, working
    router = _router([])
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    _run_workflow_begun(sink)
    _run_workflow_called(sink)
    sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))

    # When: a card's turn loads chat-1's session, and Kiro Agent replays that call as
    # session/load does: a tool_call with its input, then a tool_call_update with the
    # stored result text and no input; then w0's step asks
    replayed = [
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "tc-run",
            "status": "completed",
            "title": "Run Workflow",
            "rawInput": {"inputs": {}, "workflowPath": "/notes/count-notes.workflow.json"},
        },
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "tc-run",
            "status": "completed",
            "rawOutput": "Workflow 'w0' started successfully. Status: running.",
        },
    ]
    with card_send.card_turn("dashboard:chat-1"):
        for update in replayed:
            sink.on_watched_notification(
                "session/update", {"sessionId": "acp-parent", "update": update}
            )
        await _step_asks(router, rt, sink)

    # Then: the person's run is not stopped, and chat-1's Trust approves its step
    assert (_cancels(rt), _sent(rt)) == ([], ["yes"])


@pytest.mark.parametrize(
    ("begun", "end"),
    [
        ("in_progress", {"status": "failed"}),
        (
            "in_progress",
            {
                "status": "completed",
                "rawInput": {"workflowPath": "/w"},
                "rawOutput": {"error": "refused"},
            },
        ),
        ("completed", {"status": "completed", "rawOutput": "Workflow 'w-p' started."}),
    ],
    ids=["failed", "refused-no-run-id", "replayed"],
)
async def test_a_card_turns_call_with_the_id_of_a_persons_ended_call_is_the_cards(begun, end):
    # Given: a person's run_workflow call of chat-1 that ended naming no run
    router = _router([])
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    _run_workflow_begun(sink, status=begun)
    update = {"sessionUpdate": "tool_call_update", "toolCallId": "tc-run", **end}
    sink.on_watched_notification("session/update", {"sessionId": "acp-parent", "update": update})

    # When: a card's turn makes a call with the same id, which starts w0, and w0's step asks
    with card_send.card_turn("dashboard:chat-1"):
        _run_workflow_begun(sink)
        _run_workflow_called(sink)
        sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
        await _step_asks(router, rt, sink)

    # Then: the card's run is stopped and its step refused
    assert (_cancels(rt), _sent(rt)) == ([wire.METHOD_CANCEL], ["no"])


@pytest.mark.parametrize(
    "call_id", [None, "t" * (asks.MAX_ID_CHARS + 1)], ids=["no-id", "over-cap-id"]
)
async def test_a_call_whose_id_is_over_the_id_cap_is_read_as_a_call_with_no_id(call_id):
    # Given: chat-1's run_workflow call begun in a person's turn, with no toolCallId
    # or one longer than an id is kept
    router = _router([])
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    begun = {
        "sessionUpdate": "tool_call",
        "status": "in_progress",
        "rawInput": {"inputs": {}, "workflowPath": "/notes/count-notes.workflow.json"},
    }
    completed = {
        **begun,
        "sessionUpdate": "tool_call_update",
        "status": "completed",
        "rawOutput": {"status": "running", "workflowId": "w0"},
    }
    if call_id is not None:
        begun["toolCallId"] = completed["toolCallId"] = call_id
    sink.on_watched_notification("session/update", {"sessionId": "acp-parent", "update": begun})
    kept = dict(router._person_calls)

    # When: its completion naming w0 and w0's run_start are read in a card's turn
    with card_send.card_turn("dashboard:chat-1"):
        sink.on_watched_notification(
            "session/update", {"sessionId": "acp-parent", "update": completed}
        )
        sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
        await _step_asks(router, rt, sink)

    # Then: the call kept no record of its person's turn, so the card's turn that
    # completed it owns w0: the run is stopped and its step refused
    assert kept == {}
    assert (_cancels(rt), _sent(rt)) == ([wire.METHOD_CANCEL], ["no"])


async def test_a_call_whose_id_is_exactly_the_id_cap_is_kept():
    # Given: chat-1 on acp-parent, with a person's turn running on it
    router = _router([])
    sink = router.sink_for(FakeRuntime())
    call_id = "t" * asks.MAX_ID_CHARS

    # When: the first frame of its run_workflow call names an id of exactly the cap
    _run_workflow_begun(sink, call_id=call_id)

    # Then: the call's record is kept under its whole id
    assert list(router._person_calls) == [("acp-parent", call_id)]


async def test_the_record_of_persons_calls_keeps_the_newest_and_leaves_with_its_session():
    # Given: chat-1 on session acp-parent of a Kiro Agent process
    router = _router([])
    sink = router.sink_for(FakeRuntime())

    def turn_on(session: str, runtime: FakeRuntime) -> None:
        chat = SimpleNamespace(client=SimpleNamespace(runtime=runtime, session_id=session))
        router.note_chat_session("chat-1", chat, identity=lambda: ("", "", "dashboard:chat-1"))

    process = FakeRuntime()
    turn_on("acp-parent", process)

    # When: one more call than the record holds begins with no card mark
    for n in range(MAX_ROUTED_RUNS + 1):
        _run_workflow_begun(sink, f"tc-{n}")

    # Then: the oldest is dropped; a turn on the same session keeps the rest, a reset drops them
    assert len(router._person_calls) == MAX_ROUTED_RUNS
    assert ("acp-parent", "tc-0") not in router._person_calls
    turn_on("acp-parent", process)
    assert len(router._person_calls) == MAX_ROUTED_RUNS
    turn_on("acp-new", process)
    assert router._person_calls == {}


async def test_a_card_turns_call_naming_another_chats_run_leaves_that_run_alone():
    # Given: a person's run w2 working in chat-2, and a card's turn on chat-1
    router = _router([])
    _chat(router, "chat-2", "acp-2")
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    sink.on_notification(wire.NOTIFY_RUN_START, {"workflowId": "w2", "parentSessionId": "acp-2"})

    # When: chat-1's session reports a completed call of run_workflow's shape naming
    # w2, and w2's step asks
    with card_send.card_turn("dashboard:chat-1"):
        _run_workflow_called(sink, "w2")
        step = {**_STEP_START, "workflowId": "w2", "parentSessionId": "acp-2"}
        sink.on_notification(wire.NOTIFY_NODE_START, step)
        sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: rt.responses and not router._tasks)

    # Then: chat-2's run is not stopped, and chat-2's Trust approves its step
    assert (_cancels(rt), _sent(rt)) == ([], ["yes"])


@pytest.mark.parametrize("card", [True, False], ids=["card-turn", "persons-turn"])
async def test_a_run_a_full_mirror_refused_at_its_run_start(card, monkeypatch):
    # Given: the mirror full of live runs (one, here) when chat-1's call starts run w0
    monkeypatch.setattr(mirror, "MAX_LIVE_RUNS", 1)
    router = _router([])
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    listed_run(router, "w-other", "running")
    with card_send.card_turn("dashboard:chat-1") if card else nullcontext():
        _run_workflow_called(sink)
        sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    assert "w0" not in router.mirror

    # When: the other run ends, so w0's next notification routes it, and its step asks
    done = {"workflowId": "w-other", "status": "completed", "finalState": {}}
    sink.on_notification(wire.NOTIFY_RUN_COMPLETE, done)
    await _step_asks(router, rt, sink)

    # Then: only the card's run is stopped once routed, and its step refused
    assert (_cancels(rt), _sent(rt)) == (([wire.METHOD_CANCEL], ["no"]) if card else ([], ["yes"]))


async def test_a_page_turn_beside_an_outside_senders_still_stops_its_run():
    # Given: an untrusted sender's turn, and a card's turn nested in it on the same chat
    router = _router([])
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    key = "dashboard:chat-1"

    # When: one run starts in the sender's turn alone, and one in the card's
    with card_send.card_turn(key, outside_sender=True):
        sink.on_notification(wire.NOTIFY_RUN_START, {**_RUN_START, "workflowId": "w-sender"})
        assert card_send.card_turn_running(key) and not card_send.page_turn_running(key)
        with card_send.card_turn(key):
            sink.on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    await async_wait_until(lambda: _cancels(rt))

    # Then: only the card's run is stopped, and no mark is left behind
    assert [p["workflowId"] for m, p in rt.calls if m == wire.METHOD_CANCEL] == ["w0"]
    assert not card_send.card_turn_running(key) and not card_send.page_turn_running(key)
