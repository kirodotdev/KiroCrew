"""Background one-liners recycle the shared ``_bg`` conversation.

On a backend outside ``_bg_runtime_backends()`` (claude, opencode, pi, goose,
deepseek) ``get_bg_session()`` hands out a ``_ProviderBgSession`` over the ONE
persistent ``BACKGROUND_KEY`` entry, and its ``destroy()`` only releases the
turn semaphore. If ``run_bg_oneliner`` stopped there, titles, nav labels,
folder icons and summaries would append to that conversation for the whole
gateway uptime with no recycle criterion ever evaluated, until the provider
refused it as prompt-too-long -- and the reported percentage would still be the
last successful turn's, so even a recycle check would keep that conversation.

These cases pin: a one-liner on the shared path runs ``recycle_background``;
a prompt-too-long refusal forces the recycle there whether the caller saw the
error (one-liner) or swallowed it (``stream_and_collect``, which consolidation
uses); a one-liner sends only a few earlier ones again where the provider starts a
new conversation on its process; and the runtime-capable backends keep the recycle
criteria they had.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.config import KiroCrewConfig
from kiro_crew.llm_helpers import is_context_overflow_error, run_bg_oneliner, stream_and_collect
from kiro_crew.session import (
    _BG_BLIND_RECYCLE_PROMPTS,
    _BG_NEW_CONVERSATION_PROMPTS,
    BACKGROUND_KEY,
    CONSOLIDATE_KEY,
    SessionManager,
)
from kiro_crew.session_background import mark_context_overflowed
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: These tests start background helper turns, which are skipped while the host's
#: memory posture is critical (see ``ample_host_free_memory``).
pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

# The claude adapter's refusal as Crew formats it: the phrase sits in the JSON-RPC
# ``message``, which the raise-time classifier does not read, so no
# ``context_overflow`` tag is set on it.
_CLAUDE_TOO_LONG = (
    "Prompt error: {'code': -32603, 'message': 'Internal error: Prompt is too long "
    "· automatic compaction failed'}"
)


def _event(kind, text=""):
    e = MagicMock()
    e.kind = kind
    e.text = text
    return e


def _mock_provider_factory():
    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        m = AsyncMock()
        m.start = AsyncMock()
        m.shutdown = AsyncMock()
        m.is_process_alive = lambda: True
        # Far under every threshold: only the criterion a case arms may fire.
        m.context_usage_pct = lambda: 3.0
        m.context_usage_unknown = lambda: False
        m.context_window_tokens = lambda: 0
        m.has_active_turn = lambda: False
        m.runtime_info = lambda: (None, None)
        m.client._pid = None
        m.raise_on_stream = None

        async def _stream(_message, *, allow_image=True):
            if m.raise_on_stream is not None:
                raise m.raise_on_stream
            yield _event(EVENT_TEXT_CHUNK, "ok")
            yield _event(EVENT_COMPLETE)

        m.stream = _stream
        return m

    return factory


async def _manager(backend: str) -> SessionManager:
    cfg = KiroCrewConfig()
    cfg.session.timeout_secs = 2
    cfg.agent.acp_backend = backend
    mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
    await mgr.start_pool()
    # The background session starts on first use; these tests act on a live one.
    await mgr._ensure_background()
    return mgr


class TestOneLinersBoundTheSharedConversation:
    @pytest.mark.asyncio
    async def test_one_liners_reach_the_blind_backstop_and_recycle(self):
        """Without the recycle, prompt_count never advances on one-liner traffic."""
        mgr = await _manager("claude")
        first = mgr._sessions[BACKGROUND_KEY].provider
        for _ in range(_BG_BLIND_RECYCLE_PROMPTS):
            assert await run_bg_oneliner(mgr, "title this") == "ok"

        first.shutdown.assert_awaited_once()
        assert mgr._sessions[BACKGROUND_KEY].provider is not first
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_a_single_one_liner_is_counted(self):
        mgr = await _manager("claude")
        await run_bg_oneliner(mgr, "title this")
        assert mgr._sessions[BACKGROUND_KEY].prompt_count == 1
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_a_prompt_too_long_one_liner_forces_the_recycle(self):
        """At 3% reported, only the refusal itself can retire the conversation."""
        mgr = await _manager("claude")
        first = mgr._sessions[BACKGROUND_KEY].provider
        first.raise_on_stream = AcpError(_CLAUDE_TOO_LONG, transient=False)

        with pytest.raises(AcpError):
            await run_bg_oneliner(mgr, "title this")

        first.shutdown.assert_awaited_once()
        replacement = mgr._sessions[BACKGROUND_KEY].provider
        assert replacement is not first
        # The next one-liner runs on the fresh conversation instead of failing.
        assert await run_bg_oneliner(mgr, "title this") == "ok"
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_an_unrelated_failure_does_not_force_a_recycle(self):
        mgr = await _manager("claude")
        first = mgr._sessions[BACKGROUND_KEY].provider
        first.raise_on_stream = AcpError("backend boom", transient=False)

        with pytest.raises(AcpError):
            await run_bg_oneliner(mgr, "title this")

        first.shutdown.assert_not_awaited()
        assert mgr._sessions[BACKGROUND_KEY].provider is first
        await mgr.close_all()


def _keep_conversation(provider, new_conversation=None):
    """Give *provider* a conversation, and record how many earlier prompts each one resends.

    *new_conversation* replaces the reset, or is the error it raises.
    """
    talk = SimpleNamespace(prompts=[], resent=[])

    async def stream(message, *, allow_image=True):
        talk.resent.append(len(talk.prompts))
        talk.prompts.append(message)
        provider.prompt_unanswered = True
        yield _event(EVENT_TEXT_CHUNK, "ok")
        provider.prompt_unanswered = False
        yield _event(EVENT_COMPLETE)

    def reset():
        talk.prompts.clear()
        provider.prompt_unanswered = False

    provider.stream = stream
    provider.new_conversation = AsyncMock(side_effect=new_conversation or reset)
    return talk


async def _new_conversation_started(mgr) -> None:
    """Wait for the start the latest turn scheduled, if it scheduled one."""
    task = mgr._background_runtime.state.new_conversation
    if task is not None:
        await asyncio.wait_for(asyncio.shield(task), FALLBACK_TIMEOUT_SECS)


class TestOneLinersLeaveTheEarlierOnesBehind:
    @pytest.mark.asyncio
    async def test_a_one_liner_resends_at_most_three_earlier_ones(self):
        mgr = await _manager("claude")
        provider = mgr._sessions[BACKGROUND_KEY].provider
        talk = _keep_conversation(provider)

        for _ in range(10):
            assert await run_bg_oneliner(mgr, "title this") == "ok"
            await _new_conversation_started(mgr)

        assert talk.resent == [0, 1, 2, 3, 0, 1, 2, 3, 0, 1]
        # The process stays, and each prompt still counts toward its limits.
        assert mgr._sessions[BACKGROUND_KEY].provider is provider
        assert mgr._sessions[BACKGROUND_KEY].prompt_count == 10
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_the_answer_returns_while_the_new_conversation_starts(self):
        """A person can wait on a one-liner; the next one waits for the start instead."""
        mgr = await _manager("claude")
        starting, go_on = asyncio.Event(), asyncio.Event()

        async def slow_start():
            starting.set()
            await go_on.wait()
            talk.prompts.clear()

        talk = _keep_conversation(mgr._sessions[BACKGROUND_KEY].provider, slow_start)
        for _ in range(_BG_NEW_CONVERSATION_PROMPTS):
            answer = asyncio.ensure_future(run_bg_oneliner(mgr, "title this"))
            assert await asyncio.wait_for(answer, FALLBACK_TIMEOUT_SECS) == "ok"
        await asyncio.wait_for(starting.wait(), FALLBACK_TIMEOUT_SECS)

        acquired = asyncio.Event()
        get_bg_session = mgr.get_bg_session

        async def acquire(**kwargs):
            handle = await get_bg_session(**kwargs)
            acquired.set()
            return handle

        mgr.get_bg_session = acquire
        following = asyncio.ensure_future(run_bg_oneliner(mgr, "title this"))
        # Nothing suspends between the handle and the turn permit.
        await asyncio.wait_for(acquired.wait(), FALLBACK_TIMEOUT_SECS)
        assert not following.done()
        go_on.set()
        assert await asyncio.wait_for(following, FALLBACK_TIMEOUT_SECS) == "ok"
        assert talk.resent[-1] == 0
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_turns_that_end_together_start_one_new_conversation(self):
        mgr = await _manager("claude")
        session = mgr._sessions[BACKGROUND_KEY]
        _keep_conversation(session.provider)
        await session.semaphore.acquire()
        ended = [
            asyncio.ensure_future(mgr.recycle_background())
            for _ in range(2 * _BG_NEW_CONVERSATION_PROMPTS)
        ]
        await asyncio.sleep(0)  # each now waits for the turn permit, in this order
        session.semaphore.release()
        await asyncio.gather(*ended)
        await _new_conversation_started(mgr)

        assert session.prompt_count == 2 * _BG_NEW_CONVERSATION_PROMPTS
        session.provider.new_conversation.assert_awaited_once()
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_a_cut_one_liner_that_the_count_leaves_behind_is_left_once(self):
        mgr = await _manager("claude")
        provider = mgr._sessions[BACKGROUND_KEY].provider
        talk = _keep_conversation(provider)
        for _ in range(_BG_NEW_CONVERSATION_PROMPTS - 1):
            await run_bg_oneliner(mgr, "title this")
        with pytest.raises(ValueError, match="output budget"):
            await run_bg_oneliner(mgr, "title this", max_output_bytes=1)
        await _new_conversation_started(mgr)

        assert await run_bg_oneliner(mgr, "title this") == "ok"
        assert talk.resent[-1] == 0
        provider.new_conversation.assert_awaited_once()
        await mgr.close_all()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error",
        [NotImplementedError("reset by kill and respawn"), AcpError("session/new failed")],
        ids=["no-such-reset", "failed-start"],
    )
    async def test_without_a_new_conversation_every_one_liner_still_answers(self, error):
        mgr = await _manager("claude")
        first = mgr._sessions[BACKGROUND_KEY].provider
        talk = _keep_conversation(first, error)

        for _ in range(_BG_BLIND_RECYCLE_PROMPTS):
            assert await run_bg_oneliner(mgr, "title this") == "ok"
            await _new_conversation_started(mgr)

        assert talk.resent == list(range(_BG_BLIND_RECYCLE_PROMPTS))
        # The prompt limit still replaces the process.
        first.shutdown.assert_awaited_once()
        assert mgr._sessions[BACKGROUND_KEY].provider is not first
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_a_key_with_its_own_session_keeps_its_conversation(self):
        mgr = await _manager("claude")
        extraction, _, _ = await mgr.get_or_create(CONSOLIDATE_KEY, agent="kirocrew-lite")
        mgr.release(CONSOLIDATE_KEY)

        for _ in range(_BG_NEW_CONVERSATION_PROMPTS):
            await mgr.recycle_background(session_key=CONSOLIDATE_KEY, agent="kirocrew-lite")
        await _new_conversation_started(mgr)

        extraction.new_conversation.assert_not_awaited()
        await mgr.close_all()


class TestSwallowedOverflowStillRecycles:
    @pytest.mark.asyncio
    async def test_stream_and_collect_leaves_the_verdict_for_the_recycle(self):
        """Consolidation catches its own error, so the provider must carry it."""
        mgr = await _manager("claude")
        first = mgr._sessions[BACKGROUND_KEY].provider
        first.raise_on_stream = AcpError(_CLAUDE_TOO_LONG, transient=False)

        with pytest.raises(AcpError):
            await stream_and_collect(first, "consolidate")
        await mgr.recycle_background()

        first.shutdown.assert_awaited_once()
        assert mgr._sessions[BACKGROUND_KEY].provider is not first
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_no_mark_keeps_the_threshold_verdict(self):
        """Control for the case above: the same 3% without the mark is kept."""
        mgr = await _manager("claude")
        first = mgr._sessions[BACKGROUND_KEY].provider
        await mgr.recycle_background()
        assert mgr._sessions[BACKGROUND_KEY].provider is first
        first.shutdown.assert_not_awaited()
        await mgr.close_all()


class TestRuntimeBackendsUnchanged:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("backend", ["kas", "codex"])
    async def test_an_overflow_mark_does_not_recycle_a_runtime_backend(self, backend):
        """kiro/kas/codex keep the threshold criteria they had on ``_bg``."""
        mgr = await _manager(backend)
        provider = mgr._sessions[BACKGROUND_KEY].provider
        mark_context_overflowed(provider)

        await mgr.recycle_background(context_overflowed=True)

        provider.shutdown.assert_not_awaited()
        assert mgr._sessions[BACKGROUND_KEY].provider is provider
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_a_runtime_handle_is_not_followed_by_a_recycle(self):
        """A handle without the marker owns an ephemeral session: nothing to bound."""
        handle = MagicMock()
        handle.served_model = ""
        handle.last_prompt_stats = None
        handle.destroy = AsyncMock()

        async def _prompt(_p, *, allow_image=True):
            yield _event(EVENT_TEXT_CHUNK, "ok")
            yield _event(EVENT_COMPLETE)

        handle.prompt = _prompt
        del handle.shares_background_conversation
        sessions = MagicMock()
        sessions.get_bg_session = AsyncMock(return_value=handle)
        sessions.recycle_background = AsyncMock()

        assert await run_bg_oneliner(sessions, "title this") == "ok"
        handle.destroy.assert_awaited_once()
        sessions.recycle_background.assert_not_awaited()


class TestIsContextOverflowError:
    def test_the_classifier_tag(self):
        exc = AcpError("anything")
        exc.context_overflow = True
        assert is_context_overflow_error(exc)

    @pytest.mark.parametrize(
        "text",
        [
            _CLAUDE_TOO_LONG,
            "context window overflowed",
            "This model's maximum context length is 1048576 tokens",
        ],
    )
    def test_the_backend_spellings(self, text):
        assert is_context_overflow_error(AcpError(text))

    def test_other_errors_and_non_acp_exceptions(self):
        assert not is_context_overflow_error(AcpError("backend boom"))
        assert not is_context_overflow_error(RuntimeError("Prompt is too long"))
