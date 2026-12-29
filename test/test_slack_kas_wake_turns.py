"""KAS background jobs in a native Slack thread: which sessions get them, and the wake turn.

The wake turn is the turn Kiro Agent starts on a session when a job ends
(``slack.wake_turns``). These drive the real runner, the native handler's stream and
delivery, and the permission ladder against a fake provider and session manager.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from slack_handler_helpers import _clean_approval_state  # noqa: F401

from conftest import MockSlackClient
from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.constants import CHANNEL_SESSION_NAMESPACES, SLACK_NAMESPACE
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.providers.base import LLMEvent
from kiro_crew.slack import handler, wake_turns
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET
from kiro_crew.testing.wait import DEFAULT_INTERVAL_SECS, async_wait_until

_CAPS = {"_meta": {"kiro": {"extensionMethods": list(bt.JOB_CLIENT_METHODS)}}}
_THREAD = "1700000000.000100"
_KEY = f"{SLACK_NAMESPACE}:{_THREAD}"
_SID = "sess-slack-wake"


@pytest.fixture(autouse=True)
def _typed_turn_ran_it_unbound():
    """The thread's typed turn ran with no Bot binding, as each one records first."""
    bt.note_slack_binding(_KEY, bound=False)


# ── which sessions get jobs ──


def _jobs_on(monkeypatch: pytest.MonkeyPatch, on: bool = True) -> None:
    monkeypatch.setattr(jobs, "started_turns_on", lambda cfg=None: on)
    monkeypatch.setattr(bt, "_SLACK_BINDINGS", {})
    bt.note_slack_binding(_KEY, bound=False)  # the typed turn ran it with no Bot binding


def test_a_native_slack_thread_gets_jobs(monkeypatch):
    _jobs_on(monkeypatch)
    assert jobs.session_gets_jobs(_KEY, "default", _CAPS) is True
    assert bt.jobs_need_cold_start(_KEY, "default") is True


@pytest.mark.parametrize("namespace", [n for n in CHANNEL_SESSION_NAMESPACES if n != "slack"])
def test_every_other_channel_namespace_stays_off(monkeypatch, namespace):
    _jobs_on(monkeypatch)
    key = f"{namespace}:{_THREAD}"
    assert jobs.session_gets_jobs(key, "default", _CAPS) is False
    assert bt.jobs_need_cold_start(key, "default") is False


@pytest.mark.parametrize(
    "key,agent",
    [
        (f"slack:dm:{_THREAD}", "default"),  # not a thread timestamp
        ("slack:not-a-ts", "default"),
        (_KEY, "kirocrew-worker"),
        (f"cron:{_THREAD}", "default"),
    ],
)
def test_a_slack_key_that_is_not_a_native_thread_stays_off(monkeypatch, key, agent):
    _jobs_on(monkeypatch)
    assert jobs.session_gets_jobs(key, agent, _CAPS) is False


def test_with_started_turns_off_a_native_slack_thread_states_jobs_off(monkeypatch):
    _jobs_on(monkeypatch, on=False)
    assert jobs.session_gets_jobs(_KEY, "default", _CAPS) is False
    assert bt.jobs_need_cold_start(_KEY, "default") is False
    assert jobs.jobs_settings(False) == {"universalBackgroundTool": {"enabled": False}}


def test_a_session_started_with_jobs_off_registers_no_wake_watch(monkeypatch):
    registered: list[Any] = []
    import kiro_crew.agent_sdk as sdk

    monkeypatch.setattr(sdk, "watch_agent_turns", lambda p, cb: registered.append(cb) or True)
    monkeypatch.setattr(bt, "provider_session", lambda p: (_SID, bt.BACKEND_KAS))
    # The session started with jobs off (its queue is the plain one).
    monkeypatch.setattr(bt, "provider_jobs_on", lambda p: False)
    assert wake_turns.watch(object(), **_watch_kwargs(MockSlackClient(), _Sessions(None))) is False
    assert registered == []


# ── the wake turn ──


class _Provider:
    """A KAS session holding one turn the engine started, read by ``stream_unsolicited``."""

    def __init__(self, events: list[LLMEvent], gate: asyncio.Event | None = None) -> None:
        self.events = events
        self.gate = gate
        self.pending = True
        self.approved: list[Any] = []
        self.rejected: list[Any] = []
        self.cancelled = 0
        self.read = 0
        self.session_id = _SID

    def agent_turn_pending(self) -> bool:
        return self.pending

    async def stream_unsolicited(self, timeout=None):
        self.pending = False
        self.read += 1
        for i, event in enumerate(self.events):
            if i == 1 and self.gate is not None:
                await self.gate.wait()
            yield event
        yield LLMEvent(kind="complete", stop_reason="cancelled" if self.cancelled else "end_turn")

    #: Reads ``withdraw_if`` right before it writes, as the ACP transport does.
    approval_withdrawable = True
    #: Run inside ``approve_tool`` before the check, to end a grant at the wire.
    before_write: Any = None

    async def approve_tool(self, request_id, option_id="allow_once", withdraw_if=None):
        from kiro_crew.permission_floor import ApprovalWithdrawn

        if self.before_write is not None:
            self.before_write()
        if withdraw_if is not None and withdraw_if():
            raise ApprovalWithdrawn
        self.approved.append(request_id)
        return True

    async def reject_tool(self, request_id, **_kwargs):
        self.rejected.append(request_id)

    async def cancel(self, **_kwargs):
        self.cancelled += 1

    def context_usage_pct(self):
        return 0.0


class _Sessions:
    """The session manager's permit for one key: a real ``Semaphore(1)``."""

    def __init__(self, provider: Any) -> None:
        self.provider = provider
        self.permit = asyncio.Semaphore(1)
        self.successes = 0
        self.failures = 0
        self.stops = 0
        self.ceiling: Exception | None = None
        #: ("release", wake_queue) and ("row", role) in the order they happened.
        self.events: list[tuple[str, Any]] = []
        #: Set when a claim finds the permit held: a typed claim waiting, or a runner's try.
        self.claim_waits = asyncio.Event()

    def get_provider(self, key):
        return self.provider if key == _KEY else None

    async def try_acquire(self, key):
        if self.permit.locked():
            self.claim_waits.set()
            return False
        await self.permit.acquire()
        return True

    async def get_or_create(self, key, **_kwargs):
        if self.permit.locked():
            self.claim_waits.set()
        await self.permit.acquire()
        return self.provider, False, False

    def release(self, key, *, wake_queue=False, **_kwargs):
        self.events.append(("release", wake_queue))
        self.permit.release()

    def stop_generation(self, key):
        return self.stops

    def close_replay_gap(self, key):
        pass

    def is_retiring(self, key):
        return False

    def begin_turn(self, key):
        if self.ceiling is not None:
            raise self.ceiling

    def is_cancelled(self, key, msg_ts):
        return False

    def check_context_usage(self, key, provider):
        return 0.0

    def record_success(self, key):
        self.successes += 1

    async def record_failure(self, key):
        self.failures += 1
        return False

    def get_session_for_thread(self, thread_ts):
        return None

    def get_slack_link(self, key):
        return None, None

    #: Set when the dashboard disconnected the session from its thread.
    paused = False

    def is_slack_paused(self, key):
        return self.paused


class _Log:
    """The conversation log's write calls the wake reply makes."""

    def __init__(self, events: list[tuple[str, Any]] | None = None) -> None:
        self.rows: list[dict[str, Any]] = []
        self.events = events if events is not None else []

    def atomic_appends(self, key):
        import contextlib

        return contextlib.nullcontext()

    def append(self, key, role, content, **kwargs):
        self.events.append(("row", role))
        self.rows.append({"key": key, "role": role, "content": content, **kwargs})

    def last_row_ts(self, key):
        return "1"


def _watch_kwargs(slack: Any, sessions: Any, log: Any = None, **over: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "slack": slack,
        "sessions": sessions,
        "channel": "C1",
        "thread_ts": _THREAD,
        "reply_ts": _THREAD,
        "team_id": "T1",
        "session_key": _KEY,
        "agent": "default",
        "spec_agent": "default",
        "approval_mode": handler.APPROVAL_INTERACTIVE,
        "conversation_log": log,
    }
    kwargs.update(over)
    return kwargs


@pytest.fixture
def wake(monkeypatch, tmp_path):
    """Watch a fake KAS session the way a typed turn does; fire its wake with ``fire()``."""
    import kiro_crew.agent_sdk as sdk

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(handler, "_orch_cfg", None)
    callbacks: list[Any] = []
    monkeypatch.setattr(sdk, "watch_agent_turns", lambda p, cb: callbacks.append(cb) or True)
    monkeypatch.setattr(bt, "provider_session", lambda p: (_SID, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda p: True)
    monkeypatch.setattr(handler, "_EDIT_INTERVAL", 0.0)
    monkeypatch.setattr(handler, "is_owner", lambda user: user == "UOWNER")
    monkeypatch.setattr(wake_turns, "_ACQUIRE_POLL_SECS", DEFAULT_INTERVAL_SECS)

    class _Wake:
        def __init__(self) -> None:
            self.callbacks = callbacks

        def start(self, provider, **over):
            self.slack = MockSlackClient()
            self.sessions = _Sessions(provider)
            self.log = _Log(self.sessions.events)
            kwargs = _watch_kwargs(self.slack, self.sessions, self.log, **over)
            assert wake_turns.watch(provider, **kwargs) is True
            return self

        async def fire(self):
            callbacks[-1]()
            await async_wait_until(lambda: not wake_turns._RUNNERS)

        def count_on(self, cap=None, spent=0):
            """Count wakes on a dashboard state; *cap* is the thread's cap, *spent* of it used."""
            self.state = SimpleNamespace(slack_client=self.slack)
            monkeypatch.setattr(handler, "get_dashboard_state", lambda: self.state)
            if cap is not None:
                monkeypatch.setattr(dash_bt, "WAKE_CAP", cap)
            for _ in range(spent):
                dash_bt.count_thread_wake(self.state, _KEY)
            return self.state

    yield _Wake()


def _thread_text(slack: MockSlackClient) -> str:
    return "\n".join(
        a[1].get("text") or ""
        for a in slack.actions
        if a[0] in ("post", "update", "append_stream", "stop_stream")
    )


@pytest.mark.asyncio
async def test_the_turn_a_job_end_starts_posts_its_reply_to_the_thread(wake):
    provider = _Provider([LLMEvent(kind="text_chunk", text="The build passed: 412 tests.")])
    w = wake.start(provider)
    await w.fire()

    assert "The build passed: 412 tests." in _thread_text(w.slack)
    # The Working status and the Stop block came and went, as for a typed turn.
    statuses = [a[1]["status"] for a in w.slack.actions if a[0] == "set_thread_status"]
    assert statuses[0] and statuses[-1] == ""
    assert w.sessions.successes == 1 and w.sessions.failures == 0
    assert not w.sessions.permit.locked()
    # One assistant row, marked as a turn the agent started; no user row.
    assert [r["role"] for r in w.log.rows] == ["assistant"]
    assert w.log.rows[0]["extra_meta"]["origin"]["kind"] == "agent"
    # The row lands before the permit goes, and the release wakes the Slack queue,
    # whose drain a channel's own turn end would otherwise run.
    assert w.sessions.events == [("row", "assistant"), ("release", True)]


@pytest.mark.asyncio
async def test_a_credential_split_across_chunks_never_reaches_the_thread(wake):
    provider = _Provider(
        [
            LLMEvent(kind="text_chunk", text="key aws_secret_access_key=" + SAMPLE_AWS_SECRET[:5]),
            LLMEvent(kind="text_chunk", text=SAMPLE_AWS_SECRET[5:25]),
            LLMEvent(kind="text_chunk", text=SAMPLE_AWS_SECRET[25:]),
        ]
    )
    w = wake.start(provider)
    w.slack._stream_enabled = True
    await w.fire()

    wire = _thread_text(w.slack)
    assert SAMPLE_AWS_SECRET not in wire
    assert "[REDACTED: credential]" in wire


@pytest.mark.asyncio
async def test_an_approval_a_wake_turn_raises_is_denied_and_the_thread_is_told(wake, monkeypatch):
    # Trust and YOLO are on, but no owner's message opened a turn here: neither answers.
    monkeypatch.setattr(handler, "is_session_trusted", lambda key: True)
    monkeypatch.setattr(handler, "is_yolo_mode", lambda: True)
    ask = LLMEvent(kind="permission_request", title="rm -rf build", request_id="req-1")
    provider = _Provider([ask, LLMEvent(kind="text_chunk", text="I could not clean up.")])
    w = wake.start(provider)
    await w.fire()

    assert provider.rejected == ["req-1"] and provider.approved == []
    text = _thread_text(w.slack)
    assert "no message in this thread started this turn" in text
    # No approval prompt was posted for nobody to answer.
    assert not any(a[0] == "blocks" and "Approve" in str(a[1]) for a in w.slack.actions)
    assert not handler._pending_approvals


@pytest.mark.asyncio
async def test_a_message_sent_during_a_wake_turn_waits_behind_it(wake):
    gate = asyncio.Event()
    provider = _Provider(
        [LLMEvent(kind="text_chunk", text="part one "), LLMEvent(kind="text_chunk", text="two")],
        gate=gate,
    )
    w = wake.start(provider)
    fired = asyncio.ensure_future(w.fire())
    await async_wait_until(lambda: provider.read == 1)
    # A typed message claims the same session meanwhile: it waits for the permit.
    typed = asyncio.ensure_future(w.sessions.get_or_create(_KEY))
    await asyncio.wait_for(w.sessions.claim_waits.wait(), 30)
    assert not typed.done()
    gate.set()
    await fired
    await asyncio.wait_for(typed, 30)
    assert "part one two" in _thread_text(w.slack)


@pytest.mark.asyncio
async def test_a_typed_turn_that_reads_the_wake_first_leaves_nothing_to_run(wake):
    provider = _Provider([LLMEvent(kind="text_chunk", text="never posted")])
    w = wake.start(provider)
    await w.sessions.permit.acquire()  # a typed turn holds the session
    fired = asyncio.ensure_future(w.fire())
    await asyncio.wait_for(w.sessions.claim_waits.wait(), 30)  # the runner tried
    provider.pending = False  # its pre-turn drain took the wake's frames as its own
    w.sessions.release(_KEY)
    await fired
    assert provider.read == 0
    assert "never posted" not in _thread_text(w.slack)


@pytest.mark.asyncio
async def test_a_reconnect_that_left_no_slack_connection_holds_the_wake(wake, monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.dashboard import slack_reconnect_wait

    async def _settled(state):
        return None

    monkeypatch.setattr(slack_reconnect_wait, "wait_for_slack_reconnect", _settled)
    monkeypatch.setattr(handler, "get_dashboard_state", lambda: SimpleNamespace(slack_client=None))
    provider = _Provider([LLMEvent(kind="text_chunk", text="job result")])
    w = wake.start(provider)
    await w.fire()
    assert provider.read == 0 and provider.pending  # left for the next message
    assert w.slack.actions == [] and w.log.rows == []


@pytest.mark.asyncio
async def test_a_failed_wake_whose_session_was_replaced_leaves_the_new_one_alone(wake):
    provider = _Provider([LLMEvent(kind="text_chunk", text="partial")])
    w = wake.start(provider)
    resets: list[str] = []

    async def _reset(key):
        resets.append(key)

    w.sessions.reset = _reset
    real = provider.stream_unsolicited

    async def _times_out(timeout=None):
        async for event in real(timeout):
            if event.kind == "complete":
                event = LLMEvent(kind="complete", stop_reason="timeout")
            yield event

    provider.stream_unsolicited = _times_out
    real_status = w.slack.set_thread_status

    async def _replaced_while_clearing(channel, thread_ts, status):
        if status == "":
            w.sessions.provider = _Provider([])  # Kill Now started a new session
        return await real_status(channel, thread_ts, status)

    w.slack.set_thread_status = _replaced_while_clearing
    await w.fire()
    assert w.sessions.failures == 0 and resets == []


@pytest.mark.asyncio
async def test_a_typed_prompt_reads_a_pending_wake_first_with_its_asks_refused(wake, monkeypatch):
    monkeypatch.setattr(handler, "is_session_trusted", lambda key: True)
    monkeypatch.setattr(handler, "is_yolo_mode", lambda: True)
    ask = LLMEvent(kind="permission_request", title="rm -rf build", request_id="req-w")
    provider = _Provider([ask, LLMEvent(kind="text_chunk", text="job result")])
    w = wake.start(provider, approval_mode="auto")
    await w.sessions.permit.acquire()  # the typed turn holds the session
    await wake_turns.read_before_prompt(provider, _KEY)
    assert provider.rejected == ["req-w"] and provider.approved == []
    assert "job result" in _thread_text(w.slack)
    assert not provider.pending  # the typed prompt's drain finds nothing to take over
    assert ("release", True) not in w.sessions.events  # the typed turn keeps its permit
    assert w.sessions.permit.locked()


@pytest.mark.asyncio
async def test_a_stop_while_a_typed_turns_wake_read_sets_up_drops_the_wake(wake, monkeypatch):
    provider = _Provider([LLMEvent(kind="text_chunk", text="after the stop")])
    w = wake.start(provider)
    await w.sessions.permit.acquire()  # the typed turn holds the session
    w.callbacks[-1]()  # KAS hands the wake off at Stop count 0; the runner waits

    async def _stopped_while_setting_up(sessions, key):
        w.sessions.stops += 1  # `!stop`: no turn runs in the engine yet
        raise asyncio.CancelledError  # the router cancels the typed task

    real = handler.publish_turn_identity
    monkeypatch.setattr(handler, "publish_turn_identity", _stopped_while_setting_up)
    with pytest.raises(asyncio.CancelledError):
        await wake_turns.read_before_prompt(provider, _KEY)
    monkeypatch.setattr(handler, "publish_turn_identity", real)  # the runner's setup works
    w.sessions.release(_KEY)  # the cancelled typed turn lets go of the session
    await async_wait_until(lambda: not wake_turns._RUNNERS)
    assert "after the stop" not in _thread_text(w.slack)  # the Stop still drops it
    assert w.log.rows == []


@pytest.mark.asyncio
async def test_a_typed_turn_that_took_over_a_wake_refuses_its_asks(wake, monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.slack.handler_runtime.permission_ladder import _answer_permission_request

    monkeypatch.setattr(handler, "is_session_trusted", lambda key: True)
    monkeypatch.setattr(handler, "is_yolo_mode", lambda: True)
    provider = _Provider([])
    w = wake.start(provider)
    typed = wake_turns._wake_turn(wake_turns._WATCHED[_KEY], provider, w.slack, "1.5")
    typed._wake = False  # a person's message opened it
    typed.answer = wake_turns._SilentAnswer()
    provider._client = SimpleNamespace(_handle=SimpleNamespace(wake_request_ids=("req-t",)))
    ask = LLMEvent(kind="permission_request", title="ls", request_id="req-t")
    await _answer_permission_request(typed, provider, ask)
    assert provider.rejected == ["req-t"] and provider.approved == []
    # The typed prompt's own ask in the same turn runs the person's ladder (Trust here).
    own = LLMEvent(kind="permission_request", title="ls", request_id="req-own")
    await _answer_permission_request(typed, provider, own)
    assert provider.approved == ["req-own"]


@pytest.mark.asyncio
async def test_a_held_wake_stays_for_the_typed_prompt_that_takes_it_over(wake, monkeypatch):
    async def _review(channel):
        return True  # review mode: the wake would post nothing itself

    monkeypatch.setattr(wake_turns, "hold_now", _review)
    ask = LLMEvent(kind="permission_request", title="rm -rf build", request_id="req-h")
    provider = _Provider([ask, LLMEvent(kind="text_chunk", text="job result")])
    w = wake.start(provider)
    await w.sessions.permit.acquire()  # the typed turn holds the session
    await wake_turns.read_before_prompt(provider, _KEY)
    # Left for the typed prompt: its reply (a draft in review) carries the job result,
    # and that prompt's ladder refuses the wake's own asks (``provider_wake_request``).
    assert provider.cancelled == 0 and provider.pending
    assert "job result" not in _thread_text(w.slack) and w.log.rows == []
    assert w.sessions.permit.locked()


@pytest.mark.asyncio
async def test_a_wake_failure_under_a_typed_turn_leaves_its_provider_alone(wake):
    provider = _Provider([LLMEvent(kind="text_chunk", text="partial")])
    w = wake.start(provider)
    resets: list[str] = []

    async def _reset(key):
        resets.append(key)

    async def _breaker_trips(key):
        w.sessions.failures += 1
        return True  # at its threshold the breaker resets the provider

    w.sessions.reset = _reset
    w.sessions.record_failure = _breaker_trips
    real = provider.stream_unsolicited

    async def _times_out(timeout=None):
        async for event in real(timeout):
            if event.kind == "complete":
                event = LLMEvent(kind="complete", stop_reason="timeout")
            yield event

    provider.stream_unsolicited = _times_out
    await w.sessions.permit.acquire()  # the typed turn holds the session
    # Owed: the engine may still count the wake running, so the caller recovers.
    assert await wake_turns.read_before_prompt(provider, _KEY) is True
    assert w.sessions.failures == 0 and resets == []
    assert "partial" in _thread_text(w.slack)  # the wake's reply still lands
    await wake_turns.recover_for_typed(w.sessions, _KEY, w.slack, "C1", _THREAD)
    assert w.sessions.failures == 1 and resets == []  # the breaker reset it itself
    assert "Send your message again" in _thread_text(w.slack)


@pytest.mark.asyncio
async def test_an_inline_wake_settles_its_attempt_before_the_typed_prompt(wake):
    provider = _Provider([LLMEvent(kind="text_chunk", text="job result")])
    w = wake.start(provider)
    settled: list[str] = []
    w.sessions.settle_turn = settled.append
    await w.sessions.permit.acquire()  # the typed turn holds the session
    assert await wake_turns.read_before_prompt(provider, _KEY) is False
    assert settled == [_KEY]  # the typed prompt is a new attempt under the same permit


def test_the_slack_transport_gate_refuses_a_taken_over_wakes_asks(monkeypatch):
    import importlib

    from kiro_crew.slack import transport_dispatch

    golden = importlib.import_module("test_slack_golden_transcript")
    monkeypatch.setattr(transport_dispatch, "_get_default_agent", lambda: "")
    monkeypatch.setattr(
        transport_dispatch, "_hydrate_thread_overrides", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(transport_dispatch, "_hydrate_conv_flags", lambda *a, **k: None)
    monkeypatch.setattr(transport_dispatch, "_thread_agents", {})
    monkeypatch.setattr(transport_dispatch, "session_store_for_turn", AsyncMock(return_value=None))
    gates: list[Any] = []

    class _Driver:
        last_stop_reason = ""
        completion_observed = True

        def __init__(self, _client: Any, _renderer: Any, **kwargs: Any) -> None:
            gates.extend([kwargs["tool_gate"], kwargs["nobody_to_ask"]])

        async def run(self, _message: str) -> str:
            return "ok"

    monkeypatch.setattr(transport_dispatch, "TurnDriver", _Driver)
    provider = golden.ScriptedProvider([])
    provider._agent = "a"
    builder = MagicMock()
    builder.build_message = MagicMock(return_value=("hello", None))
    asyncio.run(
        asyncio.wait_for(
            transport_dispatch.handle_message_transport(
                golden.RecordingSlackClient(),
                golden.FakeSessions(provider),
                "C1",
                "hello",
                None,
                "1700000000.000100",
                "U_OWNER",
                context_builder=builder,
            ),
            60,
        )
    )
    assert gates, "the transport never built its driver"
    from types import SimpleNamespace

    event = LLMEvent(kind="permission_request", title="ls", request_id="req-x")
    handle = SimpleNamespace(wake_request_ids=())
    provider._client = SimpleNamespace(_handle=handle)
    builder.hooks.on_tool_call.return_value = SimpleNamespace(action="", tier="")
    assert gates[0](event) == "" and not gates[1](event)  # the prompt's own ask: as normal
    handle.wake_request_ids = ("req-x",)
    assert gates[0](event) == "deny" and gates[1](event)  # a taken-over job-end turn's ask


@pytest.mark.parametrize("path", ["capped", "stopped"])
@pytest.mark.asyncio
async def test_a_silent_wakes_running_tool_call_is_audited(wake, monkeypatch, path):
    logged: list[dict] = []
    monkeypatch.setattr(
        handler,
        "sel",
        lambda: SimpleNamespace(log_tool_invocation=lambda **kw: logged.append(kw)),
    )
    call = LLMEvent(kind="tool_call", title="cat notes.txt", tool_call_id="c1")
    events = [call, LLMEvent(kind="text_chunk", text="never shown")]
    if path == "stopped":
        events.insert(0, LLMEvent(kind="text_chunk", text="first"))
    provider = _Provider(events)
    w = wake.start(provider)
    if path == "capped":
        w.count_on(cap=1, spent=1)
    else:
        real = provider.stream_unsolicited

        async def _stopped(timeout=None):
            async for event in real(timeout):
                if event.kind == "tool_call":
                    w.sessions.stops += 1  # Stop just before the engine's call shows up
                yield event

        provider.stream_unsolicited = _stopped
    await w.fire()
    assert [(r["tool_name"], r["outcome"]) for r in logged] == [("cat notes.txt", "invoked")]
    assert "cat notes.txt" not in _thread_text(w.slack)


@pytest.mark.asyncio
async def test_a_wake_turns_agent_switch_ends_a_shared_users_grant(wake, monkeypatch):
    from kiro_crew.slack import thread_trust

    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(
        thread_trust, "end_grants_on_turn_event", lambda key, event: seen.append((key, event.kind))
    )
    w = wake.start(_Provider([LLMEvent(kind="text_chunk", text="job result")]))
    await w.fire()
    assert (_KEY, "text_chunk") in seen  # every event of the wake is shown to the grant check


def test_an_ended_pauses_owed_cap_notice_is_forgotten():
    wake_turns._PAUSED[_KEY] = (time.monotonic() - 1.0, False)  # its pause has ended
    wake_turns._CAP_NOTICE_OWED.add(_KEY)
    wake_turns._wake_allowed("slack:1800000000.000100")  # another thread wakes
    assert _KEY not in wake_turns._PAUSED and _KEY not in wake_turns._CAP_NOTICE_OWED


@pytest.mark.asyncio
async def test_a_cap_notice_a_stop_held_back_is_told_by_the_next_capped_wake(wake, monkeypatch):
    monkeypatch.setattr(dash_bt.stop_notices, "_tell", told := AsyncMock())  # to the model
    provider = _Provider([LLMEvent(kind="text_chunk", text="never shown")])
    w = wake.start(provider)
    w.count_on(cap=1, spent=1)
    await w.sessions.permit.acquire()
    fired = asyncio.ensure_future(w.fire())
    await asyncio.wait_for(w.sessions.claim_waits.wait(), 30)
    w.sessions.stops += 1  # Stop on the first over-cap wake
    w.sessions.permit.release()
    await fired
    assert "the most Kiro Crew allows" not in _thread_text(w.slack) and not told.await_count
    provider = _Provider([LLMEvent(kind="text_chunk", text="also never shown")])
    w.sessions.provider = provider
    assert wake_turns.watch(provider, **_watch_kwargs(w.slack, w.sessions, w.log)) is True
    await w.fire()
    assert _thread_text(w.slack).count("the most Kiro Crew allows") == 1 == told.await_count


@pytest.mark.asyncio
async def test_dropping_a_wake_that_already_ended_never_cancels_the_next_one(wake):
    from types import SimpleNamespace

    provider = _Provider([LLMEvent(kind="text_chunk", text="first result")])
    handle = SimpleNamespace(job_wake_seq=1, job_wake_ended_seq=0)
    provider._client = SimpleNamespace(_handle=handle)
    w = wake.start(provider)
    await w.sessions.permit.acquire()  # a typed turn holds the session
    fired = asyncio.ensure_future(w.fire())  # wake 1 handed off (its number: 1)
    await asyncio.wait_for(w.sessions.claim_waits.wait(), 30)
    w.sessions.stops += 1  # Stop while wake 1 is queued, unread
    # The engine ends wake 1 and starts the next job's wake before the drain reads.
    handle.job_wake_ended_seq, handle.job_wake_seq = 1, 2
    w.sessions.permit.release()
    await fired
    assert provider.cancelled == 0  # a session cancel would end wake 2
    assert "first result" not in _thread_text(w.slack)


def test_a_requeued_wake_keeps_its_number_and_the_hand_off_reads_its_own(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.acp import session_handle_agent_turns as sat
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    start_a = _kas_boundary("turn_start", turnStart=True)
    start_b = _kas_boundary("turn_start", turnStart=True)
    held = [start_a, start_b]  # the store's job wake starts, until a hand-off takes one
    monkeypatch.setattr(
        sat.background_tasks.STORE,
        "holds_job_wake",
        lambda sid, msg: any(frame is msg for frame in held),  # by identity, as the store
    )
    done = asyncio.Event()
    handle = SimpleNamespace(
        _turn_done=done,
        _agent_turn_reading=False,
        _runtime=SimpleNamespace(acp_backend=ACP_BACKEND_KAS),
        _session_id=_SID,
        _job_wake_open=False,
        wake_request_ids=(),
        job_wake_seq=0,
        job_wake_ended_seq=0,
        job_wake_starts=(),
        _job_wake_open_seq=0,
        _agent_turn_start=None,
        _awaited_responses={},
        _abandoned_prompt_id="held",
        _on_agent_turn=None,
    )
    end_a = _kas_boundary("turn_end", stopReason="end_turn")
    for frame in (start_a, end_a, start_b):
        sat._note_queued_frame(handle, frame)
    held[:] = [start_b]  # A was handed off (``is_job_wake`` took it) before the put-back
    for frame in (start_a, end_a, start_b):  # a drain or a request wait puts them back
        sat._note_queued_frame(handle, frame)
    assert handle.job_wake_seq == 2
    assert handle.job_wake_ended_seq == 1  # the replayed end is still A's, not B's
    handle._agent_turn_start = start_a  # the hand-off is for wake A
    provider = SimpleNamespace(_client=SimpleNamespace(_handle=handle))
    assert bt.provider_job_wake_seq(provider) == (1, 1)  # A ended: no cancel reaches B


@pytest.mark.asyncio
async def test_inline_recovery_leaves_a_replacement_session_alone(wake):
    resets: list[str] = []

    async def _reset(key):
        resets.append(key)

    provider = _Provider([])
    w = wake.start(provider)
    w.sessions.reset = _reset
    w.sessions.provider = _Provider([])  # Kill Now replaced the session meanwhile
    await wake_turns.recover_for_typed(w.sessions, _KEY, w.slack, "C1", _THREAD, provider)
    assert w.sessions.failures == 0 and resets == []
    assert "Send your message again" in _thread_text(w.slack)


def test_a_dashboard_owned_sessions_asks_keep_mains_ladder():
    from types import SimpleNamespace

    provider = SimpleNamespace(
        _client=SimpleNamespace(_handle=SimpleNamespace(wake_request_ids=("r1",)))
    )
    assert bt.provider_wake_request(provider, "r1", _KEY) is True
    # A linked thread runs under its dashboard chat's key: main's ladder decides there.
    assert bt.provider_wake_request(provider, "r1", "dashboard:chat-1") is False


def test_only_a_job_wakes_own_asks_are_remembered_whoever_reads_them(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.acp import session_handle_agent_turns as sat
    from kiro_crew.acp.types import JsonRpcMessage
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    wake_start = _kas_boundary("turn_start", turnStart=True)
    monkeypatch.setattr(
        sat.background_tasks.STORE, "holds_job_wake", lambda sid, msg: msg is wake_start
    )

    def _ask(rid: str) -> Any:
        return JsonRpcMessage.from_dict(
            {"jsonrpc": "2.0", "id": rid, "method": "session/request_permission", "params": {}}
        )

    done = asyncio.Event()  # a prompt's turn reads this queue
    handle = SimpleNamespace(
        _turn_done=done,
        _agent_turn_reading=False,
        _runtime=SimpleNamespace(acp_backend=ACP_BACKEND_KAS),
        _session_id=_SID,
        _job_wake_open=False,
        wake_request_ids=(),
        job_wake_seq=0,
        job_wake_ended_seq=0,
        job_wake_starts=(),
        _job_wake_open_seq=0,
        _agent_turn_start=None,
        _awaited_responses={"r": 1},  # a request reader awaits: no hand-off here
        _abandoned_prompt_id=None,
        _on_agent_turn=None,
    )
    sat._note_queued_frame(handle, _ask("own-before"))
    sat._note_queued_frame(handle, wake_start)
    sat._note_queued_frame(handle, _ask("wake-1"))
    sat._note_queued_frame(handle, _kas_boundary("turn_end", stopReason="end_turn"))
    sat._note_queued_frame(handle, _ask("own-after"))
    assert handle.wake_request_ids == ("wake-1",)
    assert (handle.job_wake_seq, handle.job_wake_ended_seq) == (1, 1)  # one wake, ended


@pytest.mark.asyncio
async def test_a_stopped_held_wake_that_compacted_rearms_context_for_the_typed_prompt(
    wake, monkeypatch
):
    calls: list[dict] = []
    monkeypatch.setattr(handler, "rearm_reinjection", lambda s, k, **kw: calls.append(kw))

    async def _review(channel):
        return True

    monkeypatch.setattr(wake_turns, "hold_now", _review)
    provider = _Provider(
        [
            LLMEvent(kind="compaction_status", text="completed"),
            LLMEvent(kind="text_chunk", text="never shown"),
        ]
    )
    w = wake.start(provider)
    await w.fire()  # KAS hands it off; held, the runner leaves it pending
    w.sessions.stops += 1  # a Stop since the hand-off: the typed prompt cancels it
    await w.sessions.permit.acquire()  # the typed turn holds the session
    await wake_turns.read_before_prompt(provider, _KEY)
    assert calls == [{"consumed": False, "landed": True, "compacted": True}]


@pytest.mark.asyncio
async def test_an_inline_wake_leaves_the_typed_turns_working_status_alone(wake):
    provider = _Provider([LLMEvent(kind="text_chunk", text="job result")])
    w = wake.start(provider)
    await w.sessions.permit.acquire()  # the typed turn holds the session, its status set
    await wake_turns.read_before_prompt(provider, _KEY)
    assert "job result" in _thread_text(w.slack)
    assert [a for a in w.slack.actions if a[0] == "set_thread_status"] == []


@pytest.mark.asyncio
async def test_a_failed_wake_send_under_a_typed_turn_books_no_breaker(wake, monkeypatch):
    provider = _Provider([LLMEvent(kind="text_chunk", text="job result")])
    w = wake.start(provider)

    async def _send_fails(turn):
        await turn.book_failure()  # delivery's own verdict for a failed answer send

    monkeypatch.setattr(handler, "_deliver_answer", _send_fails)
    await w.sessions.permit.acquire()  # the typed turn holds the session
    await wake_turns.read_before_prompt(provider, _KEY)
    assert w.sessions.failures == 0


@pytest.mark.asyncio
async def test_a_thread_the_dashboard_disconnected_gets_no_wake_output(wake):
    provider = _Provider([LLMEvent(kind="text_chunk", text="job result")])
    w = wake.start(provider)
    w.sessions.paused = True
    await w.fire()
    assert provider.read == 0 and provider.pending  # left for the next message
    assert w.slack.actions == [] and w.log.rows == []


@pytest.mark.asyncio
async def test_a_stop_while_the_wake_waits_for_the_session_drains_it_unposted(wake):
    provider = _Provider([LLMEvent(kind="text_chunk", text="after the stop")])
    w = wake.start(provider)
    await w.sessions.permit.acquire()  # a typed turn holds the session
    fired = asyncio.ensure_future(w.fire())
    await asyncio.wait_for(w.sessions.claim_waits.wait(), 30)  # the runner waits
    w.sessions.stops += 1  # `!stop` finds nothing running
    w.sessions.permit.release()
    await fired
    assert provider.cancelled == 1
    assert "after the stop" not in _thread_text(w.slack)
    assert w.log.rows == []


@pytest.mark.parametrize("cap", ["thread", "gateway", "raced"])
@pytest.mark.asyncio
async def test_past_a_cap_a_wake_is_cancelled_and_the_thread_told_once(wake, monkeypatch, cap):
    w = wake.start(_Provider([LLMEvent(kind="text_chunk", text="first")]))
    state = w.count_on(cap=1 if cap == "thread" else None)
    for n in range(0 if cap == "thread" else dash_bt.GATEWAY_WAKE_CAP - 1):
        assert dash_bt.wake_allowed(state, f"chat-{n}") is True  # dashboard chats' wakes
    expire = wake_turns._expire_options

    async def _expire(key):  # raced: a chat takes the last slot between the check and count
        assert cap != "raced" or dash_bt.wake_allowed(state, "chat-last") is True
        await expire(key)

    monkeypatch.setattr(wake_turns, "_expire_options", _expire)
    monkeypatch.setattr(dash_bt.stop_notices, "_tell", told := AsyncMock())  # to the model
    await w.fire()
    for _ in range(2):
        w.sessions.provider = provider = _Provider([LLMEvent(kind="text_chunk", text="late")])
        assert wake_turns.watch(provider, **_watch_kwargs(w.slack, w.sessions, w.log)) is True
        await w.fire()
        assert provider.cancelled == 1
    text = _thread_text(w.slack)
    assert "first" in text and "late" not in text
    assert text.count("the most Kiro Crew allows") == 1
    assert ("across all chats" in text) is (cap != "thread")
    told.assert_awaited_once()


def test_a_pinned_answer_or_a_linked_key_registers_no_watch(monkeypatch):
    import kiro_crew.agent_sdk as sdk

    registered: list[Any] = []
    monkeypatch.setattr(sdk, "watch_agent_turns", lambda p, cb: registered.append(cb) or True)
    monkeypatch.setattr(bt, "provider_session", lambda p: (_SID, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda p: True)
    kwargs = _watch_kwargs(MockSlackClient(), _Sessions(None), skip=True)
    assert wake_turns.watch(_Provider([]), **kwargs) is False
    linked = _watch_kwargs(MockSlackClient(), _Sessions(None), session_key="dashboard:chat-1")
    assert wake_turns.watch(object(), **linked) is False
    assert registered == []


@pytest.mark.asyncio
async def test_in_a_review_channel_the_wake_waits_for_the_next_message(wake, monkeypatch):
    async def _review(channel):
        return True

    monkeypatch.setattr(wake_turns, "hold_now", _review)
    provider = _Provider([LLMEvent(kind="text_chunk", text="unreviewed")])
    w = wake.start(provider)
    await w.fire()
    assert provider.read == 0 and provider.pending is True
    assert "unreviewed" not in _thread_text(w.slack)


@pytest.mark.asyncio
async def test_a_turn_ceiling_refusal_stops_the_runner_instead_of_retrying(wake):
    from kiro_crew.messaging.turn_ceiling import TurnCeilingExceeded

    provider = _Provider([LLMEvent(kind="text_chunk", text="over the ceiling")])
    w = wake.start(provider)
    w.sessions.ceiling = TurnCeilingExceeded("paused", announce=False)
    await w.fire()
    assert provider.read == 0
    assert [e for e in w.sessions.events if e[0] == "release"] == [("release", True)]


@pytest.mark.asyncio
async def test_a_turn_ceiling_refusal_leaves_the_wake_unread_and_held(wake, monkeypatch):
    from kiro_crew.messaging.turn_ceiling import TurnCeilingExceeded

    taken: list[str] = []
    refuse = [True]
    real_gate = handler.turn_ceiling.gate

    def _gate(key, begin):
        if not refuse[0]:
            return real_gate(key, begin)

        def _refused():
            raise TurnCeilingExceeded("paused", announce=False)

        return _refused

    monkeypatch.setattr(bt.STORE, "take_wake", lambda sid: taken.append(sid))
    monkeypatch.setattr(handler.turn_ceiling, "gate", _gate)  # the gate itself refuses
    w = wake.start(_Provider([LLMEvent(kind="text_chunk", text="over the ceiling")]))
    await w.fire()
    assert taken == []  # still unread: its idle hold stays for the next message
    refuse[0] = False
    await w.fire()
    assert taken == [_SID]  # read once the turn is admitted


@pytest.mark.asyncio
async def test_a_stop_pressed_before_the_stream_opens_drains_the_wake_unposted(wake, monkeypatch):
    provider = _Provider([LLMEvent(kind="text_chunk", text="after the stop")])
    w = wake.start(provider)

    async def _stop_while_publishing(sessions, key):
        w.sessions.stops += 1

    monkeypatch.setattr(handler, "publish_turn_identity", _stop_while_publishing)
    await w.fire()
    assert provider.read == 1 and provider.cancelled == 1
    assert "after the stop" not in _thread_text(w.slack)
    assert w.log.rows == []


@pytest.mark.asyncio
async def test_a_wake_on_a_replaced_session_is_not_dropped_by_the_old_runner(wake):
    gate = asyncio.Event()
    old = _Provider(
        [LLMEvent(kind="text_chunk", text="old "), LLMEvent(kind="text_chunk", text="end")],
        gate=gate,
    )
    w = wake.start(old)
    w.callbacks[-1]()
    await async_wait_until(lambda: old.read == 1)
    # The session is replaced while the old runner is still inside its turn.
    new = _Provider([LLMEvent(kind="text_chunk", text="from the new session")])
    w.sessions.provider = new
    assert wake_turns.watch(new, **_watch_kwargs(w.slack, w.sessions, w.log)) is True
    w.callbacks[-1]()  # the new session's wake, while the old runner still runs
    gate.set()
    await async_wait_until(lambda: not wake_turns._RUNNERS and new.read == 1)
    assert new.read == 1
    assert "from the new session" in _thread_text(w.slack)


def test_a_review_channel_turn_still_watches_so_its_wake_is_kept(monkeypatch):
    from types import SimpleNamespace

    turn = SimpleNamespace(
        slack=None,
        sessions=_Sessions(None),
        channel="C1",
        thread_ts=_THREAD,
        reply_ts=_THREAD,
        team_id="T1",
        approval_mode="interactive",
        context_builder=None,
        conversation_log=None,
        consolidator=None,
        cron_service=None,
        subagent_manager=None,
        task_runner=None,
        channel_agent=None,
        route_pinned=False,
        channel_activation="review",
        user_id="UOWNER",
    )
    assert wake_turns.thread_kwargs(turn, _KEY, "default", "default")["skip"] is False
    turn.route_pinned = True
    # A pinned answer in its own native thread is that thread's turn: it watches.
    assert wake_turns.thread_kwargs(turn, _KEY, "default", "default")["skip"] is False
    # One that answers for another conversation does not.
    assert wake_turns.thread_kwargs(turn, "cron:nightly", "default", "default")["skip"] is True


@pytest.mark.asyncio
async def test_a_switch_to_review_while_the_runner_waits_posts_nothing(wake, monkeypatch):
    reads = iter([False, True])

    async def _review(channel):
        return next(reads)

    monkeypatch.setattr(wake_turns, "hold_now", _review)
    provider = _Provider([LLMEvent(kind="text_chunk", text="unreviewed")])
    w = wake.start(provider)
    await w.fire()
    assert provider.read == 0 and provider.pending is True
    assert w.sessions.events == [("release", True)]


@pytest.mark.parametrize("activation,held", [("review", True), ("off", True), ("mention", False)])
@pytest.mark.asyncio
async def test_review_and_off_channels_hold_the_wake(monkeypatch, activation, held):
    from types import SimpleNamespace

    cfg = SimpleNamespace(channel_config=lambda channel: SimpleNamespace(activation=activation))
    monkeypatch.setattr(handler, "_orch_cfg", cfg)
    assert await wake_turns.hold_now("C1") is held


@pytest.mark.asyncio
async def test_a_stop_while_the_runner_prepares_drains_the_wake_unposted(wake, monkeypatch):
    provider = _Provider([LLMEvent(kind="text_chunk", text="after the stop")])
    w = wake.start(provider)
    real = wake_turns._live_slack

    async def _stop_during_reconnect(fallback):
        w.sessions.stops += 1  # a Stop while the runner already holds the permit
        return await real(fallback)

    monkeypatch.setattr(wake_turns, "_live_slack", _stop_during_reconnect)
    await w.fire()
    assert provider.cancelled == 1
    assert "after the stop" not in _thread_text(w.slack)


@pytest.mark.asyncio
async def test_a_held_wake_spends_no_slot_of_the_thread_cap(wake, monkeypatch):
    # Held at the admission check under the permit.
    held = [False, True]

    async def _hold(channel):
        return held.pop(0) if held else False

    monkeypatch.setattr(wake_turns, "hold_now", _hold)
    w = wake.start(_Provider([LLMEvent(kind="text_chunk", text="held")]))
    w.count_on(cap=1)
    await w.fire()
    assert not held and "held" not in _thread_text(w.slack)
    provider = _Provider([LLMEvent(kind="text_chunk", text="the first counted wake")])
    w.sessions.provider = provider
    assert wake_turns.watch(provider, **_watch_kwargs(w.slack, w.sessions, w.log)) is True
    await w.fire()
    assert "the first counted wake" in _thread_text(w.slack)


def test_a_thread_bound_to_a_bot_or_never_recorded_stays_off(monkeypatch):
    _jobs_on(monkeypatch)
    assert jobs.session_gets_jobs(_KEY, "default", _CAPS) is True
    bt.note_slack_binding(_KEY, bound=True)  # `!bot` or a channel's Crew agent record
    assert jobs.session_gets_jobs(_KEY, "default", _CAPS) is False
    other = f"{SLACK_NAMESPACE}:1700000000.000999"  # no typed turn recorded it
    assert jobs.session_gets_jobs(other, "default", _CAPS) is False


@pytest.mark.asyncio
async def test_a_wake_of_a_thread_taken_over_stops_holding_its_session(wake, monkeypatch):
    from kiro_crew.acp.kas_background_jobs import observe_frame

    w = wake.start(_Provider([LLMEvent(kind="text_chunk", text="old conversation")]))
    _engine_runs_a_wake()
    observe_frame(_SID, _kas_boundary("turn_end", stopReason="end_turn"))  # ended, unread
    assert _KEY in bt.STORE.busy_session_keys()
    monkeypatch.setattr(w.sessions, "get_session_for_thread", lambda ts: "dashboard:chat-9")
    await w.fire()
    assert _KEY not in bt.STORE.busy_session_keys()  # nothing reads it: idle expiry applies
    bt.STORE.take_wake(_SID)  # an unlink routes the thread back, and its reader takes it
    assert bt.STORE.wake_task_id(_SID) == "j1"  # the job's identity is still there


@pytest.mark.asyncio
async def test_a_wake_after_the_thread_moved_to_another_chat_posts_nothing(wake, monkeypatch):
    provider = _Provider([LLMEvent(kind="text_chunk", text="old conversation")])
    w = wake.start(provider)
    # A dashboard chat was connected to the thread since the job started.
    monkeypatch.setattr(w.sessions, "get_session_for_thread", lambda ts: "dashboard:chat-9")
    await w.fire()
    assert provider.read == 0
    assert "old conversation" not in _thread_text(w.slack)
    turn = type("T", (), {})()
    turn.__dict__.update(
        _watch_kwargs(w.slack, w.sessions),
        route_pinned=True,
        channel_activation=None,
        user_id="UOWNER",
        cron_service=None,
        subagent_manager=None,
        task_runner=None,
        channel_agent=None,
        context_builder=None,
        consolidator=None,
    )
    assert wake_turns.thread_kwargs(turn, _KEY, "default", "default")["skip"] is True


@pytest.mark.asyncio
async def test_a_channel_the_policy_no_longer_admits_holds_the_wake(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.slack import channel_policy

    cfg = SimpleNamespace(channel_config=lambda channel: SimpleNamespace(activation="mention"))
    monkeypatch.setattr(handler, "_orch_cfg", cfg)
    monkeypatch.setattr(channel_policy, "channel_refusal", lambda channel, **kw: "not allowed")
    assert await wake_turns.hold_now("C1") is True
    monkeypatch.setattr(channel_policy, "channel_refusal", lambda channel, **kw: "")
    assert await wake_turns.hold_now("C1") is False


@pytest.mark.asyncio
async def test_slack_removed_from_the_channels_policy_holds_the_wake(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.slack import channel_policy

    cfg = SimpleNamespace(channel_config=lambda channel: SimpleNamespace(activation="mention"))
    monkeypatch.setattr(handler, "_orch_cfg", cfg)
    monkeypatch.setattr(channel_policy, "channel_refusal", lambda channel, **kw: "")
    permitted = [False]

    async def _permitted(name):
        return permitted[0]

    monkeypatch.setattr(handler, "channel_inbound_permitted", _permitted)
    assert await wake_turns.hold_now("C1") is True
    permitted[0] = True
    assert await wake_turns.hold_now("C1") is False


@pytest.mark.asyncio
async def test_a_failed_compaction_in_a_wake_is_a_failure_and_resets_the_session(wake):
    provider = _Provider([LLMEvent(kind="text_chunk", text="partial")])
    w = wake.start(provider)
    resets: list[str] = []

    async def _reset(key):
        resets.append(key)

    w.sessions.reset = _reset
    real = provider.stream_unsolicited

    async def _compaction_fails(timeout=None):
        async for event in real(timeout):
            if event.kind == "complete":
                event = LLMEvent(kind="complete", stop_reason=handler.STOP_REASON_COMPACTION_FAILED)
            yield event

    provider.stream_unsolicited = _compaction_fails
    await w.fire()
    assert w.sessions.failures == 1 and w.sessions.successes == 0
    assert resets == [_KEY]
    assert wake_turns._FAILED_REPLY in _thread_text(w.slack)


@pytest.mark.parametrize("mode", ["auto", "interactive"])
@pytest.mark.asyncio
async def test_every_ask_in_a_wake_no_owners_turn_started_is_denied_before_any_rung(
    wake, monkeypatch, mode
):
    monkeypatch.setattr(handler, "is_session_trusted", lambda key: True)
    monkeypatch.setattr(handler, "is_yolo_mode", lambda: True)
    ask = LLMEvent(kind="permission_request", title="ls", request_id="req-a")
    provider = _Provider([ask, LLMEvent(kind="text_chunk", text="ok")])
    w = wake.start(provider, approval_mode=mode)
    await w.fire()
    assert provider.approved == [] and provider.rejected == ["req-a"]


@pytest.mark.asyncio
async def test_a_failure_the_breaker_already_reset_is_not_reset_again(wake):
    provider = _Provider([LLMEvent(kind="text_chunk", text="partial")])
    w = wake.start(provider)
    resets: list[str] = []

    async def _reset(key):
        resets.append(key)

    async def _breaker_trips(key):
        w.sessions.failures += 1
        return True  # at its threshold the breaker reset the session itself

    w.sessions.reset = _reset
    w.sessions.record_failure = _breaker_trips
    real = provider.stream_unsolicited

    async def _compaction_fails(timeout=None):
        async for event in real(timeout):
            if event.kind == "complete":
                event = LLMEvent(kind="complete", stop_reason=handler.STOP_REASON_COMPACTION_FAILED)
            yield event

    provider.stream_unsolicited = _compaction_fails
    await w.fire()
    assert w.sessions.failures == 1 and resets == []


@pytest.mark.asyncio
async def test_an_unfinished_wake_is_a_failure_and_resets_the_session(wake):
    provider = _Provider([LLMEvent(kind="text_chunk", text="partial")])
    w = wake.start(provider)
    resets: list[str] = []

    async def _reset(key):
        resets.append(key)

    w.sessions.reset = _reset
    real = provider.stream_unsolicited

    async def _times_out(timeout=None):
        async for event in real(timeout):
            if event.kind == "complete":
                event = LLMEvent(kind="complete", stop_reason="timeout")
            yield event

    provider.stream_unsolicited = _times_out
    await w.fire()
    assert w.sessions.failures == 1 and w.sessions.successes == 0
    assert resets == [_KEY]


@pytest.mark.asyncio
async def test_a_failed_wake_resets_only_after_its_reply_row(wake):
    provider = _Provider([LLMEvent(kind="text_chunk", text="partial")])
    w = wake.start(provider)

    async def _reset(key):
        w.sessions.events.append(("reset", key))

    async def _record_failure(key):
        w.sessions.events.append(("failure", key))
        w.sessions.failures += 1
        return False

    w.sessions.reset = _reset
    w.sessions.record_failure = _record_failure
    real = provider.stream_unsolicited

    async def _times_out(timeout=None):
        async for event in real(timeout):
            if event.kind == "complete":
                event = LLMEvent(kind="complete", stop_reason="timeout")
            yield event

    provider.stream_unsolicited = _times_out
    await w.fire()
    # A reset lets a queued message run: the failed reply's row is written first.
    assert w.sessions.events == [
        ("row", "assistant"),
        ("failure", _KEY),
        ("reset", _KEY),
        ("release", True),
    ]


@pytest.mark.asyncio
async def test_a_stop_while_the_reader_opens_cancels_and_posts_nothing(wake):
    ask = LLMEvent(kind="permission_request", title="rm -rf build", request_id="req-9")
    provider = _Provider([LLMEvent(kind="text_chunk", text="after the stop"), ask])
    w = wake.start(provider)
    w.count_on()
    real = provider.stream_unsolicited

    async def _stopped_on_open(timeout=None):
        w.sessions.stops += 1  # Stop lands while the reader resolves its timeout
        async for event in real(timeout):
            yield event

    provider.stream_unsolicited = _stopped_on_open
    await w.fire()
    assert provider.cancelled == 1
    assert provider.rejected == ["req-9"] and provider.approved == []
    assert "after the stop" not in _thread_text(w.slack)
    assert w.log.rows == []
    assert not dash_bt._registry(w.state)["thread_wakes"].get(_KEY)  # it spends no cap slot


@pytest.mark.asyncio
async def test_a_stop_after_the_first_chunk_shows_no_later_chunk(wake):
    ask = LLMEvent(kind="permission_request", title="rm -rf build", request_id="req-7")
    provider = _Provider(
        [
            LLMEvent(kind="text_chunk", text="first words"),
            LLMEvent(kind="text_chunk", text="after the stop"),
            ask,
        ]
    )
    w = wake.start(provider)
    w.slack._stream_enabled = True  # the reply streams, as on a live workspace
    real = provider.stream_unsolicited

    async def _stopped_mid_stream(timeout=None):
        async for event in real(timeout):
            if event.text == "after the stop":
                w.sessions.stops += 1  # `!stop` lands after the first chunk was read
            yield event

    provider.stream_unsolicited = _stopped_mid_stream
    await w.fire()
    assert provider.cancelled == 1
    assert provider.rejected == ["req-7"] and provider.approved == []
    assert "after the stop" not in _thread_text(w.slack)
    assert w.log.rows == []
    # The partial reply's stream is closed, not left streaming until Slack times it out.
    assert [a for a in w.slack.actions if a[0] == "stop_stream"]


@pytest.mark.asyncio
async def test_a_wake_spends_the_threads_last_options_buttons(wake, monkeypatch):
    from kiro_crew.dashboard import chat_utils_slack_options

    spent: list[str] = []

    async def _expire(state, key, ts=None):
        spent.append(key)

    monkeypatch.setattr(chat_utils_slack_options, "expire_slack_options", _expire)
    w = wake.start(_Provider([LLMEvent(kind="text_chunk", text="job result")]))
    await w.fire()
    assert spent == [_KEY]  # the runner's wake moves past the last question
    provider = _Provider([LLMEvent(kind="text_chunk", text="second result")])
    w.sessions.provider = provider
    assert wake_turns.watch(provider, **_watch_kwargs(w.slack, w.sessions, w.log)) is True
    await w.sessions.permit.acquire()  # a typed turn holds the session
    await wake_turns.read_before_prompt(provider, _KEY)
    # Inline: once as it starts, once more after it, for a control the wake posted.
    assert spent == [_KEY, _KEY, _KEY]
    # A dashboard chat took the thread over: the held wake spends nothing of the new
    # owner's, only the typed prompt's own session after it.
    spent.clear()
    provider = _Provider([LLMEvent(kind="text_chunk", text="third result")])
    w.sessions.provider = provider
    assert wake_turns.watch(provider, **_watch_kwargs(w.slack, w.sessions, w.log)) is True
    w.sessions.get_session_for_thread = lambda ts: "dashboard:new-owner"
    await wake_turns.read_before_prompt(provider, _KEY)
    assert spent == [_KEY]


@pytest.mark.parametrize("code_channel", [False, True])
def test_a_code_channel_top_level_turn_starts_no_wake_runner(monkeypatch, code_channel):
    import importlib
    from types import SimpleNamespace

    from kiro_crew.slack import transport_dispatch

    joined_code_channel = transport_dispatch.joined_code_channel

    golden = importlib.import_module("test_slack_golden_transcript")
    monkeypatch.setattr(transport_dispatch, "_get_default_agent", lambda: "")
    monkeypatch.setattr(
        transport_dispatch, "_hydrate_thread_overrides", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(transport_dispatch, "_hydrate_conv_flags", lambda *a, **k: None)
    monkeypatch.setattr(transport_dispatch, "_thread_agents", {})
    monkeypatch.setattr(transport_dispatch, "session_store_for_turn", AsyncMock(return_value=None))
    monkeypatch.setattr(
        joined_code_channel,
        "verdict_record",
        lambda channel, ts: SimpleNamespace() if code_channel else None,
    )
    skips: list[bool] = []
    monkeypatch.setattr(wake_turns, "watch", lambda client, **kw: skips.append(kw["skip"]))
    bound: list[bool] = []
    monkeypatch.setattr(bt, "note_slack_binding", lambda key, **kw: bound.append(kw["bound"]))

    class _Driver:
        last_stop_reason = ""
        completion_observed = True

        def __init__(self, _client: Any, _renderer: Any, **kwargs: Any) -> None:
            pass

        async def run(self, _message: str) -> str:
            return "ok"

    monkeypatch.setattr(transport_dispatch, "TurnDriver", _Driver)
    provider = golden.ScriptedProvider([])
    provider._agent = "a"
    builder = MagicMock()
    builder.build_message = MagicMock(return_value=("hello", None))
    try:
        asyncio.run(
            asyncio.wait_for(
                transport_dispatch.handle_message_transport(
                    golden.RecordingSlackClient(),
                    golden.FakeSessions(provider),
                    "C1",
                    "hello",
                    None,
                    "1700000000.000100",
                    "U_OWNER",
                    context_builder=builder,
                ),
                60,
            )
        )
    except Exception:  # noqa: BLE001 -- only the watch's registration is pinned here
        pass
    # Answered on the channel timeline: no runner would follow it there, so the session
    # starts with jobs off too (an auto-moved call's result would reach nobody).
    assert skips == [code_channel]
    assert bound == [code_channel]


@pytest.mark.asyncio
async def test_a_stop_while_a_wake_is_held_still_drops_it_later(wake, monkeypatch):
    held = [True]

    async def _hold(channel):
        return held[0]

    monkeypatch.setattr(wake_turns, "hold_now", _hold)
    provider = _Provider([LLMEvent(kind="text_chunk", text="after the stop")])
    w = wake.start(provider)
    await w.fire()  # review mode: the runner leaves the wake pending
    assert provider.pending
    w.sessions.stops += 1  # `!stop` finds nothing running
    held[0] = False  # the thread answers again
    await w.sessions.permit.acquire()  # the next typed message holds the session
    await wake_turns.read_before_prompt(provider, _KEY)
    assert provider.cancelled == 1
    assert "after the stop" not in _thread_text(w.slack)


def _kas_frame(update: dict) -> Any:
    from kiro_crew.acp.types import JsonRpcMessage

    return JsonRpcMessage.from_dict(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {"sessionId": _SID, "update": update},
        }
    )


def _kas_boundary(kind: str, **kiro: Any) -> Any:
    return _kas_frame(
        {"sessionUpdate": "session_info_update", "_meta": {"kiro": {"kind": kind, **kiro}}}
    )


def _kas_job_end() -> Any:
    return _kas_frame(
        {
            "sessionUpdate": "user_message_chunk",
            "content": {"type": "text", "text": "[JOB NOTIFICATION] ..."},
            "_meta": {"kiro": {"notification": {"kind": "system-notification", "jobId": "j1"}}},
        }
    )


class _GateRequest(dict):
    """The request the owner-data gate judges: its arrival snapshots, as a mapping."""


def _engine_runs_a_wake(key: str = _KEY) -> None:
    """KAS's own frames for a job's end and its wake turn, as the reader sees them."""
    from kiro_crew.acp.kas_background_jobs import observe_frame

    bt.STORE.note_wake_notification(_SID, "j1")
    bt.STORE.bind(_SID, key, None)
    observe_frame(_SID, _kas_job_end())
    observe_frame(_SID, _kas_boundary("turn_start", turnStart=True))


def test_the_engine_running_a_job_wake_closes_owner_data_until_its_turn_end():
    from kiro_crew.acp.kas_background_jobs import observe_frame
    from kiro_crew.dashboard import shared_turn

    _engine_runs_a_wake()
    # Whoever reads it (a runner, a typed prompt's drain, or nobody yet while a request
    # reader awaits): the flag is the engine's own boundary, kept per ACP session.
    assert shared_turn._marked_for(_GateRequest(), _KEY) is True
    # An MCP reload swaps the session's handle, not its session: the re-watch binds the
    # same session id to the same key again, and the flag stays.
    bt.STORE.bind(_SID, _KEY, None)
    assert shared_turn._marked_for(_GateRequest(), _KEY) is True
    observe_frame(_SID, _kas_boundary("turn_end", stopReason="end_turn"))
    assert shared_turn._marked_for(_GateRequest(), _KEY) is False


@pytest.mark.asyncio
async def test_a_member_only_thread_keeps_memory_after_a_wake(wake):
    from kiro_crew.acp.kas_background_jobs import observe_frame
    from kiro_crew.slack import turn_requester

    _engine_runs_a_wake()
    w = wake.start(_Provider([LLMEvent(kind="text_chunk", text="job result")]))
    await w.fire()  # the runner reads and posts the wake
    observe_frame(_SID, _kas_boundary("turn_end", stopReason="end_turn"))
    # The wake added no sender: the members' record is as before it.
    assert turn_requester.session_senders(_KEY) is None
    assert turn_requester.shared_session_marked(_KEY) is False


def test_the_owners_typed_prompt_after_a_wake_is_not_fenced():
    from kiro_crew.acp.kas_background_jobs import observe_frame
    from kiro_crew.dashboard import shared_turn

    _engine_runs_a_wake()
    # The engine moves on to the owner's prompt: the wake's turn is over.
    observe_frame(_SID, _kas_boundary("turn_start", turnStart=True, userMessageTag="m1"))
    assert shared_turn._marked_for(_GateRequest(), _KEY) is False


def test_a_dashboard_chats_wake_and_a_replaced_session_keep_mains_rules():
    from kiro_crew.dashboard import shared_turn

    _engine_runs_a_wake("dashboard:chat-1")
    assert shared_turn._marked_for(_GateRequest(), "dashboard:chat-1") is False
    _engine_runs_a_wake()
    bt.STORE.bind("sess-successor", _KEY, _ignore_listener)  # the key's session was replaced
    assert shared_turn._marked_for(_GateRequest(), _KEY) is False


def _ignore_listener(*_args: Any) -> None:
    return None


def test_a_running_wakes_record_outlives_the_store_trim(monkeypatch):
    from kiro_crew.dashboard import shared_turn

    _engine_runs_a_wake()
    monkeypatch.setattr(bt, "MAX_SESSIONS", 3)
    for n in range(5):  # typed turns in new threads bind new sessions
        bt.STORE.bind(f"sess-other-{n}", f"slack:1800000{n:03d}.000100", _ignore_listener)
        bt.STORE.note_wake_notification(f"sess-other-{n}", "jx")
    assert shared_turn._marked_for(_GateRequest(), _KEY) is True


def test_a_member_lesson_save_is_refused_while_a_wake_runs(monkeypatch):
    from kiro_crew.dashboard import shared_turn

    _engine_runs_a_wake()
    monkeypatch.setattr(shared_turn, "session_all_members", lambda key: True)
    monkeypatch.setattr(shared_turn, "running_turn_member", lambda key: ("person:m", object()))
    called: list[bool] = []

    async def _handler(request):
        called.append(True)

    request = _GateRequest(internal_auth=True)
    request.method, request.path = "POST", "/api/lessons"
    request.headers = {"X-Session-Key": _KEY}
    request.remote = ""
    response = asyncio.run(shared_turn.shared_turn_owner_data_middleware(request, _handler))
    # Even a member-only thread's lesson save: no member's message opened the wake.
    assert called == [] and response.status == 403


def test_an_unreadable_wake_state_fails_closed_for_native_slack_only(monkeypatch):
    from kiro_crew.dashboard import shared_turn

    def _broken():
        raise RuntimeError("store unreadable")

    monkeypatch.setattr(bt.STORE, "unattended_wake_keys", _broken)
    assert shared_turn._marked_for(_GateRequest(), _KEY) is True
    assert shared_turn._marked_for(_GateRequest(), "dashboard:chat-1") is False


@pytest.mark.asyncio
async def test_a_wake_whose_send_fails_still_records_its_reply(wake):
    provider = _Provider([LLMEvent(kind="text_chunk", text="job result")])
    w = wake.start(provider)
    real_post = w.slack.post_message

    async def _refused(channel, text, thread_ts=None):
        if "job result" in text:
            raise RuntimeError("slack refused the post")
        return await real_post(channel, text, thread_ts)

    real_update = w.slack.update_message

    async def _refused_update(channel, ts, text="", blocks=None):
        if "job result" in (text or ""):
            raise RuntimeError("slack refused the update")
        return await real_update(channel, ts, text, blocks)

    w.slack.post_message = _refused
    w.slack.update_message = _refused_update
    await w.fire()
    assert "job result" not in _thread_text(w.slack)  # the answer never reached Slack
    assert [r["content"] for r in w.log.rows] == ["job result"]


@pytest.mark.asyncio
async def test_a_stopped_over_cap_wake_posts_no_cap_notice(wake):
    provider = _Provider([LLMEvent(kind="text_chunk", text="never shown")])
    w = wake.start(provider)
    w.count_on(cap=1, spent=1)
    await w.sessions.permit.acquire()  # the wake waits behind a typed turn
    fired = asyncio.ensure_future(w.fire())
    await asyncio.wait_for(w.sessions.claim_waits.wait(), 30)
    w.sessions.stops += 1  # `!stop` after the hand-off
    w.sessions.permit.release()
    await fired
    assert "the most Kiro Crew allows" not in _thread_text(w.slack)


@pytest.mark.asyncio
async def test_a_new_hand_off_takes_a_fresh_stop_count(wake):
    provider = _Provider([LLMEvent(kind="text_chunk", text="first")])
    w = wake.start(provider)
    await w.sessions.permit.acquire()  # a typed turn holds the session
    fired = asyncio.ensure_future(w.fire())  # KAS hands off a wake
    await asyncio.wait_for(w.sessions.claim_waits.wait(), 30)
    provider.pending = False  # the typed prompt's drain took it over
    w.sessions.release(_KEY)
    await fired
    w.sessions.stops += 1  # a Stop later, while the session is idle
    provider.events = [LLMEvent(kind="text_chunk", text="second result")]
    provider.pending = True  # another job ends on the same session
    await w.fire()
    assert "second result" in _thread_text(w.slack) and provider.cancelled == 0


@pytest.mark.asyncio
async def test_a_failed_standalone_wake_send_books_after_its_row(wake, monkeypatch):
    provider = _Provider([LLMEvent(kind="text_chunk", text="job result")])
    w = wake.start(provider)

    async def _record_failure(key):
        w.sessions.events.append(("failure", key))
        return False

    w.sessions.record_failure = _record_failure

    async def _send_fails(turn):
        await turn.book_failure()  # delivery's verdict for a refused answer send
        await wake_turns.save_wake_reply(turn)

    monkeypatch.setattr(handler, "_deliver_answer", _send_fails)
    await w.fire()
    # A breaker reset retires the permit: it waits until the reply's row is written.
    assert w.sessions.events[:2] == [("row", "assistant"), ("failure", _KEY)]


@pytest.mark.asyncio
async def test_a_stopped_held_wake_drained_before_a_prompt_takes_its_origin(wake, monkeypatch):
    async def _review(channel):
        return True

    monkeypatch.setattr(wake_turns, "hold_now", _review)
    taken: list[str] = []
    monkeypatch.setattr(bt.STORE, "take_wake", lambda sid: taken.append(sid))
    provider = _Provider([LLMEvent(kind="text_chunk", text="never shown")])
    w = wake.start(provider)
    await w.fire()  # KAS hands it off; held, the runner leaves it pending
    w.sessions.stops += 1  # a Stop since the hand-off: the typed prompt cancels it
    await w.sessions.permit.acquire()
    await wake_turns.read_before_prompt(provider, _KEY)
    assert taken == [_SID]


@pytest.mark.asyncio
async def test_a_stop_after_admission_held_a_wake_still_drops_it_later(wake, monkeypatch):
    held = [False, True]  # passes the runner's first check, then admission holds it

    async def _hold(channel):
        return held.pop(0) if held else False

    monkeypatch.setattr(wake_turns, "hold_now", _hold)
    provider = _Provider([LLMEvent(kind="text_chunk", text="after the stop")])
    w = wake.start(provider)
    await w.fire()
    assert provider.pending
    w.sessions.stops += 1  # `!stop` finds nothing running
    await w.sessions.permit.acquire()  # the next typed message holds the session
    await wake_turns.read_before_prompt(provider, _KEY)
    assert provider.cancelled == 1
    assert "after the stop" not in _thread_text(w.slack)


@pytest.mark.asyncio
async def test_a_retired_sessions_stop_count_never_drops_its_successors_wake(wake, monkeypatch):
    held = [True]

    async def _hold(channel):
        return held[0]

    monkeypatch.setattr(wake_turns, "hold_now", _hold)
    old = _Provider([LLMEvent(kind="text_chunk", text="old result")])
    w = wake.start(old)
    await w.fire()  # held: the old wake stays pending with its hand-off count
    w.sessions.stops += 1  # a Stop on the old session
    held[0] = False
    # The old session is retired; its successor's job ends later.
    new = _Provider([LLMEvent(kind="text_chunk", text="new result")])
    w.sessions.provider = new
    assert wake_turns.watch(new, **_watch_kwargs(w.slack, w.sessions, w.log)) is True
    await w.fire()
    assert new.cancelled == 0 and "new result" in _thread_text(w.slack)


@pytest.mark.asyncio
async def test_a_stopped_held_wake_that_failed_compaction_is_owed_a_reset(wake, monkeypatch):
    async def _review(channel):
        return True

    monkeypatch.setattr(wake_turns, "hold_now", _review)
    provider = _Provider([LLMEvent(kind="text_chunk", text="never shown")])
    w = wake.start(provider)
    real = provider.stream_unsolicited

    async def _compaction_fails(timeout=None):
        async for event in real(timeout):
            if event.kind == "complete":
                event = LLMEvent(kind="complete", stop_reason=handler.STOP_REASON_COMPACTION_FAILED)
            yield event

    provider.stream_unsolicited = _compaction_fails
    await w.fire()  # KAS hands it off; held, the runner leaves it pending
    w.sessions.stops += 1  # a Stop since the hand-off: the typed prompt cancels it
    await w.sessions.permit.acquire()  # the typed turn holds the session
    # The engine may still count it running: the typed caller resets before sending.
    assert await wake_turns.read_before_prompt(provider, _KEY) is True


@pytest.mark.asyncio
async def test_a_stopped_wakes_stream_is_closed_past_a_native_stop_fence(wake):
    from kiro_crew.slack.agent_sessions import fence

    provider = _Provider([LLMEvent(kind="text_chunk", text="first words")])
    w = wake.start(provider)
    w.slack._stream_enabled = True
    closed: list[bool] = []
    real_stop = w.slack.stop_stream

    async def _fenced_stop(channel, ts, *args, **kwargs):
        # A real client drops a write the native Stop fence muted.
        closed.append(not fence.turn_muted(channel, ts=ts))
        return await real_stop(channel, ts, *args, **kwargs)

    w.slack.stop_stream = _fenced_stop
    real = provider.stream_unsolicited

    async def _stopped_natively(timeout=None):
        async for event in real(timeout):
            if event.kind == "complete":
                # Slack's Stop muted this turn's scope without naming its stream.
                scope = fence.current_scope()
                assert scope is not None
                scope.messages.update(a[1]["ts"] for a in w.slack.actions if a[0] == "start_stream")
                fence.mute_turns("C1", _THREAD)
                w.sessions.stops += 1
            yield event

    provider.stream_unsolicited = _stopped_natively
    await w.fire()
    assert closed and all(closed)


@pytest.mark.asyncio
async def test_a_capped_wake_spends_no_options_buttons(wake, monkeypatch):
    from kiro_crew.dashboard import chat_utils_slack_options

    spent: list[str] = []

    async def _expire(state, key, ts=None):
        spent.append(key)

    monkeypatch.setattr(chat_utils_slack_options, "expire_slack_options", _expire)
    w = wake.start(_Provider([LLMEvent(kind="text_chunk", text="never shown")]))
    w.count_on(cap=1, spent=1)
    await w.fire()
    assert spent == []


@pytest.mark.asyncio
async def test_a_cancelled_wake_closes_its_open_stream(wake):
    provider = _Provider([LLMEvent(kind="text_chunk", text="first words")])
    w = wake.start(provider)
    w.slack._stream_enabled = True
    real_status = w.slack.set_thread_status

    async def _cancel_while_clearing(channel, thread_ts, status):
        if status == "":
            raise asyncio.CancelledError  # `!stop` cancels the task before delivery
        return await real_status(channel, thread_ts, status)

    w.slack.set_thread_status = _cancel_while_clearing
    await w.fire()
    await async_wait_until(lambda: any(a[0] == "stop_stream" for a in w.slack.actions))


@pytest.mark.asyncio
async def test_an_unacknowledged_cancel_of_a_capped_wake_resets_the_session(wake):
    from kiro_crew.agent_sdk.drivers.acp_vocab import STOP_REASON_CANCEL_UNACKED

    provider = _Provider([LLMEvent(kind="text_chunk", text="never shown")])
    w = wake.start(provider)
    w.count_on(cap=1, spent=1)
    resets: list[str] = []

    async def _reset(key):
        resets.append(key)

    w.sessions.reset = _reset
    real = provider.stream_unsolicited

    async def _unacked(timeout=None):
        async for event in real(timeout):
            if event.kind == "complete":
                event = LLMEvent(kind="complete", stop_reason=STOP_REASON_CANCEL_UNACKED)
            yield event

    provider.stream_unsolicited = _unacked
    await w.fire()
    assert provider.cancelled == 1 and resets == [_KEY]
    assert "never shown" not in _thread_text(w.slack)


@pytest.mark.asyncio
async def test_a_stop_after_the_engine_turn_ended_drops_the_reply(wake):
    provider = _Provider([LLMEvent(kind="text_chunk", text="final words")])
    w = wake.start(provider)
    real = provider.stream_unsolicited

    async def _ends(timeout=None):
        async for event in real(timeout):
            yield event

    provider.stream_unsolicited = _ends
    real_status = w.slack.set_thread_status

    async def _stop_while_clearing(channel, thread_ts, status):
        if status == "":
            w.sessions.stops += 1  # `!stop` lands while the Working status is cleared
        return await real_status(channel, thread_ts, status)

    w.slack.set_thread_status = _stop_while_clearing
    await w.fire()
    assert "final words" not in "\n".join(
        a[1].get("text") or "" for a in w.slack.actions if a[0] in ("post", "stop_stream")
    )
    assert w.log.rows == []
    statuses = [a[1]["status"] for a in w.slack.actions if a[0] == "set_thread_status"]
    assert statuses[-1] == ""


@pytest.mark.asyncio
async def test_a_stop_during_delivery_before_the_answer_send_drops_the_reply(wake, monkeypatch):
    provider = _Provider([LLMEvent(kind="text_chunk", text="final words")])
    w = wake.start(provider)
    real = wake_turns.stop_pressed
    seen: list[bool] = []

    def _stop_lands_in_delivery(turn):
        w.sessions.stops += 1  # `!stop` during delivery's first yield
        seen.append(real(turn))
        return seen[-1]

    monkeypatch.setattr(wake_turns, "stop_pressed", _stop_lands_in_delivery)
    w.slack._stream_enabled = True  # the text streams live before the Stop
    await w.fire()
    assert seen == [True]
    assert w.log.rows == []
    # Stopped, not deleted: only the Stop block goes; the text the thread saw stays.
    blocks = {a[1]["ts"] for a in w.slack.actions if a[0] == "blocks"}
    deleted = {a[1]["ts"] for a in w.slack.actions if a[0] == "delete"}
    assert deleted <= blocks
    assert "final words" not in "\n".join(
        a[1].get("text") or "" for a in w.slack.actions if a[0] in ("post", "stop_stream")
    )


@pytest.mark.asyncio
async def test_a_wake_that_compacted_rearms_context_for_the_next_turn(wake, monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(handler, "rearm_reinjection", lambda s, k, **kw: calls.append(kw))
    provider = _Provider(
        [
            LLMEvent(kind="compaction_status", text="completed"),
            LLMEvent(kind="text_chunk", text="done"),
        ]
    )
    w = wake.start(provider)
    await w.fire()
    assert calls == [{"consumed": False, "landed": True, "compacted": True}]


@pytest.mark.asyncio
async def test_a_landed_wake_settles_what_it_collected_inline(wake, monkeypatch):
    landed: list[str] = []
    monkeypatch.setattr(handler, "note_turn_landed", lambda s, k: landed.append(k))
    w = wake.start(_Provider([LLMEvent(kind="text_chunk", text="done")]))
    await w.fire()
    assert landed == [_KEY]


@pytest.mark.asyncio
async def test_a_stopped_wake_that_compacted_still_rearms_context(wake, monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(handler, "rearm_reinjection", lambda s, k, **kw: calls.append(kw))
    provider = _Provider(
        [
            LLMEvent(kind="compaction_status", text="completed"),
            LLMEvent(kind="text_chunk", text="never shown"),
        ]
    )
    w = wake.start(provider)
    real = provider.stream_unsolicited

    async def _stopped_on_open(timeout=None):
        w.sessions.stops += 1
        async for event in real(timeout):
            yield event

    provider.stream_unsolicited = _stopped_on_open
    await w.fire()
    assert provider.cancelled == 1
    assert calls == [{"consumed": False, "landed": True, "compacted": True}]
