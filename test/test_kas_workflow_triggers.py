"""The dashboard's Kiro Workflows triggers.

The revision push over ``/api/ws``, the re-decision of held step approvals when a
chat's approval mode changes, and the reconnect a Kiro Agent process exit sends.
"""

from __future__ import annotations

import asyncio
import copy
import threading
from types import SimpleNamespace

import pytest
from kas_workflow_helpers import (
    ChatProvider,
    FakeRuntime,
    driven,
    listed_run,
    loop_state,
    make_router,
    name_chat_session,
    parallel_state,
    question_request,
    step_node,
)

from kiro_crew import runtime_death
from kiro_crew.dashboard import kas_workflow_triggers as triggers
from kiro_crew.dashboard import slot_projection
from kiro_crew.kas_workflows import chat as kas_chat
from kiro_crew.kas_workflows import router as router_mod
from kiro_crew.kas_workflows import wire
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture(autouse=True)
def _tmp_path_is_a_recent_project(_floor_monkeypatch, tmp_path):
    """tmp_path is the run's project; listing it as recent keeps the real confinement."""
    _floor_monkeypatch.setattr(
        "kiro_crew.kas_workflows.project_root.recent_project_dirs", lambda: [str(tmp_path)]
    )


class _Owners:
    """A state whose owner fan-out records every frame."""

    def __init__(self) -> None:
        self.frames: list[tuple[str, dict]] = []

    def broadcast_ws_owners(self, msg_type: str, data: dict) -> None:
        self.frames.append((msg_type, dict(data)))


class _Timers:
    """A scheduler that records each armed window; the test fires them by hand."""

    def __init__(self) -> None:
        self.armed: list[tuple[float, object]] = []

    def __call__(self, delay: float, callback) -> None:
        self.armed.append((delay, callback))

    def fire(self) -> None:
        _delay, callback = self.armed.pop(0)
        callback()

    def settle(self) -> None:
        """Fire windows until a quiet one disarms the push."""
        while self.armed:
            self.fire()


def _revisions(state: _Owners) -> list[int]:
    assert all(t == triggers.KAS_REVISION_FRAME for t, _ in state.frames)
    return [d["revision"] for _t, d in state.frames]


def test_a_burst_sends_one_leading_and_one_trailing_frame_with_the_latest_value():
    state, timers = _Owners(), _Timers()
    publish = triggers.revision_publisher(state, window_secs=0.25, schedule=timers)

    publish(1)
    publish(2)
    publish(3)
    assert _revisions(state) == [1]
    assert [d for d, _cb in timers.armed] == [0.25]

    timers.fire()
    assert _revisions(state) == [1, 3]
    # The trailing frame re-arms; a quiet window then disarms.
    timers.fire()
    assert _revisions(state) == [1, 3]
    assert timers.armed == []


class _Sidebar(_Owners):
    """An owner fan-out whose chat list push records which chats' rows then need a person."""

    def __init__(self) -> None:
        super().__init__()
        self.pushed: list[tuple[str, ...]] = []

    def push_slots_update(self) -> None:
        chats = ("chat-1", "chat-2")
        self.pushed.append(tuple(c for c in chats if slot_projection.kas_slot_needs_person(c)))


def _sidebar_router(monkeypatch) -> tuple[_Sidebar, _Timers, router_mod.KasWorkflowRouter]:
    """A router whose ``changed`` hook is the publisher on a :class:`_Sidebar`; chat-1 named."""
    state, timers = _Sidebar(), _Timers()
    router = make_router(audit=lambda **_k: None)
    publish = triggers.revision_publisher(state, schedule=timers)
    router.set_dashboard_hooks(router_mod.DashboardHooks(changed=publish))
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    name_chat_session(router)
    return state, timers, router


def _polls(router, rt, first: int, count: int) -> None:
    """*count* idle polls of run w1's watch, each with its own time, as Kiro Agent sends them."""
    for i in range(first, first + count):
        router.sink_for(rt).on_notification(
            wire.NOTIFY_WATCH_POLL,
            {"workflowId": "w1", "nodeId": "zz", "outcome": "idle", "at": f"t{i}"},
        )


def test_a_run_that_only_polls_a_watch_pushes_no_chat_list(monkeypatch):
    # Given: an idle chat-1 whose run works, nobody waiting on a person
    state, timers, router = _sidebar_router(monkeypatch)
    rt = driven(router, parallel_state())
    timers.settle()

    # When: the run polls its watch once in each of thirty windows, then thirty times in one
    for i in range(30):
        _polls(router, rt, i, 1)
        timers.settle()
    _polls(router, rt, 30, 30)
    timers.settle()

    # Then: every window sent its frame and no chat list went out
    assert len(state.frames) > 30 and state.pushed == []


_PERMISSION = {
    "sessionId": "sa",
    "toolCall": {"title": "Run ls", "rawInput": {"command": "ls"}},
    "options": [
        {"optionId": "y", "kind": "allow_once", "name": "Allow"},
        {"optionId": "n", "kind": "reject_once", "name": "Deny"},
    ],
}
_STEP_ASKS = {
    "permission request": _PERMISSION,
    "question": question_request(),
    "plan approval": {**_PERMISSION, "_meta": {"kiro": {"toolId": wire.TOOL_UPDATE_WORKFLOW}}},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("ask", sorted(_STEP_ASKS))
async def test_a_step_waiting_for_a_person_and_the_answer_each_push_the_chat_list_once(
    ask, monkeypatch
):
    # Given: an idle chat-1 whose run's step works, with the push quiet
    state, timers, router = _sidebar_router(monkeypatch)
    rt = driven(router, parallel_state())
    router._step_runtime["sa"] = router._run_runtime["w1"]
    timers.settle()

    # When: the step asks the person amid a burst of the run's polls
    _polls(router, rt, 0, 5)
    ask_params = copy.deepcopy(_STEP_ASKS[ask])
    router.sink_for(rt).on_step_request(11, "sa", "session/request_permission", ask_params)
    await async_wait_until(lambda: router.approvals() or router.questions())
    _polls(router, rt, 5, 5)
    timers.settle()

    # Then: the chat list went out once, with chat-1 needing the person
    assert state.pushed == [("chat-1",)]

    # When: the person answers
    if ask == "question":
        await router.answer_question(router.questions()[0]["key"], {"tc-9": ["MySQL"]})
    else:
        await router.answer(router.approvals()[0]["key"], "n")
    timers.settle()

    # Then: it went out once more, with chat-1 not needing the person
    assert state.pushed == [("chat-1",), ()]


@pytest.mark.asyncio
async def test_the_first_send_and_each_chat_entering_or_leaving_push_the_chat_list(monkeypatch):
    # Given: chat-2's run parked on a spent loop before any send, then chat-1's run working
    state, timers, router = _sidebar_router(monkeypatch)
    name_chat_session(router, "chat-2", "acp-2")
    driven(router, loop_state(parentSessionId="acp-2"), wid="w2")
    rt = driven(router, parallel_state())
    router._step_runtime["sa"] = router._run_runtime["w1"]
    timers.settle()

    # Then: the first send pushed chat-2 once
    assert state.pushed == [("chat-2",)]

    # When: chat-1's step asks the person, who then answers
    ask_params = copy.deepcopy(_PERMISSION)
    router.sink_for(rt).on_step_request(11, "sa", "session/request_permission", ask_params)
    await async_wait_until(router.approvals)
    timers.settle()
    await router.answer(router.approvals()[0]["key"], "n")
    timers.settle()

    # Then: chat-1 entering and leaving pushed once each, chat-2 staying in
    assert state.pushed == [("chat-2",), ("chat-1", "chat-2"), ("chat-2",)]


def test_a_move_after_a_quiet_window_is_sent_at_once():
    state, timers = _Owners(), _Timers()
    publish = triggers.revision_publisher(state, schedule=timers)

    publish(1)
    timers.fire()
    publish(2)
    assert _revisions(state) == [1, 2]


def test_with_no_running_loop_the_frame_is_sent_inline():
    state = _Owners()
    publish = triggers.revision_publisher(state)

    publish(4)
    publish(5)
    assert _revisions(state) == [4, 5]


@pytest.mark.asyncio
async def test_on_a_running_loop_the_window_is_armed_on_that_loop():
    state = _Owners()
    publish = triggers.revision_publisher(state, window_secs=3600)

    publish(1)
    publish(2)
    assert _revisions(state) == [1]


def test_a_failing_fan_out_is_swallowed():
    class _Broken:
        def broadcast_ws_owners(self, _t, _d):
            raise RuntimeError("socket gone")

    publish = triggers.revision_publisher(_Broken())
    publish(1)


def _steps(state: _Owners) -> list[tuple[str, str]]:
    assert all(t == triggers.KAS_STEP_TRANSCRIPT_FRAME for t, _ in state.frames)
    return [(d["workflowId"], d["nodeId"]) for _t, d in state.frames]


def test_a_streaming_step_sends_one_leading_and_one_trailing_frame():
    state, timers = _Owners(), _Timers()
    publish = triggers.transcript_publisher(state, window_secs=1.0, schedule=timers)

    for _ in range(5):
        publish("w1", "plan")
    assert _steps(state) == [("w1", "plan")]
    assert [d for d, _cb in timers.armed] == [1.0]

    timers.fire()
    assert _steps(state) == [("w1", "plan"), ("w1", "plan")]
    timers.fire()
    assert timers.armed == [], "a quiet window disarms"


def test_each_step_has_its_own_window():
    state, timers = _Owners(), _Timers()
    publish = triggers.transcript_publisher(state, schedule=timers)

    publish("w1", "plan")
    publish("w1", "plan")
    publish("w1", "code")
    assert _steps(state) == [("w1", "plan"), ("w1", "code")], "one step's burst holds no other"


def test_a_step_that_went_quiet_sends_its_next_change_at_once():
    state, timers = _Owners(), _Timers()
    publish = triggers.transcript_publisher(state, schedule=timers)

    publish("w1", "plan")
    timers.fire()
    publish("w1", "plan")
    assert _steps(state) == [("w1", "plan"), ("w1", "plan")]


def test_the_frame_ids_pass_the_routes_redactor(monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.workflows._redact_obj",
        lambda obj: {k: v.replace("SECRET", "[redacted]") for k, v in obj.items()},
    )
    state = _Owners()
    triggers.transcript_publisher(state)("w1", "step-SECRET")
    assert _steps(state) == [("w1", "step-[redacted]")]


def test_a_failing_transcript_fan_out_is_swallowed():
    class _Broken:
        def broadcast_ws_owners(self, _t, _d):
            raise RuntimeError("socket gone")

    triggers.transcript_publisher(_Broken())("w1", "plan")


def test_a_step_transcript_change_pushes_no_chat_list(monkeypatch):
    # Given: chat-1 needs a person, and the transcript push on a state that records chat list pushes
    monkeypatch.setattr(slot_projection, "kas_slots_needing_person", lambda: frozenset({"chat-1"}))
    state, timers = _Sidebar(), _Timers()
    publish = triggers.transcript_publisher(state, schedule=timers)

    # When: two steps stream in turn, each going quiet after its burst
    for node in ("plan", "code", "plan"):
        publish("w1", node)
        publish("w1", node)
        timers.settle()

    # Then: every burst sent its transcript frames and no chat list went out
    assert len(_steps(state)) == 6 and state.pushed == []


def test_install_adds_the_push_to_the_dashboard_hooks_and_uninstall_removes_them(
    monkeypatch,
):
    monkeypatch.setattr(router_mod, "_ROUTER", None)
    monkeypatch.setattr(router_mod, "_HOOKS", None)
    state = _Owners()

    triggers.install_kas_workflow_triggers(state)
    hooks = router_mod._HOOKS
    assert hooks is not None
    assert hooks.notify is not None and hooks.append_marker is not None
    assert hooks.changed is not None and hooks.transcript_changed is not None
    hooks.changed(9)
    assert _revisions(state) == [9]
    state.frames.clear()
    hooks.transcript_changed("w1", "plan")
    assert _steps(state) == [("w1", "plan")]

    triggers.uninstall_kas_workflow_triggers()
    assert router_mod._HOOKS is None


# ── A chat's mode change re-decides its held step approvals ──


async def _no_refusal(_cmd: str):
    return None


async def _held_step(tmp_path, mode: list[str]):
    """A router holding one step approval of chat-1's run, asked under *mode*."""
    chat_rt = FakeRuntime()
    chat_rt.answers[wire.METHOD_NEW] = {
        "workflowId": "w1",
        "initialState": {
            "status": "running",
            "workflowName": "investigate",
            "parentSessionId": "acp-parent",
        },
    }
    router = make_router(name_grant=_no_refusal, audit=lambda **_f: None)
    sink = router.sink_for(chat_rt)
    launch = router.launch_request(str(tmp_path), "bundled://investigate", {})
    await router.start_in_session(chat_rt, "acp-parent", launch)
    sink.on_notification(
        wire.NOTIFY_RUN_START,
        {"workflowId": "w1", "nodeTree": [{"type": "step", "id": "a", "label": "Plan"}]},
    )
    sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": "w1", "nodeId": "a", "type": "step", "sessionId": "step-1"},
    )
    router.note_chat_session(
        "chat-1",
        ChatProvider(chat_rt),
        lambda _: (mode[0], mode[0]),
        identity=lambda: ("", "", "dashboard:chat-1"),
    )
    sink.on_step_request(
        12,
        "step-1",
        "session/request_permission",
        {
            "sessionId": "step-1",
            "toolCall": {"title": "Run it", "rawInput": {"command": "npm test"}},
            "options": [
                {"optionId": "yes", "kind": "allow_once", "name": "Allow"},
                {"optionId": "no", "kind": "reject_once", "name": "Reject"},
            ],
        },
    )
    await async_wait_until(lambda: router.approvals())
    return router, chat_rt


@pytest.mark.asyncio
async def test_recheck_with_no_router_reads_no_config(monkeypatch):
    monkeypatch.setattr(router_mod, "_ROUTER", None)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: pytest.fail("read config"))

    assert await triggers.recheck_step_approvals() == 0


@pytest.mark.asyncio
async def test_recheck_with_nothing_held_reads_no_config(monkeypatch):
    monkeypatch.setattr(router_mod, "_ROUTER", make_router())
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: pytest.fail("read config"))

    assert await triggers.recheck_step_approvals() == 0


@pytest.mark.asyncio
async def test_with_the_switch_off_a_held_step_keeps_waiting(tmp_path, monkeypatch):
    mode = ["normal"]
    router, chat_rt = await _held_step(tmp_path, mode)
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: False)
    mode[0] = "trust"

    assert await triggers.recheck_step_approvals({"chat-1"}) == 0
    assert len(router.approvals()) == 1
    assert chat_rt.responses == []


@pytest.mark.asyncio
async def test_a_chat_switched_to_trust_releases_its_held_step(tmp_path, monkeypatch):
    mode = ["normal"]
    router, chat_rt = await _held_step(tmp_path, mode)
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: True)
    mode[0] = "trust"

    assert await triggers.recheck_step_approvals({"chat-1"}) == 1
    assert router.approvals() == []
    assert chat_rt.responses == [(12, {"outcome": {"outcome": "selected", "optionId": "yes"}})]


@pytest.mark.asyncio
async def test_a_chat_in_trust_whose_held_calls_were_not_approved_keeps_its_held_step(
    tmp_path, monkeypatch
):
    mode = ["normal"]
    router, chat_rt = await _held_step(tmp_path, mode)
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: True)
    mode[0] = "trust"

    assert await triggers.recheck_step_approvals({"chat-2"}) == 0
    assert len(router.approvals()) == 1
    assert chat_rt.responses == []


@pytest.mark.asyncio
async def test_a_failing_recheck_answers_zero(monkeypatch):
    class _Broken:
        def approvals(self):
            return [{"key": "k"}]

        async def recheck_pending(self, approving=()):
            raise RuntimeError("runtime gone")

    monkeypatch.setattr(router_mod, "_ROUTER", _Broken())
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: True)

    assert await triggers.recheck_step_approvals() == 0


# ── A chat whose run works or waits is held off the idle clock ──


def _run_state(status: str, *, asks: bool = False) -> dict:
    state = {
        "status": status,
        "workflowName": "walk",
        "parentSessionId": "acp-parent",
        "root": {
            "nodeId": "w1",
            "type": "sequence",
            "status": status,
            "children": [step_node("ask", status, "s1")],
        },
    }
    if asks:
        state["attention"] = [{"kind": "question", "nodeId": "ask", "sessionId": "s1"}]
    return state


def _chat_run_router(state: dict, *, live_process: bool) -> router_mod.KasWorkflowRouter:
    """A router whose run w1 belongs to chat-1, driven by a live process or by none.

    The router holds its driving process weakly, so the router keeps it here.
    """
    router = make_router()
    name_chat_session(router, "chat-1", "acp-parent")
    if live_process:
        router._test_process = driven(router, state)  # type: ignore[attr-defined]
    else:
        router.mirror.apply_load({"workflowId": "w1", "state": state, "nodePlan": []})
    return router


@pytest.mark.parametrize(
    "state,live_process,held",
    [
        pytest.param(_run_state("running"), True, True, id="running"),
        pytest.param(_run_state("paused", asks=True), True, True, id="waiting_on_a_person"),
        pytest.param(_run_state("paused"), True, False, id="paused_with_no_ask"),
        pytest.param(_run_state("completed"), True, False, id="finished"),
        pytest.param(_run_state("running"), False, False, id="no_live_process"),
    ],
)
def test_a_chat_is_held_while_its_run_works_or_waits_on_a_person(
    monkeypatch, state, live_process, held
):
    monkeypatch.setattr(router_mod, "_ROUTER", _chat_run_router(state, live_process=live_process))

    keys = triggers.idle_held_sessions(_gateway(_Chat()))

    assert keys == (frozenset({"dashboard:chat-1"}) if held else frozenset())


def test_a_run_whose_chat_is_gone_holds_nothing(monkeypatch):
    router = _chat_run_router(_run_state("running"), live_process=True)
    monkeypatch.setattr(router_mod, "_ROUTER", router)

    assert triggers.idle_held_sessions(_gateway(None)) == frozenset()


def test_unreadable_rows_hold_nothing(monkeypatch):
    class _Broken:
        def rows(self):
            raise RuntimeError("mirror broken")

    monkeypatch.setattr(router_mod, "_ROUTER", _Broken())

    assert triggers.idle_held_sessions(_gateway(_Chat())) == frozenset()


def test_install_hands_the_session_manager_the_hold_and_uninstall_takes_it_back(monkeypatch):
    monkeypatch.setattr(router_mod, "_HOOKS", None)
    monkeypatch.setattr(
        router_mod, "_ROUTER", _chat_run_router(_run_state("running"), live_process=True)
    )
    holds: list[object] = []
    gateway = _gateway(_Chat())
    gateway.sessions = SimpleNamespace(admission_closed=False, set_idle_hold=holds.append)

    triggers.install_kas_workflow_triggers(gateway)
    assert len(holds) == 1 and callable(holds[0])
    assert holds[0]() == frozenset({"dashboard:chat-1"})

    triggers.uninstall_kas_workflow_triggers()
    assert holds[1:] == [None]


# ── A Kiro Agent process exit reconnects the runs it left without a process ──


@pytest.fixture(autouse=True)
def _no_listener_outlives_a_test():
    yield
    triggers._unsubscribe_all()


def _undriven_router() -> router_mod.KasWorkflowRouter:
    """A router that mirrors one paused run of chat-1 that no live process drives."""
    router = make_router()
    name_chat_session(router, "chat-1", "acp-parent")
    listed_run(router, "w1", "paused")
    return router


class _Chat:
    def __init__(self, *, running: bool = False, task=None) -> None:
        self.key = "chat-1"
        self.running = running
        self.task = task
        self.sent: list[str] = []

    def enqueue_or_run_prompt(self, message, *_args, **_kwargs):
        self.sent.append(message)
        return True


def _gateway(chat: _Chat | None, *, stopping: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        get_slot=lambda key: chat if chat is not None and key == chat.key else None,
        push_slots_update=lambda: None,
        workflow_startup_stopping=stopping,
        sessions=SimpleNamespace(admission_closed=False),
        _background_tasks=set(),
    )


def _is_reconnect(message: str) -> bool:
    return router_mod.KasWorkflowRouter.reconnect_token(message) is not None


CHAT_1 = frozenset({"chat-1"})


@pytest.mark.asyncio
async def test_with_the_switch_off_an_exit_sends_nothing(monkeypatch):
    router = _undriven_router()
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: False)
    chat = _Chat()

    assert await triggers.reconnect_after_process_exit(_gateway(chat), CHAT_1) == []
    assert chat.sent == []
    assert "chat-1" not in router._reconnect_tries


@pytest.mark.asyncio
async def test_an_idle_chat_gets_one_reconnect_turn(monkeypatch):
    monkeypatch.setattr(router_mod, "_ROUTER", _undriven_router())
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: True)
    chat = _Chat()

    assert await triggers.reconnect_after_process_exit(_gateway(chat), CHAT_1) == ["chat-1"]
    assert len(chat.sent) == 1 and _is_reconnect(chat.sent[0])
    # The router's interval bound holds: a second exit right after sends nothing.
    assert await triggers.reconnect_after_process_exit(_gateway(chat), CHAT_1) == []


@pytest.mark.asyncio
async def test_a_chat_the_crash_did_not_reach_gets_no_turn_and_keeps_its_tries(monkeypatch):
    router = _undriven_router()
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: True)
    chat = _Chat()

    assert await triggers.reconnect_after_process_exit(_gateway(chat), {"chat-2"}) == []
    assert chat.sent == []
    assert "chat-1" not in router._reconnect_tries


@pytest.mark.asyncio
async def test_a_busy_chat_is_reconnected_once_its_turn_settles(monkeypatch):
    router = _undriven_router()
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: True)
    turn = asyncio.get_running_loop().create_future()
    chat = _Chat(running=True, task=turn)

    pass_ = asyncio.ensure_future(triggers.reconnect_after_process_exit(_gateway(chat), CHAT_1))
    await async_wait_until(lambda: "chat-1" in router._reconnect_tries)
    assert chat.sent == []
    chat.running = False
    turn.set_result(None)

    assert await pass_ == ["chat-1"]
    assert len(chat.sent) == 1 and _is_reconnect(chat.sent[0])


@pytest.mark.asyncio
async def test_a_chat_pause_all_holds_gets_no_reconnect_turn_and_keeps_its_run(monkeypatch):
    from kiro_crew import crew_pause

    # Given: an idle chat that Pause all holds, whose run's process crashed
    router = _undriven_router()
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: True)
    chat = _Chat()
    monkeypatch.setattr(crew_pause, "holds_slot", lambda slot: slot is chat)

    # When: the crash pass reaches the chat
    sent = await triggers.reconnect_after_process_exit(_gateway(chat), CHAT_1)

    # Then: no reconnect turn is queued, and the run waits for the chat's next turn
    assert sent == [] and chat.sent == []
    assert router._undriven_live("chat-1") == ["w1"]


@pytest.mark.asyncio
async def test_a_chat_still_busy_after_its_turn_is_left_to_its_next_turn(monkeypatch):
    router = _undriven_router()
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: True)
    turn = asyncio.get_running_loop().create_future()
    chat = _Chat(running=True, task=turn)

    pass_ = asyncio.ensure_future(triggers.reconnect_after_process_exit(_gateway(chat), CHAT_1))
    await async_wait_until(lambda: "chat-1" in router._reconnect_tries)
    # The failed turn ends, and a queued one starts at once.
    turn.set_result(None)

    assert await pass_ == []
    assert chat.sent == []


class _ColdChat(_Chat):
    """A chat restored at gateway start: its transcript window is not read yet."""

    def __init__(self) -> None:
        super().__init__()
        self.window_pending = True
        self.events: list[str] = []
        loop_thread = threading.get_ident()
        chat = self

        class _Window:
            def read(self, _slot):
                where = "off the loop" if threading.get_ident() != loop_thread else "on the loop"
                chat.events.append(f"read {where}")
                return ()

        self._lazy_window = _Window()

    def load_window(self, *_prefetched) -> None:
        self.window_pending = False
        self.events.append("loaded")

    def enqueue_or_run_prompt(self, message, *args, **kwargs):
        self.events.append("queued with the window pending" if self.window_pending else "queued")
        return super().enqueue_or_run_prompt(message, *args, **kwargs)


@pytest.mark.asyncio
async def test_a_cold_chat_reads_its_window_off_the_loop_before_its_reconnect_turn(monkeypatch):
    # Given: a chat restored at gateway start, whose run's process crashed
    monkeypatch.setattr(router_mod, "_ROUTER", _undriven_router())
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: True)
    chat = _ColdChat()

    # When: the crash pass sends it its reconnect turn
    assert await triggers.reconnect_after_process_exit(_gateway(chat), CHAT_1) == ["chat-1"]

    # Then: the window was read on a worker thread and loaded before the turn was queued
    assert chat.events == ["read off the loop", "loaded", "queued"]
    assert len(chat.sent) == 1 and _is_reconnect(chat.sent[0])


@pytest.mark.asyncio
async def test_a_turn_started_while_a_cold_chat_reads_its_window_gets_no_reconnect_behind_it(
    monkeypatch,
):
    # Given: a cold chat whose run's process crashed, and a person who starts a
    # turn in it while its window is read
    monkeypatch.setattr(router_mod, "_ROUTER", _undriven_router())
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: True)
    chat = _ColdChat()
    read = chat._lazy_window.read

    def read_while_a_turn_starts(slot):
        chat.running = True
        return read(slot)

    chat._lazy_window.read = read_while_a_turn_starts

    # When: the crash pass reaches the chat
    sent = await triggers.reconnect_after_process_exit(_gateway(chat), CHAT_1)

    # Then: the busy check saw the turn, and no reconnect turn is queued behind it
    assert sent == [] and chat.sent == []
    assert chat.events == ["read off the loop", "loaded"]


@pytest.mark.asyncio
async def test_a_stopping_gateway_sends_nothing(monkeypatch):
    monkeypatch.setattr(router_mod, "_ROUTER", _undriven_router())
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: True)
    chat = _Chat()

    assert await triggers.reconnect_after_process_exit(_gateway(chat, stopping=True), CHAT_1) == []
    assert chat.sent == []


def _process_of(router: router_mod.KasWorkflowRouter, wid: str, slot_key: str) -> FakeRuntime:
    """A live process driving run *wid* of chat *slot_key*; the router keeps it here."""
    name_chat_session(router, slot_key, f"acp-{slot_key}")
    state = {**_run_state("running"), "parentSessionId": f"acp-{slot_key}"}
    runtime = driven(router, state, wid=wid)
    router._test_processes = [*getattr(router, "_test_processes", []), runtime]
    return runtime


def _recorded_passes(monkeypatch) -> tuple[router_mod.KasWorkflowRouter, list[tuple]]:
    router = make_router()
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    passes: list[tuple] = []

    async def recorder(state, chats):
        passes.append((state, set(chats)))
        return []

    monkeypatch.setattr(triggers, "reconnect_after_process_exit", recorder)
    return router, passes


@pytest.mark.asyncio
async def test_each_crash_schedules_one_pass_until_uninstalled(monkeypatch):
    monkeypatch.setattr(router_mod, "_HOOKS", None)
    monkeypatch.setattr(triggers, "EXIT_RECONNECT_WAIT_SECS", 0.0)
    router, passes = _recorded_passes(monkeypatch)
    process = _process_of(router, "w1", "chat-1")
    gateway = _gateway(None)

    def crash_once() -> None:
        runtime_death.announce(process, reason="exit", expected=False, leases=0, acp_sessions=1)

    triggers.install_kas_workflow_triggers(gateway)
    triggers.install_kas_workflow_triggers(gateway)  # a second install replaces the first
    crash_once()
    await async_wait_until(lambda: passes == [(gateway, {"chat-1"})])
    await async_wait_until(lambda: not gateway._background_tasks)

    triggers.uninstall_kas_workflow_triggers()
    crash_once()
    assert not gateway._background_tasks
    assert passes == [(gateway, {"chat-1"})]


class _Handle:
    def __init__(self, delay: float, callback) -> None:
        self.delay = delay
        self.callback = callback
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class _Later:
    """A ``call_later`` that records each armed handle; the test fires them by hand."""

    def __init__(self) -> None:
        self.handles: list[_Handle] = []

    def __call__(self, delay: float, callback) -> _Handle:
        handle = _Handle(delay, callback)
        self.handles.append(handle)
        return handle

    def live(self) -> list[_Handle]:
        return [h for h in self.handles if not h.cancelled]


def _death(*, expected: bool) -> runtime_death.RuntimeDeath:
    reason = "provider shutdown" if expected else "exit"
    return runtime_death.RuntimeDeath(
        pid=None, reason=reason, expected=expected, leases=1, acp_sessions=1
    )


@pytest.mark.asyncio
async def test_a_teardown_the_gateway_chose_sends_no_reconnect(monkeypatch):
    router, _passes = _recorded_passes(monkeypatch)
    process = _process_of(router, "w1", "chat-1")
    later = _Later()
    on_death, _cancel = triggers._death_listener(_gateway(None), schedule=later)

    on_death(process, _death(expected=True))

    assert later.handles == []


@pytest.mark.asyncio
async def test_a_crash_of_a_process_that_drove_no_run_sends_no_reconnect(monkeypatch):
    router, _passes = _recorded_passes(monkeypatch)
    _process_of(router, "w1", "chat-1")
    later = _Later()
    on_death, _cancel = triggers._death_listener(_gateway(None), schedule=later)

    on_death(FakeRuntime(), _death(expected=False))

    assert later.handles == []


@pytest.mark.asyncio
async def test_a_crash_reconnects_its_own_chats_only_after_the_claim_window(monkeypatch):
    router, passes = _recorded_passes(monkeypatch)
    process = _process_of(router, "w1", "chat-1")
    _process_of(router, "w2", "chat-2")
    gateway = _gateway(None)
    later = _Later()
    on_death, _cancel = triggers._death_listener(gateway, schedule=later)

    process.alive = False
    on_death(process, _death(expected=False))
    assert passes == []
    [handle] = later.live()
    # KAS's claim on a dead process's run holds 30 s, one beat interval.
    assert handle.delay == triggers.EXIT_RECONNECT_WAIT_SECS > 30

    handle.callback()
    await async_wait_until(lambda: passes == [(gateway, {"chat-1"})])


@pytest.mark.asyncio
async def test_a_second_crash_inside_the_wait_moves_the_one_pass_after_it(monkeypatch):
    router, passes = _recorded_passes(monkeypatch)
    first_process = _process_of(router, "w1", "chat-1")
    second_process = _process_of(router, "w2", "chat-2")
    gateway = _gateway(None)
    later = _Later()
    on_death, _cancel = triggers._death_listener(gateway, schedule=later)

    on_death(first_process, _death(expected=False))
    on_death(second_process, _death(expected=False))

    first, second = later.handles
    assert first.cancelled and not second.cancelled
    second.callback()
    await async_wait_until(lambda: passes == [(gateway, {"chat-1", "chat-2"})])
    await async_wait_until(lambda: not gateway._background_tasks)
    assert passes == [(gateway, {"chat-1", "chat-2"})]


@pytest.mark.asyncio
async def test_the_cancel_drops_a_pass_that_has_not_started(monkeypatch):
    router, _passes = _recorded_passes(monkeypatch)
    process = _process_of(router, "w1", "chat-1")
    later = _Later()
    on_death, cancel = triggers._death_listener(_gateway(None), schedule=later)
    on_death(process, _death(expected=False))

    cancel()

    assert later.live() == []
