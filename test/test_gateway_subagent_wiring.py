"""The sub-agent completion consumer, pinned through ``on_done`` as it is wired.

``_init_subagents`` builds the ``SubagentManager`` and hands it ``_subagent_done``
as ``on_done``: the one consumer every terminal path of a sub-agent reports
through. It resolves the parent's tab (loading a restored tab's window first),
broadcasts the member's "done" frame on that tab, composes the completion, folds
a wave member into its digest, and routes the result to the tab, the parent's
channel session, its cron session, or the notification bell.

These tests drive that consumer through the real ``on_done`` with every
collaborator replaced, and pin what decides the route before any of it runs:
which slot the completion lands in, which slot name its frames carry, and the
records that must route nothing. :class:`_Done` is the harness the sibling
``test_gateway_subagent_*.py`` and ``test_gateway_runtime_charge.py`` files
share.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock

import pytest

from kiro_crew import runtime_death
from kiro_crew.acp.liveness import ToolCallState
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard.chat_runner import _STARTED_QUEUE_IDS, _STARTED_TURN_CONSUMPTION
from kiro_crew.dashboard.handlers import messaging as messaging_handlers
from kiro_crew.slack import gateway as gw_mod
from kiro_crew.subagent import HostSpawnDecision, SubagentInfo

#: Every wait in these tests is on a condition; this is only the lost-run guard.
_LOST_RUN_SECS = 30.0


class _Slot:
    """A dashboard tab with exactly the state the completion consumer reads."""

    def __init__(self, key: str = "main") -> None:
        self.key = key
        self.window_pending = False
        self.task: Any = None
        self.running = False
        self._pending_synthesis = False
        self._synthesis_armers: set[str] = set()
        self._subagents_inline_collected: set[str] = set()
        self._subagent_deliveries_inflight = 0
        self._synthesis_completion_turns = 0
        #: Every completion ever queued, in order; ``_queue`` is what is still waiting.
        self.queued: list[tuple[str, str, Any]] = []
        self._queue: list[dict[str, Any]] = []
        self.owed: list[tuple[str, list[Any]]] = []
        # The admission state ``idle_slot_admits_drain`` reads, all open.
        self._lock = asyncio.Lock()
        self._turn_admission_reserved = False
        self.is_closing = False
        self._last_turn_auth_required = False
        self._stopping = False
        self._stop_state = "idle"

    def queue_append(self, text: str, *, kind: str = "", meta: Any = None) -> str:
        self.queued.append((text, kind, meta))
        queue_id = f"q{len(self.queued)}"
        self._queue.append({"id": queue_id, "content": text, "kind": kind})
        return queue_id

    def note_pending_subagent_delivery(self, content: str, deliveries: list[Any]) -> None:
        self.owed.append((content, list(deliveries)))


class _Tasks(set):  # type: ignore[type-arg]
    """``dashboard_state._background_tasks``, remembering every task added to it."""

    def __init__(self) -> None:
        super().__init__()
        self.added: list[Any] = []

    def add(self, task: Any) -> None:
        self.added.append(task)
        super().add(task)


class _Done:
    """One gateway whose ``on_done`` is captured, with its effects recorded.

    The parent ``dashboard:main`` has the tab ``main``; every other key has none
    unless a test says so. ``subagent_event_slot`` is replaced by ``evt:<key>`` so
    a frame's slot shows which of the two names it was given.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[Any] = []
        self.chats: list[tuple[Any, str, dict[str, Any]]] = []
        #: For each turn, whether the tab recorded that very turn as its task.
        self.turn_is_slot_task: list[bool] = []
        self.chat_error: BaseException | None = None
        self.stream_results: list[Any] = ["parent reply"]
        self.streamed_clients: list[Any] = []
        self.bound_slot: Any = None
        #: Answers for the parent's bound tab, used up first, one per lookup.
        self.bound_slots: list[Any] = []
        self.tabs: dict[str, str] = {"dashboard:main": "main"}
        #: The tabs the queue drain was asked to start a turn on, in order.
        self.drains: list[Any] = []
        #: Makes the drain refuse, as it does during shutdown or memory preparation.
        self.drain_refuses = False

        self.client = MagicMock(name="client")
        self.clients: list[Any] = [self.client]
        #: Whether the parent's session is live, and the ``is_new`` a claim
        #: answers: ``True`` is a session the claim started, the parent having ended.
        self.parent_live = True
        self.claim_is_new = False
        sessions = MagicMock(name="sessions")
        sessions.has_session = MagicMock(side_effect=lambda _key: self.parent_live)
        sessions.get_or_create = AsyncMock(side_effect=self._get_or_create)
        sessions.reset = AsyncMock(side_effect=self._reset)
        sessions.cancel_current = AsyncMock(
            side_effect=lambda key, **_kw: self.calls.append(("cancel", key))
        )
        sessions.release = MagicMock(
            side_effect=lambda key, **_kw: self.calls.append(("release", key))
        )
        sessions.get_thread = MagicMock(return_value=None)
        sessions.get_channel = MagicMock(return_value=None)
        self.sessions = sessions

        state = MagicMock(name="dashboard_state")
        state._background_tasks = _Tasks()
        #: The dashboard's slot registry by key: each ``tab()``, and each tab
        #: the parent's binding resolved to.
        self.registry: dict[str, Any] = {}
        state.get_slot = MagicMock(side_effect=lambda name: self.registry.get(name))
        self.state = state

        mgr = MagicMock(name="subagent_mgr")
        mgr.running = []
        mgr.running_agents_for = MagicMock(return_value=[])
        mgr.has_in_memory_pending_work_for = MagicMock(return_value=False)
        mgr.batch_reports_in_flight = MagicMock(return_value=False)
        mgr.wave_has_live_nested_spawns = MagicMock(return_value=False)
        mgr.published_queued_depths = MagicMock(return_value={})
        mgr.running_count = 0
        self.mgr = mgr
        self.manager_kwargs: dict[str, Any] = {}
        #: ``(kwargs, gate)`` for each ``_interactive_approval`` the wiring builds.
        self.approvals: list[tuple[dict[str, Any], AsyncMock]] = []

        def _approval(_orch: Any, source: str, **kwargs: Any) -> AsyncMock:
            gate = AsyncMock(name=f"{source} approval", return_value=True)
            self.approvals.append((kwargs, gate))
            return gate

        def _manager(**kwargs: Any) -> MagicMock:
            self.manager_kwargs = kwargs
            return mgr

        monkeypatch.setattr(gw_mod, "SubagentManager", _manager)
        monkeypatch.setattr(gw_mod.GatewayOrchestrator, "_interactive_approval", _approval)
        monkeypatch.setattr(gw_mod, "subagent_event_slot", lambda key: f"evt:{key}")
        monkeypatch.setattr(gw_mod, "dashboard_slot_key", lambda key: self.tabs.get(key, ""))
        monkeypatch.setattr(messaging_handlers, "_slot_for_parent", self._slot_for_parent)
        monkeypatch.setattr(gw_mod, "load_window_off_loop", AsyncMock(side_effect=self._load))
        monkeypatch.setattr(gw_mod, "_start_next_queued_turn", self._drain_queue)
        monkeypatch.setattr(gw_mod, "_subagent_batch_pending", AsyncMock(return_value=True))
        monkeypatch.setattr(gw_mod, "_subagent_queued_count", AsyncMock(return_value=0))
        monkeypatch.setattr(gw_mod, "session_store_for_turn", AsyncMock(return_value="STORE"))
        monkeypatch.setattr(gw_mod, "run_in_embed_pool", AsyncMock(side_effect=self._build_message))
        monkeypatch.setattr(gw_mod, "stream_and_collect", self._stream)
        monkeypatch.setattr(gw_mod, "redact_credentials", self._redact_credentials)
        monkeypatch.setattr(gw_mod, "redact_exfiltration_urls", self._redact_urls)
        monkeypatch.setattr(runtime_death, "caused_by_this_session", lambda _client: True)

        orch = gw_mod.GatewayOrchestrator(
            KiroCrewConfig(),
            no_crons=True,
            no_open=True,
            credentials={gw_mod.CRED_OWNER_ID: "U_OWNER"},
        )
        orch.sessions = sessions
        orch.ctx_builder = MagicMock(name="ctx_builder")
        orch.dashboard_state = state
        orch.conv_log = None
        orch.slack = None
        orch.cron_svc = MagicMock(name="cron_svc")
        orch.cron_svc.get_job.return_value = None
        orch._deliver_cron_response = AsyncMock()
        orch._cron_job_is_silent = MagicMock(return_value=False)
        self.orch = orch
        orch._init_subagents()
        self.on_done = self.manager_kwargs["on_done"]

    # ── collaborators ────────────────────────────────────────────────────────

    async def _get_or_create(self, key: str, **_kw: Any) -> tuple[Any, bool, bool]:
        self.calls.append(("acquire", key))
        client = self.clients.pop(0) if len(self.clients) > 1 else self.clients[0]
        return client, self.claim_is_new, False

    def _slot_for_parent(self, _state: Any, _key: str) -> Any:
        slot = self.bound_slots.pop(0) if self.bound_slots else self.bound_slot
        if slot is not None:
            # The bound tab is the one the registry now holds under its key.
            self.registry[slot.key] = slot
        return slot

    async def _reset(self, key: str, **_kw: Any) -> bool:
        """An idle session's reset: recorded, and it happened."""
        self.calls.append(("reset", key))
        return True

    async def _load(self, slot: Any) -> None:
        self.calls.append(("load", slot.key))

    async def _run_chat(self, _state: Any, slot: Any, text: str, **kwargs: Any) -> None:
        self.chats.append((slot, text, kwargs))
        self.turn_is_slot_task.append(slot.task is asyncio.current_task())
        if self.chat_error is not None:
            raise self.chat_error

    async def _drain_queue(self, state: Any, slot: Any) -> bool:
        """``_start_next_queued_turn``: start the queue's head as the tab's turn."""
        self.drains.append(slot)
        if self.drain_refuses or not slot._queue:
            return False
        head = slot._queue.pop(0)
        started = _STARTED_QUEUE_IDS.get()
        if started is not None:
            started.append(head["id"])
        kwargs: dict[str, Any] = {"_turn_actor": "subagent"}
        # As the drain does: a row that owes a delivery gets a consumption hook,
        # whose per-turn cell it hands the route beside the started id.
        if any(content == head["content"] and owed for content, owed in slot.owed):
            consumed = [False]

            def _note_consumed(value: bool = True) -> None:
                consumed[0] = value

            kwargs["_on_consumed"] = _note_consumed
            cells = _STARTED_TURN_CONSUMPTION.get()
            if cells is not None:
                cells[head["id"]] = consumed
        task = asyncio.create_task(self._run_chat(state, slot, head["content"], **kwargs))
        slot.task = task
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)

        def _clear(t: Any) -> None:
            if slot.task is t:
                slot.task = None

        task.add_done_callback(_clear)
        return True

    async def _build_message(self, fn: Any, *args: Any, **kwargs: Any) -> tuple[str, None]:
        self.calls.append(("build", args, kwargs))
        return f"built:{args[0]}", None

    async def _stream(self, client: Any, msg: str, **_kw: Any) -> Any:
        self.streamed_clients.append(client)
        self.calls.append(("stream", msg))
        result = (
            self.stream_results.pop(0) if len(self.stream_results) > 1 else (self.stream_results[0])
        )
        if isinstance(result, BaseException):
            raise result
        return result

    @staticmethod
    def _redact_credentials(text: str) -> tuple[str, int]:
        return text.replace("SECRET", "[R]"), 0

    @staticmethod
    def _redact_urls(text: str) -> tuple[str, int]:
        return text.replace("EXFIL", "[U]"), 0

    # ── driving ──────────────────────────────────────────────────────────────

    def tab(self, key: str = "main") -> _Slot:
        """A tab the folded slot name resolves to."""
        slot = _Slot(key)
        self.registry[key] = slot
        return slot

    async def done(self, info: SubagentInfo) -> None:
        await asyncio.wait_for(self.on_done(info), _LOST_RUN_SECS)

    async def drain(self) -> None:
        """Run every turn the consumer dispatched to completion."""
        pending = [t for t in self.state._background_tasks if not t.done()]
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), _LOST_RUN_SECS)

    def frames(self, kind: str) -> list[dict[str, Any]]:
        return [c.args[1] for c in self.state.broadcast_ws.call_args_list if c.args[0] == kind]

    def notices(self) -> list[tuple[Any, ...]]:
        return [(c.args, c.kwargs) for c in self.state.notify.call_args_list]


def make_info(
    agent_id: str = "a1",
    *,
    parent: str = "dashboard:main",
    task: str = "do the thing",
    result: str = "the result",
    error: str = "",
    batch_id: str = "",
    batch_total: int = 0,
) -> SubagentInfo:
    info = SubagentInfo(
        id=agent_id,
        task=task,
        parent_session_key=parent,
        batch_id=batch_id,
        batch_total=batch_total,
    )
    info.done = True
    info.result = result
    info.error = error
    info.elapsed = 12.0
    info.credits = 0.25
    info.tool_count = 1
    return info


def harness(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Done]:
    """The ``done`` fixture's body, for the sibling files' own ``done`` fixtures."""
    runtime_death._reset_for_tests()
    yield _Done(monkeypatch)
    runtime_death._reset_for_tests()


@pytest.fixture
def done(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Done]:
    yield from harness(monkeypatch)


async def _until(predicate: Callable[[], bool], what: str) -> None:
    """Yield to the loop until *predicate* holds; fail naming *what* if it never does."""
    for _ in range(10_000):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError(f"never reached: {what}")


class _RecordingAsyncio:
    """The facade's ``asyncio`` with ``sleep`` and ``wait_for`` recorded.

    ``timeouts`` is how many ``wait_for`` calls end in ``TimeoutError`` before
    one runs its awaitable.
    """

    def __init__(self, calls: list[Any]) -> None:
        self._calls = calls
        self.timeouts = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)

    async def sleep(self, delay: float, *_args: Any) -> None:
        self._calls.append(("sleep", delay))

    async def wait_for(self, awaitable: Any, timeout: float | None) -> Any:
        self._calls.append(("wait_for", timeout))
        if self.timeouts:
            self.timeouts -= 1
            awaitable.close()
            raise asyncio.TimeoutError
        return await awaitable


def recording_clock(done: _Done, monkeypatch: pytest.MonkeyPatch) -> _RecordingAsyncio:
    """Install a :class:`_RecordingAsyncio` as the facade's ``asyncio`` for *done*."""
    recording = _RecordingAsyncio(done.calls)
    monkeypatch.setattr(gw_mod, "asyncio", recording)
    return recording


# ── the parent's tab ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_done_frame_names_the_tab_the_completion_resolved(done: _Done) -> None:
    done.tab("main")

    await done.done(make_info())
    await done.drain()

    statuses = done.frames("subagent_status")
    assert [(f["id"], f["event"], f["slot"]) for f in statuses] == [("a1", "done", "main")]


@pytest.mark.asyncio
async def test_a_parent_with_no_tab_names_its_event_slot(done: _Done) -> None:
    await done.done(make_info(parent="subagent:p1"))

    statuses = done.frames("subagent_status")
    assert [(f["event"], f["slot"]) for f in statuses] == [("done", "evt:subagent:p1")]


@pytest.mark.asyncio
async def test_the_tab_bound_to_the_parent_wins_over_the_folded_name(done: _Done) -> None:
    folded = done.tab("main")
    bound = _Slot("channel-born")
    done.bound_slot = bound

    await done.done(make_info())
    await done.drain()

    assert [slot for slot, _text, _kw in done.chats] == [bound]
    assert folded.task is None
    assert done.frames("subagent_status")[0]["slot"] == "channel-born"


@pytest.mark.asyncio
async def test_a_restored_tab_loads_its_window_before_the_completion_lands(
    done: _Done,
) -> None:
    restored = _Slot("main")
    restored.window_pending = True
    loaded = _Slot("main")
    done.bound_slots = [restored, loaded]

    await done.done(make_info())
    await done.drain()

    assert ("load", "main") in done.calls
    assert [slot for slot, _text, _kw in done.chats] == [loaded]
    assert restored.task is None


@pytest.mark.asyncio
async def test_a_restored_tab_whose_window_cannot_be_read_takes_the_parents_own_route(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    restored = _Slot("main")
    restored.window_pending = True
    done.bound_slot = restored
    monkeypatch.setattr(
        gw_mod, "load_window_off_loop", AsyncMock(side_effect=PermissionError(13, "in use"))
    )
    own_route = AsyncMock(name="_inject_subagent_into_channel_parent")
    monkeypatch.setattr(done.orch, "_inject_subagent_into_channel_parent", own_route)

    await done.done(make_info())
    await done.drain()

    own_route.assert_awaited_once()
    assert own_route.await_args.kwargs["parent_key"] == "dashboard:main"
    assert done.chats == [] and restored.queued == [] and restored.task is None
    statuses = done.frames("subagent_status")
    assert [(f["event"], f["slot"]) for f in statuses] == [("done", "evt:dashboard:main")]


# ── records that route nothing ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_flush_only_record_with_no_wave_routes_nothing(done: _Done) -> None:
    slot = done.tab("main")
    info = make_info(result="")
    info._digest_flush_only = True

    await done.done(info)
    await done.drain()

    assert done.frames("subagent_status") == []
    assert done.chats == [] and slot.queued == [] and slot.task is None
    assert done.notices() == []
    assert not any(c[0] == "acquire" for c in done.calls)


@pytest.mark.asyncio
async def test_the_manager_gets_the_consumer_and_holds_queue_dispatch(done: _Done) -> None:
    assert asyncio.iscoroutinefunction(done.on_done)
    assert done.manager_kwargs["defer_queue_dispatch"] is True
    done.sessions.set_child_teardown_handler.assert_called_once_with(done.mgr)
    done.mgr.start_reaper.assert_called_once_with()


# ── the manager's other callbacks ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_yolo_is_read_from_the_safety_override_at_call_time(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    active = MagicMock(is_active=MagicMock(return_value=True))
    monkeypatch.setattr(gw_mod, "safety_override", lambda: active)

    assert done.manager_kwargs["is_yolo"]() is True
    active.is_active.assert_called_once_with()


@pytest.mark.asyncio
async def test_a_spawn_request_resolves_the_slot_its_parent_answers_to(done: _Done) -> None:
    ((spawn_kwargs, _spawn_gate),) = done.approvals
    resolve = spawn_kwargs["slot_resolver"]
    assert spawn_kwargs == {
        "slot_resolver": resolve,
        "raise_when_unreachable": True,
        "on_host_decision": ANY,
    }
    done.mgr.get = MagicMock(
        side_effect=lambda agent_id: make_info(agent_id) if agent_id == "a9" else None
    )

    assert resolve("spawn:a9") == "evt:dashboard:main"
    assert resolve("spawn:gone") == ""
    assert [c.args for c in done.mgr.get.call_args_list] == [("a9",), ("gone",)]


@pytest.mark.asyncio
async def test_a_child_tool_prompt_the_gate_answered_with_nobody_asked_returns_a_host_decision(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    approve = done.manager_kwargs["on_tool_approval"]
    event = MagicMock(request_id=1)
    assert await approve(event, "dashboard:main") is True, "a person answered"
    (spawn_kwargs, _spawn_gate), (tool_kwargs, tool_gate) = done.approvals
    assert tool_kwargs == {"slot_resolver": spawn_kwargs["slot_resolver"], "on_host_decision": ANY}
    tool_gate.assert_awaited_once_with(event, "dashboard:main")

    def _alone(_orch: Any, _source: str, **kwargs: Any) -> Callable[..., Any]:
        async def _expired(event: Any, _parent: str = "") -> bool:
            kwargs["on_host_decision"](event.request_id, "approval_timeout")
            return False

        return _expired

    monkeypatch.setattr(gw_mod.GatewayOrchestrator, "_interactive_approval", _alone)
    answer = await approve(event, "dashboard:main")
    assert isinstance(answer, HostSpawnDecision)
    assert answer == (False, "approval_timeout")


@pytest.mark.asyncio
async def test_a_spawn_the_gate_answered_with_nobody_asked_returns_a_host_decision(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gw_mod, "deliver_spawn_approval", AsyncMock(return_value=None))
    approve = done.manager_kwargs["on_spawn_approval"]
    spawn_kwargs, spawn_gate = done.approvals[0]

    async def _expired(event: Any, _parent: str = "") -> bool:
        spawn_kwargs["on_host_decision"](event.request_id, "approval_timeout")
        return False

    spawn_gate.side_effect = _expired
    answer = await approve("spawn:a1", "run it", "dashboard:main")
    assert isinstance(answer, HostSpawnDecision)
    assert answer == (False, "approval_timeout")
    spawn_gate.side_effect = None
    assert await approve("spawn:a1", "run it", "dashboard:main") is True, "a person answered"


@pytest.mark.asyncio
async def test_a_spawn_approval_asks_the_channel_seam_before_the_gate(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers: list[Any] = [False, None]
    asked: list[tuple[str, str, str]] = []

    async def _seam(request_id: str, description: str, parent: str) -> Any:
        asked.append((request_id, description, parent))
        return answers.pop(0)

    monkeypatch.setattr(gw_mod, "deliver_spawn_approval", _seam)
    approve = done.manager_kwargs["on_spawn_approval"]
    _kwargs, spawn_gate = done.approvals[0]

    assert await approve("spawn:a1", "run it", "telegram:9") is False
    spawn_gate.assert_not_awaited()
    assert await approve("spawn:a2", "run that", "dashboard:main") is True
    assert asked == [
        ("spawn:a1", "run it", "telegram:9"),
        ("spawn:a2", "run that", "dashboard:main"),
    ]
    (event, parent), _kw = spawn_gate.await_args
    assert (event.kind, event.request_id, event.title, parent) == (
        "permission_request",
        "spawn:a2",
        "run that",
        "dashboard:main",
    )


@pytest.mark.asyncio
async def test_an_event_without_a_dashboard_is_dropped(done: _Done) -> None:
    done.orch.dashboard_state = None

    await done.manager_kwargs["on_event"]("subagent_spawn", make_info(), {})

    done.state.broadcast_ws.assert_not_called()


@pytest.mark.asyncio
async def test_an_event_frame_carries_the_wave_and_the_tab_queued_depth(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    on_event = done.manager_kwargs["on_event"]

    placed: list[str] = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.computer_use_live_runs.run_started",
        lambda _state, info: placed.append(info.id),
    )

    await on_event("subagent_spawn", make_info(batch_id="w1", batch_total=2), {"x": 1})
    # The live view of the run stands under the row that is the chat's newest one now.
    assert placed == ["a1"]
    await on_event("subagent_queued", make_info(), {"queued": "unknown"})

    assert done.frames("subagent_spawn") == [
        {"id": "a1", "slot": "evt:dashboard:main", "batch_id": "w1", "x": 1}
    ]
    assert done.frames("subagent_queued") == [
        {"id": "a1", "slot": "evt:dashboard:main", "queued": "unknown"}
    ]


@pytest.mark.asyncio
async def test_a_failed_injection_notice_lands_on_the_loaded_tab_and_queues_its_failure(
    done: _Done,
) -> None:
    restored = _Slot("evt:dashboard:main")
    restored.window_pending = True
    loaded = MagicMock(name="loaded tab", _pending_subagent_failures=[])
    tabs = iter([restored, loaded])
    done.state.get_slot = MagicMock(side_effect=lambda _name: next(tabs))
    info = make_info()

    await done.manager_kwargs["on_event"](
        "subagent_injection_failed",
        info,
        {"error": "boom SECRET", "failure_msg": "report EXFIL"},
    )

    assert ("load", "evt:dashboard:main") in done.calls
    loaded.append.assert_called_once()
    assert "Error: boom [R]" in loaded.append.call_args.args[1]
    assert loaded._pending_subagent_failures == ["report [U]"]
    (content, deliveries), _kw = loaded.note_pending_subagent_delivery.call_args
    assert content == "report [U]" and [d.agent_id for d in deliveries] == ["a1"]
    done.state.push_slots_update.assert_called_once_with()
    assert len(done.frames("subagent_injection_failed")) == 1


@pytest.mark.asyncio
async def test_a_failed_digest_notice_owes_its_held_members_to_the_drain(done: _Done) -> None:
    from kiro_crew.subagent import SubagentDelivery

    tab = MagicMock(name="tab", window_pending=False, _pending_subagent_failures=[])
    done.state.get_slot = MagicMock(return_value=tab)
    held = [SubagentDelivery("h1", 1.0, 0.0), SubagentDelivery("h2", 2.0, 0.0)]

    await done.manager_kwargs["on_event"](
        "subagent_injection_failed",
        make_info(),
        {"error": "boom", "failure_msg": "report", "held_deliveries": held},
    )

    (content, deliveries), _kw = tab.note_pending_subagent_delivery.call_args
    assert content == "report" and [d.agent_id for d in deliveries] == ["a1", "h1", "h2"]
    assert "held in the same wave digest: `h1`, `h2`" in tab.append.call_args.args[1]
    # Delivery records are the ledger's, not the UI frame's.
    assert done.frames("subagent_injection_failed") == [
        {"id": "a1", "slot": "evt:dashboard:main", "error": "boom", "failure_msg": "report"}
    ]


@pytest.mark.asyncio
async def test_a_failed_injection_card_cuts_its_task_between_words(done: _Done) -> None:
    # At 100 characters a plain cut leaves ``.../pull/4316``: another, real link.
    pr = "https://github.com/kirodotdev/KiroCrew/pull/43162"
    task = f"You are a REPAIR subagent for one review finding on {pr}. Fix it and push."
    tab = MagicMock(name="tab", window_pending=False, _pending_subagent_failures=[])
    done.state.get_slot = MagicMock(return_value=tab)

    await done.manager_kwargs["on_event"](
        "subagent_injection_failed", make_info(task=task), {"error": "boom", "failure_msg": "m"}
    )

    card = tab.append.call_args.args[1]
    assert "Task: You are a REPAIR subagent for one review finding on …\n" in card


@pytest.mark.asyncio
async def test_a_failed_injection_card_omits_credits_and_elapsed(done: _Done) -> None:
    """The card is a delivery alert: the completion it reports may already be in
    the transcript, so a figure on it could count the run twice."""
    from kiro_crew.constants import SUBAGENT_COMPLETION_META_KEY

    tab = MagicMock(name="tab", window_pending=False, _pending_subagent_failures=[])
    done.state.get_slot = MagicMock(return_value=tab)

    await done.manager_kwargs["on_event"](
        "subagent_injection_failed",
        make_info(),
        {"error": "boom", "failure_msg": "m"},
    )

    tab.append.assert_called_once()
    meta = tab.append.call_args.kwargs["meta"][SUBAGENT_COMPLETION_META_KEY]
    assert "credits" not in meta and "elapsed" not in meta


@pytest.mark.asyncio
async def test_a_failed_injection_notice_whose_tab_cannot_be_read_still_reaches_the_ui(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    restored = MagicMock(name="restored tab", window_pending=True, _pending_subagent_failures=[])
    done.state.get_slot = MagicMock(return_value=restored)
    monkeypatch.setattr(
        gw_mod, "load_window_off_loop", AsyncMock(side_effect=PermissionError(13, "in use"))
    )

    await done.manager_kwargs["on_event"](
        "subagent_injection_failed",
        make_info(),
        {"error": "boom", "failure_msg": "report"},
    )

    restored.append.assert_not_called()
    assert restored._pending_subagent_failures == []
    assert done.frames("subagent_injection_failed") == [
        {"id": "a1", "slot": "evt:dashboard:main", "error": "boom", "failure_msg": "report"}
    ]


@pytest.mark.asyncio
async def test_a_stalled_child_kicks_the_parents_parked_queue(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    drain = AsyncMock()
    monkeypatch.setattr(gw_mod, "drain_idle_parent_queue_for_stall", drain)

    await done.manager_kwargs["on_event"]("subagent_stalled", make_info(), {"stalled": True})
    await done.drain()

    drain.assert_awaited_once_with(done.state, "dashboard:main")
    assert len(done.frames("subagent_stalled")) == 1


@pytest.mark.asyncio
async def test_an_orphan_notice_without_a_tab_falls_through_to_the_owner_dm(done: _Done) -> None:
    notify = done.manager_kwargs["on_orphan_notify"]

    assert await notify("subagent:p1", "orphaned") is False
    assert await notify("dashboard:main", "orphaned") is False


@pytest.mark.asyncio
async def test_an_orphan_notice_loads_a_restored_tab_first(done: _Done) -> None:
    restored = _Slot("main")
    restored.window_pending = True
    loaded = MagicMock(name="loaded tab", _pending_subagent_failures=[])
    tabs = iter([restored, loaded])
    done.state.get_slot = MagicMock(side_effect=lambda _name: next(tabs))

    assert await done.manager_kwargs["on_orphan_notify"]("dashboard:main", "lost SECRET") is True

    assert ("load", "main") in done.calls
    assert loaded._pending_subagent_failures == ["lost [R]"]


@pytest.mark.asyncio
async def test_an_undrained_orphan_notice_announced_again_is_not_shown_twice(done: _Done) -> None:
    shown = {
        "role": "assistant",
        "content": "cut off [R]",
        "meta": {"subagentCompletion": {"agentId": "a1"}, "mid": "m1"},
    }
    tab = MagicMock(name="tab", window_pending=False, messages=[shown])
    tab._pending_subagent_failures = []
    done.state.get_slot = MagicMock(return_value=tab)
    notify = done.manager_kwargs["on_orphan_notify"]

    assert await notify("dashboard:main", "cut off SECRET", {"agentId": "a1"}) is True
    tab.append.assert_not_called()
    assert tab._pending_subagent_failures == ["cut off [R]"]

    assert await notify("dashboard:main", "cut off SECRET", {"agentId": "a2"}) is True
    tab.append.assert_called_once()
    assert tab.append.call_args.args[1] == "cut off [R]"


@pytest.mark.asyncio
async def test_an_orphan_notice_whose_tab_cannot_be_read_falls_through_to_the_owner_dm(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    restored = MagicMock(name="restored tab", window_pending=True, _pending_subagent_failures=[])
    done.state.get_slot = MagicMock(return_value=restored)
    monkeypatch.setattr(gw_mod, "load_window_off_loop", AsyncMock(side_effect=OSError("disk gone")))

    assert await done.manager_kwargs["on_orphan_notify"]("dashboard:main", "lost") is False

    restored.append.assert_not_called()
    assert restored._pending_subagent_failures == []


@pytest.mark.asyncio
async def test_an_orphan_dm_that_reaches_no_surface_reports_it(done: _Done) -> None:
    done.state.notify = MagicMock(side_effect=RuntimeError("bell down"))

    assert await done.manager_kwargs["on_orphan_dm"]("orphaned SECRET") is False
    done.state.notify.assert_called_once_with(
        "subagent", "Sub-agent orphaned by restart", "orphaned [R]"
    )


@pytest.mark.asyncio
async def test_an_agent_only_notice_reaches_the_agent_and_adds_no_row(done: _Done) -> None:
    tab = MagicMock(name="tab", window_pending=False, messages=[])
    tab._pending_subagent_failures = []
    done.state.get_slot = MagicMock(return_value=tab)
    notify = done.manager_kwargs["on_orphan_notify"]

    assert await notify("dashboard:main", "resumed SECRET", None, visible=False) is True
    tab.append.assert_not_called()
    assert tab._pending_subagent_failures == ["resumed [R]"]


# ── health notices ───────────────────────────────────────────────────────────


def _health_tab(
    done: _Done, monkeypatch: pytest.MonkeyPatch, *, takes: bool = True, paused: bool = False
) -> MagicMock:
    """An idle tab bound to the parent; *takes* is whether the queue drain starts the notice."""
    from kiro_crew import crew_pause
    from kiro_crew.dashboard import session_control, session_deliver

    slot = MagicMock(name="tab", key="main", executor="local", window_pending=False)
    slot.linked_session_key = ""
    slot.running = False
    slot._queue = []

    def _append(text: str, *, kind: str = "", meta: Any = None) -> str:
        slot._queue.append({"id": "h1", "content": text, "kind": kind, "meta": meta})
        return "h1"

    def _remove(queue_id: str) -> str | None:
        kept = [item for item in slot._queue if item["id"] != queue_id]
        gone = len(kept) != len(slot._queue)
        slot._queue[:] = kept
        return "removed" if gone else None

    async def _drain(_state: Any, drained: Any, ids_before: set[str]) -> bool:
        assert drained is slot and ids_before == set()
        if takes:
            slot._queue.clear()  # the drain consumed the head and started its turn
        return takes

    slot.queue_append = MagicMock(side_effect=_append)
    slot.queue_remove_by_id = MagicMock(side_effect=_remove)
    monkeypatch.setattr(session_deliver, "drain_behind_waiting", _drain)
    monkeypatch.setattr(session_control, "containment_meta", lambda _state, _slot: {"fence": 1})
    monkeypatch.setattr(crew_pause, "holds_slot", lambda _slot: paused)
    done.bound_slot = slot
    return slot


def _running_child(parent: str = "dashboard:main") -> SubagentInfo:
    """A running child flagged stalled outside any tool call: the fact a notice states."""
    info = make_info(parent=parent)
    info.done = False
    info.stalled = True
    return info


@pytest.mark.asyncio
async def test_a_health_notice_waits_for_the_turn_a_resume_owes_its_parent(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot = _health_tab(done, monkeypatch)
    monkeypatch.setattr("kiro_crew.crew_pause.resume_owes", lambda s: s is slot)

    took = await done.manager_kwargs["on_health_notice"](
        _running_child(), "stuck", reason="stalled"
    )

    assert took is False
    slot.queue_append.assert_not_called()


@pytest.mark.asyncio
async def test_a_health_notice_starts_an_idle_parents_turn_through_the_queue_drain(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot = _health_tab(done, monkeypatch)

    took = await done.manager_kwargs["on_health_notice"](
        _running_child(), "stuck SECRET", reason="stalled"
    )

    assert took is True
    slot.queue_append.assert_called_once_with(
        "stuck [R]",
        kind="subagent_health_prompt",
        # The admission stamp, injected text, no commands or `$skill` expansions (an
        # automatic prompt), and the fact the drain rechecks before it starts.
        meta={
            "fence": 1,
            "textInjected": True,
            "commands_off": True,
            "expansions_off": True,
            "subagentHealth": {"id": "a1", "reason": "stalled"},
        },
    )
    slot.queue_remove_by_id.assert_not_called()


def test_a_health_notice_turn_is_attributed_to_the_runtime() -> None:
    from kiro_crew.dashboard.chat_turn.steer_queue import _actor_for_queue_items

    assert _actor_for_queue_items([{"kind": "subagent_health_prompt"}]) == "autonudge"


@pytest.mark.parametrize(
    "why", ["running", "queued", "paused", "stopped", "stale", "in_tool", "finished", "refused"]
)
@pytest.mark.asyncio
async def test_a_health_notice_is_never_left_waiting_in_a_parents_queue(
    done: _Done, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """A notice that waits can outlive the fact it states, so every such parent declines."""
    slot = _health_tab(done, monkeypatch, takes=why != "refused", paused=why == "paused")
    slot.running = why == "running"
    # A person's Stop holds the tab's sub-agent reports for its next turn.
    slot._reports_held = why == "stopped"
    if why == "queued":
        slot._queue.append({"id": "q0", "content": "an older message", "kind": ""})
    info = _running_child()
    info.done = why == "finished"
    info.stalled = why != "stale"  # "stale": the stalled run streamed again
    if why == "in_tool":  # waiting on its own tool call, which is not idle
        info._tool_tracker.dispatch(
            "call-1", ToolCallState(title="bash", command="sleep 840", is_shell=True)
        )

    took = await done.manager_kwargs["on_health_notice"](info, "stuck", reason="stalled")

    assert took is False
    # "refused": the drain would not start it (a closing tab, a Stop), so it is taken back.
    assert slot.queue_append.called is (why == "refused")
    assert [item["id"] for item in slot._queue] == (["q0"] if why == "queued" else [])
    # The drain publishes the slot with the notice still queued, so taking it back
    # publishes the empty queue; a notice that was never queued publishes nothing.
    assert done.state.push_slots_update.called is (why == "refused")


@pytest.mark.asyncio
async def test_a_health_notice_never_wakes_a_session_other_than_the_parents(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tab that shows the parent but runs on another session holds none of its context."""
    slot = _health_tab(done, monkeypatch)
    slot.key = "other"
    slot.linked_session_key = "dashboard:other"

    took = await done.manager_kwargs["on_health_notice"](
        _running_child(), "stuck", reason="stalled"
    )

    assert took is False
    slot.queue_append.assert_not_called()


@pytest.mark.parametrize(
    "parent", ["cron:nightly", "cron:nightly:run7", "slack:1700000000.000100", "subagent:p1"]
)
@pytest.mark.asyncio
async def test_a_health_notice_wakes_only_a_dashboard_parent(
    done: _Done, monkeypatch: pytest.MonkeyPatch, parent: str
) -> None:
    """Decided by the parent's origin, with or without a tab linked to its exact key: a
    scheduled job takes no turn outside its schedule."""
    slot = _health_tab(done, monkeypatch)
    slot.key = "linked-tab"
    slot.linked_session_key = parent
    done.tabs[parent] = "linked-tab"

    took = await done.manager_kwargs["on_health_notice"](
        _running_child(parent), "stuck", reason="stalled"
    )

    assert took is False
    slot.queue_append.assert_not_called()


@pytest.mark.asyncio
async def test_a_health_notice_for_a_dashboard_parent_with_no_tab_is_declined(
    done: _Done,
) -> None:
    done.tabs.clear()

    took = await done.manager_kwargs["on_health_notice"](
        _running_child(), "stuck", reason="stalled"
    )

    assert took is False
