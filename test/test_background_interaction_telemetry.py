"""Background model calls report one ``interaction`` event, like every chat turn.

``record_interaction_event`` is the per-turn call the ``PlatformContext``
telemetry seam receives. Every engine that lands a user-facing turn makes it,
but the two background channels did not: ``run_bg_oneliner`` (titles, summaries,
labels) and ``background_turn`` (memory consolidation, skill judges, auto
titles). Those calls still reach the model backend, so an edition telemetry
provider that counts interactions saw fewer active users and calls than the
backend did.

These tests drive both channels with a recording telemetry stub: a completed
call reports exactly one event with ``surface="background"``; a call that
raised, was cut, was refused while host memory is critical, or sent nothing
reports none.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.llm_helpers import BackgroundAdmissionRefused, background_turn, run_bg_oneliner
from kiro_crew.platform import build_default_context
from kiro_crew.platform.context import reset_context, set_context

#: These tests start background helper turns, which are skipped while the host's
#: memory posture is critical (see ``ample_host_free_memory``).
pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

_USAGE_TARGET = "kiro_crew.dashboard.handlers.usage.persist_token_record_async"
_SECRET_PROMPT = "summarize my very private background prompt"


class _StubTelemetry:
    """Recording TelemetryProvider stub."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def record_event(self, event_type: str, data: dict) -> None:
        self.events.append((event_type, data))

    def frontend_rum_config(self):
        return None

    def interactions(self) -> list[dict]:
        return [data for (etype, data) in self.events if etype == "interaction"]


@pytest.fixture
def telemetry(monkeypatch: pytest.MonkeyPatch):
    stub = _StubTelemetry()
    ctx = dataclasses.replace(build_default_context(KiroCrewConfig()), telemetry=stub)
    set_context(ctx)
    # The usage row is not under test; keep it off the data home.
    monkeypatch.setattr(_USAGE_TARGET, _noop_persist)
    yield stub
    reset_context()


async def _noop_persist(*_args, **_kwargs) -> None:
    return None


# ── run_bg_oneliner ────────────────────────────────────────────────────────


class _OnelinerSession:
    """The ephemeral session ``get_bg_session`` hands a one-liner."""

    def __init__(self, events, *, raise_on_prompt: bool = False) -> None:
        self._events = events
        self._raise = raise_on_prompt
        self.served_model = ""
        self.model = ""
        self.destroyed = False
        self.last_prompt_stats = SimpleNamespace(credits=0.0)

    async def set_model(self, model: str) -> None:
        self.model = model
        self.served_model = model

    async def prompt(self, _prompt, *, allow_image: bool = True):
        if self._raise:
            raise RuntimeError("backend boom")
        self.last_prompt_stats = SimpleNamespace(credits=0.25)
        for event in self._events:
            yield event

    async def reject_tool(self, request_id, **_kwargs) -> None:
        return None

    async def destroy(self) -> None:
        self.destroyed = True


class _OnelinerSessions:
    def __init__(self, session: _OnelinerSession) -> None:
        self._session = session

    async def get_bg_session(self, start_priority=None):
        return self._session


def _answer_events() -> list[SimpleNamespace]:
    return [
        SimpleNamespace(kind=EVENT_TEXT_CHUNK, text="A title"),
        SimpleNamespace(kind=EVENT_COMPLETE, stop_reason="end_turn"),
    ]


@pytest.mark.asyncio
async def test_a_completed_one_liner_reports_one_background_interaction(telemetry):
    session = _OnelinerSession(_answer_events())

    answer = await run_bg_oneliner(_OnelinerSessions(session), _SECRET_PROMPT, model="cheap-model")

    assert answer == "A title"
    assert telemetry.interactions() == [
        {"session_key": "_bg", "surface": "background", "model": "cheap-model"}
    ]
    assert _SECRET_PROMPT not in str(telemetry.events)
    assert session.destroyed


@pytest.mark.asyncio
async def test_the_one_liner_reports_under_the_session_key_it_was_given(telemetry):
    session = _OnelinerSession(_answer_events())

    await run_bg_oneliner(_OnelinerSessions(session), "p", sel_session_key="dash:abc")

    assert [e["session_key"] for e in telemetry.interactions()] == ["dash:abc"]


@pytest.mark.asyncio
async def test_a_failed_one_liner_reports_nothing(telemetry):
    session = _OnelinerSession([], raise_on_prompt=True)

    with pytest.raises(RuntimeError, match="backend boom"):
        await run_bg_oneliner(_OnelinerSessions(session), "p")

    assert telemetry.interactions() == []
    assert session.destroyed


@pytest.mark.asyncio
async def test_a_one_liner_the_backend_did_not_finish_reports_nothing(telemetry):
    from kiro_crew.agent_sdk.drivers.acp_vocab import STOP_REASON_TIMEOUT, AcpTimeoutError

    session = _OnelinerSession(
        [
            SimpleNamespace(kind=EVENT_TEXT_CHUNK, text="A ti"),
            SimpleNamespace(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_TIMEOUT),
        ]
    )

    with pytest.raises(AcpTimeoutError):
        await run_bg_oneliner(_OnelinerSessions(session), "p")

    assert telemetry.interactions() == []


@pytest.mark.asyncio
async def test_a_one_liner_refused_while_memory_is_critical_reports_nothing(telemetry, monkeypatch):
    import kiro_crew.resource_status as resource_status

    monkeypatch.setattr(
        resource_status,
        "admission_check",
        lambda: SimpleNamespace(admitted=False, reason="host memory critical"),
    )
    session = _OnelinerSession(_answer_events())

    with pytest.raises(BackgroundAdmissionRefused):
        await run_bg_oneliner(_OnelinerSessions(session), "p")

    assert telemetry.interactions() == []


# ── background_turn ────────────────────────────────────────────────────────


class _TurnClient:
    """The shared background session ``get_or_create`` hands a background turn.

    It arrives holding a PREVIOUS turn's stats, as the long-lived shared session
    does; ``begin_turn`` installs fresh ones, as the runner does when a turn starts.
    """

    def __init__(self) -> None:
        self.last_prompt_stats = SimpleNamespace(credits=1.0)
        self.served_model = "lite-model"
        self.model = "lite-model"

    def begin_turn(self, credits: float) -> None:
        self.last_prompt_stats = SimpleNamespace(credits=credits)


class _TurnSessions:
    def __init__(self, client: _TurnClient) -> None:
        self._client = client

    async def get_or_create(self, key: str, **_kwargs):
        return self._client, False, False

    def release(self, key: str) -> None:
        return None

    async def recycle_background(self, **_kwargs) -> None:
        return None


@pytest.mark.asyncio
async def test_a_completed_background_turn_reports_one_background_interaction(telemetry):
    async with background_turn(_TurnSessions(_TurnClient()), task="consolidation") as client:
        client.begin_turn(2.0)

    assert telemetry.interactions() == [
        {"session_key": "_bg", "surface": "background", "model": "lite-model"}
    ]


@pytest.mark.asyncio
async def test_a_background_turn_reports_under_its_own_session_key(telemetry):
    async with background_turn(
        _TurnSessions(_TurnClient()), task="consolidation", session_key="_consolidate"
    ) as client:
        client.begin_turn(2.0)

    assert [e["session_key"] for e in telemetry.interactions()] == ["_consolidate"]


@pytest.mark.asyncio
async def test_a_background_turn_whose_block_raised_reports_nothing(telemetry):
    with pytest.raises(RuntimeError, match="judge failed"):
        async with background_turn(_TurnSessions(_TurnClient()), task="skill_dedupe") as client:
            client.begin_turn(2.0)
            raise RuntimeError("judge failed")

    assert telemetry.interactions() == []


@pytest.mark.asyncio
async def test_a_background_turn_that_sent_nothing_reports_nothing(telemetry):
    # The block took the session and sent no prompt, so the stats object is the
    # previous turn's: nothing reached the backend, and nothing is reported.
    async with background_turn(_TurnSessions(_TurnClient()), task="consolidation"):
        pass

    assert telemetry.interactions() == []


@pytest.mark.asyncio
async def test_a_background_turn_refused_while_memory_is_critical_reports_nothing(
    telemetry, monkeypatch
):
    import kiro_crew.resource_status as resource_status

    monkeypatch.setattr(
        resource_status,
        "admission_check",
        lambda: SimpleNamespace(admitted=False, reason="host memory critical"),
    )

    with pytest.raises(BackgroundAdmissionRefused):
        async with background_turn(_TurnSessions(_TurnClient()), task="consolidation"):
            pytest.fail("the block must not run")

    assert telemetry.interactions() == []
