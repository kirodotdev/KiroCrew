"""``GET /v1/crew/owner/bots/{slug}/health``.

Each row of the health state table over a real chat slot: what the read says, that the
stalled verdict is the dashboard's own, that only the owner reads it,
and that nothing looks at a chat while no turn runs in it.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import weakref
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from chat_agent_selection_helpers import _finished, _turn_state
from chat_test_helpers import drain_background_tasks
from guide_route_helpers import run_guide_app
from member_goals_helpers import ORDINARY, _seed, _slug
from test_app_session_bot_identity import PRIVATE_BOT, _add_bots

from kiro_crew import members as members_mod
from kiro_crew.acp import raw_sdk_tasks
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_provider_untracked import native_turn_running
from kiro_crew.acp.types import EVENT_THINKING_CHUNK, JsonRpcMessage
from kiro_crew.agent_sdk import background_tasks
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE
from kiro_crew.config.paths import data_home
from kiro_crew.dashboard import (
    chat_runner,
)
from kiro_crew.dashboard import crew_api_owner_bot_config as bot_config
from kiro_crew.dashboard import crew_api_owner_bot_health as health
from kiro_crew.dashboard import kas_workflow_triggers as kas_triggers
from kiro_crew.dashboard import (
    mate_thread_wakes,
)
from kiro_crew.dashboard import routes as routes_pkg
from kiro_crew.dashboard import (
    server,
    session_health,
    slot_queue_repository,
    slot_retention,
    workflow_inject,
)
from kiro_crew.dashboard.chat_handlers import SlotCloseError
from kiro_crew.dashboard.chat_utils import (
    TRANSIENT_NOTICE_META_KEY,
    TRANSIENT_NOTICE_RETRYING,
    TRANSIENT_NOTICE_THROTTLE_RETRYING,
)
from kiro_crew.dashboard.handlers import kas_workflows as kas_handlers
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.dashboard.state_parts import slot_directory
from kiro_crew.kas_workflows import router as kas_router
from kiro_crew.kas_workflows import wire
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.providers.base import LLMProvider
from kiro_crew.slack import events_queue
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout
from kiro_crew.workflows.registry import RunRegistry

PATH = "/v1/crew/owner/bots/{slug}/health"
KEY = members_mod.DM_SLOT_KEY_PREFIX + "scout"


class _Turn:
    """A turn's task that has not ended."""

    def done(self) -> bool:
        return False


def _alive(answer: bool | None | Exception) -> Any:
    """``is_provider_alive`` of a session manager; ``None`` when there is no session."""
    return AsyncMock(side_effect=[answer])


@pytest.fixture
def chat(monkeypatch) -> SimpleNamespace:
    monkeypatch.setattr(
        health, "_MONITOR", session_health.SessionHealthMonitor(include_log_scan=False)
    )
    slot = _ChatSlot(KEY)
    slot.mode, slot.agent = members_mod.DM_SLOT_MODE, ORDINARY
    sessions = SimpleNamespace(
        is_provider_alive=_alive(True),
        start_in_flight=lambda _key: False,
        get_provider=lambda _key: None,
        is_busy=lambda _key: False,
        has_open_replay_gap=lambda _key: False,
        is_compacting=lambda _key: False,
        has_queued=lambda _key: False,
    )
    state = SimpleNamespace(
        owner_id="",
        _slots={KEY: slot},
        sessions=sessions,
        subagents=_manager([]),
        conversation_log=SimpleNamespace(get_metadata_status=lambda _key: ({}, True)),
        pending_coordinator_approvals=lambda _key: [],
        workflow_service=SimpleNamespace(registry=RunRegistry()),
        _background_tasks=set(),
        unrestored_slot_keys=set(),
        restoring_open_slots=False,
        slot_list_rebuilding=False,
    )
    state.slot_exists = functools.partial(slot_directory.slot_exists, state)
    return SimpleNamespace(slot=slot, state=state)


def _run(slot: _ChatSlot, *, answered: bool = True) -> None:
    """Put a running turn on *slot*, whose engine has answered unless told otherwise."""
    slot.task = _Turn()  # type: ignore[assignment]
    handle = SimpleNamespace(
        first_event_due_since=None if answered else 12.0, is_turn_active=True, _ingress_seq=1
    )
    slot._acp_client = SimpleNamespace(_handle=handle)


def _waiting_for(chat) -> str:
    turn = health._turn(chat.state, chat.slot)
    assert turn is not None and turn["stalled"] is False
    return turn["waiting_for"]


# ── the state table ──────────────────────────────────────────────────────────


def test_an_idle_chat_has_no_turn(chat) -> None:
    assert health._turn(chat.state, chat.slot) is None


def test_a_turn_that_moves_waits_for_nothing(chat) -> None:
    _run(chat.slot)
    assert _waiting_for(chat) == "none"


def test_an_open_approval(chat) -> None:
    _run(chat.slot)
    chat.slot._approval_futures["r"] = SimpleNamespace(done=lambda: False)  # type: ignore[assignment]
    assert _waiting_for(chat) == "approval"


def test_a_question(chat) -> None:
    _run(chat.slot)
    chat.slot._question_pending = True
    assert _waiting_for(chat) == "question"


@pytest.mark.parametrize(
    ("notice", "said"),
    [(TRANSIENT_NOTICE_THROTTLE_RETRYING, "rate_limit"), (TRANSIENT_NOTICE_RETRYING, "retry")],
)
def test_a_retry_says_whether_a_rate_limit_caused_it(chat, notice, said) -> None:
    _run(chat.slot)
    chat.slot._transient_5xx_retries = 1
    chat.slot.append("error", "retrying", "msg msg-err", meta={TRANSIENT_NOTICE_META_KEY: notice})
    assert _waiting_for(chat) == said


@pytest.mark.parametrize(
    ("reason", "status", "said"),
    [("rate_limit", 429, "rate_limit"), ("", 429, "rate_limit"), ("server_error", 500, "retry")],
)
def test_the_engines_own_retry_is_a_wait_until_something_follows(chat, reason, status, said):
    from kiro_crew.dashboard.harness_notice_rows import notice_row

    _run(chat.slot, answered=False)
    content, meta = notice_row(
        raw_sdk_tasks.RetryNotice(attempt=1, max_retries=10, reason=reason, status=status)
    )
    stats = chat.slot._acp_client._handle.last_prompt_stats = SimpleNamespace(event_count=3)
    chat.slot.append("notice", content, "msg msg-info", meta=meta)
    assert _waiting_for(chat) == said
    assert _waiting_for(chat) == said  # nothing came since
    stats.event_count += 1  # the model thinks: an event, no row
    assert _waiting_for(chat) == "engine"
    chat.slot.append("assistant", "back", "msg msg-a")
    assert _waiting_for(chat) == "engine"


@pytest.mark.parametrize(
    ("notice", "said"),
    [("throttle_retrying", "rate_limit"), ("retrying", "retry")],
)
def test_the_gateways_retry_is_a_wait_until_the_turn_runs_again(chat, notice, said):
    from kiro_crew.dashboard import chat_utils

    _run(chat.slot)
    chat.slot._transient_5xx_retries = 1  # stays raised until the turn ends
    value = getattr(chat_utils, f"TRANSIENT_NOTICE_{notice.upper()}")
    chat.slot.append(
        "error", "retrying", "msg msg-err", meta={chat_utils.TRANSIENT_NOTICE_META_KEY: value}
    )
    chat.slot.append("inject", "again", "msg", meta={"injectKind": "user_replay"})
    stats = chat.slot._acp_client._handle.last_prompt_stats = SimpleNamespace(event_count=1)
    assert _waiting_for(chat) == said
    assert _waiting_for(chat) == said  # nothing came since
    stats.event_count += 1  # the re-send is answered with thinking: an event, no row
    assert _waiting_for(chat) == "none"
    chat.slot.append("assistant", "back", "msg msg-a")
    assert _waiting_for(chat) == "none"
    _run(chat.slot, answered=False)  # the next re-send is out, not answered yet
    assert _waiting_for(chat) == said


@pytest.mark.parametrize("transient", [0, 1])
@pytest.mark.parametrize("counter", [a for a, _ in session_health._RECOVERY_COUNTERS])
def test_an_old_rate_limit_is_not_the_cause_of_another_retry(chat, counter, transient) -> None:
    _run(chat.slot, answered=False)
    chat.slot._transient_5xx_retries = transient
    setattr(chat.slot, counter, 1)
    meta = {TRANSIENT_NOTICE_META_KEY: TRANSIENT_NOTICE_THROTTLE_RETRYING}
    chat.slot.append("error", "retrying", "msg msg-err", meta=meta)
    chat.slot.append("assistant", "back", "msg msg-a")  # that retry was answered
    own = counter == "_transient_5xx_retries"
    assert _waiting_for(chat) == ("rate_limit" if own else "retry")


@pytest.mark.parametrize(
    ("notice", "said"),
    [("throttle_resuming", "rate_limit"), ("resuming", "retry")],
)
def test_a_retry_after_the_turn_had_output_is_a_wait_too(chat, notice, said):
    from kiro_crew.dashboard import chat_utils

    _run(chat.slot)
    chat.slot.append("assistant", "half an answer", "msg msg-a")
    value = getattr(chat_utils, f"TRANSIENT_NOTICE_{notice.upper()}")
    # No retry counter: this path resumes the turn without raising it.
    chat.slot.append(
        "error", "resuming", "msg msg-err", meta={chat_utils.TRANSIENT_NOTICE_META_KEY: value}
    )
    stats = chat.slot._acp_client._handle.last_prompt_stats = SimpleNamespace(event_count=9)
    assert _waiting_for(chat) == said
    stats.event_count += 1  # the engine resumes
    assert _waiting_for(chat) == "none"


def test_an_engine_that_has_not_answered(chat) -> None:
    _run(chat.slot, answered=False)
    assert _waiting_for(chat) == "engine"
    chat.slot._acp_client = None  # still starting
    assert _waiting_for(chat) == "engine"


def test_an_engine_on_its_own_client_that_has_not_answered(chat) -> None:
    from kiro_crew.acp.client import AcpClient

    _run(chat.slot)
    client = AcpClient(acp_backend="claude")
    chat.slot._acp_client = client
    assert _waiting_for(chat) == "engine"  # not spawned yet
    client._spawned = True
    assert _waiting_for(chat) == "engine"  # spawned, nothing back
    client.last_prompt_stats.event_count = 1
    assert _waiting_for(chat) == "none"


def test_a_wait_for_workers(chat) -> None:
    _run(chat.slot)
    chat.slot._acp_client._handle._inflight_tool = SimpleNamespace(
        tool_name="wait", dispatch_ts=1.0
    )
    chat.state.subagents = SimpleNamespace(
        running=[SimpleNamespace(parent_session_key=f"dashboard:{KEY}")]
    )
    assert _waiting_for(chat) == "workers"


def test_a_wait_tool(chat) -> None:
    _run(chat.slot)
    chat.slot._wait_state = {"until": 1}
    assert _waiting_for(chat) == "timer"


def test_stalled_is_the_dashboards_verdict_at_its_threshold(chat, monkeypatch) -> None:
    now = [1000.0]
    clock = SimpleNamespace(monotonic=lambda: now[0], time=lambda: 50_000.0)
    monkeypatch.setattr(health, "time", clock)
    _run(chat.slot, answered=False)
    health._turn(chat.state, chat.slot)
    now[0] += session_health.STALL_AFTER_SECS - 1
    assert health._turn(chat.state, chat.slot)["stalled"] is False
    now[0] += 1
    turn = health._turn(chat.state, chat.slot)
    assert turn["stalled"] is True and turn["waiting_for"] == "engine"

    # A turn that waits for a person never is, however long it waits.
    chat.slot._question_pending = True
    assert health._turn(chat.state, chat.slot)["stalled"] is False


def test_a_retried_turn_that_then_stops_moving_is_stalled(chat, monkeypatch) -> None:
    now = [1000.0]
    clock = SimpleNamespace(monotonic=lambda: now[0], time=lambda: 50_000.0)
    monkeypatch.setattr(health, "time", clock)
    _run(chat.slot)
    chat.slot._transient_5xx_retries = 1  # stays raised until the turn ends
    assert health._turn(chat.state, chat.slot)["stalled"] is False
    now[0] += session_health.STALL_AFTER_SECS
    assert health._turn(chat.state, chat.slot)["stalled"] is True


def test_last_activity_is_when_the_turn_last_moved(chat, monkeypatch) -> None:
    mono, wall = [1000.0], [50_000.0]
    clock = SimpleNamespace(monotonic=lambda: mono[0], time=lambda: wall[0])
    monkeypatch.setattr(health, "time", clock)
    monkeypatch.setattr(_ChatSlot, "turn_started_wall", lambda _self: 49_900.0)
    _run(chat.slot)
    health._turn(chat.state, chat.slot)
    mono[0] += 90
    wall[0] += 90
    turn = health._turn(chat.state, chat.slot)
    assert (turn["started_at"], turn["last_activity_at"]) == (49_900, 50_000)
    chat.slot._acp_client._handle._ingress_seq += 1
    assert health._turn(chat.state, chat.slot)["last_activity_at"] == 50_090


def _thought(text: str, *, ownerless: bool = False) -> JsonRpcMessage:
    update = {
        "sessionUpdate": "agent_thought_chunk",
        "content": {"type": "text", "text": text},
    }
    msg = JsonRpcMessage(method="session/update", params={"sessionId": "sA", "update": update})
    msg.fanout_no_owner = ownerless
    if ownerless:
        del msg.params["sessionId"]
    return msg


def _thinking_turn(path: str, chunks: int) -> tuple[Any, Any]:
    """What the slot holds, and the event stream, of a turn that sends only thinking."""
    end = JsonRpcMessage(id=1, result={"stopReason": "end_turn"})
    thoughts = [_thought(f"step {n}") for n in range(chunks)]
    if path == "session_handle":
        runtime = MagicMock(pid=None, send_notification=AsyncMock())
        handle = AcpSessionHandle("sA", asyncio.Queue(), runtime)
        for msg in (*thoughts, end):
            handle._queue.put_nowait(msg)
        return SimpleNamespace(_handle=handle), handle._dispatch_events(
            req_id=1, timeout=default_timeout()
        )

    client = AcpClient(acp_backend=ACP_BACKEND_CLAUDE)
    client._session_id = "sA"

    async def prompt_loop(*_args: Any):
        for msg in thoughts:
            yield "update", msg
        yield "complete", end

    client._prompt_loop = prompt_loop  # type: ignore[method-assign]
    return client, client._dispatch_events(req_id=1, timeout=default_timeout())


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["own_client", "session_handle"])
async def test_streamed_thinking_is_progress_and_silence_after_it_is_not(
    chat, monkeypatch, path
) -> None:
    mono, wall = [1000.0], [50_000.0]
    clock = SimpleNamespace(monotonic=lambda: mono[0], time=lambda: wall[0])
    monkeypatch.setattr(health, "time", clock)
    monkeypatch.setattr(_ChatSlot, "turn_started_wall", lambda _self: 49_900.0)
    _run(chat.slot)
    chat.slot._acp_client, events = _thinking_turn(path, chunks=4)

    def read_after(secs: float) -> tuple[bool, int]:
        mono[0] += secs
        wall[0] += secs
        turn = health._turn(chat.state, chat.slot)
        return turn["stalled"], turn["last_activity_at"]

    window = int(session_health.STALL_AFTER_SECS)
    step = window // 2 + 1  # the second chunk is already past the window
    reads = [read_after(0)]
    async for event in events:
        if event.kind == EVENT_THINKING_CHUNK:
            reads.append(read_after(step))
            if len(reads) == 5:
                silent = read_after(window)
    assert reads == [(False, 50_000 + n * step) for n in range(5)]
    assert silent == (True, 50_000 + 4 * step)


def test_thinking_that_may_be_another_sessions_is_not_progress(chat, monkeypatch) -> None:
    now = [1000.0]
    clock = SimpleNamespace(monotonic=lambda: now[0], time=lambda: 50_000.0)
    monkeypatch.setattr(health, "time", clock)
    _run(chat.slot)
    chat.slot._acp_client, _events = _thinking_turn("session_handle", chunks=0)
    handle = chat.slot._acp_client._handle
    assert health._turn(chat.state, chat.slot)["stalled"] is False
    now[0] += session_health.STALL_AFTER_SECS
    # On an engine that serves several chats, a frame that names no session reaches each.
    seen = handle._handle_update(_thought("a peer's", ownerless=True))
    assert [event.kind for event in seen] == [EVENT_THINKING_CHUNK]
    assert health._turn(chat.state, chat.slot)["stalled"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("alive", "starting", "said"),
    [
        (True, False, "running"),
        (False, False, "stopped"),
        (RuntimeError("cannot say"), False, "unknown"),
        (None, True, "starting"),
        (None, False, "not_started"),
    ],
)
async def test_the_engine_state(chat, alive, starting, said) -> None:
    chat.state.sessions.is_provider_alive = _alive(alive)
    chat.state.sessions.start_in_flight = lambda _key: starting
    assert await health._engine_state(chat.state, f"dashboard:{KEY}") == said


# ── sub-agents and workflows: an idle chat with work is not told as idle ─────


def _manager(
    running: list | None = None, queued: int | Exception = 0, delivering: int = 0
) -> SimpleNamespace:
    """The sub-agent manager the dashboard's Reload asks. *running* ``None``: unreadable."""

    async def queued_count_for_async(_key: str) -> int:
        if isinstance(queued, Exception):
            raise queued
        return queued

    return SimpleNamespace(
        running_agents_for=lambda _key: running,
        queued_count_for_async=queued_count_for_async,
        queued_count_or_none_async=queued_count_for_async,
        has_in_memory_pending_work_for=lambda _key: False,
        has_current_execution_for=lambda _key: False,
        _admission=SimpleNamespace(taskq_required_but_unavailable=lambda: None),
    )


def _status(chat) -> str:
    if not hasattr(chat, "bound"):
        _bind()  # once: a second seed would save over the first config.json
        chat.bound = True
    _status_code, body = _get(chat.state)
    assert body["turn"] is None, "no turn runs"
    assert "workers" not in body
    return body["status"]


@pytest.mark.parametrize(
    ("manager", "said"),
    [
        (None, "unknown"),
        (_manager([]), "idle"),
        (_manager([{"id": "a1"}]), "unknown"),
        (_manager(None), "unknown"),
        (_manager([], queued=1), "unknown"),
        (_manager([], queued=OSError("store")), "unknown"),
    ],
)
def test_a_chat_with_no_turn_and_kiro_crew_sub_agents(chat, manager, said) -> None:
    chat.state.subagents = manager
    assert _status(chat) == said


def test_a_sub_agent_that_still_delivers_its_result(chat) -> None:
    chat.state.subagents = _manager([])
    chat.slot._subagent_deliveries_inflight = 1
    assert _status(chat) == "unknown"


def _tearing_down(chat) -> None:
    chat.state.subagents.has_current_execution_for = lambda key: key == f"dashboard:{KEY}"


def _in_its_dispatch_window(chat) -> None:
    chat.state.subagents.has_in_memory_pending_work_for = lambda key: key == f"dashboard:{KEY}"


def _pending_work_unreadable(chat) -> None:
    chat.state.subagents.has_in_memory_pending_work_for = lambda _key: None


def _result_queued(chat) -> None:
    from kiro_crew.dashboard.chat_utils_injected_rows import SUBAGENT_COMPLETION_KIND

    chat.slot._queue.append({"id": "q1", "kind": SUBAGENT_COMPLETION_KIND, "text": "done"})


def _held_by_a_stop(chat) -> None:
    chat.slot._held_reports.append({"id": "r1", "text": "done"})


def _synthesis_armed(chat) -> None:
    chat.slot._pending_synthesis = True


#: Each piece of sub-agent work the dashboard counts before it says nothing will wake
#: a chat (``background_wake_absent``).
SUB_AGENT_WORK = [
    _tearing_down,
    _in_its_dispatch_window,
    _pending_work_unreadable,
    _result_queued,
    _held_by_a_stop,
    _synthesis_armed,
]


@pytest.mark.parametrize("work", SUB_AGENT_WORK, ids=lambda f: f.__name__.strip("_"))
def test_sub_agent_work_the_dashboard_counts_is_not_idle(chat, work) -> None:
    chat.state.subagents = _manager([])
    assert _status(chat) == "idle"
    work(chat)
    assert _status(chat) == "unknown"


@pytest.mark.parametrize("work", SUB_AGENT_WORK, ids=lambda f: f.__name__.strip("_"))
def test_a_result_that_waits_is_told_apart_from_a_sub_agent_that_goes_on(chat, work) -> None:
    """``wake_lineage`` takes a worker for running on the second and not on the first."""
    work(chat)
    names = ("sub_agents", "sub_agent_results")
    asked = health._Chat(chat.state, chat.slot, KEY, f"dashboard:{KEY}")
    reads = asyncio.run(health.read_work(asked, names))
    waits = work in (_result_queued, _held_by_a_stop, _synthesis_armed)
    assert [reads[name] is health.Read.EMPTY for name in names] == [waits, not waits]


def test_a_workflow_started_from_the_chat(chat) -> None:
    registry = chat.state.workflow_service.registry
    run = SimpleNamespace(session_key="dashboard:another", status="running", task=None)
    registry._runs["wf_1"] = run
    assert _status(chat) == "idle"
    run.session_key = f"dashboard:{KEY}"
    assert _status(chat) == "unknown"
    run.status = "completed"
    assert _status(chat) == "idle"
    chat.state.workflow_service = None  # its runs are not read back yet
    assert _status(chat) == "unknown"


def test_a_chat_that_is_not_open_can_have_sub_agents(chat) -> None:
    chat.state._slots = {}
    chat.state.subagents = _manager([{"id": "a1"}])
    assert _status(chat) == "unknown"


def _hold(chat, how: str) -> None:
    """A turn the Bot's chat does not run itself, seen one way only."""
    session = f"dashboard:{KEY}"
    if how in ("is_busy", "start_in_flight", "has_open_replay_gap"):
        setattr(chat.state.sessions, how, lambda key: key == session)
    elif how == "provider":
        provider = MagicMock(spec=LLMProvider)
        provider.has_active_turn.return_value = True
        chat.state.sessions.get_provider = lambda key: provider if key == session else None
    else:  # another chat on the same session, its turn running or only admitted
        other = _ChatSlot("chat-alias")
        other.linked_session_key = session
        if how == "alias_running":
            other.task = _Turn()  # type: ignore[assignment]
        else:
            other._turn_admission_reserved = True
        chat.state._slots[other.key] = other


@pytest.mark.parametrize("opened", [True, False], ids=["open", "closed"])
@pytest.mark.parametrize(
    "how",
    [
        "is_busy",
        "start_in_flight",
        "has_open_replay_gap",
        "provider",
        "alias_running",
        "alias_admitted",
    ],
)
def test_a_turn_the_chat_does_not_show_is_not_told_as_idle(chat, how, opened) -> None:
    _bind()
    if not opened:
        chat.state._slots = {}
    _hold(chat, how)
    _status_code, body = _get(chat.state)
    assert (body["status"], body["turn"]) == ("unknown", None)
    if opened:
        assert body["queued"] == 0
    else:
        assert (body["engine"], body["queued"]) == ("unknown", None)


def test_a_turn_the_chat_has_only_admitted_is_not_told_as_idle(chat) -> None:
    _bind()
    chat.slot._turn_admission_reserved = True
    _status_code, body = _get(chat.state)
    assert body["status"] == "unknown"


def test_a_scheduled_retry_wait_is_not_told_as_activity(chat, monkeypatch) -> None:
    clock = ManualClock(1000.0, monotonic_start=1000.0)
    clock.install(monkeypatch, health)
    _run(chat.slot)
    monkeypatch.setattr(_ChatSlot, "turn_started_wall", lambda _self: 1000.0)
    assert health._turn(chat.state, chat.slot) is not None
    chat.slot._retry_wait_until = 1600.0
    clock.advance(300.0)
    turn = health._turn(chat.state, chat.slot)
    assert turn is not None
    assert (turn["last_activity_at"], turn["stalled"]) == (1000, False)


@pytest.mark.parametrize(
    ("alive", "engine"),
    [(True, "running"), (False, "stopped"), (None, "not_started"), (OSError(), "unknown")],
)
def test_the_engine_of_a_chat_that_is_not_open_is_asked(chat, alive, engine) -> None:
    _bind()
    chat.state._slots = {}
    chat.state.sessions.is_provider_alive = _alive(alive)
    _status_code, body = _get(chat.state)
    assert (body["status"], body["engine"], body["queued"]) == ("idle", engine, None)


class _Router:
    """The Kiro Workflows router: its rows, or an error when they cannot be read."""

    def __init__(self, *rows: dict[str, Any], fails: bool = False) -> None:
        self._rows, self._fails = list(rows), fails

    def rows(self) -> list[dict[str, Any]]:
        if self._fails:
            raise OSError("rows")
        return self._rows


def _run_row(status: str, **more: Any) -> dict[str, Any]:
    return {"slotKey": KEY, "driven": True, "status": status, **more}


def _task_store(kind: str, status: str) -> background_tasks.BackgroundTaskStore:
    store = background_tasks.BackgroundTaskStore()
    store.bind("sid", f"dashboard:{KEY}", lambda _sid, _task: None)
    store.upsert("sid", background_tasks.BACKEND_KAS, "t1", kind=kind, status=status)
    return store


_ENDED = background_tasks.STATUS_COMPLETED
_LIVE = background_tasks.STATUS_RUNNING


@pytest.mark.parametrize("opened", [True, False], ids=["open", "closed"])
@pytest.mark.parametrize(
    ("router", "task", "said"),
    [
        (_Router(_run_row(wire.STATUS_RUNNING)), None, "unknown"),
        (_Router(_run_row(wire.STATUS_PAUSED, attention=True)), None, "unknown"),
        (_Router(fails=True), None, "unknown"),
        (None, (background_tasks.KIND_SHELL, _LIVE), "unknown"),
        (None, (background_tasks.KIND_SUBAGENT, _LIVE), "unknown"),
        (_Router(_run_row(wire.STATUS_PAUSED)), None, "idle"),
        (_Router(_run_row(wire.STATUS_RUNNING, driven=False)), None, "idle"),
        (_Router(_run_row(wire.STATUS_RUNNING, slotKey="chat-other")), None, "idle"),
        (_Router(), (background_tasks.KIND_SUBAGENT, _ENDED), "idle"),
    ],
    ids=[
        "run-works",
        "run-waits-for-a-person",
        "runs-unreadable",
        "background-shell",
        "engine-sub-agent",
        "run-parked",
        "run-not-driven",
        "run-of-another-chat",
        "task-ended",
    ],
)
def test_work_the_engine_does_outside_a_turn(chat, monkeypatch, opened, router, task, said):
    _bind()
    monkeypatch.setattr(kas_router, "_ROUTER", router)
    if task is not None:
        store = _task_store(*task)
        store._records["sid"].ended_awaiting_wake = 0.0  # the wake of an ended one came
        monkeypatch.setattr(background_tasks, "STORE", store)
    chat.state.get_slot = chat.state._slots.get
    if not opened:
        chat.state._slots.clear()
    _status_code, body = _get(chat.state)
    assert (body["status"], body["turn"]) == (said, None)


def test_an_approval_with_no_turn_is_not_told_as_idle(chat) -> None:
    _bind()
    chat.state.pending_coordinator_approvals = lambda key: [{"id": "a"}] if key == KEY else []
    _status_code, body = _get(chat.state)
    assert body["status"] == "unknown"


@pytest.mark.parametrize("held", [True, False])
def test_the_idle_sweep_and_health_share_one_list_of_work(chat, monkeypatch, held) -> None:
    _bind()
    asked: list[Any] = []

    def _holds(_state: Any, slot: Any) -> bool:
        asked.append(slot)
        return held

    monkeypatch.setattr(slot_retention, "work_holds_slot", _holds)
    _status_code, body = _get(chat.state)
    assert (body["status"], asked) == ("unknown" if held else "idle", [chat.slot])

    asked.clear()
    monkeypatch.setattr(slot_retention, "slot_last_activity", lambda _slot: 1.0)
    picked, _active = slot_retention.select_idle_slot_keys(
        chat.state, looped=set(), cutoff=2.0, subscribed=set(), skip_busy=True
    )
    assert (picked, asked) == ([] if held else [KEY], [chat.slot])

    asked.clear()
    monkeypatch.setattr(slot_retention, "live_loop_slot_keys", lambda **_kw: set())
    monkeypatch.setattr(slot_retention, "service_subscribed_slot_keys", set)
    check = slot_retention._still_idle_check(chat.state, chat.slot, KEY, 2.0, subscribed=set())
    with pytest.raises(SlotCloseError) if held else contextlib.nullcontext():
        check()
    assert asked == [chat.slot]


def _raises(*_args: Any, **_kwargs: Any) -> Any:
    raise OSError("not read")


def _saved_queue(rows: Any, readable: bool = True) -> SimpleNamespace:
    meta = {} if rows is None else {"queued_prompts": rows}
    return SimpleNamespace(get_metadata_status=lambda _key: (meta, readable))


def _claude_shell() -> background_tasks.BackgroundTaskStore:
    return _task_store(background_tasks.KIND_SHELL, background_tasks.STATUS_LAUNCHED)


def _set(where: str, name: str, value: Any) -> Any:
    """A step that puts *value* on *name* of the chat's *where* (a dotted path)."""

    def step(chat: Any, _monkeypatch: Any) -> None:
        target = chat
        for part in where.split("."):
            target = getattr(target, part)
        setattr(target, name, value)

    return step


def _patch(module: Any, name: str, value: Any) -> Any:
    return lambda _chat, monkeypatch: monkeypatch.setattr(module, name, value)


class _Orchestrator:
    """The Slack gateway, as the key of the queues it holds while Slack is down."""


_ORCHESTRATOR = _Orchestrator()


def _slack_down(_chat: Any, monkeypatch: Any) -> None:
    held = weakref.WeakKeyDictionary({_ORCHESTRATOR: {SESSION}})
    monkeypatch.setattr(events_queue, "_held_while_slack_down", held)


def _wake(ended: float = 0.0, running: bool = False) -> Any:
    """A step: a job of the chat's engine ended at *ended*, its wake turn runs or not."""

    def step(_chat: Any, monkeypatch: Any) -> None:
        ManualClock(1000.0, monotonic_start=1000.0).install(monkeypatch, background_tasks)
        store = _task_store(background_tasks.KIND_SHELL, _ENDED)
        store._records["sid"].ended_awaiting_wake = ended
        store.note_wake_running("sid", running)
        monkeypatch.setattr(background_tasks, "STORE", store)

    return step


def _opened_meanwhile(chat: Any, _monkeypatch: Any) -> None:
    def read(_key: str) -> tuple[dict, bool]:
        chat.state._slots[KEY] = chat.slot
        return {}, True

    chat.state.conversation_log = SimpleNamespace(get_metadata_status=read)


def _engine(name: str, answer: Any) -> Any:
    """A step: the chat's engine answers *name* with *answer*, and tracks no turn."""
    provider = SimpleNamespace(**{"has_active_turn": lambda: False, name: answer})
    return _set("state.sessions", "get_provider", lambda _key: provider)


SESSION = f"dashboard:{KEY}"
_YES, _NONE = (lambda *_a: True), (lambda *_a: None)
_STORE_DOWN = SimpleNamespace(taskq_required_but_unavailable=lambda: "could not be opened")
_BOTH, _OPEN, _CLOSED = (True, False), (True,), (False,)
_SUBS, _RUNS = "state.subagents", "state.workflow_service.registry"

#: A row a cell: the source of work, what one look at it finds, the chats (open, not
#: open) it is asked for, and how to make it so. An empty source is the fixture itself
#: (``test_every_source_read_and_empty_is_idle``).
CELLS: list[tuple[str, str, tuple[bool, ...], Any]] = [
    ("turns", "work", _BOTH, _set("state.sessions", "is_busy", _YES)),
    ("turns", "failed", _BOTH, _set("state.sessions", "is_busy", _raises)),
    ("turns", "provider-failed", _BOTH, _set("state.sessions", "get_provider", _raises)),
    ("turns", "own-turn-failed", _OPEN, _patch(health, "_turn", _raises)),
    ("turns", "absent", _BOTH, _set("state", "sessions", SimpleNamespace(is_provider_alive=None))),
    ("turns", "engine-turn", _BOTH, _engine("native_turn_running", _YES)),
    ("turns", "engine-turn-failed", _BOTH, _engine("native_turn_running", _raises)),
    ("turns", "followed", _BOTH, _engine("has_active_turn", _YES)),
    ("turns", "given-up", _BOTH, _engine("prompt_owed", _YES)),
    ("turns", "given-up-failed", _BOTH, _engine("prompt_owed", _raises)),
    ("turns", "own-start", _BOTH, _engine("agent_turn_pending", _YES)),
    ("turns", "starts", _BOTH, _set("state.sessions", "start_in_flight", _YES)),
    ("turns", "starts-failed", _BOTH, _set("state.sessions", "start_in_flight", _raises)),
    ("turns", "reset", _BOTH, _set("state.sessions", "has_open_replay_gap", _YES)),
    ("turns", "reset-failed", _BOTH, _set("state.sessions", "has_open_replay_gap", _raises)),
    ("turns", "opened-meanwhile", _CLOSED, _opened_meanwhile),
    ("compaction", "work", _BOTH, _set("state.sessions", "is_compacting", _YES)),
    ("compaction", "failed", _BOTH, _set("state.sessions", "is_compacting", _raises)),
    ("compaction", "absent", _BOTH, _set("state.sessions", "is_compacting", None)),
    ("queue", "work", _OPEN, lambda chat, _mp: chat.slot._queue.append({"id": "q", "text": "hi"})),
    ("queue", "work", _CLOSED, _set("state", "conversation_log", _saved_queue([{"id": "q"}]))),
    ("queue", "failed", _OPEN, _patch(slot_queue_repository, "holds_sendable_entry", _raises)),
    ("queue", "failed", _CLOSED, _set("state", "conversation_log", _saved_queue(None, False))),
    ("queue", "damaged", _CLOSED, _set("state", "conversation_log", _saved_queue("torn"))),
    ("queue", "absent", _CLOSED, _set("state", "conversation_log", None)),
    ("queue", "wake", _BOTH, _set("state", "_mate_app_wakes", {KEY: {"app": ["ref"]}})),
    ("queue", "report", _BOTH, _set("state", "_mate_wakes", {KEY: {"worker": {}}})),
    ("queue", "wake-is-sent", _BOTH, _set("state", "_mate_wake_tasks", {KEY: object()})),
    ("queue", "wake-failed", _BOTH, _patch(mate_thread_wakes, "has_pending", _raises)),
    ("queue", "channel", _BOTH, _set("state.sessions", "has_queued", _YES)),
    ("queue", "channel-failed", _BOTH, _set("state.sessions", "has_queued", _raises)),
    ("queue", "slack-down", _BOTH, _slack_down),
    ("sub_agents", "work", _BOTH, _set(_SUBS, "running_agents_for", lambda _k: [{}])),
    ("sub_agents", "failed", _BOTH, _set(_SUBS, "running_agents_for", _raises)),
    ("sub_agents", "none", _BOTH, _set(_SUBS, "running_agents_for", _NONE)),
    ("sub_agents", "ends", _BOTH, _set(_SUBS, "has_current_execution_for", _YES)),
    ("sub_agents", "ends-failed", _BOTH, _set(_SUBS, "has_current_execution_for", _NONE)),
    ("sub_agents", "absent", _BOTH, _set("state", "subagents", None)),
    ("sub_agent_results", "work", _OPEN, _set("slot", "_subagent_deliveries_inflight", 1)),
    ("sub_agent_results", "failed", _OPEN, _set("slot", "_queue", [None])),
    ("task_store", "work", _BOTH, _set("state", "subagents", _manager([], queued=1))),
    ("task_store", "failed", _BOTH, _set("state", "subagents", _manager([], queued=OSError("x")))),
    (
        "task_store",
        "none",
        _BOTH,
        _set(_SUBS, "queued_count_or_none_async", AsyncMock(return_value=None)),
    ),
    ("task_store", "absent", _BOTH, _set(_SUBS, "_admission", _STORE_DOWN)),
    ("workflows", "work", _BOTH, _set(_RUNS, "has_pending_work_for", _YES)),
    ("workflows", "failed", _BOTH, _set(_RUNS, "has_pending_work_for", _raises)),
    ("workflows", "absent", _BOTH, _set("state", "workflow_service", None)),
    (
        "engine_work",
        "run",
        _BOTH,
        _patch(kas_router, "_ROUTER", _Router(_run_row(wire.STATUS_RUNNING))),
    ),
    ("engine_work", "run-failed", _BOTH, _patch(kas_router, "_ROUTER", _Router(fails=True))),
    (
        "engine_work",
        "task",
        _BOTH,
        _patch(background_tasks, "STORE", _task_store(background_tasks.KIND_SHELL, _LIVE)),
    ),
    ("engine_work", "claude-shell", _BOTH, _patch(background_tasks, "STORE", _claude_shell())),
    ("engine_work", "task-failed", _BOTH, _patch(background_tasks, "STORE", None)),
    (
        "engine_work",
        "reconnect",
        _BOTH,
        lambda _chat, mp: mp.setitem(kas_triggers._RECONNECTS, KEY, 1),
    ),
    ("engine_work", "boot", _BOTH, _patch(kas_handlers, "_BOOT_RECOVERY", [_Turn()])),
    ("engine_work", "wake-due", _BOTH, _wake(ended=999.0)),
    ("engine_work", "wake-runs", _BOTH, _wake(running=True)),
    ("holds", "work", _BOTH, _set("state", "pending_coordinator_approvals", lambda _k: [{}])),
    ("holds", "failed", _BOTH, _set("state", "pending_coordinator_approvals", _raises)),
]


@pytest.mark.parametrize("opened", _BOTH, ids=["open", "closed"])
def test_every_source_read_and_empty_is_idle(chat, opened) -> None:
    """The other half of the table: with nothing wrong, idle can still be said."""
    _bind()
    chat.state.get_slot = chat.state._slots.get
    if not opened:
        chat.state._slots.clear()
    _status_code, body = _get(chat.state)
    assert body["status"] == "idle"


@pytest.mark.parametrize(
    ("opened", "step"),
    [
        pytest.param(opened, step, id=f"{source}-{found}-{'open' if opened else 'closed'}")
        for source, found, chats, step in CELLS
        for opened in chats
    ],
)
def test_one_source_with_work_or_not_read_is_not_idle(chat, monkeypatch, opened, step) -> None:
    _bind()
    chat.state.get_slot = chat.state._slots.get
    if not opened:
        chat.state._slots.clear()
    step(chat, monkeypatch)
    status_code, body = _get(chat.state)
    assert (status_code, body.get("status"), body.get("turn")) == (200, "unknown", None)


def test_the_table_has_every_source_with_work_and_failed_for_both_chats() -> None:
    """A source added to the route without its rows here fails."""
    # A compaction is read with the turns.
    assert {source for source, *_rest in CELLS} - {"compaction"} == set(health.SOURCES)
    for source in health.SOURCES:
        for failed in (False, True):
            chats = {
                opened
                for name, found, asked, _step in CELLS
                if name == source and found.endswith("failed") is failed
                for opened in asked
            }
            # A chat that is not open holds no result of a sub-agent.
            asked_of = {True} if source == "sub_agent_results" else {True, False}
            assert chats == asked_of, (source, failed)


class _Ends:
    """Work that waits until :attr:`let_go`, then ends as *how* says."""

    def __init__(self, how: str) -> None:
        self.how, self.let_go = how, asyncio.Event()

    async def __call__(self, *_args: Any, **_kwargs: Any) -> None:
        await self.let_go.wait()
        if self.how == "raises":
            raise OSError("not delivered")

    async def end(self, tasks: list[asyncio.Task[Any]]) -> None:
        self.let_go.set()
        for task in tasks:
            if self.how == "cancelled":
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


_HOWS = pytest.mark.parametrize("how", ["returns", "raises", "cancelled"])


async def _status_of(client: Any) -> str:
    path = PATH.format(slug=_slug(ORDINARY))
    answer = await client.get(path, headers={"X-Test-Auth": "owner"})
    return (await answer.json())["status"]


@_HOWS
def test_a_workflow_result_on_its_way_is_work_until_its_delivery_ends(chat, monkeypatch, how):
    """The run itself has ended: only the delivery task holds its result."""
    _bind()
    created: dict[str, Any] = {}

    async def create(**kwargs: Any) -> Any:
        created.update(kwargs)
        return SimpleNamespace(timeout_secs=None, registry=RunRegistry())

    monkeypatch.setattr("kiro_crew.workflows.service.WorkflowService.create", create)
    chat.state.context_builder = chat.state.task_runner = chat.state.kas_workflow_hooks_task = None
    chat.state.workflow_startup_stopping = False
    chat.state.sessions.is_provider_alive = AsyncMock(return_value=True)

    async def go(client: Any) -> None:
        delivery = _Ends(how)
        monkeypatch.setattr(workflow_inject, "inject_bound_workflow_result", delivery)
        await server._initialize_workflow_service(chat.state)
        assert await _status_of(client) == "idle"
        created["on_done"]("run-other", {"session_key": "dashboard:chat-other"})
        assert await _status_of(client) == "idle"
        created["on_done"]("run-1", {"session_key": SESSION})
        assert await _status_of(client) == "unknown"
        await delivery.end(list(chat.state._background_tasks))
        assert await _status_of(client) == "idle"

    run_guide_app(go, chat.state, extra_routes=[_route()])


@_HOWS
def test_the_reconnects_of_a_start_are_work_until_they_end(chat, monkeypatch, how) -> None:
    _bind()
    monkeypatch.setattr(kas_handlers, "_BOOT_RECOVERY", [])
    chat.state.sessions.is_provider_alive = AsyncMock(return_value=True)

    async def go(client: Any) -> None:
        recovery = _Ends(how)
        monkeypatch.setattr(kas_handlers, "recover_runs_on_boot", recovery)
        assert await _status_of(client) == "idle"
        kas_handlers.start_kas_boot_recovery(chat.state)
        assert await _status_of(client) == "unknown"
        await recovery.end(list(chat.state._background_tasks))
        assert await _status_of(client) == "idle"

    run_guide_app(go, chat.state, extra_routes=[_route()])


@pytest.mark.parametrize("opened", _BOTH, ids=["open", "closed"])
def test_an_engine_that_stopped_working_is_idle_again(chat, opened) -> None:
    """The gateway gave the turn up; the engine runs it on, then answers or dies."""
    _bind()
    if not opened:
        chat.state._slots.clear()
    runtime = SimpleNamespace(alive=True, owes=True)
    runtime.is_alive = lambda: runtime.alive
    runtime.session_prompt_unanswered = lambda _sid: runtime.owes
    provider = SimpleNamespace(_runtime=runtime, _handle=SimpleNamespace(session_id="sid"))
    provider.has_active_turn = lambda: False
    provider.native_turn_running = functools.partial(native_turn_running, provider)
    # What a session holds is the provider around it, which does not forward that answer.
    outer = AcpProvider.__new__(AcpProvider)
    outer._client = provider
    chat.state.sessions.get_provider = lambda _key: outer
    chat.state.sessions.is_provider_alive = AsyncMock(return_value=True)

    assert _get(chat.state)[1]["status"] == "unknown"
    runtime.owes = False
    assert _get(chat.state)[1]["status"] == "idle"
    runtime.owes, runtime.alive = True, False
    assert _get(chat.state)[1]["status"] == "idle"

    # Claude Code runs on a client of its own, which keeps the record itself.
    client = AcpClient(acp_backend=ACP_BACKEND_CLAUDE)
    client._process = SimpleNamespace(returncode=None)  # type: ignore[assignment]
    outer._client = client
    assert _get(chat.state)[1]["status"] == "idle"
    client.prompt_unanswered, client._owed_prompt = True, 7
    assert _get(chat.state)[1]["status"] == "unknown"
    client._owed_prompt = None
    assert _get(chat.state)[1]["status"] == "idle"


def test_a_job_whose_wake_never_comes_is_idle_again(chat, monkeypatch) -> None:
    _bind()
    _wake(ended=1000.0 - background_tasks.WAKE_GRACE_SECS)(chat, monkeypatch)
    assert _get(chat.state)[1]["status"] == "idle"


def test_a_bot_that_asked_and_ended_its_turn_is_idle(chat) -> None:
    """No work runs, waits or comes: the next move is the person's."""
    _bind()
    chat.slot._question_pending = {"card": {"blocking": False}}
    assert _get(chat.state)[1]["status"] == "idle"


@pytest.mark.parametrize("answer", [None, [], 0, "", 1, "yes"])
def test_only_an_exact_false_is_read_as_empty(answer) -> None:
    assert health.Read.of(False, answer) is health.Read.UNKNOWN
    assert health.Read.of(False, False) is health.Read.EMPTY
    assert health.Read.of(answer, True) is health.Read.WORK


def test_the_sub_agent_manager_has_what_the_sources_ask() -> None:
    """The stand-in above answers by these names; the real manager must too."""
    from kiro_crew.subagent import SubagentManager
    from kiro_crew.subagent_manager.admission.taskq_bridge import _TaskqBridgeMixin

    for name in (
        "running_agents_for",
        "queued_count_or_none_async",
        "has_in_memory_pending_work_for",
        "has_current_execution_for",
    ):
        assert callable(getattr(SubagentManager, name))
    assert callable(_TaskqBridgeMixin.taskq_required_but_unavailable)


@pytest.mark.asyncio
async def test_a_crashed_run_is_due_a_reconnect_until_it_is_cancelled(monkeypatch) -> None:
    router = SimpleNamespace(slots_driven_by=lambda _runtime: frozenset({KEY}))
    monkeypatch.setattr(kas_router, "_ROUTER", router)
    timer = SimpleNamespace(cancel=lambda: None)
    on_death, cancel = kas_triggers._death_listener(
        SimpleNamespace(), schedule=lambda _secs, _call: timer
    )
    for _crash in range(2):  # a second crash before the first reconnect is one wait
        on_death(object(), SimpleNamespace(expected=False))  # type: ignore[arg-type]
    assert kas_triggers.reconnect_due(KEY)
    cancel()
    assert not kas_triggers.reconnect_due(KEY)


@pytest.mark.asyncio
async def test_a_crashed_run_is_due_a_reconnect_until_it_was_sent(monkeypatch) -> None:
    router = SimpleNamespace(slots_driven_by=lambda _runtime: frozenset({KEY}))
    monkeypatch.setattr(kas_router, "_ROUTER", router)
    seen: list[bool] = []

    async def send(_state: Any, _chats: Any) -> list[str]:
        seen.append(kas_triggers.reconnect_due(KEY))
        return []

    monkeypatch.setattr(kas_triggers, "reconnect_after_process_exit", send)
    fire: list[Any] = []
    state = SimpleNamespace(_background_tasks=set())
    on_death, _cancel = kas_triggers._death_listener(
        state,
        schedule=lambda _secs, call: fire.append(call) or SimpleNamespace(cancel=lambda: None),
    )
    on_death(object(), SimpleNamespace(expected=False))  # type: ignore[arg-type]
    fire[0]()
    await asyncio.gather(*list(state._background_tasks))
    await async_wait_until(lambda: not kas_triggers.reconnect_due(KEY))
    assert seen == [True]


def _bind() -> None:
    _seed()
    members_mod.write_dm_binding(_slug(ORDINARY), member=ORDINARY, slot_key=KEY)


_NOT_READ = {"status": "unknown", "engine": "unknown", "queued": None, "turn": None}


@pytest.mark.parametrize("binding", ["{not json", '{"member_id": "another"}'])
def test_a_binding_that_cannot_be_read_is_not_told_as_no_chat(chat, binding) -> None:
    _bind()
    _run(chat.slot)
    members_mod.dm_binding_path(_slug(ORDINARY)).write_text(binding, encoding="utf-8")
    _status_code, body = _get(chat.state)
    assert {k: body[k] for k in _NOT_READ} == _NOT_READ


def test_a_binding_the_gateway_may_not_look_at_is_not_told_as_no_chat(chat, monkeypatch) -> None:
    """Only a missing file is no thread; a look the OS refuses is a thread this read
    cannot see."""
    _bind()
    _run(chat.slot)

    class _Refused:
        def stat(self):
            raise PermissionError("refused")

        def exists(self):
            return False

        def is_file(self):
            return False

    monkeypatch.setattr(members_mod, "dm_binding_path", lambda _slug: _Refused())
    _status_code, body = _get(chat.state)
    assert {k: body[k] for k in _NOT_READ} == _NOT_READ


def test_a_binding_read_once_decides(chat, monkeypatch) -> None:
    _bind()
    _run(chat.slot)
    real = members_mod.read_dm_binding
    calls: list[str] = []

    def flaky(slug: str) -> dict | None:
        calls.append(slug)
        return None if len(calls) == 1 else real(slug)  # the first read fails

    monkeypatch.setattr(members_mod, "read_dm_binding", flaky)
    _status_code, body = _get(chat.state)
    assert body["status"] != "idle"


@pytest.mark.parametrize("pending", ["unrestored", "restoring", "not_begun"])
def test_a_chat_the_restore_has_not_built_is_not_told_as_idle(chat, pending) -> None:
    _bind()
    chat.state._slots = {}
    if pending == "unrestored":
        chat.state.unrestored_slot_keys = {KEY}
    elif pending == "restoring":
        chat.state.restoring_open_slots = True
    else:  # served, but the restore has not started: startup is still finding chats
        chat.state.slot_list_rebuilding = True
    _status_code, body = _get(chat.state)
    assert {k: body[k] for k in _NOT_READ} == _NOT_READ


# ── the timer ────────────────────────────────────────────────────────────────


@pytest.fixture
def looks(monkeypatch) -> list[Any]:
    seen: list[Any] = []
    real = health._turn

    def look(state, slot):
        seen.append(slot)
        return real(state, slot)

    monkeypatch.setattr(health, "_turn", look)
    monkeypatch.setattr(health, "SAMPLE_SECS", 0)
    return seen


@pytest.mark.asyncio
async def test_a_bots_turn_is_looked_at_until_it_ends(chat, looks) -> None:
    _run(chat.slot)
    health.watch(chat.state, chat.slot)
    watch = health._WATCHES[chat.slot]
    health.watch(chat.state, chat.slot)
    assert health._WATCHES[chat.slot] is watch, "one watch for one chat"
    await async_wait_until(lambda: len(looks) >= 2)
    chat.slot.task = None
    await await_until(watch)
    assert watch.done()


@pytest.mark.asyncio
async def test_only_a_bots_own_chat_is_watched(chat, looks) -> None:
    chat.slot.mode = "chat"
    _run(chat.slot)
    health.watch(chat.state, chat.slot)
    assert chat.slot not in health._WATCHES and not chat.state._background_tasks


@pytest.mark.asyncio
async def test_a_real_turn_is_watched_before_its_engine_starts(tmp_path, monkeypatch) -> None:
    """Through turn admission, on a real Bot record and its own chat."""
    await asyncio.to_thread(_add_bots, monkeypatch)
    state = _turn_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot(
        members_mod.DM_SLOT_KEY_PREFIX + PRIVATE_BOT,
        agent=PRIVATE_BOT,
        mode=members_mod.DM_SLOT_MODE,
    )
    started = state.sessions.get_or_create.return_value
    watched: list[bool] = []

    async def start(*_args: Any, **_kwargs: Any) -> Any:
        watched.append(slot in health._WATCHES)
        return started

    state.sessions.get_or_create = AsyncMock(side_effect=start)
    monkeypatch.setattr(health, "SAMPLE_SECS", 0)
    await _finished(chat_runner._run_chat(state, slot, "hi"), "the chat turn")
    await _finished(drain_background_tasks(state), "the background tasks draining")
    assert watched and watched[0], "the engine started with nobody looking at the turn"


# ── the route ────────────────────────────────────────────────────────────────


def _route() -> tuple[str, str, Any]:
    app = web.Application()
    routes_pkg.register_all(app)
    return next(
        (r.method, r.resource.canonical, r.handler)
        for r in app.router.routes()
        if r.method == "GET" and r.resource is not None and r.resource.canonical == PATH
    )


def _get(state: Any, *, who: str = "owner", slug: str = ""):
    async def go(client):
        path = PATH.format(slug=slug or _slug(ORDINARY))
        r = await client.get(path, headers={"X-Test-Auth": who})
        return r.status, await r.json()

    return run_guide_app(go, state, extra_routes=[_route()])


def test_the_read_of_a_running_bot(chat) -> None:
    _seed()
    members_mod.write_dm_binding(_slug(ORDINARY), member=ORDINARY, slot_key=KEY)
    _run(chat.slot)
    chat.slot._question_pending = True
    chat.slot.queue_append("later")

    status, body = _get(chat.state)

    assert status == 200
    turn = body.pop("turn")
    assert body == {
        "object": "bot.health",
        "bot": ORDINARY,
        "status": "running",
        "engine": "running",
        "queued": 1,
        "stall_after_seconds": 600,
    }
    assert set(turn) == {"started_at", "last_activity_at", "waiting_for", "stalled"}
    assert turn["waiting_for"] == "question"


def test_the_read_of_a_bot_that_never_chatted(chat) -> None:
    _seed()
    status, body = _get(chat.state)
    assert status == 200
    assert (body["status"], body["engine"], body["queued"], body["turn"]) == (
        "idle",
        "not_started",
        0,
        None,
    )


def test_one_bots_damaged_row_or_chat_record_leaves_the_others_answered(chat) -> None:
    """Only a settings file that cannot be read as a whole answers 503 for every Bot."""
    _bind()
    path = data_home() / "config.json"
    saved = json.loads(path.read_text(encoding="utf-8"))

    def add(name: str, row: Any) -> None:
        rows = {**saved["agents"], name: row}
        path.write_text(json.dumps({**saved, "agents": rows}), encoding="utf-8")

    add("torn", "no row")
    assert _get(chat.state)[1]["status"] == "idle"
    status, body = _get(chat.state, slug="torn")
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")

    add("other", {"kiro_agent": "kirocrew"})
    members_mod.write_dm_binding("other", member="other", slot_key="member-other")
    members_mod.dm_binding_path("other").write_text("{not json", encoding="utf-8")
    assert _get(chat.state)[1]["status"] == "idle"
    status, body = _get(chat.state, slug="other")
    assert (status, body["status"]) == (200, "unknown")


@pytest.mark.parametrize(
    ("broken", "listed"),
    [
        *((broken, listed) for broken in ("base", "overlay", "raises") for listed in (False, True)),
        ("agents", False),  # one row is dropped: a Bot still listed is answered
    ],
)
def test_a_bot_the_settings_files_cannot_name_is_not_told_as_gone(
    chat, monkeypatch, broken, listed
) -> None:
    _bind()
    if broken == "raises":
        monkeypatch.setattr(bot_config, "_load_config", _raises)
    else:
        real = bot_config._load_config

        def degraded() -> Any:
            cfg = real()
            if not listed:
                cfg.agents.pop(ORDINARY)
            if broken == "agents":
                cfg._read_degraded_sections = frozenset({"agents"})
            else:
                setattr(cfg, f"_{broken}_unreadable", True)
            return cfg

        monkeypatch.setattr(bot_config, "_load_config", degraded)
    status, body = _get(chat.state)
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")


def test_an_unknown_bot_is_not_found(chat) -> None:
    _seed()
    status, body = _get(chat.state, slug="nobody")
    assert (status, body["error"]["code"]) == (404, "not_found")


@pytest.mark.parametrize("who", ["app", "internal", "internal-app"])
def test_only_the_machine_owner_reads_it(chat, who) -> None:
    _seed()
    chat.state.sessions = MagicMock()
    status, body = _get(chat.state, who=who)
    assert (status, body["error"]["code"]) == (403, "owner_only")
