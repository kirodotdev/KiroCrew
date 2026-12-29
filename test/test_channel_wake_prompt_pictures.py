"""A wake in a Slack thread or a Discord or Webex DM never attaches a picture it names.

An auto-nudge cycle or a structured monitor wake starts a channel turn with the
runtime's text: the loop's message under the gateway's cycle header, or the monitor's
wake envelope. That text is context, not the person's words, and the prompt builder
upgrades a readable picture path into an image block only inside the person's own
text (:mod:`kiro_crew.prompt_segments`). So each wake's turn goes out as injected
context and the picture stays a path, while a person's own message in the same
conversation still attaches the picture it names.

A plain DM nudge can pass its own busy check and then find that a person's turn has
taken the session. It is a skipped cycle: never steered into that turn or queued
behind it, where a drain would replay it with the person's queued messages as theirs.

The tests drive the real fire functions with a context builder over tmp dirs and a
session faked at ``stream``, and run the real prompt builder over the prompt the
turn sent. The DM wakes reach the real Discord and Webex dispatchers.
"""

from __future__ import annotations

import asyncio
import base64
import pathlib
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from discord_helpers import FakeProvider as DiscordFakeProvider
from discord_helpers import _dispatcher as discord_dispatcher
from discord_helpers import _drop_live_config_snapshot  # noqa: F401
from discord_helpers import _prime_live as discord_prime_live
from slack_gateway_coverage_helpers import (
    _loop,
    _make_orchestrator,
    _mock_dashboard_state,
    _nudge_sessions,
)
from slack_handler_helpers import FakeProvider as SlackFakeProvider
from slack_handler_helpers import _clean_approval_state  # noqa: F401
from slack_handler_helpers import FakeSessionManager
from webex_dispatch_helpers import _EMAIL
from webex_dispatch_helpers import FakeClient as WebexFakeClient
from webex_dispatch_helpers import FakeProvider as WebexFakeProvider
from webex_dispatch_helpers import FakeSessions as WebexFakeSessions
from webex_dispatch_helpers import _cfg as webex_cfg
from webex_dispatch_helpers import _dispatcher as webex_dispatcher
from webex_dispatch_helpers import _inbound as webex_inbound

from conftest import MockSlackClient
from kiro_crew.acp.prompt_blocks import build_prompt_blocks
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.messaging import queue_drain, turn_ceiling
from kiro_crew.messaging.transport import InboundMessage
from kiro_crew.monitoring.controller import format_monitor_wake
from kiro_crew.monitoring.models import MonitorDispatchResult, MonitorState
from kiro_crew.slack import gateway as gw
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.usefixtures("close_skills_loaders")

# Smallest valid 1x1 PNG.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
_PRINCIPAL = "U9"


def _picture(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / "shots" / "shot.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_PNG)
    return path


def _context_builder(tmp_path: pathlib.Path) -> Any:
    from kiro_crew.context import ContextBuilder
    from kiro_crew.learn import LessonStore
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path / "lessons"),
    )


def _blocks(prompt: str) -> list[str]:
    return [block["type"] for block in build_prompt_blocks(prompt)]


def _sent_as_text(prompt: str, shot: pathlib.Path) -> None:
    """*prompt* goes out as one text block that still names *shot* as written."""
    blocks = build_prompt_blocks(prompt)
    assert [b["type"] for b in blocks] == ["text"]
    assert shot.as_posix() in blocks[0]["text"]


def _nudge_message(shot: pathlib.Path) -> str:
    return f"Compare the page with {shot.as_posix()} and report."


class _MonitorService:
    """The AutoNudge service seams a structured wake's completion hook calls."""

    def __init__(self) -> None:
        self.completions: list[Any] = []

    async def record_monitor_turn_completion(self, completion: Any) -> None:
        self.completions.append(completion)

    async def monitor_dispatch_is_authorized(self, _monitor_id: str, _fingerprint: str) -> bool:
        return True

    def mark_monitor_turn_accepted(self, _monitor_id: str, _fingerprint: str) -> None:
        return None


def _watched(loop: Any) -> Any:
    loop.monitor = MonitorState(
        kind="github_pull_request",
        target="owner/repo#123",
        objective="review_ready",
        created_ts=1_000.0,
        last_wake_fingerprint="fp-a",
        wake_in_flight=True,
    )
    return loop


def _envelope(shot: pathlib.Path) -> str:
    """The controller's own wake envelope, its next action naming *shot*."""
    return format_monitor_wake(
        monitor_id="loop-1",
        kind="github_pull_request",
        target="owner/repo#123",
        objective="review_ready",
        fingerprint="fp-a",
        reason_code="actionable",
        canonical={"state": "open", "head_revision": "abc123"},
        wake_instructions=_nudge_message(shot),
    )


# ── Slack thread ──


class _SlackSession:
    """The thread's session: it records each prompt object and answers."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def stream(self, message: str, **_kwargs: Any) -> Any:
        self.prompts.append(message)
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def approve_tool(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def reject_tool(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def _slack_orchestrator(tmp_path: pathlib.Path, session: _SlackSession) -> Any:
    orch = _make_orchestrator()
    orch.sessions = _nudge_sessions(session)
    orch.slack = MagicMock()
    orch.slack.post_message = AsyncMock()
    orch.ctx_builder = _context_builder(tmp_path)
    orch.conv_log = None
    orch.autonudge_svc = _MonitorService()

    async def _approve(_event: object, _parent: str = "") -> bool:
        return True

    orch._interactive_approval = lambda *a, **k: _approve
    return orch


@pytest.mark.asyncio
@pytest.mark.parametrize("structured", [False, True], ids=["nudge", "monitor-wake"])
async def test_a_slack_thread_wake_names_its_picture_as_a_path(tmp_path, monkeypatch, structured):
    monkeypatch.setattr(gw, "_persist_turn_row", AsyncMock())
    shot = _picture(tmp_path)
    session = _SlackSession()
    orch = _slack_orchestrator(tmp_path, session)

    if structured:
        result = await orch._fire_slack_nudge(_watched(_loop()), _envelope(shot))
        assert result is MonitorDispatchResult.DISPATCHED
    else:
        assert await orch._fire_slack_nudge(_loop(message=_nudge_message(shot))) is True

    [prompt] = session.prompts
    _sent_as_text(prompt, shot)


class _SlackHandlerSession(SlackFakeProvider):
    """The Slack handler's provider double, recording each prompt object."""

    def __init__(self) -> None:
        super().__init__([])
        self.prompts: list[str] = []

    async def stream(self, message, timeout=120.0):  # type: ignore[override]
        self.prompts.append(message)
        async for event in super().stream(message, timeout):
            yield event


@pytest.mark.asyncio
async def test_a_persons_own_slack_message_attaches_its_picture(tmp_path):
    """Control: a person's message in the same thread is their own words."""
    from kiro_crew.slack.handler import handle_message

    shot = _picture(tmp_path)
    provider = _SlackHandlerSession()
    sessions = FakeSessionManager(provider)

    await handle_message(
        MockSlackClient(),
        sessions,
        "C123",
        f"Look at {shot.as_posix()} please.",
        "111.222",
        "msg1",
        "U_OWNER",
        context_builder=_context_builder(tmp_path),
    )

    assert sessions.keys_seen == ["slack:111.222"]
    [prompt] = provider.prompts
    assert _blocks(prompt) == ["text", "image"]


# ── Discord and Webex DMs ──


class _DiscordSession(DiscordFakeProvider):
    def __init__(self) -> None:
        super().__init__()
        self.prompts: list[str] = []

    async def stream(self, message: str, **_kwargs: Any) -> Any:  # type: ignore[override]
        self.prompts.append(message)
        async for event in super().stream(message):
            yield event


def _dm_orchestrator(channel: str, transport: Any) -> Any:
    orch = _make_orchestrator()
    state = _mock_dashboard_state()
    state.channel_transports = {channel: transport}
    orch.dashboard_state = state
    orch.autonudge_svc = MagicMock()
    orch.autonudge_svc.remove = AsyncMock()
    return orch


def _discord(tmp_path: pathlib.Path) -> tuple[Any, Any, _DiscordSession]:
    """The gateway, the real Discord dispatcher over its fakes, and the DM's session."""
    dispatcher, _client, sessions = discord_dispatcher({_PRINCIPAL})
    dispatcher.ctx_builder = _context_builder(tmp_path)
    session = _DiscordSession()
    acquire = sessions.get_or_create

    async def _get_or_create(key: str, **kwargs: Any) -> Any:
        await acquire(key, **kwargs)
        sessions.last_provider = session
        return session, True, False

    sessions.get_or_create = _get_or_create
    transport = SimpleNamespace(
        dispatcher=dispatcher, resolve_conversation=AsyncMock(return_value="DM123")
    )
    return _dm_orchestrator("discord", transport), dispatcher, session


class _WebexSession(WebexFakeProvider):
    def __init__(self) -> None:
        super().__init__([AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")])
        self.prompts: list[str] = []

    async def stream(self, message: str, **_kwargs: Any) -> Any:  # type: ignore[override]
        self.prompts.append(message)
        async for event in super().stream(message):
            yield event


def _webex(tmp_path: pathlib.Path, cfg: Any = None) -> tuple[Any, Any, _WebexSession]:
    """The gateway, the real Webex dispatcher over its fakes, and the DM's session."""
    session = _WebexSession()
    sessions = WebexFakeSessions(session)
    sessions.get_origin_link = lambda _key: None
    dispatcher = webex_dispatcher(sessions, _context_builder(tmp_path), WebexFakeClient(), cfg=cfg)
    transport = SimpleNamespace(
        dispatcher=dispatcher,
        is_authorized=lambda _email: True,
        resolve_conversation=AsyncMock(return_value="ROOM"),
    )
    return _dm_orchestrator("webex", transport), dispatcher, session


@pytest.mark.asyncio
@pytest.mark.parametrize("structured", [False, True], ids=["nudge", "monitor-wake"])
async def test_a_discord_dm_wake_names_its_picture_as_a_path(tmp_path, structured):
    shot = _picture(tmp_path)
    orch, dispatcher, session = _discord(tmp_path)
    key = dispatcher.current_session_key(_PRINCIPAL)

    if structured:
        orch.autonudge_svc = _MonitorService()
        result = await orch._fire_discord_nudge(_watched(_loop(key)), _envelope(shot))
        assert result is MonitorDispatchResult.DISPATCHED
    else:
        assert await orch._fire_discord_nudge(_loop(key, message=_nudge_message(shot))) is True

    [prompt] = session.prompts
    _sent_as_text(prompt, shot)


@pytest.mark.asyncio
async def test_a_webex_dm_wake_names_its_picture_as_a_path(tmp_path):
    shot = _picture(tmp_path)
    orch, dispatcher, session = _webex(tmp_path)
    key = dispatcher.current_session_key(_EMAIL)

    assert await orch._fire_webex_nudge(_loop(key, message=_nudge_message(shot))) is True

    [prompt] = session.prompts
    _sent_as_text(prompt, shot)


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["discord", "webex"])
async def test_a_persons_own_dm_attaches_its_picture(tmp_path, channel):
    """Control: a person's DM is their own words."""
    shot = _picture(tmp_path)
    text = f"Look at {shot.as_posix()} please."
    if channel == "discord":
        _orch, dispatcher, session = _discord(tmp_path)
        await dispatcher.handle_message(
            InboundMessage(
                channel_type="discord",
                user_id=_PRINCIPAL,
                conversation_id="DM123",
                text=text,
                person_origin=True,
            )
        )
    else:
        _orch, dispatcher, session = _webex(tmp_path)
        await dispatcher.handle_message(webex_inbound(text))

    [prompt] = session.prompts
    assert _blocks(prompt) == ["text", "image"]


@pytest.mark.asyncio
async def test_a_message_replayed_after_a_dm_wake_is_the_persons_own(tmp_path):
    """Only the wake's own turn is context. A queue drain at the end of the wake's
    turn replays the person's queued message inside the same generated span, and
    that message's picture attaches."""
    shot = _picture(tmp_path)
    _orch, dispatcher, session = _discord(tmp_path)
    wake = InboundMessage(
        channel_type="discord",
        user_id=_PRINCIPAL,
        conversation_id="DM123",
        text=f"[auto-nudge cycle 1]\n{_nudge_message(shot)}",
    )
    replayed = InboundMessage(
        channel_type="discord",
        user_id=_PRINCIPAL,
        conversation_id="DM123",
        text=f"Look at {shot.as_posix()} please.",
        person_origin=True,
    )

    with turn_ceiling.generated_turn():
        await dispatcher.handle_message(wake, interpret_commands=False)
        await dispatcher.handle_message(replayed, drain=False, interpret_commands=False)

    wake_prompt, replayed_prompt = session.prompts
    _sent_as_text(wake_prompt, shot)
    assert _blocks(replayed_prompt) == ["text", "image"]


# ── A DM nudge that finds a person's turn taking the session ──

#: A second 1x1 PNG with other bytes, so a batch naming both pictures inlines two.
_OTHER_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR42mP4z8AAAAMBAQD3A0FDAAAAAElFTkSuQmCC"
)


@pytest.fixture
def _held_drains(monkeypatch):
    """A registered drain and a held retry are process-wide: start with none, look at a
    held lease on every loop turn, and leave none behind."""
    queue_drain.reset_drains()
    monkeypatch.setattr(queue_drain, "_HELD_POLL_FIRST_SECS", 0.0)
    monkeypatch.setattr(queue_drain, "_HELD_POLL_MAX_SECS", 0.0)
    yield
    queue_drain.reset_drains()


def _persons_picture(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / "shots" / "person.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_OTHER_PNG)
    return path


def _held_retries(channel: str) -> list[Any]:
    """The waits for a held lease that *channel*'s drain has scheduled."""
    return [task for (name, _key), task in queue_drain._HELD_RETRIES.items() if name == channel]


def _racing_dm(tmp_path: pathlib.Path, channel: str, queue_mode: str) -> tuple[Any, Any, Any, str]:
    """The gateway, the real dispatcher, the DM's session and its key, in *queue_mode*.

    The fire path checks the session is free, then looks the conversation up before it
    dispatches. A person's turn takes the session in that gap.
    """
    if channel == "discord":
        orch, dispatcher, session = _discord(tmp_path)
        dispatcher.cfg.messaging.queue_mode = queue_mode
        discord_prime_live(dispatcher.cfg)
        key = dispatcher.current_session_key(_PRINCIPAL)
    else:
        cfg = webex_cfg()
        cfg.messaging.queue_mode = queue_mode
        orch, dispatcher, session = _webex(tmp_path, cfg=cfg)
        key = dispatcher.current_session_key(_EMAIL)
    transport = orch.dashboard_state.channel_transports[channel]
    conversation = transport.resolve_conversation.return_value

    async def _taken_meanwhile(*_args: Any) -> str:
        dispatcher.sessions._busy = True
        return conversation

    transport.resolve_conversation = _taken_meanwhile
    return orch, dispatcher, session, key


async def _fire(orch: Any, channel: str, key: str, shot: pathlib.Path) -> Any:
    loop = _loop(key, message=_nudge_message(shot))
    if channel == "discord":
        return await orch._fire_discord_nudge(loop)
    return await orch._fire_webex_nudge(loop)


def _persons_message(channel: str, text: str) -> Any:
    if channel == "discord":
        return InboundMessage(
            channel_type="discord",
            user_id=_PRINCIPAL,
            conversation_id="DM123",
            text=text,
            person_origin=True,
        )
    return replace(webex_inbound(text), person_origin=True)


@pytest.mark.usefixtures("_held_drains")
@pytest.mark.asyncio
@pytest.mark.parametrize("queue_mode", ["queue", "steer"])
@pytest.mark.parametrize("channel", ["discord", "webex"])
async def test_a_dm_nudge_that_finds_the_session_taken_is_a_skipped_cycle(
    tmp_path, channel, queue_mode
):
    shot = _picture(tmp_path)
    orch, dispatcher, session, key = _racing_dm(tmp_path, channel, queue_mode)
    sessions = dispatcher.sessions

    assert await _fire(orch, channel, key, shot) is False

    assert sessions._busy, "a person's turn holds the session"
    assert sessions.get_provider(key).steered == [], "nothing is steered into that turn"
    assert sessions.queued == [], "nothing is queued behind it"
    assert _held_retries(channel) == [], "and no drain waits on the nudge's behalf"
    assert session.prompts == []
    orch.autonudge_svc.remove.assert_not_called()


@pytest.mark.usefixtures("_held_drains")
@pytest.mark.asyncio
@pytest.mark.parametrize("holder", ["channel-turn", "other-turn"])
@pytest.mark.parametrize("channel", ["discord", "webex"])
async def test_a_persons_message_queued_after_a_skipped_dm_nudge_attaches_its_picture(
    tmp_path, channel, holder
):
    """The person's own message, queued behind the turn that took the session, drains
    as their turn alone: the drain at the tail of their own channel turn, or the wait
    for the lease when another surface's turn holds it."""
    shot, own = _picture(tmp_path), _persons_picture(tmp_path)
    orch, dispatcher, session, key = _racing_dm(tmp_path, channel, "queue")
    sessions = dispatcher.sessions
    assert await _fire(orch, channel, key, shot) is False
    text = f"Look at {own.as_posix()} please."

    await dispatcher.handle_message(_persons_message(channel, text))
    assert [entry[1] for entry in sessions.queued] == [text]
    [retry] = _held_retries(channel)
    sessions._busy = False
    if holder == "channel-turn":
        await dispatcher._drain_queue(key)
    await asyncio.wait_for(retry, FALLBACK_TIMEOUT_SECS)

    [prompt] = session.prompts
    assert _blocks(prompt) == ["text", "image"]
    assert shot.as_posix() not in prompt, "the nudge never joined the person's turn"


@pytest.mark.usefixtures("_held_drains")
@pytest.mark.asyncio
async def test_a_message_replayed_into_a_held_session_after_a_dm_wake_is_queued(tmp_path):
    """Only the span's own generated turn is refused. A message a drain replays after
    the wake's turn, in the same span, that finds the session held is the person's,
    and is queued as before."""
    shot = _picture(tmp_path)
    _orch, dispatcher, session = _discord(tmp_path)
    dispatcher.cfg.messaging.queue_mode = "queue"
    discord_prime_live(dispatcher.cfg)
    sessions = dispatcher.sessions
    text = f"Look at {shot.as_posix()} please."
    wake = InboundMessage(
        channel_type="discord",
        user_id=_PRINCIPAL,
        conversation_id="DM123",
        text=f"[auto-nudge cycle 1]\n{_nudge_message(shot)}",
    )

    with turn_ceiling.generated_turn():
        await dispatcher.handle_message(wake, interpret_commands=False)
        sessions._busy = True
        await dispatcher.handle_message(
            _persons_message("discord", text), drain=False, interpret_commands=False
        )

    assert len(session.prompts) == 1, "the wake ran its turn"
    assert [entry[1] for entry in sessions.queued] == [text]
