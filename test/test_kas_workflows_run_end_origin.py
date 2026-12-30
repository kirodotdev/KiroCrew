"""The turn that reads a workflow run's end inherits the run's origin.

When a run ends, Kiro Agent wakes the run's parent session with a model turn no
client sent, and the chat reads it as an observe turn. A run channel content
started keeps the ``gateway --approval yolo`` grant from its steps; its end's turn
is held to the same: neither that turn's own calls nor the steps of a run its
model starts take the grant, and so for a run whose origin was not kept. A run
that ends while the chat's own turn runs gets no observe turn: Kiro Agent folds
its end into that turn, which is held to the same. Nothing else about such a turn
changes, and a run a dashboard turn started is unchanged. The end of a run a
Dashboard card's turn started, which Kiro Crew stops, is read by a card's turn, and
a person's Continue after that turn is a card's turn too. A run a monitor's or loop's
wake started, and one started by the turn that reads its end, keeps its own record of
allowed cloud services in place of the chat's (``HeldOrigin.run_services``).

Driven through a real ``_run_chat`` on the chat's slot task, with a scripted
provider (``chat_runner_coverage_helpers``) and the dashboard's own readers.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from chat_runner_coverage_helpers import (
    _answer_card,
    _async_iter,
    _complete,
    _permission,
    _quiet_sel,
    _runner_state,
    _settle,
    _slot,
)
from kas_workflow_helpers import FakeRuntime, listed_run, make_router, name_chat_session
from test_kas_workflows_card_turn_run import _run_workflow_begun, _run_workflow_called
from test_kas_workflows_step_gate import PERM, _sent, _shell
from test_soft_confirm import _off

from kiro_crew import session_directive
from kiro_crew.acp.types import EVENT_TOOL_CALL, EVENT_TOOL_RESULT
from kiro_crew.dashboard import archived_prefix, card_send, chat_runner, session_approvals
from kiro_crew.dashboard.chat_turn.kas_step_mode import _kas_turn_channel_reader
from kiro_crew.dashboard.server import _apply_startup_yolo
from kiro_crew.kas_workflows import policy
from kiro_crew.kas_workflows import router as router_mod
from kiro_crew.kas_workflows import wire
from kiro_crew.kas_workflows.router_base import ChatModeReader, RunOrigin
from kiro_crew.providers.base import LLMEvent
from kiro_crew.safety_override import reset_singleton
from kiro_crew.security import soft_confirm
from kiro_crew.testing.wait import async_wait_until

PARENT = "acp-parent"


async def _gate_passes(_event, _key, **_kw):
    return policy.StepGate()


async def _no_name_refusal(_command):
    return None


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """A chat on Kiro Agent with Kiro Workflows on, in a gateway started as
    ``gateway --approval yolo``."""
    monkeypatch.setattr(chat_runner, "kas_workflows_enabled", lambda _cfg: True)
    reset_singleton()
    state, client = _runner_state(tmp_path)
    cfg = SimpleNamespace(
        agent=SimpleNamespace(dangerously_skip_permissions=False, yolo_duration="6h")
    )
    with patch("kiro_crew.safety_override.sel"):
        _apply_startup_yolo(state, cfg, approval_mode="yolo")
    client.client = MagicMock(
        pop_pending_oauth_requests=MagicMock(return_value=[]),
        runtime=SimpleNamespace(acp_backend="kas", is_alive=lambda: True),
        session_id=PARENT,
    )
    state.sessions.get_or_create.return_value = (client, False, False)
    slot = _slot()
    state._slots[slot.key] = slot
    router = make_router(gate=_gate_passes, name_grant=_no_name_refusal, audit=lambda **_kw: None)
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    name_chat_session(router, slot.key, PARENT)
    started: list[tuple[str, str]] = []
    router.set_turn_starter(lambda key, message: started.append((key, message)) or True)
    yield state, client, slot, router, started
    reset_singleton()


_ORIGINS = {
    "channel": RunOrigin.CHANNEL,
    "no-record": RunOrigin.CHANNEL,
    "dashboard": RunOrigin.CHAT,
    "card": RunOrigin.OUTSIDE,
}


def _running_run(router, slot, *, origin: str) -> FakeRuntime:
    """Run ``w-old`` runs: started by ``"channel"`` content, by a ``"dashboard"`` turn, by a
    Dashboard ``"card"``'s, or, for ``"no-record"``, read from Kiro Agent's run list after a gateway restart,
    so no start of it was seen."""
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    # The chat's turn that started the run, as its reader answers then.
    router.note_chat_session(
        slot.key,
        None,
        lambda _: ("normal", "normal"),
        identity=lambda: ("", "", f"dashboard:{slot.key}"),
        turn_channel=lambda: _ORIGINS[origin],
    )
    if origin == "no-record":
        listed_run(router, "w-old", "running", PARENT)
    else:
        sink.on_notification(
            wire.NOTIFY_RUN_START,
            {"workflowId": "w-old", "workflowName": "deploy", "parentSessionId": PARENT},
        )
    return rt


def _end_run(router, rt: FakeRuntime, status: str = "completed") -> None:
    """Run ``w-old`` ends with *status*."""
    router.sink_for(rt).on_notification(
        wire.NOTIFY_RUN_COMPLETE,
        {
            "workflowId": "w-old",
            "status": status,
            "parentSessionId": PARENT,
            "finalState": {"status": status, "workflowName": "deploy"},
        },
    )


def _ended_run(router, slot, *, origin: str) -> FakeRuntime:
    """Run ``w-old``, of *origin* (:func:`_running_run`), ends."""
    rt = _running_run(router, slot, origin=origin)
    _end_run(router, rt)
    return rt


async def _observe_turn(state, slot, client, message: str, observed) -> None:
    """The chat's observe turn for *message*, reading *observed* as Kiro Agent's turn."""
    client.stream_observe = MagicMock(side_effect=lambda *_a, **_kw: observed())
    client.stream = MagicMock(side_effect=lambda *_a, **_kw: _async_iter([_complete()]))
    client.stream_command = client.stream
    # A permission request the turn shows is refused, as a person would refuse it.
    state.push_slots_update.side_effect = lambda: _answer_card(slot, "rejected")
    slot._empty_response_retries = 2
    with _quiet_sel():
        # On the slot's task, as the observe starter runs it (enqueue_or_run_prompt).
        slot.task = asyncio.ensure_future(chat_runner._run_chat(state, slot, message))
        await asyncio.wait_for(asyncio.shield(slot.task), timeout=60)
    await _settle(slot)


@pytest.mark.parametrize(
    ("origin", "approved"), [("channel", False), ("no-record", False), ("dashboard", True)]
)
@pytest.mark.asyncio
async def test_the_run_end_turns_own_call_takes_the_grant_only_for_a_dashboard_run(
    chat, origin, approved
):
    # Given: run w-old has ended, started by channel content, of no kept origin or by the dashboard
    state, client, slot, router, started = chat
    _ended_run(router, slot, origin=origin)
    await async_wait_until(lambda: started)
    [(key, message)] = started
    assert key == slot.key

    async def observed():
        yield _permission()
        yield _complete()

    # When: the chat's observe turn reads Kiro Agent's turn, which asks for a shell call
    await _observe_turn(state, slot, client, message, observed)
    # Then: the grant approves it only when a dashboard turn started the run
    if approved:
        client.approve_tool.assert_awaited_once_with("req-cov-1")
    else:
        client.approve_tool.assert_not_awaited()


@pytest.mark.parametrize(
    ("origin", "trust", "expected"),
    [
        ("channel", False, "held"),
        ("no-record", False, "held"),
        ("dashboard", False, "yes"),
        # The chat's Trust answers an ordinary call of a channel's run, and none of a card's.
        ("channel", True, "yes"),
        ("card", True, "held"),
    ],
)
@pytest.mark.asyncio
async def test_a_run_the_run_end_turns_model_starts_inherits_the_origin(
    chat, origin, trust, expected
):
    # Given: run w-old has ended, started by channel content, of no kept origin, by the
    # dashboard or by a card
    state, client, slot, router, started = chat
    slot._trust = trust
    rt = _ended_run(router, slot, origin=origin)
    await async_wait_until(lambda: started)
    [(_key, message)] = started
    sink = router.sink_for(rt)

    async def observed():
        # The model of Kiro Agent's turn starts run w-new.
        sink.on_notification(
            wire.NOTIFY_RUN_START,
            {
                "workflowId": "w-new",
                "parentSessionId": PARENT,
                "nodeTree": [{"type": "step", "id": "a", "label": "Do"}],
            },
        )
        yield _complete()

    await _observe_turn(state, slot, client, message, observed)
    # When: a step of w-new asks for a shell call after the turn ended
    sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": "w-new", "nodeId": "a", "type": "step", "sessionId": "s0"},
    )
    sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: router.approvals() or rt.responses)
    # Then: the grant approves it only when a dashboard turn started w-old
    assert (_sent(rt) or ["held"])[0] == expected


def _quiet_end() -> list[LLMEvent]:
    """Kiro Agent's model calls Kiro Crew's quiet-end tool, which answers its marker."""
    marker = session_directive.encode("nothing_to_do", {}, "Quiet end requested.")
    return [
        LLMEvent(
            kind=EVENT_TOOL_CALL,
            tool_call_id="tc-quiet",
            title="nothing_to_do",
            tool_name="nothing_to_do",
            mcp_server_name=session_directive.CORE_MCP_SERVER,
        ),
        LLMEvent(
            kind=EVENT_TOOL_RESULT, tool_call_id="tc-quiet", tool_output=marker, tool_final=True
        ),
    ]


@pytest.mark.parametrize("origin", ["channel", "no-record", "dashboard"])
@pytest.mark.asyncio
async def test_the_run_end_turn_ends_quietly_whatever_the_runs_origin(chat, origin):
    # Given: run w-old has ended, started by channel content, of no kept origin or by the dashboard
    state, client, slot, router, started = chat
    _ended_run(router, slot, origin=origin)
    await async_wait_until(lambda: started)
    [(_key, message)] = started

    async def observed():
        for event in _quiet_end():
            yield event
        yield _complete()

    # When: the chat's observe turn reads Kiro Agent's turn, whose model ends it quietly
    await _observe_turn(state, slot, client, message, observed)
    # Then: the quiet end is applied for every origin: the run's origin narrows the grant only
    rows = [
        m
        for m in slot.messages
        if m.get("role") == "tool" and (m.get("meta") or {}).get("tool_name") == "nothing_to_do"
    ]
    assert rows and all(m["meta"].get("ends_turn") is True for m in rows)


async def _turn_the_run_ends_in(state, slot, client, router, rt, then) -> list[bool]:
    """A dashboard turn of the chat runs; run ``w-old`` ends during it, and Kiro Agent's
    turn goes on with *then*'s events, as Kiro Agent folds a run's end into the turn
    its parent session is running. The router hands the end to the dashboard's own
    observe turn starter; returns what that starter answered."""
    from kiro_crew.dashboard.handlers.kas_workflows import observe_turn_starter

    real_starter = observe_turn_starter(state)
    answers: list[bool] = []

    def starter(slot_key: str, message: str) -> bool:
        answers.append(real_starter(slot_key, message))
        return answers[-1]

    router.set_turn_starter(starter)

    async def events():
        _end_run(router, rt)
        # The router calls the starter on the loop's next pass.
        await async_wait_until(lambda: answers)
        async for event in then():
            yield event

    client.stream = MagicMock(side_effect=lambda *_a, **_kw: events())
    client.stream_command = client.stream
    # A permission request the turn shows is refused, as a person would refuse it.
    state.push_slots_update.side_effect = lambda: _answer_card(slot, "rejected")
    slot._empty_response_retries = 2
    with _quiet_sel():
        slot.task = asyncio.ensure_future(chat_runner._run_chat(state, slot, "hello"))
        await asyncio.wait_for(asyncio.shield(slot.task), timeout=60)
    await _settle(slot)
    return answers


@pytest.mark.parametrize(
    ("origin", "approved"), [("channel", False), ("no-record", False), ("dashboard", True)]
)
@pytest.mark.asyncio
async def test_a_run_that_ends_during_the_chats_turn_holds_that_turns_later_call(
    chat, origin, approved
):
    # Given: run w-old runs, started by channel content, of no kept origin or by the dashboard
    state, client, slot, router, _started = chat
    rt = _running_run(router, slot, origin=origin)

    async def then():
        yield _permission()
        yield _complete()

    # When: it ends while a dashboard turn of the chat runs, which then asks for a shell call
    answers = await _turn_the_run_ends_in(state, slot, client, router, rt, then)
    # Then: no observe turn is queued behind the busy chat, and the grant approves the
    # call only when a dashboard turn started w-old
    assert answers == [False]
    if approved:
        client.approve_tool.assert_awaited_once_with("req-cov-1")
    else:
        client.approve_tool.assert_not_awaited()


@pytest.mark.parametrize(
    ("origin", "expected"), [("channel", "held"), ("no-record", "held"), ("dashboard", "yes")]
)
@pytest.mark.asyncio
async def test_a_run_started_after_a_run_ended_during_the_chats_turn_inherits_its_origin(
    chat, origin, expected
):
    # Given: run w-old runs, started by channel content, of no kept origin or by the dashboard
    state, client, slot, router, _started = chat
    rt = _running_run(router, slot, origin=origin)
    sink = router.sink_for(rt)

    async def then():
        # The model of the chat's running turn starts run w-new.
        sink.on_notification(
            wire.NOTIFY_RUN_START,
            {
                "workflowId": "w-new",
                "parentSessionId": PARENT,
                "nodeTree": [{"type": "step", "id": "a", "label": "Do"}],
            },
        )
        yield _complete()

    await _turn_the_run_ends_in(state, slot, client, router, rt, then)
    # When: a step of w-new asks for a shell call after the turn ended
    sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": "w-new", "nodeId": "a", "type": "step", "sessionId": "s0"},
    )
    sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: router.approvals() or rt.responses)
    # Then: the grant approves it only when a dashboard turn started w-old
    assert (_sent(rt) or ["held"])[0] == expected


def _card_stopped_run(router, slot) -> FakeRuntime:
    """Run ``w-old``, which a Dashboard card's turn on the chat started and Kiro Crew stops."""
    rt = FakeRuntime()
    router.note_chat_session(
        slot.key,
        None,
        lambda _: ("normal", "normal"),
        identity=lambda: ("", "", f"dashboard:{slot.key}"),
        turn_channel=lambda: False,
        card_turn=chat_runner._kas_card_turn_reader(slot),
    )
    with card_send.card_turn(chat_runner.effective_session_key(slot)):
        router.sink_for(rt).on_notification(
            wire.NOTIFY_RUN_START,
            {"workflowId": "w-old", "workflowName": "deploy", "parentSessionId": PARENT},
        )
    return rt


@pytest.mark.asyncio
async def test_the_end_of_a_card_stopped_run_is_read_by_a_cards_turn(chat):
    # Given: run w-old, which a Dashboard card's turn on the chat started and Kiro Crew stopped
    from kiro_crew.dashboard.handlers.kas_workflows import observe_turn_starter

    state, client, slot, router, _started = chat
    rt = _card_stopped_run(router, slot)
    sink = router.sink_for(rt)

    def stops() -> list[str]:
        return [p["workflowId"] for m, p in rt.calls if m == wire.METHOD_CANCEL]

    await async_wait_until(lambda: stops() == ["w-old"])
    router.set_turn_starter(observe_turn_starter(state))

    async def observed():
        yield _permission()
        # The model of Kiro Agent's turn starts run w-new.
        sink.on_notification(
            wire.NOTIFY_RUN_START, {"workflowId": "w-new", "parentSessionId": PARENT}
        )
        yield _complete()

    client.stream_observe = MagicMock(side_effect=lambda *_a, **_kw: observed())
    client.stream = MagicMock(side_effect=lambda *_a, **_kw: _async_iter([_complete()]))
    client.stream_command = client.stream
    state.push_slots_update.side_effect = lambda: _answer_card(slot, "rejected")
    slot._empty_response_retries = 2

    # When: its end arrives, and the dashboard's starter sends the chat the observe turn
    with _quiet_sel():
        _end_run(router, rt, "aborted")
        await async_wait_until(lambda: slot.task is not None)
        await asyncio.wait_for(asyncio.shield(slot.task), timeout=60)
    await _settle(slot)

    # Then: the turn's call takes no grant, and the run its model starts is stopped
    client.approve_tool.assert_not_awaited()
    await async_wait_until(lambda: stops() == ["w-old", "w-new"])


@pytest.mark.asyncio
async def test_a_call_the_woken_turn_begins_before_the_observe_turn_runs_is_a_cards(chat):
    # Given: run w-old, which a Dashboard card's turn on the chat started and Kiro Crew stopped
    from kiro_crew.dashboard.handlers.kas_workflows import observe_turn_starter

    state, client, slot, router, _started = chat
    rt = _card_stopped_run(router, slot)
    sink = router.sink_for(rt)

    def stops() -> list[str]:
        return [p["workflowId"] for m, p in rt.calls if m == wire.METHOD_CANCEL]

    await async_wait_until(lambda: stops() == ["w-old"])
    router.set_turn_starter(observe_turn_starter(state))

    async def observed():
        # The call's completion and run w-new's start, read during the observe turn.
        _run_workflow_called(sink, "w-new")
        sink.on_notification(
            wire.NOTIFY_RUN_START, {"workflowId": "w-new", "parentSessionId": PARENT}
        )
        yield _complete()

    client.stream_observe = MagicMock(side_effect=lambda *_a, **_kw: observed())
    client.stream = MagicMock(side_effect=lambda *_a, **_kw: _async_iter([_complete()]))
    client.stream_command = client.stream
    slot._empty_response_retries = 2

    # When: its end arrives, and the first frame of a run_workflow call of the turn Kiro
    # Agent wakes is read before the observe turn's task has run
    with _quiet_sel():
        _end_run(router, rt, "aborted")
        _run_workflow_begun(sink)
        await async_wait_until(lambda: slot.task is not None)
        await asyncio.wait_for(asyncio.shield(slot.task), timeout=60)
    await _settle(slot)

    # Then: the run that call starts is stopped
    await async_wait_until(lambda: stops() == ["w-old", "w-new"])


async def _drained_turn(state, slot, monkeypatch, drain) -> dict:
    """Start the chat's next queued entry with the queue's *drain*; its turn's keywords."""
    turn: dict = {}

    def run_chat(_state, _slot, _prompt, **kwargs):
        turn.update(kwargs)
        return asyncio.sleep(0)

    def spawn(_state, _slot, coro):
        coro.close()
        return MagicMock(done=MagicMock(return_value=True))

    monkeypatch.setattr(chat_runner, "_run_chat", run_chat)
    monkeypatch.setattr(chat_runner, "spawn_guarded_turn", spawn)
    slot.task = None
    assert await drain(state, slot) is True
    return turn


@pytest.mark.parametrize("path", ["at-once", "queued", "recovery"])
@pytest.mark.asyncio
async def test_a_continue_after_a_card_stopped_runs_end_turn_is_a_cards_turn(
    chat, monkeypatch, path
):
    # Given: run w-old, which a Dashboard card's turn on the chat started and Kiro Crew stopped
    from kiro_crew.acp.client import AcpError
    from kiro_crew.dashboard.handlers import kas_workflows as kas_handlers

    state, client, slot, router, _started = chat
    rt = _card_stopped_run(router, slot)
    router.set_turn_starter(kas_handlers.observe_turn_starter(state))
    drain = chat_runner._start_next_queued_turn
    if path == "queued":
        # The starter skips a chat whose turn runs; with its check answering no while a
        # turn is admitted, the turn it hands over waits in the chat's queue.
        monkeypatch.setattr(kas_handlers, "_busy_or_paused", lambda _slot: False)
        slot._turn_admission_reserved = True
    if path == "recovery":

        async def no_drain(_state, _slot, **_kwargs) -> bool:
            return False

        # The dead attempt's retry stays in the queue instead of starting from its tail.
        monkeypatch.setattr(chat_runner, "_start_next_queued_turn", no_drain)

    async def observed():
        if path == "recovery":
            raise AcpError("ACP process exited (code=-15)")
        yield _complete()

    client.stream_observe = MagicMock(side_effect=lambda *_a, **_kw: observed())
    client.stream = MagicMock(side_effect=lambda *_a, **_kw: _async_iter([_complete()]))
    client.stream_command = client.stream
    slot._empty_response_retries = 2

    # When: its end turn starts at once, waits in the queue, or is the retry of an attempt
    # whose Kiro Agent process exited; the queue's drain starts the last two
    with _quiet_sel():
        _end_run(router, rt, "aborted")
        if path == "queued":
            await async_wait_until(lambda: slot._queue)
            slot._turn_admission_reserved = False
        else:
            await async_wait_until(lambda: slot.task is not None)
            await asyncio.wait_for(asyncio.shield(slot.task), timeout=60)
    await _settle(slot)
    drained = None if path == "at-once" else await _drained_turn(state, slot, monkeypatch, drain)

    # Then: a turn the drain starts runs as a card's, and the chat's newest request is a
    # card's, so a person's Continue after the turn is a card's turn too
    assert drained is None or drained.get("_card_origin") is True
    assert archived_prefix.request_marks(reversed(slot.messages), "owner", slot).card


@pytest.mark.parametrize(
    ("origin", "expected"), [("channel", "yes"), ("dashboard", "yes"), ("card", "held")]
)
@pytest.mark.asyncio
async def test_a_run_started_after_a_cards_run_ended_in_the_turn_is_the_cards(
    chat, origin, expected
):
    """The chat's Trust answers its steps no more than it answered the card's run's."""
    state, client, slot, router, _started = chat
    rt = _running_run(router, slot, origin=origin)
    sink = router.sink_for(rt)

    async def then():
        sink.on_notification(
            wire.NOTIFY_RUN_START,
            {
                "workflowId": "w-new",
                "parentSessionId": PARENT,
                "nodeTree": [{"type": "step", "id": "a", "label": "Do"}],
            },
        )
        yield _complete()

    await _turn_the_run_ends_in(state, slot, client, router, rt, then)
    slot._trust = True
    sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": "w-new", "nodeId": "a", "type": "step", "sessionId": "s0"},
    )
    sink.on_step_request(1, "s0", PERM, _shell())
    await async_wait_until(lambda: router.approvals() or rt.responses)
    assert (_sent(rt) or ["held"])[0] == expected


def _starts_a_run(sink, workflow_id: str):
    """A turn whose model starts run *workflow_id*."""

    async def events():
        sink.on_notification(
            wire.NOTIFY_RUN_START, {"workflowId": workflow_id, "parentSessionId": PARENT}
        )
        yield _complete()

    return events


@pytest.fixture
def trust_chat(chat, monkeypatch):
    """The same chat on Trust with the grant ended, and ``gcloud compute`` allowed in its
    session; its steps meet the real gate, and a run takes the origin of its turn."""
    state, client, slot, router, started = chat
    reset_singleton()
    slot._trust = True
    slot._session_approvals = {session_approvals.cloud_kind("gcloud compute")}
    monkeypatch.setattr(router, "_gate", policy.step_gate)
    monkeypatch.setattr(soft_confirm, "off_state", lambda *_a, **_kw: _off())
    router.note_chat_session(
        slot.key,
        None,
        mode=ChatModeReader(lambda _from_channel: ("trust", "trust"), slot),
        identity=lambda: ("", "", f"dashboard:{slot.key}"),
        turn_channel=_kas_turn_channel_reader(slot),
        unattended=lambda: False,
    )
    return state, client, slot, router, started


async def _asks_for_a_cloud_command(router, rt, workflow_id: str) -> bool:
    """A step of *workflow_id* deletes a VM: whether a person is asked first."""
    sink = router.sink_for(rt)
    session = f"s-{workflow_id}"
    sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": workflow_id, "nodeId": "a", "type": "step", "sessionId": session},
    )
    params = _shell("gcloud compute instances delete vm-1")
    params["sessionId"] = session
    before = len(router.approvals()) + len(rt.responses)
    answered = len(rt.responses)
    sink.on_step_request(before + 1, session, PERM, params)
    await async_wait_until(lambda: len(router.approvals()) + len(rt.responses) > before)
    return len(rt.responses) == answered


async def _a_turn_starts_run_w_old(state, slot, client, sink, **opened_by) -> None:
    """A turn of the chat, with *opened_by*'s ``_run_chat`` keywords, starts run ``w-old``."""
    client.stream = MagicMock(side_effect=lambda *_a, **_kw: _starts_a_run(sink, "w-old")())
    client.stream_command = client.stream
    slot._empty_response_retries = 2
    with _quiet_sel():
        slot.task = asyncio.ensure_future(chat_runner._run_chat(state, slot, "check", **opened_by))
        await asyncio.wait_for(asyncio.shield(slot.task), timeout=60)
    await _settle(slot)


@pytest.mark.parametrize("opened_by", ["wake", "retried-wake", "person"])
@pytest.mark.asyncio
async def test_a_run_of_a_wakes_turn_and_one_of_its_end_turn_ask_despite_the_chats_yes(
    trust_chat, opened_by
):
    # Given: a turn of the chat, opened by a loop's wake, a retry of one or a person, whose
    # model starts run w-old
    state, client, slot, router, started = trust_chat
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    wake = {
        "wake": {"_directive_self_wake": True},
        "retried-wake": {"_recovered_wake": ("loop-1", 1)},
        "person": {},
    }[opened_by]
    await _a_turn_starts_run_w_old(state, slot, client, sink, **wake)
    asked = [await _asks_for_a_cloud_command(router, rt, "w-old")]

    # When: the run ends, and the model of the turn that reads its end starts run w-new
    _end_run(router, rt)
    await async_wait_until(lambda: started)
    [(_key, message)] = started
    await _observe_turn(state, slot, client, message, _starts_a_run(sink, "w-new"))
    asked.append(await _asks_for_a_cloud_command(router, rt, "w-new"))

    # Then: a step of each asks when a wake opened the first turn, and neither when a person did
    assert asked == [opened_by != "person"] * 2


@pytest.mark.asyncio
async def test_a_monitors_run_that_ends_in_a_persons_turn_leaves_that_turn_the_persons(
    trust_chat,
):
    # Given: a run a monitor's wake started
    state, client, slot, router, _started = trust_chat
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    await _a_turn_starts_run_w_old(state, slot, client, sink, _directive_self_wake=True)

    # When: it ends during a person's turn, whose model then starts run w-new
    await _turn_the_run_ends_in(state, slot, client, router, rt, _starts_a_run(sink, "w-new"))

    # Then: w-new is the person's, so it goes by what the chat allowed
    assert await _asks_for_a_cloud_command(router, rt, "w-new") is False
