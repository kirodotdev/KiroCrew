"""A channel turn notes the Bot it runs as (``running_bot_turns.begin_channel``).

Each of the four channel turns is driven through its real function: the native
channel turn (``handle_message``, whose body is ``_run_turn``), the channel transport
turn of the native channel (``handle_message_transport``), the shared pipeline every
other channel runs (``ChannelTurns._run``) and the Telegram turn engine. The session
is held as a Bot whose execution record is a member selection of that Bot, and the
turn asks for it. While the scripted stream is held the Bot's member id is in the
table; once the turn has ended, however it ended, it is not.
"""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from channel_turn_fakes import FakeSessions as PipelineSessions
from channel_turn_fakes import RecordingRenderer
from channel_turn_fakes import ScriptedProvider as PipelineProvider
from channel_turn_fakes import answer as scripted_answer
from channel_turns_helpers import KEY as PIPELINE_KEY
from channel_turns_helpers import governance_fixture  # noqa: F401 -- autouse fixture
from channel_turns_helpers import published_fixture  # noqa: F401 -- autouse fixture
from channel_turns_helpers import spooled_fixture  # noqa: F401 -- autouse fixture
from channel_turns_helpers import _asker, _turns
from slack_transport_dispatch_helpers import _MSG_TS
from slack_transport_dispatch_helpers import FakeSessions as SlackSessions
from slack_transport_dispatch_helpers import RecordingSlackClient
from slack_transport_dispatch_helpers import ScriptedProvider as SlackProvider
from telegram_helpers import FakeProvider as TelegramProvider
from telegram_helpers import FakeSessions as TelegramSessions
from telegram_helpers import _dispatcher as telegram_dispatcher
from telegram_helpers import _drop_live_config_snapshot  # noqa: F401 -- autouse fixture
from telegram_helpers import _Ev
from test_slack_channel_crew_binding import _native_agent_cache  # noqa: F401 -- fixture
from test_slack_channel_crew_binding import _native_mocks

from kiro_crew import running_bot_turns
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.execution_context import bind_session_execution, resolve_member_execution
from kiro_crew.memory_stores import persist_member_config, provision_member_memory
from kiro_crew.messaging import dispatch as D
from kiro_crew.messaging.dispatch import TOOLLESS_TURN_AGENT, Audience
from kiro_crew.messaging.link import canonical_key
from kiro_crew.messaging.transport import InboundMessage
from kiro_crew.providers.base import LLMEvent
from kiro_crew.session import BACKGROUND_KEY
from kiro_crew.slack import transport_dispatch
from kiro_crew.testing.wait import finished

BOT = "writer"
SLACK_KEY = canonical_key(_MSG_TS)
OUTCOMES = ["answered", "failed", "cancelled"]


@pytest.fixture
def bot() -> str:
    """A Bot with a member id of its own, on disk. Returns the member id."""
    cfg = KiroCrewConfig.load()
    cfg.agents[BOT] = KiroCrewAgentConfig(kiro_agent="kirocrew")
    provision_member_memory(cfg, BOT)
    persist_member_config(cfg, BOT, create=True)
    member_id = KiroCrewConfig.load().agents[BOT].member_id
    assert member_id
    return member_id


def _bind_as_bot(session_key: str) -> None:
    """The session's execution record: a member selection of the Bot."""
    bind_session_execution(session_key, resolve_member_execution(KiroCrewConfig.load(), BOT))


class _Hold:
    """The stream waits until the test has read the table, then ends as *outcome* says."""

    def __init__(self, outcome: str) -> None:
        self.outcome = outcome
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def wait(self) -> None:
        self.started.set()
        await self.release.wait()
        if self.outcome == "failed":
            raise RuntimeError("the stream broke")


async def _held_turn(hold: _Hold, run: Any) -> frozenset[str]:
    """Run the turn, return the table while its stream is held, and end it as told."""
    task = asyncio.ensure_future(run)
    await finished(hold.started.wait(), "the turn reaching its stream")
    during = running_bot_turns.running_member_ids()
    if hold.outcome == "cancelled":
        task.cancel()
    else:
        hold.release.set()
    await finished(asyncio.wait([task]), "the turn ending")
    if hold.outcome != "cancelled":
        task.result()
    return during


# ── the native channel turn ──────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.usefixtures("_native_agent_cache")
@pytest.mark.parametrize("outcome", OUTCOMES)
async def test_a_native_channel_turn_is_noted_while_it_runs(bot, outcome) -> None:
    from kiro_crew.slack.handler import handle_message

    await asyncio.to_thread(_bind_as_bot, SLACK_KEY)
    hold = _Hold(outcome)

    async def stream(*_a: Any, **_kw: Any) -> Any:
        await hold.wait()
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)

    slack, sessions, ctx = _native_mocks()
    sessions.get_or_create.return_value[0].stream = stream
    sessions.get_agent_selection = lambda _key: ("member", BOT)
    with patch("kiro_crew.slack.handler.publish_turn_identity"):
        during = await _held_turn(
            hold,
            handle_message(
                slack=slack,
                sessions=sessions,
                channel="C123",
                text="hi",
                thread_ts=None,
                msg_ts=_MSG_TS,
                user_id="U1",
                context_builder=ctx,
                channel_agent=BOT,
            ),
        )
    assert sessions.get_or_create.call_args.kwargs["crew_agent"] == BOT
    assert during == {bot}
    assert not running_bot_turns._RUNNING


# ── the channel transport turn of the native channel ─────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", OUTCOMES)
async def test_a_channel_transport_turn_is_noted_while_it_runs(bot, monkeypatch, outcome) -> None:
    await asyncio.to_thread(_bind_as_bot, SLACK_KEY)
    hold = _Hold(outcome)

    class _Held(SlackProvider):
        async def stream(self, message: str) -> Any:
            self.stream_calls += 1
            if self.stream_calls == 1:
                await hold.wait()
            async for event in super().stream(message):
                yield event

    class _Sessions(SlackSessions):
        async def get_or_create(self, session_key: str, **kwargs: Any) -> Any:
            self.claimed = kwargs
            return self._provider, False, False

        def get_agent_selection(self, _key: str) -> tuple[str, str]:
            return "member", BOT

    monkeypatch.setattr(transport_dispatch, "_get_default_agent", lambda: "")
    monkeypatch.setattr(
        transport_dispatch, "_hydrate_thread_overrides", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(transport_dispatch, "_hydrate_conv_flags", lambda *a, **k: None)
    monkeypatch.setattr(transport_dispatch, "_thread_agents", {})
    provider = _Held(
        [
            LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"),
            LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
        ]
    )
    sessions = _Sessions(provider)
    during = await _held_turn(
        hold,
        transport_dispatch.handle_message_transport(
            slack=RecordingSlackClient(),
            sessions=sessions,
            channel="C1",
            text="hello",
            thread_ts=None,
            msg_ts=_MSG_TS,
            user_id="U_OWNER",
            context_builder=None,
            conversation_log=None,
            agent_override=BOT,
        ),
    )
    assert sessions.claimed["crew_agent"] == BOT
    assert during == {bot}
    assert not running_bot_turns._RUNNING


# ── the shared channel pipeline ──────────────────────────────────────────────


class _PipelineSessions(PipelineSessions):
    def get_agent_selection(self, _key: str) -> tuple[str, str]:
        return "member", BOT


def _held_pipeline_provider(hold: _Hold) -> PipelineProvider:
    class _Held(PipelineProvider):
        async def stream(self, message: str) -> Any:
            await hold.wait()
            async for event in super().stream(message):
                yield event

    return _Held(scripted_answer("the reply"))


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", OUTCOMES)
async def test_a_channel_pipeline_turn_is_noted_while_it_runs(bot, outcome) -> None:
    await asyncio.to_thread(_bind_as_bot, PIPELINE_KEY)
    hold = _Hold(outcome)
    sessions = _PipelineSessions(_held_pipeline_provider(hold))
    turns = _turns(sessions, agent=BOT)
    during = await _held_turn(hold, turns.answer(_asker(), "hi", RecordingRenderer()))
    assert sessions.calls("get_or_create")[0][2]["agent"] == BOT
    assert during == {bot}
    assert not running_bot_turns._RUNNING


@pytest.mark.asyncio
async def test_a_tool_less_pipeline_turn_notes_no_bot(bot, monkeypatch, tmp_path) -> None:
    """A guest's turn runs the tool-less template, whatever the session was held as."""
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setattr(D, "_toolless_spec_before_spawn", lambda _key: True)
    key = f"weixin:{TOOLLESS_TURN_AGENT}:direct:peerB"
    await asyncio.to_thread(_bind_as_bot, key)
    hold = _Hold("answered")
    sessions = _PipelineSessions(_held_pipeline_provider(hold))
    turns = _turns(sessions, agent=BOT)
    asker = _asker(key, audience=Audience.GUEST)
    during = await _held_turn(hold, turns.answer(asker, "hi", RecordingRenderer()))
    assert sessions.calls("get_or_create")[0][2]["agent"] == TOOLLESS_TURN_AGENT
    assert during == frozenset()
    assert not running_bot_turns._RUNNING


# ── the Telegram turn engine ─────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", OUTCOMES)
async def test_a_telegram_turn_is_noted_while_it_runs(bot, outcome) -> None:
    hold = _Hold(outcome)

    class _Held(TelegramProvider):
        async def stream(self, message: str) -> Any:
            await hold.wait()
            yield _Ev(EVENT_TEXT_CHUNK, text="Answer")
            yield _Ev(EVENT_COMPLETE, stop_reason="end_turn")

    class _Sessions(TelegramSessions):
        async def get_or_create(self, key: str, **kwargs: Any) -> Any:
            got = await super().get_or_create(key, **kwargs)
            if key != BACKGROUND_KEY:
                # The session this conversation is held under, recorded as the Bot's.
                await asyncio.to_thread(_bind_as_bot, key)
            return _Held(), got[1], got[2]

        def get_agent_selection(self, _key: str) -> tuple[str, str]:
            return "member", BOT

    dispatcher, _client, _sessions = telegram_dispatcher({7}, default_agent=BOT)
    sessions = _Sessions()
    dispatcher.sessions = sessions
    # The live config the turn reads holds the Bot, as the gateway's applied one does.
    applied = dataclasses.replace(live.snapshot(), agents=KiroCrewConfig.load().agents)
    live.reset_for_tests()
    live.watch().prime(applied)
    message = InboundMessage(channel_type="telegram", user_id="7", conversation_id="7", text="hi")
    during = await _held_turn(hold, dispatcher.handle_message(message))
    assert sessions.last_agent == BOT
    assert during == {bot}
    assert not running_bot_turns._RUNNING
