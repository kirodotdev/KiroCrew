"""A long foreground ``sleep`` is refused where KAS background jobs are on.

The rule and its settings are judged directly. The refusal itself is judged on the
wire: a real ``AcpRuntime`` reads a scripted KAS engine's frames, a real
``AcpSessionHandle`` and ``AcpSessionProvider`` run the turn, and the real consumer of
each path (a chat with and without Trust, YOLO, a cron run, a spawned sub-agent) reads
the stream. What counts is what the engine was answered.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from dashboard_approval_helpers import (
    _answer_approval,
    _context_builder,
    _drain,
    _make_slot,
    _make_state,
)

from kiro_crew.acp import sleep_guard
from kiro_crew.acp.runtime import AcpRuntime, AcpSessionHandle
from kiro_crew.acp.session_frame_queue import SessionFrameQueue
from kiro_crew.acp.session_handle_agent_turns import KasJobsFrameQueue
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    EVENT_PERMISSION_REQUEST,
    METHOD_REQUEST_PERMISSION,
    METHOD_SESSION_UPDATE,
    AcpEvent,
)
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.deny_notice import (
    DENY_CAUSE_FOREGROUND_SLEEP,
    build_refusal_steer_notice,
    host_reject_reason,
)
from kiro_crew.failure_recurrence import find_recurring
from kiro_crew.hooks import HookManager, HooksConfig, ToolHookResult
from kiro_crew.llm_helpers import ToolApprovalPolicy, stream_and_collect
from kiro_crew.rejection_reason import REJECTION_REASON_MAX_CHARS
from kiro_crew.sel import SecurityEventLog
from kiro_crew.slack.gateway import _annotate_partial_block, _GateTally
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

# ── the rule ──


@pytest.mark.parametrize(
    "command",
    [
        "sleep 11",
        "sleep 45",
        "  sleep 45",
        "SLEEP 45",
        "sleep 10.5",
        "sleep 1m",
        "sleep 0.5h",
        "sleep .5d",
        # The operands add up.
        "sleep 6 5",
        "sleep 1m 30s",
        "sleep infinity",
        "sleep 45; tail -5 /tmp/log",
        "sleep 45;tail -5 /tmp/log",
        "sleep 45 && gh pr checks 12",
        "sleep 45 || true",
        "sleep 45\ntail -5 /tmp/log",
        "sleep 45 # wait for the build",
        "sleep 45 2>/dev/null",
        "sleep 45 &>/dev/null",
        "sleep 45 > /dev/null 2>&1; date",
        "sleep 45 >/dev/null 2>&1 && date",
        "Start-Sleep 60",
        "Start-Sleep -Seconds 60",
        "start-sleep -s 60; Get-Date",
        "Start-Sleep -Seconds:60",
        "Start-Sleep -Milliseconds 60000",
        "Start-Sleep -ms 60000",
        "sleep -Seconds 60",
    ],
)
def test_a_leading_sleep_over_the_limit_is_long(command):
    assert sleep_guard.is_long_sleep(command) is True


@pytest.mark.parametrize(
    "command",
    [
        "",
        "sleep",
        "sleep 0",
        "sleep 10",
        "sleep 10s",
        "sleep 4 5",
        "sleep 5; curl -s localhost",
        # A redirect's file descriptor is no operand.
        "sleep 9 2>/dev/null",
        "sleep 9 # up to 60",
        "Start-Sleep -Milliseconds 500",
        "Start-Sleep -Seconds 10",
        # A duration that cannot be read is let through.
        "sleep $DELAY",
        "sleep 5 $DELAY",
        'sleep "$DELAY"',
        "sleep $((60 * 2))",
        "sleep --help",
        "sleep 60x",
        "Start-Sleep -Duration 60",
        # The shell does not wait for it.
        "sleep 60 & echo started",
        "sleep 60 >/dev/null 2>&1 &",
        "sleep 300 >/dev/null 2>&1 & echo $!",
        "sleep 60 &>/dev/null &",
        "sleep 60 >&2 & echo hi",
        # Another first word: KAS can move the call, or another program sleeps.
        "sleeper 60",
        "sleep.sh 60",
        "cd /tmp && sleep 60",
        "env sleep 60",
        "/bin/sleep 60",
        "(sleep 60)",
        "until test -f /tmp/done; do sleep 30; done",
        "while true; do sleep 60; done",
        "pytest -q",
        "echo sleep 60",
    ],
)
def test_any_other_command_is_not(command):
    assert sleep_guard.is_long_sleep(command) is False


def test_a_very_long_operand_is_judged_in_linear_steps():
    """No nested repetition: a refused parse never re-reads the digits from each start."""
    assert sleep_guard.is_long_sleep("sleep " + "1" * 200_000 + "x") is False
    assert sleep_guard.is_long_sleep("sleep " + "1" * 200_000) is True
    assert sleep_guard.is_long_sleep("sleep 60 " + ">&" * 100_000) is True


# ── what the model is told ──


@pytest.mark.parametrize(
    "words",
    [
        "start_in_background: true",
        # A line each round: KAS checks in on a job that prints nothing for 5 minutes.
        "start one job with `start_in_background: true` that checks, prints a line and sleeps 30 s "
        "each round",
        "with or without `start_in_background`",
        "monitor_start",
        "end your turn",
        "sleep 10",
    ],
)
def test_the_tool_result_names_each_replacement(words):
    """KAS's model reads the reason's first line alone, cut at the engine's limit."""
    reason = host_reject_reason(sleep_guard.REFUSAL, cause=DENY_CAUSE_FOREGROUND_SLEEP)
    assert words in reason
    assert not reason.endswith("…") and len(reason) <= REJECTION_REASON_MAX_CHARS


def test_neither_wording_calls_it_a_safety_policy():
    notice = build_refusal_steer_notice(
        "sleep 45", sleep_guard.REFUSAL, cause=DENY_CAUSE_FOREGROUND_SLEEP, reason_sent=True
    )
    result = host_reject_reason(sleep_guard.REFUSAL, cause=DENY_CAUSE_FOREGROUND_SLEEP)
    for text in (notice, result):
        assert "safety policy" not in text and "holds the turn" in text


# ── the switch ──


def test_the_switch_is_on_unless_it_is_set_false():
    assert HooksConfig().sleep_guard is True
    assert HooksConfig.from_dict({}).sleep_guard is True
    assert HooksConfig.from_dict({"sleep_guard": False}).sleep_guard is False
    assert HooksConfig.from_dict({"sleep_guard": "maybe"}).sleep_guard is True
    assert HooksConfig(sleep_guard=False).to_dict()["sleep_guard"] is False


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("{}", True),
        ('{"hooks": {"sleep_guard": true}}', True),
        ('{"hooks": {"sleep_guard": false}}', False),
        # The other guard's switch is its own.
        ('{"hooks": {"batch_write_guard": false}}', True),
        # A file that does not parse could hold a ``false``: the guard stays off.
        ('{"hooks": {"sleep_guard": false', False),
    ],
)
def test_the_switch_through_a_real_config_load(tmp_path, text, expected):
    from kiro_crew.config.loader import _invalidate_config_cache

    base = tmp_path / "config.json"
    base.write_text(text, encoding="utf-8")
    overlay = tmp_path / "config.local.json"
    _invalidate_config_cache()
    try:
        with (
            patch("kiro_crew.config.loader.config_path", return_value=base),
            patch("kiro_crew.config.loader.config_local_path", return_value=overlay),
        ):
            assert sleep_guard.guard_on() is expected
    finally:
        _invalidate_config_cache()


def test_the_switch_reads_as_off_when_config_cannot_be_loaded(monkeypatch):
    def _broken(cls):
        raise OSError("disk")

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_broken))
    assert sleep_guard.guard_on() is False


def test_the_settings_page_lists_the_switch_and_does_not_change_it():
    from kiro_crew.dashboard.handlers.config_all_settings import READONLY_REASONS

    assert READONLY_REASONS["hooks.sleep_guard"] == READONLY_REASONS["hooks.batch_write_guard"]


# ── the wire ──

_SID = "sess-sleep"
_KEY = "dashboard:chat-sleep"
_CALL = "run_command_toolu_sleep"
_PERMISSION_ID = 901
_OPTIONS = [
    {"optionId": "accept", "name": "Allow", "kind": "allow_once"},
    {"optionId": "reject", "name": "Deny", "kind": "reject_once"},
]


class _Engine:
    """KAS's side of one prompt: it asks for one shell call, then ends the turn.

    The turn ends only once the request is answered, so a test that finishes has
    seen an answer. ``answers`` holds what the request was answered with.
    """

    def __init__(self, command: str, *, child: bool = False) -> None:
        self.command = command
        self.child = child
        self.answers: list[dict[str, Any]] = []
        self.steers: list[str] = []
        self._prompt_id: Any = None
        self.reader = asyncio.StreamReader()

    def feed(self, frame: dict[str, Any]) -> None:
        self.reader.feed_data((json.dumps({"jsonrpc": "2.0", **frame}) + "\n").encode())

    def _update(self, update: dict[str, Any]) -> None:
        self.feed(
            {"method": METHOD_SESSION_UPDATE, "params": {"sessionId": _SID, "update": update}}
        )

    def write(self, data: bytes) -> None:
        for line in data.decode().splitlines():
            self._read(json.loads(line))

    def _read(self, frame: dict[str, Any]) -> None:
        method = frame.get("method")
        if method == "session/prompt":
            self._prompt_id = frame["id"]
            self._ask()
        elif method == "_session/steer":
            self.steers.append(json.dumps(frame["params"]))
            self.feed({"id": frame["id"], "result": {}})
        elif frame.get("id") == _PERMISSION_ID and "result" in frame:
            self.answers.append(frame["result"])
            self._finish(frame["result"]["outcome"].get("optionId") == "accept")
        elif "id" in frame and method:
            self.feed({"id": frame["id"], "result": {}})

    def _ask(self) -> None:
        if not self.child:
            self._update(
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": _CALL,
                    "title": self.command,
                    "kind": "execute",
                    "status": "pending",
                    "rawInput": {"command": self.command},
                    "_meta": {"kiro": {"toolOrigin": "default"}},
                }
            )
        # KAS's native sub-agent asks under the parent's session id; a request that
        # names no call this session made is read as a child's.
        tool_call: dict[str, Any] = {"status": "pending", "title": self.command}
        if not self.child:
            tool_call["toolCallId"] = _CALL
        self.feed(
            {
                "id": _PERMISSION_ID,
                "method": METHOD_REQUEST_PERMISSION,
                "params": {
                    "sessionId": _SID,
                    "toolCall": tool_call,
                    "options": _OPTIONS,
                    "_meta": {"kiro": {"toolId": "run_command", "command": self.command}},
                },
            }
        )

    def _finish(self, ran: bool) -> None:
        if not self.child:
            self._update(
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": _CALL,
                    "status": "completed" if ran else "failed",
                    "title": self.command,
                }
            )
        self._update(
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "carrying on"},
            }
        )
        self.feed({"id": self._prompt_id, "result": {"stopReason": "end_turn"}})

    @property
    def option(self) -> str:
        [answer] = self.answers
        return str(answer["outcome"].get("optionId", ""))

    @property
    def reason(self) -> str:
        [answer] = self.answers
        return str(((answer.get("_meta") or {}).get("kiro") or {}).get("rejectionReason", ""))


@asynccontextmanager
async def _session(
    command: str,
    *,
    jobs: bool = True,
    child: bool = False,
    stated: bt.JobsStated | None = True,
) -> AsyncIterator[tuple[_Engine, AcpSessionProvider]]:
    """*stated*: the record of what the session's start stated of its jobs; None for none."""
    engine = _Engine(command, child=child)
    runtime = AcpRuntime(work_dir="/tmp")
    runtime._acp_backend = ACP_BACKEND_KAS
    proc = MagicMock()
    proc.stdout = engine.reader
    proc.stdin.write = MagicMock(side_effect=engine.write)
    proc.stdin.drain = AsyncMock()
    proc.returncode = None
    proc.pid = UNALLOCATABLE_PID
    runtime._process = proc
    runtime._pid = UNALLOCATABLE_PID
    runtime._initialized = True
    queue: Any = KasJobsFrameQueue() if jobs else SessionFrameQueue()
    runtime._session_queues[_SID] = queue
    handle = AcpSessionHandle(_SID, queue, runtime)
    handle.kas_projected_agent = "kirocrew"  # the agent whose spec hooks a run fires
    handle._session_key = _KEY
    bt.restore_session_jobs(_KEY, stated)
    reading = asyncio.ensure_future(runtime._reader_loop())
    try:
        yield engine, AcpSessionProvider(handle, runtime)
    finally:
        reading.cancel()
        await asyncio.gather(reading, *handle._audit_tasks, return_exceptions=True)
        bt.restore_session_jobs(_KEY, None)


@pytest.fixture(autouse=True)
def rows(_floor_monkeypatch) -> list[dict[str, Any]]:
    """Every audit row the run writes, whichever module bound ``sel`` to write it."""
    written: list[dict[str, Any]] = []
    _floor_monkeypatch.setattr(
        SecurityEventLog, "log_tool_invocation", lambda _self, **row: written.append(row)
    )
    return written


@pytest.fixture
def switch(monkeypatch) -> Callable[[Any], None]:
    """Set what ``hooks.sleep_guard`` reads as; an exception is raised."""

    def _set(value: Any) -> None:
        def _guard_on() -> bool:
            if isinstance(value, Exception):
                raise value
            return bool(value)

        monkeypatch.setattr(sleep_guard, "guard_on", _guard_on)

    _set(True)
    return _set


async def _collect(provider: AcpSessionProvider) -> list[AcpEvent]:
    """Read one turn as a consumer that allows every request it sees."""
    seen: list[AcpEvent] = []
    async for event in provider.stream("go"):
        seen.append(event)
        if event.kind == EVENT_PERMISSION_REQUEST:
            await provider.approve_tool(event.request_id)
    return seen


def _assert_refused(engine: _Engine, written: list[dict[str, Any]]) -> None:
    assert engine.option == "reject"
    assert "start_in_background: true" in engine.reason
    # The notice went into the running turn, before the reject.
    [notice] = engine.steers
    assert "start_in_background: true" in notice and "safety policy" not in notice
    # One row, the guard's own, and no row that reads as a security refusal.
    [row] = [r for r in written if r.get("request_id") == _PERMISSION_ID]
    assert row["outcome"] == sleep_guard.OUTCOME_REJECTED
    assert row["error"] == DENY_CAUSE_FOREGROUND_SLEEP


@pytest.mark.asyncio
async def test_no_consumer_sees_a_refused_sleep(switch, rows):
    async with _session("sleep 45; tail -5 /tmp/log") as (engine, provider):
        seen = await await_until(asyncio.ensure_future(_collect(provider)), what="the turn")
    _assert_refused(engine, rows)
    assert EVENT_PERMISSION_REQUEST not in [event.kind for event in seen]
    # Nothing stays pending and nothing is owed at the turn's end.
    assert not provider._handle._permission_gate_events
    assert not provider._handle.undelivered_host_refusals


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "session", "setting"),
    [
        pytest.param("sleep 5; curl -s localhost", {}, True, id="a-short-sleep"),
        pytest.param("until test -f x; do sleep 30; done", {}, True, id="a-loop"),
        pytest.param("sleep 45", {"jobs": False}, True, id="background-jobs-off"),
        pytest.param("sleep 45", {"child": True}, True, id="a-native-sub-agents-call"),
        pytest.param("sleep 45", {}, False, id="switched-off"),
        pytest.param("sleep 45", {}, OSError("config"), id="setting-unreadable"),
    ],
)
async def test_the_request_reaches_its_consumer(switch, rows, command, session, setting):
    switch(setting)
    async with _session(command, **session) as (engine, provider):
        seen = await await_until(asyncio.ensure_future(_collect(provider)), what="the turn")
    assert [event.kind for event in seen].count(EVENT_PERMISSION_REQUEST) == 1
    assert engine.option == "accept"
    assert engine.steers == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stated",
    [
        # The person's Auto background switch is off: KAS does not read the
        # ``start_in_background`` the refusal would send the model to.
        pytest.param(bt.MOVED_JOBS, id="auto-background-off"),
        # The store keeps a bounded number of records, so a live chat's can be gone.
        pytest.param(None, id="no-record"),
    ],
)
async def test_a_chat_not_known_to_move_long_calls_keeps_its_sleep(switch, rows, stated):
    async with _session("sleep 45", stated=stated) as (engine, provider):
        await await_until(asyncio.ensure_future(_collect(provider)), what="the turn")
    assert engine.option == "accept" and engine.steers == []


@pytest.mark.asyncio
@pytest.mark.parametrize("stated", [True, bt.RUN_JOBS])
async def test_a_chat_or_a_run_that_started_with_jobs_is_refused_its_sleep(switch, rows, stated):
    async with _session("sleep 45", stated=stated) as (engine, provider):
        await await_until(asyncio.ensure_future(_collect(provider)), what="the turn")
    _assert_refused(engine, rows)


@pytest.mark.asyncio
async def test_a_turn_stopped_while_the_guard_reads_its_switch_still_answers(switch, rows):
    """An unanswered permission request would hold the engine's turn for good."""
    reading, go_on = threading.Event(), threading.Event()

    def _slow() -> bool:
        reading.set()
        go_on.wait(FALLBACK_TIMEOUT_SECS)
        return True

    with patch.object(sleep_guard, "guard_on", _slow):
        async with _session("sleep 45") as (engine, provider):
            turn = asyncio.ensure_future(_collect(provider))
            try:
                await async_wait_until(reading.is_set)
                turn.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await turn
            finally:
                go_on.set()
            await async_wait_until(lambda: bool(engine.answers))
    assert engine.option == "reject"


@pytest.mark.asyncio
async def test_a_refused_sleep_is_no_recurring_failure(switch, rows):
    """The model was told what to do instead; the person has nothing to learn from it."""
    for _ in range(2):
        async with _session("sleep 45") as (engine, provider):
            await await_until(asyncio.ensure_future(_collect(provider)), what="the turn")
        assert engine.option == "reject"
    refused = [r for r in rows if r.get("outcome") == sleep_guard.OUTCOME_REJECTED]
    assert len(refused) == 2
    events = [
        {
            "event_type": "tool_invocation",
            "timestamp": f"2026-12-0{day}T10:00:00+00:00",
            "caller_identity": f"s{day}",
            "outcome": row["outcome"],
            "error": row["error"],
        }
        for day, row in enumerate(refused, start=1)
    ]
    assert find_recurring(events) == []
    # The same rows with another cause do recur, so the shape is one the scan reads.
    assert find_recurring([{**event, "error": "hook_deny"} for event in events])


@pytest.mark.asyncio
async def test_a_command_that_cannot_be_read_reaches_its_consumer(switch, rows, monkeypatch):
    def _broken(_command: str) -> bool:
        raise RuntimeError("unreadable")

    monkeypatch.setattr(sleep_guard, "is_long_sleep", _broken)
    async with _session("sleep 45") as (engine, provider):
        await await_until(asyncio.ensure_future(_collect(provider)), what="the turn")
    assert engine.option == "accept"


# ── each path's own consumer ──


async def _chat_turn(tmp_path, provider: AcpSessionProvider, *, trust: bool, yolo: bool) -> Any:
    state, _client = _make_state(tmp_path, context_builder=_context_builder(ToolHookResult.allow()))
    state.sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    if yolo:
        state.enable_yolo()
    slot = _make_slot(trust=trust)

    async def _turn() -> None:
        await _run_chat(state, slot, "go")
        if slot.task:
            await slot.task

    # The person allows whatever card the turn shows.
    person = asyncio.ensure_future(_answer_approval(slot, str(_PERMISSION_ID), "approved"))
    try:
        await await_until(asyncio.ensure_future(_turn()), what="the chat turn")
    finally:
        await _drain(person)
    return slot


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("trust", "yolo"),
    [
        pytest.param(False, False, id="asks-each-time"),
        pytest.param(True, False, id="trust"),
        pytest.param(False, True, id="yolo"),
    ],
)
async def test_a_chat_refuses_it_without_a_card(switch, rows, tmp_path, trust, yolo):
    async with _session("sleep 45") as (engine, provider):
        slot = await _chat_turn(tmp_path, provider, trust=trust, yolo=yolo)
    _assert_refused(engine, rows)
    # No card in any mode: nobody is asked to allow a call that would be refused.
    assert not [m for m in slot.messages if m.get("role") == "permission"]
    assert [m["content"] for m in slot.messages if m.get("role") == "assistant"] == ["carrying on"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "policy", [ToolApprovalPolicy.AUTO_APPROVE, ToolApprovalPolicy.HOOK_BASED], ids=str
)
async def test_a_cron_run_refuses_it_and_reports_no_lost_call(switch, rows, policy):
    tally = _GateTally()
    async with _session("sleep 45") as (engine, provider):
        turn = stream_and_collect(
            provider,
            "go",
            approval_policy=policy,
            retry_transient=False,
            unattended=True,
            on_tool_gate=tally.note,
        )
        reply = await await_until(asyncio.ensure_future(turn), what="the cron turn")
    _assert_refused(engine, rows)
    assert (tally.refused, tally.unresolved) == (0, 0) and tally.clean
    assert _annotate_partial_block(reply, tally) == reply


@pytest.fixture
def agent_root(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.subagent_persistence._SUBAGENTS_DIR", tmp_path)


@pytest.mark.usefixtures("healthy_host_memory")
@pytest.mark.asyncio
async def test_a_spawned_sub_agent_refuses_it(switch, rows, agent_root):
    from kiro_crew.subagent import SubagentManager

    async with _session("sleep 45") as (engine, provider):
        sessions = MagicMock()
        sessions.get_pid = MagicMock(return_value=None)
        sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
        sessions.reset = AsyncMock()
        sessions.get_agent = MagicMock(return_value="")
        sessions.get_agent_selection = MagicMock(return_value=("template", ""))
        sessions.get_approval_policy = MagicMock(return_value="auto")
        ctx = MagicMock()
        ctx.build_message = MagicMock(return_value=("go", None))
        ctx.hooks = HookManager(
            HooksConfig(auto_approve_subagent_spawn=True, auto_approve_subagent_tools=True)
        )
        manager = SubagentManager(sessions=sessions, ctx_builder=ctx)
        manager._should_use_session_sharing = MagicMock(return_value=False)
        try:
            await manager.wait_taskq_ready()
            info = manager.spawn("go", parent_session_key="dashboard:default")
            assert info is not None and info.id in manager._tasks, info
            await await_until(manager._tasks[info.id], what="the sub-agent run")
        finally:
            manager._shutting_down = True
            store = manager._taskq
            if store is not None:
                store.close()
    _assert_refused(engine, rows)
    assert info.result == "carrying on"
