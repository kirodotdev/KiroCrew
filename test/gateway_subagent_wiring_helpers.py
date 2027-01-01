"""The harness the ``test_gateway_subagent_*.py`` files share: the wired ``on_done``.

:class:`_Done` builds the gateway's sub-agent consumer with every collaborator
replaced; :func:`harness` is the body each file's own ``done`` fixture yields from.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import runtime_death
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard.chat_runner import _STARTED_QUEUE_IDS, _STARTED_TURN_CONSUMPTION
from kiro_crew.dashboard.handlers import messaging as messaging_handlers
from kiro_crew.slack import gateway as gw_mod
from kiro_crew.subagent import SubagentInfo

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
