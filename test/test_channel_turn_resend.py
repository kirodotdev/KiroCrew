"""A channel turn re-sends its prompt after a throttle or provider 5xx before any output.

``driver.still_due = ...`` opts in (ChannelTurns, the Slack transport, Telegram).
The backend drops the failed prompt first (``discard_unanswered_prompt``, the
dashboard's rewind), so the model reads one copy; a backend that cannot drop it
gets no re-send and the error is raised as it came. The waits run through the
in-turn curves, injected here so nothing sleeps.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from channel_turn_fakes import (
    FakeSessions,
    RecordingRenderer,
    ScriptedProvider,
    answer,
    complete,
    permission,
    steer_consumed,
    text,
    thinking,
    tool_call,
)
from channel_turns_helpers import _answer, _asker, _turns
from test_kas_unanswered_prompt_rewind import _REVERT, _REVERTED, _THROTTLE, _make, _row_assigned
from test_timed_out_continuation import _stall

from kiro_crew import llm_helpers as be
from kiro_crew.acp.client import AcpError
from kiro_crew.acp.held_elsewhere_fabric import SessionHeldElsewhere
from kiro_crew.acp.types import METHOD_PROMPT, STOP_REASON_CANCELLED, STOP_REASON_COMPACTION_FAILED
from kiro_crew.agent_sdk.drivers.acp_vocab import is_user_worded_failure
from kiro_crew.dashboard import transient_resume
from kiro_crew.messaging import dispatch as D
from kiro_crew.messaging import dispatch_recovery, driver_fabric
from kiro_crew.messaging.dispatch_contract import MonitorWake, Verdict
from kiro_crew.messaging.driver import TurnDriver
from kiro_crew.prompt_segments import SOURCE_USER, SOURCE_USER_TEXT, segments_of
from kiro_crew.testing.wait import default_timeout

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_BOUND = default_timeout()  # every await below is bounded


def _err(**flags: Any) -> AcpError:
    exc = AcpError("provider said no", transient=flags.pop("transient", True))
    for key, value in {"throttle": False, "server_error": False, **flags}.items():
        setattr(exc, key, value)
    return exc


def _throttle() -> AcpError:
    return _err(throttle=True)


class _Kas:
    """The engine as KAS keeps it: a prompt's row is stored before the model request,
    so a failed prompt stays in ``history`` until it is dropped."""

    def __init__(self, *turns: list[Any], drop: Any = True) -> None:
        self.turns = [list(t) for t in turns]
        self.history: list[str] = []
        self.gates: list[Any] = []
        self.drop = drop

    async def stream(self, message: str, **kw: Any) -> Any:
        self.gates.append(kw.get("prompt_gate", "absent"))
        if kw.get("prompt_gate"):
            kw["prompt_gate"]()  # under the write lock, right before the prompt is written
        self.history.append(message)
        for item in self.turns.pop(0) if self.turns else [text("ok"), complete()]:
            if isinstance(item, BaseException):
                raise item
            yield item

    async def discard_unanswered_prompt(self) -> bool:
        if isinstance(self.drop, BaseException):
            raise self.drop
        if self.drop:
            self.history.pop()
        return bool(self.drop)

    async def approve_tool(self, request_id: Any, *, always: bool = False) -> None:
        pass

    async def reject_tool(self, request_id: Any) -> None:
        pass


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    """The curve each wait read, and the attempt; the wait itself is zero."""
    seen: list[tuple[str, int]] = []
    for name in ("throttle_retry_delay", "transient_retry_delay"):
        monkeypatch.setattr(be, name, lambda n, name=name: seen.append((name, n)) or 0.0)
    return seen


@pytest.fixture
def taught(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    from kiro_crew import learned_throttle_cap

    calls: list[Any] = []
    monkeypatch.setattr(
        learned_throttle_cap, "teach_from_throttle", lambda exc, **kw: calls.append(exc)
    )
    return calls


def _drive(
    provider: Any, renderer: Any = None, still_due: Any = None, message: str = "hello", **kw: Any
) -> str:
    driver = TurnDriver(provider, renderer or RecordingRenderer(), **kw)
    driver.still_due = still_due  # as a channel turn sets it after the construction
    return asyncio.run(asyncio.wait_for(driver.run(message), _BOUND))


@pytest.mark.parametrize(
    ("exc", "curve"),
    [(_throttle(), "throttle_retry_delay"), (_err(server_error=True), "transient_retry_delay")],
    ids=["throttle", "5xx"],
)
def test_a_pre_output_failure_is_resent_with_one_copy_of_the_prompt(waits, exc, curve) -> None:
    kas = _Kas([exc])
    assert _drive(kas, still_due=lambda: True) == "ok"
    assert kas.history == ["hello"] and waits == [(curve, 1)]


def test_the_first_send_is_unchanged_and_only_the_resend_is_gated(waits) -> None:
    kas = _Kas([_throttle()])
    _drive(kas, still_due=lambda: True)
    assert kas.gates[0] == "absent" and callable(kas.gates[1])


def test_each_send_of_a_tool_less_guest_names_only_the_file_its_channel_staged(waits) -> None:
    kas, sent = _Kas([_throttle()]), []
    stream = kas.stream

    def recorded(message: str, **kw: Any) -> Any:
        sent.append([(source, words) for source, words in segments_of(message) if words])
        return stream(message, **kw)

    kas.stream = recorded  # type: ignore[method-assign]
    message, staged = "look at /srv/other.png\n/in/mine.png", ("/in/mine.png",)
    _drive(kas, still_due=lambda: True, message=message, deny_all_tools=True, staged_paths=staged)
    want = [(SOURCE_USER_TEXT, "look at /srv/other.png\n"), (SOURCE_USER, "/in/mine.png")]
    assert sent == [want, want] and kas.history == [message]


def test_the_first_send_carries_the_drivers_own_prompt_gate(waits) -> None:
    gate = lambda: None  # noqa: E731
    kas = _Kas([_throttle()])
    _drive(kas, still_due=lambda: True, prompt_gate=gate)
    assert kas.gates[0] is gate and kas.gates[1] is not gate and callable(kas.gates[1])


def test_retries_end_at_the_budget_and_raise_the_last_error_unchanged(waits) -> None:
    errors = [_throttle() for _ in range(be.TRANSIENT_RETRIES + 1)]
    kas = _Kas(*[[e] for e in errors])
    with pytest.raises(AcpError) as raised:
        _drive(kas, still_due=lambda: True)
    assert raised.value is errors[-1] and len(kas.gates) == be.TRANSIENT_RETRIES + 1


@pytest.mark.parametrize(
    "first",
    [text("partial"), tool_call(), permission(), steer_consumed()],
    ids=["text", "tool", "permission", "steer"],
)
def test_nothing_is_resent_after_output(waits, first) -> None:
    exc = _throttle()
    kas = _Kas([first, exc])
    with pytest.raises(AcpError) as raised:
        _drive(kas, still_due=lambda: True, approval_mode="auto")
    assert raised.value is exc and len(kas.gates) == 1


@pytest.mark.parametrize(
    "exc",
    [
        _err(throttle=True, usage_limit=True),
        _err(connection_failure=True),
        _err(transient=False),
        AcpError("signed out", transient=False),
    ],
    ids=["usage-limit", "connection-drop", "terminal", "signed-out"],
)
def test_errors_that_are_not_a_throttle_or_5xx_are_raised_unchanged(waits, exc) -> None:
    kas = _Kas([exc])
    with pytest.raises(AcpError) as raised:
        _drive(kas, still_due=lambda: True)
    assert raised.value is exc and len(kas.gates) == 1 and waits == []


def test_a_driver_that_did_not_opt_in_raises_as_today(waits) -> None:
    exc = _throttle()
    kas = _Kas([exc])
    with pytest.raises(AcpError) as raised:
        _drive(kas)
    assert raised.value is exc and kas.gates == ["absent"]


@pytest.mark.parametrize(
    "drop",
    [False, RuntimeError("no")],
    ids=["cannot-drop", "drop-raises"],
)
def test_no_resend_when_the_backend_did_not_drop_the_prompt(waits, drop) -> None:
    exc = _throttle()
    provider = _Kas([exc], drop=drop)
    with pytest.raises(AcpError) as raised:
        _drive(provider, still_due=lambda: True)
    assert raised.value is exc and len(provider.gates) == 1 and waits == []


class _Held(_Kas):
    """The engine while another program holds the session: it refuses a send before it
    stores the prompt, so it has none to drop."""

    def __init__(self, refusals: int) -> None:
        super().__init__(drop=False)
        self.refusals = refusals

    async def stream(self, message: str, **kw: Any) -> Any:
        if len(self.gates) < self.refusals:
            self.gates.append("refused")
            raise SessionHeldElsewhere("sess-1", " (node, pid 4242)", {"code": -32000})
        async for event in super().stream(message, **kw):
            yield event


def test_a_session_another_program_holds_is_sent_again_with_nothing_to_drop(waits) -> None:
    kas = _Held(refusals=2)
    assert _drive(kas, still_due=lambda: True) == "ok"
    assert kas.history == ["hello"]
    assert waits == [("transient_retry_delay", 1), ("transient_retry_delay", 2)]


def test_a_program_that_keeps_the_session_is_named_when_the_budget_is_spent(waits) -> None:
    kas = _Held(refusals=be.TRANSIENT_RETRIES + 5)
    with pytest.raises(SessionHeldElsewhere, match=r"another program \(node, pid 4242\)") as raised:
        _drive(kas, still_due=lambda: True)
    assert is_user_worded_failure(raised.value)  # the channel shows these words
    assert len(kas.gates) == be.TRANSIENT_RETRIES + 1 and kas.history == []


def test_a_session_lost_within_the_turn_does_not_start_the_message_again(waits) -> None:
    """After a timed-out call the turn goes on with a prompt of its own. The engine ran the
    message by then, whoever holds the session now."""
    exc = SessionHeldElsewhere("sess-1", " (node, pid 4242)", {"code": -32000})
    kas = _Kas([tool_call(), _stall()], [exc])
    with pytest.raises(SessionHeldElsewhere) as raised:
        _drive(kas, still_due=lambda: True, approval_mode="auto")
    assert raised.value is exc and kas.history.count("hello") == 1 and waits == []


def test_a_provider_without_the_seams_raises_as_today(waits) -> None:
    """A stream with no ``prompt_gate`` and no rewind: the opt-in is a no-op."""

    class Bare:
        def __init__(self) -> None:
            self.sent = 0
            self.exc = _throttle()

        async def stream(self, message: str) -> Any:
            self.sent += 1
            raise self.exc
            yield  # pragma: no cover

    bare = Bare()
    with pytest.raises(AcpError) as raised:
        _drive(bare, still_due=lambda: True)
    assert raised.value is bare.exc and bare.sent == 1


def test_a_stop_during_the_wait_ends_the_turn_as_a_stop_does(monkeypatch) -> None:
    stops = [0]
    monkeypatch.setattr(be, "throttle_retry_delay", lambda n: stops.__setitem__(0, 1) or 0.0)
    kas, renderer = _Kas([_throttle()]), RecordingRenderer()
    assert _drive(kas, renderer, still_due=lambda: stops[0] == 0) == ""
    assert [e.stop_reason for e in renderer.done] == [STOP_REASON_CANCELLED] and not renderer.shown
    assert kas.history == [] and len(kas.gates) == 1  # the re-send never opened a prompt


def test_a_sender_no_longer_admitted_at_the_resend_is_refused_by_its_gate(waits) -> None:
    class Refused(Exception):
        pass

    asks = []

    def gate() -> None:
        asks.append(1)
        if len(asks) > 1:
            raise Refused

    kas = _Kas([_throttle()])
    with pytest.raises(Refused):
        _drive(kas, still_due=lambda: True, prompt_gate=gate)
    assert kas.history == [] and len(asks) == 2


def test_the_learned_cap_hears_each_throttle_that_is_resent(waits, taught) -> None:
    first, second = _throttle(), _throttle()
    _drive(_Kas([first], [second]), still_due=lambda: True)
    assert taught == [first, second]


def test_the_cause_words_are_the_resume_paths_words() -> None:
    assert be.acp_error_resume_cause(_throttle()) == transient_resume.THROTTLE
    assert be.acp_error_resume_cause(_err(server_error=True)) == transient_resume.SERVER_ERROR


# ── the real KAS session handle ──────────────────────────────────────────────

_SERVER_5XX = {
    "code": -32603,
    "message": "Prompt failed",
    "data": {"message": "Internal server error (HTTP 500)", "errorType": "InternalServerException"},
}


class _HandleProvider:
    """A ``TurnDriver`` provider over a real ``AcpSessionHandle``."""

    def __init__(self, handle: Any) -> None:
        self.handle = handle

    def stream(self, message: str, **kw: Any) -> Any:
        return self.handle.prompt(message, timeout=default_timeout(), **kw)

    async def discard_unanswered_prompt(self) -> bool:
        return await self.handle.discard_unanswered_prompt()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("frame", "cause"),
    [(_THROTTLE, "throttle"), (_SERVER_5XX, "server_error")],
    ids=["throttle", "5xx"],
)
async def test_kas_yields_no_event_before_a_pre_output_failure(frame, cause) -> None:
    handle, _runtime = _make([([_row_assigned("row-1")], None, frame)])
    seen = []
    with pytest.raises(AcpError) as raised:
        async for event in handle.prompt("hello", timeout=default_timeout()):
            seen.append(event.kind)
    assert seen == [] and be.acp_error_resume_cause(raised.value) == cause


@pytest.mark.parametrize("frame", [_THROTTLE, _SERVER_5XX], ids=["throttle", "5xx"])
def test_kas_holds_one_copy_of_the_prompt_after_a_resend(waits, frame) -> None:
    async def scenario() -> list:
        handle, runtime = _make(
            [
                ([_row_assigned("row-1")], None, frame),
                _REVERTED,
                ([_row_assigned("row-2")], {"stopReason": "end_turn"}, None),
            ]
        )
        send = runtime.send_request

        async def gated_send(method: str, params: dict, *, before_write: Any = None, **kw: Any):
            if before_write is not None:  # the re-send's gate, under the write lock
                before_write()
            return await send(method, params, **kw)

        runtime.send_request = gated_send
        driver = TurnDriver(_HandleProvider(handle), RecordingRenderer())
        driver.still_due = lambda: True
        await asyncio.wait_for(driver.run("hello"), _BOUND)
        return runtime.requests

    requests = asyncio.run(scenario())
    assert [m for m, _ in requests] == [METHOD_PROMPT, _REVERT, METHOD_PROMPT]
    assert requests[1][1]["messageId"] == "row-1"


# ── ChannelTurns: the compaction replay never stacks on it ───────────────────


class _KasScripted(ScriptedProvider):
    """``ScriptedProvider`` with the two seams the re-send needs. ``at_lock`` runs on a
    re-send right before its gate, under the write lock; ``drops`` counts rewinds."""

    at_lock: Any = None
    drops = 0

    async def stream(self, message: str, **kw: Any) -> Any:
        if kw.get("prompt_gate"):
            if self.at_lock is not None and self.prompts:  # a re-send, not the first send
                self.at_lock()
            kw["prompt_gate"]()
        async for event in super().stream(message):
            yield event

    async def discard_unanswered_prompt(self) -> bool:
        self.drops += 1
        return True


def _abandoned() -> list[Any]:
    return [complete(STOP_REASON_COMPACTION_FAILED)]


def test_worst_case_sends_for_one_message_are_pinned(waits) -> None:
    """(1 + TRANSIENT_RETRIES) sends on the first attempt, then one per compaction replay."""
    budget = D._COMPACTION_FAILED_RETRIES
    first = _KasScripted(*[[_throttle()]] * be.TRANSIENT_RETRIES, _abandoned(), transient=True)
    replays = [_KasScripted(_abandoned(), transient=True) for _ in range(budget)]
    _answer(_turns(FakeSessions(first, *replays)), renderer=RecordingRenderer())
    sends = [len(p.prompts) for p in (first, *replays)]
    assert sends == [be.TRANSIENT_RETRIES + 1] + [1] * budget and sum(sends) == 6


def test_a_compaction_replay_is_never_resent(waits) -> None:
    first = _KasScripted(_abandoned(), transient=True)
    replay = _KasScripted([_throttle()], transient=True)
    _answer(_turns(FakeSessions(first, replay)), renderer=RecordingRenderer())
    assert len(first.prompts) == 1 and len(replay.prompts) == 1


# ── step 2: the re-send passes every check the first send passed ─────────────


def test_nothing_is_resent_after_a_thought(waits) -> None:
    exc = _err(server_error=True)
    kas = _Kas([thinking("let me look"), exc])
    with pytest.raises(AcpError) as raised:
        _drive(kas, still_due=lambda: True)
    assert raised.value is exc and len(kas.gates) == 1


class _Torn(_Kas):
    """A provider a forced Stop tore down: opening a prompt fails before any gate."""

    def __init__(self, *turns: list[Any]) -> None:
        super().__init__(*turns)
        self.torn = False

    async def stream(self, message: str, **kw: Any) -> Any:
        if self.torn:
            raise RuntimeError("provider is shut down")
        async for event in super().stream(message, **kw):
            yield event


def test_a_forced_stop_during_the_wait_ends_cancelled_not_in_an_error(monkeypatch) -> None:
    kas, stopped = _Torn([_throttle()]), [False]

    def stop_and_tear_down(n: int) -> float:
        stopped[0] = kas.torn = True
        return 0.0

    monkeypatch.setattr(be, "throttle_retry_delay", stop_and_tear_down)
    renderer = RecordingRenderer()
    _drive(kas, renderer, still_due=lambda: not stopped[0])
    assert [e.stop_reason for e in renderer.done] == [STOP_REASON_CANCELLED]


def test_a_stop_ends_the_wait_within_a_second(monkeypatch) -> None:
    monkeypatch.setattr(be, "throttle_retry_delay", lambda n: 24.0)
    slept, stopped = [], [False]

    async def one_slice(secs: float) -> None:
        slept.append(secs)
        stopped[0] = len(slept) == 2  # the Stop lands during the second slice

    monkeypatch.setattr(driver_fabric, "_sleep", one_slice)
    kas, renderer = _Kas([_throttle()]), RecordingRenderer()
    _drive(kas, renderer, still_due=lambda: not stopped[0])
    assert slept == [1.0, 1.0] and len(kas.gates) == 1
    assert [e.stop_reason for e in renderer.done] == [STOP_REASON_CANCELLED]


def _during_the_wait(monkeypatch, act: Any) -> None:
    def curve(n: int) -> float:
        act()
        return 0.0

    monkeypatch.setattr(be, "throttle_retry_delay", curve)


def test_a_new_conversation_during_the_wait_drops_the_resend(monkeypatch) -> None:
    provider = _KasScripted([_throttle()])
    sessions = FakeSessions(provider)
    _during_the_wait(monkeypatch, lambda: setattr(sessions, "max_gen", sessions.max_gen + 1))
    renderer = RecordingRenderer()
    _answer(_turns(sessions), renderer=renderer)
    assert len(provider.prompts) == 1
    assert [e.stop_reason for e in renderer.done] == [STOP_REASON_CANCELLED]


def test_a_shutdown_during_the_wait_refuses_the_resend_as_the_first_send(monkeypatch) -> None:
    provider = _KasScripted([_throttle()])
    sessions = FakeSessions(provider)
    _during_the_wait(monkeypatch, lambda: setattr(sessions, "closing", True))
    outcome = _answer(_turns(sessions), renderer=RecordingRenderer())
    first = _answer(_turns(FakeSessions(closing=True)), renderer=RecordingRenderer())
    assert len(provider.prompts) == 1 and outcome.verdict is first.verdict


def test_a_stop_between_the_claim_and_the_driver_is_seen_by_the_resend() -> None:
    """The baselines are the claim's: a Stop before the driver is built still counts."""
    sessions = FakeSessions()
    at_claim = (sessions.stop_gen, sessions.max_gen)
    sessions.stop_gen += 1  # while the context was built
    due = dispatch_recovery.turn_still_due(sessions, "weixin:agentA:direct:userA", *at_claim)
    assert due() is False and sessions.count("begin_turn") == 1


class _Hook:
    accepted = False
    completed: list[Any] = []

    async def authorize(self) -> bool:
        return True

    def mark_accepted(self) -> None:
        pass

    async def complete(self, disposition: Any, usage: Any) -> None:
        pass


def test_a_throttled_monitor_wake_is_not_resent(monkeypatch, taught) -> None:
    """A wake does not opt in: one prompt, no wait, and it ends as a throttled wake did
    before the re-send existed (the throttle is raised, the turn FAILED)."""
    curves: list[int] = []
    monkeypatch.setattr(be, "throttle_retry_delay", lambda n: curves.append(n) or 0.0)
    slept: list[float] = []

    async def one_slice(secs: float) -> None:
        slept.append(secs)

    monkeypatch.setattr(driver_fabric, "_sleep", one_slice)
    provider = _KasScripted([_throttle()])
    outcome = _answer(
        _turns(FakeSessions(provider), drift=D.DISCORD_DRIFT),
        asker=_asker(route=None),
        monitor=MonitorWake(_Hook(), lambda: True),  # type: ignore[arg-type]
    )
    assert len(provider.prompts) == 1 and outcome.verdict is Verdict.FAILED
    assert (curves, slept, provider.drops, taught) == ([], [], 0, [])


_REFUSALS = ["closing", "admission"]


def _refused_turn(monkeypatch, refusal: str, *, place: str) -> tuple[Any, Any, list, Any]:
    """One ChannelTurns turn refused by *refusal* at *place*: ``first`` (the first send's
    closing gate), ``wait`` (during the re-send's wait) or ``lock`` (under its lock)."""
    provider = _KasScripted([_throttle()])
    sessions, flags = FakeSessions(provider), {"admitted": True}
    spooled: list = []

    async def spool(**kw: Any) -> None:
        spooled.append(kw)

    monkeypatch.setattr(D, "spool_refused_turn", spool)

    def refuse() -> None:
        if refusal == "closing":
            sessions.closing = True
        else:
            flags["admitted"] = False

    if place == "first":
        refuse()
    elif place == "wait":
        _during_the_wait(monkeypatch, refuse)
    else:
        monkeypatch.setattr(be, "throttle_retry_delay", lambda n: 0.0)
        provider.at_lock = refuse
    asker = _asker(still_admitted=lambda: flags["admitted"])
    renderer = RecordingRenderer()
    outcome = _answer(_turns(sessions, drift=D.DISCORD_DRIFT), asker=asker, renderer=renderer)
    return outcome, renderer, spooled, provider


@pytest.mark.parametrize("place", ["wait", "lock"])
@pytest.mark.parametrize("refusal", _REFUSALS)
def test_a_closing_gate_refusal_at_a_resend_ends_as_at_the_first_send(
    monkeypatch, refusal: str, place: str
) -> None:
    outcome, renderer, spooled, provider = _refused_turn(monkeypatch, refusal, place=place)
    with monkeypatch.context() as m:
        first, first_renderer, first_spooled, _ = _refused_turn(m, refusal, place="first")
    assert outcome.verdict is first.verdict
    assert (renderer.events, renderer.shown) == (first_renderer.events, first_renderer.shown)
    assert len(spooled) == len(first_spooled)
    # Refused, never re-sent, and the failed prompt was dropped once.
    assert len(provider.prompts) == 1 and provider.drops == 1


# ── wait_while_due ───────────────────────────────────────────────────────────


@pytest.fixture
def slices(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []

    async def one_slice(secs: float) -> None:
        slept.append(secs)

    monkeypatch.setattr(driver_fabric, "_sleep", one_slice)  # undone after the test
    return slept


def test_the_wait_does_not_sleep_when_not_due_at_entry(slices) -> None:
    assert asyncio.run(driver_fabric.wait_while_due(6.0, lambda: False)) is False
    assert slices == []


def test_a_stop_in_slice_n_ends_the_wait_in_that_slice(slices) -> None:
    def due() -> bool:
        return len(slices) < 3  # the Stop lands during the third slice

    assert asyncio.run(driver_fabric.wait_while_due(24.0, due)) is False
    assert slices == [1.0, 1.0, 1.0]


def test_a_fractional_delay_sleeps_its_remainder_once(slices) -> None:
    assert asyncio.run(driver_fabric.wait_while_due(2.5, lambda: True)) is True
    assert slices == [1.0, 1.0, 0.5]


def test_the_sleep_seam_is_restored_between_tests() -> None:
    assert driver_fabric._sleep is asyncio.sleep


# ── a /new during the wait, per builder ──────────────────────────────────────


@pytest.mark.asyncio
async def test_telegram_a_new_conversation_during_the_wait_shows_nothing_of_the_old_turn(
    monkeypatch,
) -> None:
    from telegram_helpers import FakeProvider, _dispatcher, _dm

    from kiro_crew.session import BACKGROUND_KEY

    class Provider(FakeProvider):
        def __init__(self) -> None:
            super().__init__()
            self.prompts: list[str] = []
            self.active_turn = False

        async def stream(self, message: str, **kw: Any) -> Any:
            if kw.get("prompt_gate"):
                kw["prompt_gate"]()
            self.prompts.append(message)
            if len(self.prompts) == 1:
                raise _throttle()
            yield text("the old answer")
            yield complete()

        async def discard_unanswered_prompt(self) -> bool:
            return True

    d, cli, sess = _dispatcher({7})
    provider, generation, real = Provider(), [0], sess.get_or_create

    async def get_or_create(key: str, **kw: Any) -> Any:
        if key == BACKGROUND_KEY:
            return await real(key, **kw)
        return provider, False, False

    monkeypatch.setattr(sess, "get_or_create", get_or_create)
    monkeypatch.setattr(sess, "max_generation", lambda bucket: generation[0], raising=False)
    _during_the_wait(monkeypatch, lambda: generation.__setitem__(0, 1))
    await asyncio.wait_for(d.handle_message(_dm("hello")), default_timeout())
    shown = " ".join(str(item) for item in cli.sent)
    assert len(provider.prompts) == 1
    assert "the old answer" not in shown and "Error" not in shown


@pytest.mark.usefixtures("ample_host_free_memory")
def test_slack_a_stop_during_the_wait_shows_nothing_of_the_old_turn(monkeypatch, tmp_path) -> None:
    """A Slack thread has no ``/new`` (a new session is a new thread,
    ``interactions_sessions._handle_session_new``), so its re-send is ended by a Stop."""
    from unittest.mock import AsyncMock

    from slack_transport_dispatch_helpers import _MSG_TS, FakeSessions, RecordingSlackClient

    from kiro_crew.history import ConversationLog
    from kiro_crew.slack import transport_dispatch

    monkeypatch.setattr(transport_dispatch, "_get_default_agent", lambda: "")
    monkeypatch.setattr(
        transport_dispatch, "_hydrate_thread_overrides", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(transport_dispatch, "_hydrate_conv_flags", lambda *a, **k: None)
    monkeypatch.setattr(transport_dispatch, "_thread_agents", {})
    provider = _KasScripted([_throttle()], answer("the old answer"))
    provider.cwd = str(tmp_path)
    sessions, stops = FakeSessions(provider), [0]
    sessions.stop_generation = lambda key: stops[0]  # type: ignore[attr-defined]
    _during_the_wait(monkeypatch, lambda: stops.__setitem__(0, 1))
    slack = RecordingSlackClient()
    asyncio.run(
        asyncio.wait_for(
            transport_dispatch.handle_message_transport(
                slack=slack,
                sessions=sessions,
                channel="C1",
                text="hello",
                thread_ts=None,
                msg_ts=_MSG_TS,
                user_id="U_OWNER",
                context_builder=None,
                conversation_log=ConversationLog(base_dir=tmp_path),
                agent_override=None,
            ),
            default_timeout(),
        )
    )
    shown = " ".join(str(kw.get("text", "")) for _, kw in slack.transcript)
    assert len(provider.prompts) == 1
    assert "the old answer" not in shown and transport_dispatch._TRANSPORT_ERROR_TEXT not in shown
