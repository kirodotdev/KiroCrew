"""A ``/compact`` sent by a channel, the Task Runner or the CLI chat on a backend
that keeps its session.

Those callers do not go through the compaction coordinator. They call
``messaging.commands.start_compaction``, which bounds the ``/compact`` prompt turn
with a wait of its own. On every other backend a turn that outlives that wait is
left to the caller: a restart, a discard, or a session the harness can still
serve. A member of ``ACP_BACKENDS_UNHELPFUL_COMPACT_KEEPS_SESSION`` (strands)
keeps its session and its process, and its worker answers a prompt that arrives
during a turn with an error. So for a member:

* ``start_compaction`` ends the turn before it raises the wait's ``TimeoutError``,
  with the one cancel helper the coordinator uses (``session_compaction_kept_session``);
* Slack, Discord and Telegram, which discard the native conversation after a
  failed ``/compact``, keep it;
* a cancel that does not end the turn stops the process, the one case that does.

Every test has a row for a backend outside the set, which must behave as before.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from conftest import MockSlackClient
from kiro_crew import session_compaction, session_compaction_kept_session
from kiro_crew.acp_backends import ACP_BACKEND_OPENCODE, ACP_BACKEND_STRANDS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.config import KiroCrewConfig
from kiro_crew.messaging import commands
from kiro_crew.session import SessionManager
from kiro_crew.session_idle_compaction import IDLE_COMPACT_CANCEL_ACK_SECS
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_BOUND = 0.05


def _provider(backend: str, *, compact: str, cancel_answers: str = "acked") -> Any:
    """A provider for *backend* whose ``compact()`` does *compact*.

    ``hangs`` runs until it is cancelled, ``fails`` raises, ``ends`` returns.
    ``provider.order`` records what happened to the turn, in order.
    """
    provider = AsyncMock()
    provider.start = AsyncMock()
    provider.shutdown = AsyncMock()
    provider.is_process_alive = lambda: True
    provider.has_active_turn = lambda: False
    provider.context_usage_pct = lambda: 0.0
    provider.capabilities = capabilities_for(backend)
    provider.order = []
    ended = asyncio.Event()

    async def run(*args: Any) -> None:
        provider.order.append(f"compact{args}")
        if compact == "fails":
            raise RuntimeError("the model returned no usable summary")
        if compact == "hangs":
            try:
                await ended.wait()
            except BaseException:
                provider.order.append("stream closed")
                raise
            provider.order.append("turn ended")

    async def cancel(*, wait_ack_timeout: float = 0.0) -> str:
        provider.order.append(f"cancel: {cancel_answers}")
        if cancel_answers == "acked":
            ended.set()
        return cancel_answers

    provider.compact = AsyncMock(side_effect=run)
    provider.cancel = AsyncMock(side_effect=cancel)
    provider.wait_for_compaction = AsyncMock(return_value={"type": "completed", "summary": ""})
    return provider


@pytest.fixture
def bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        commands,
        "COMPACT_PROMPT_TIMEOUT_SECS",
        _BOUND,  # flake-ok: above 0 so the stalled compact() starts before the bound fires
    )


# ── start_compaction ─────────────────────────────────────────────────────────


def test_there_is_one_cancel_helper_and_one_bound() -> None:
    kept = session_compaction_kept_session
    assert session_compaction._kept is kept
    assert commands.run_then_end_own_turn is kept.run_then_end_own_turn
    assert commands.keeps_session_on_unhelpful_compaction is (
        kept.keeps_session_on_unhelpful_compaction
    )
    assert kept.COMPACT_CANCEL_ACK_SECS == IDLE_COMPACT_CANCEL_ACK_SECS


# The helper's own three guards. Each says "the turn really ended": the cancel was
# answered ``acked`` or ``no_turn``, and the stream then ended inside the bound.


async def _run_helper(provider: Any, ended: asyncio.Event) -> str | None:
    async def run() -> None:
        await ended.wait()

    return await session_compaction_kept_session.run_then_end_own_turn(run, provider, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["timeout", "error"])
async def test_a_cancel_not_acknowledged_is_refused_though_the_stream_ends(answer: str) -> None:
    ended = asyncio.Event()

    async def cancel(*, wait_ack_timeout: float = 0.0) -> str:
        ended.set()
        return answer

    provider = AsyncMock()
    provider.cancel = AsyncMock(side_effect=cancel)

    with pytest.raises(session_compaction_kept_session.CompactTurnStillRunning):
        await _run_helper(provider, ended)


@pytest.mark.asyncio
async def test_a_cancel_that_raises_is_not_read_as_acknowledged() -> None:
    ended = asyncio.Event()

    async def cancel(*, wait_ack_timeout: float = 0.0) -> str:
        ended.set()
        raise OSError("the pipe is closed")

    provider = AsyncMock()
    provider.cancel = AsyncMock(side_effect=cancel)

    with pytest.raises(session_compaction_kept_session.CompactTurnStillRunning):
        await _run_helper(provider, ended)


@pytest.mark.asyncio
async def test_an_acknowledged_cancel_whose_stream_does_not_end_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The cancel says ``acked`` and the stream stays open: the worker is still
    inside the turn, the state a kept session must never be left in."""
    monkeypatch.setattr(session_compaction_kept_session, "COMPACT_CANCEL_ACK_SECS", 0)
    provider = AsyncMock()
    provider.cancel = AsyncMock(return_value="acked")

    with pytest.raises(session_compaction_kept_session.CompactTurnStillRunning):
        await _run_helper(provider, asyncio.Event())


@pytest.mark.asyncio
async def test_a_backend_outside_the_set_keeps_the_plain_bounded_wait(bound: None) -> None:
    provider = _provider(ACP_BACKEND_OPENCODE, compact="hangs")

    with pytest.raises(asyncio.TimeoutError):
        await commands.start_compaction(provider)

    assert provider.order == ["compact()", "stream closed"]
    provider.cancel.assert_not_awaited()
    provider.shutdown.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_member_has_its_turn_ended_before_the_wait_gives_up(bound: None) -> None:
    provider = _provider(ACP_BACKEND_STRANDS, compact="hangs")

    with pytest.raises(asyncio.TimeoutError):
        await commands.start_compaction(provider)

    # Cancelled while the stream was still read, and the turn ended on that cancel.
    assert provider.order == ["compact()", "cancel: acked", "turn ended"]
    assert provider.cancel.await_args.kwargs["wait_ack_timeout"] > 0
    provider.shutdown.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["timeout", "error"])
async def test_a_cancel_that_does_not_end_the_turn_stops_the_process(
    answer: str, bound: None, caplog: pytest.LogCaptureFixture
) -> None:
    provider = _provider(ACP_BACKEND_STRANDS, compact="hangs", cancel_answers=answer)

    with caplog.at_level("WARNING"), pytest.raises(asyncio.TimeoutError):
        await commands.start_compaction(provider)

    assert provider.order == ["compact()", f"cancel: {answer}", "stream closed"]
    provider.shutdown.assert_awaited_once()
    assert "stopping the harness process" in caplog.text


@pytest.mark.asyncio
async def test_a_turn_that_ended_on_its_own_at_the_wait_is_not_a_timeout(bound: None) -> None:
    """``no_turn``: the turn ended between the wait and the cancel, so nothing was
    cancelled and the caller reads the result as for any compaction that ended."""
    provider = _provider(ACP_BACKEND_STRANDS, compact="hangs", cancel_answers="no_turn")
    ended = asyncio.Event()

    async def run() -> None:
        await ended.wait()

    async def cancel(*, wait_ack_timeout: float = 0.0) -> str:
        ended.set()
        return "no_turn"

    provider.compact = AsyncMock(side_effect=run)
    provider.cancel = AsyncMock(side_effect=cancel)

    await commands.start_compaction(provider)

    provider.shutdown.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", [ACP_BACKEND_STRANDS, ACP_BACKEND_OPENCODE])
async def test_a_compact_inside_the_wait_is_never_cancelled(backend: str, bound: None) -> None:
    provider = _provider(backend, compact="ends")

    await commands.start_compaction(provider, "keep the plan", timeout=FALLBACK_TIMEOUT_SECS)

    assert provider.order == ["compact('keep the plan',)"]
    provider.cancel.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", [ACP_BACKEND_STRANDS, ACP_BACKEND_OPENCODE])
async def test_a_compact_that_fails_raises_what_it_raised(backend: str, bound: None) -> None:
    provider = _provider(backend, compact="fails")

    with pytest.raises(RuntimeError, match="no usable summary"):
        await commands.start_compaction(provider)

    provider.cancel.assert_not_awaited()
    provider.shutdown.assert_not_awaited()


# ── Slack, Discord, Telegram: the discard after a failed compact ─────────────


@pytest.fixture
def cfg() -> KiroCrewConfig:
    c = KiroCrewConfig()
    c.session.timeout_secs = 2
    return c


def _manager(cfg: KiroCrewConfig, backend: str, compact: str) -> tuple[SessionManager, list]:
    made: list = []

    def factory(session_key: Any = None, **kwargs: Any) -> Any:
        made.append(_provider(backend, compact=compact))
        return made[-1]

    return SessionManager(cfg, provider_factory=factory), made


async def _live(mgr: SessionManager, key: str) -> str:
    await mgr.get_or_create(key)
    mgr.release(key)
    folded = mgr._fold_key(key)
    mgr._session_map.set(folded, "sid-live")
    return folded


async def _slack(mgr: SessionManager) -> tuple[str, list[str]]:
    from kiro_crew.slack import handler as h

    key = await _live(mgr, "dashboard:chat-7")
    client = MockSlackClient()
    await h._handle_compact_command(client, mgr, "C1", "t1", "m1", key)
    return key, [str(action) for action in client.actions]


async def _discord(mgr: SessionManager, cfg: KiroCrewConfig) -> tuple[str, list[str]]:
    from kiro_crew.discord.transport_dispatch import DiscordDispatcher

    d = DiscordDispatcher(sessions=mgr, ctx_builder=MagicMock(), cfg=cfg, allowed_user_ids={"U1"})
    d.client = AsyncMock()
    key = d._inbound_session_key("U1", "C1", "")
    await _live(mgr, key)
    await d._handle_compact("U1", "C1", "", None)
    return key, [str(c) for c in d.client.mock_calls]


async def _telegram(mgr: SessionManager, cfg: KiroCrewConfig) -> tuple[str, list[str]]:
    from kiro_crew.telegram.transport_dispatch import TelegramDispatcher

    d = TelegramDispatcher(sessions=mgr, ctx_builder=MagicMock(), cfg=cfg, allowed_user_ids={"7"})
    d.client = AsyncMock()
    route = ("7", "")
    key = d._session_key(route)
    await _live(mgr, key)
    await d._handle_compact(route, 7)
    return key, [str(c) for c in d.client.mock_calls]


async def _run_channel(channel: str, mgr: SessionManager, cfg: KiroCrewConfig) -> tuple[str, str]:
    if channel == "slack":
        key, said = await _slack(mgr)
    elif channel == "discord":
        key, said = await _discord(mgr, cfg)
    else:
        key, said = await _telegram(mgr, cfg)
    return mgr._fold_key(key), "\n".join(said)


_CHANNELS = ["slack", "discord", "telegram"]


@pytest.mark.asyncio
@pytest.mark.parametrize("compact", ["fails", "hangs"])
@pytest.mark.parametrize("channel", _CHANNELS)
async def test_a_member_keeps_its_conversation_after_a_failed_or_slow_compact(
    channel: str, compact: str, cfg: KiroCrewConfig, bound: None
) -> None:
    mgr, made = _manager(cfg, ACP_BACKEND_STRANDS, compact)
    try:
        key, said = await _run_channel(channel, mgr, cfg)

        assert "Compaction failed unexpectedly." in said
        assert mgr.has_session(key), "the session was torn down"
        assert mgr.get_provider(key) is made[0]
        assert not mgr._session_map.get_discarded_sid(key), "the conversation was discarded"
        made[0].shutdown.assert_not_awaited()
        if compact == "hangs":
            # The turn was ended first, so the kept process takes the next prompt.
            assert made[0].order == ["compact()", "cancel: acked", "turn ended"]
        else:
            made[0].cancel.assert_not_awaited()
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("compact", ["fails", "hangs"])
@pytest.mark.parametrize("channel", _CHANNELS)
async def test_every_other_backend_is_still_discarded_there(
    channel: str, compact: str, cfg: KiroCrewConfig, bound: None
) -> None:
    mgr, made = _manager(cfg, ACP_BACKEND_OPENCODE, compact)
    try:
        key, said = await _run_channel(channel, mgr, cfg)

        assert "Compaction failed unexpectedly." in said
        assert not mgr.has_session(key)
        assert mgr._session_map.get_discarded_sid(key) == "sid-live"
        made[0].cancel.assert_not_awaited()
        if compact == "hangs":
            assert made[0].order == ["compact()", "stream closed"]
    finally:
        await mgr.close_all()


# ── webex: a wait of its own, through the same function ──────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", [ACP_BACKEND_STRANDS, ACP_BACKEND_OPENCODE])
async def test_webex_ends_a_member_turn_at_its_own_wait(
    backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import test_webex_dispatch as wx

    monkeypatch.setattr(
        wx.webex_dispatch,
        "_COMPACT_TIMEOUT_S",
        _BOUND,  # flake-ok: above 0 so the stalled compact() starts before the bound fires
    )
    order: list[str] = []
    ended = asyncio.Event()

    class Hanging(wx.FakeProvider):
        capabilities = capabilities_for(backend)

        async def compact(self) -> None:
            try:
                await ended.wait()
            except BaseException:
                order.append("stream closed")
                raise
            order.append("turn ended")

        async def cancel(self, *, wait_ack_timeout: float = 0.0) -> str:
            order.append("cancel")
            ended.set()
            return "acked"

    sessions = wx.FakeSessions(Hanging([]))
    client = wx.FakeClient()
    d = wx._dispatcher(sessions, wx.FakeCtx(), client)

    await d.handle_message(wx._inbound("/compact"))

    assert "timed out" in client.sent[-1][1]
    assert sessions.released
    member = backend == ACP_BACKEND_STRANDS
    assert order == (["cancel", "turn ended"] if member else ["stream closed"])
