"""Dashboard chat: a control-plane request timeout before any reply takes the transient ladder."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_dashboard_chat import TestRunChatTransientRetry as _TransientSuite

from kiro_crew.acp.session_handle import AcpRequestTimeout, AcpRuntimeOverloaded
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.chat_utils import TRANSIENT_RETRY_KIND
from kiro_crew.llm_helpers import TRANSIENT_RETRIES
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

_SET_MODE_TIMEOUT = "Request session/set_mode timed out after 90s"


def _timeout() -> AcpRequestTimeout:
    return AcpRequestTimeout(_SET_MODE_TIMEOUT)


def _session_start_timeout() -> AcpRequestTimeout:
    exc = AcpRequestTimeout("Request session/new timed out after 90s")
    exc.session_start_failed = True
    return exc


def _mcp_readiness_timeout() -> AcpRequestTimeout:
    exc = AcpRequestTimeout("Crew's MCP servers were not ready in time")
    exc.mcp_readiness_timeout = True
    return exc


def _overloaded() -> AcpRequestTimeout:
    return AcpRuntimeOverloaded("Request initialize timed out after 90s")


class TestRequestTimeoutBeforeAnyReply:
    _make_state = staticmethod(_TransientSuite._make_state)
    _wire_sessions = staticmethod(_TransientSuite._wire_sessions)
    _client = staticmethod(_TransientSuite._client)
    _drain_bg = staticmethod(_TransientSuite._drain_bg)
    _assistant_texts = _TransientSuite._assistant_texts

    @staticmethod
    def _answers(after_text: BaseException | None = None):
        prompts: list[str] = []

        async def _stream(msg):
            prompts.append(msg)
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok-result")
            if after_text is not None:
                raise after_text
            yield LLMEvent(kind=EVENT_COMPLETE)

        return _stream, prompts

    @staticmethod
    def _claims_failing(state, client, fail) -> list[int]:
        """The session claim (where ``session/set_mode`` runs) raises ``fail(n)`` when not None.

        Callers mark no session registered, so each claim is a cold start under the
        session-switch dispatch lock, as a real ``session/set_mode`` timeout is.
        """
        calls: list[int] = []

        async def _get_or_create(*_args, **_kwargs):
            calls.append(len(calls) + 1)
            failure = fail(len(calls))
            if failure is not None:
                raise failure
            return client, True, False

        state.sessions.get_or_create = AsyncMock(side_effect=_get_or_create)
        return calls

    @staticmethod
    def _terminal_errors(slot) -> list[dict]:
        return [
            m
            for m in slot.messages
            if m.get("role") == "error"
            and (m.get("meta") or {}).get("kind") != TRANSIENT_RETRY_KIND
        ]

    @staticmethod
    def _retry_rows(slot) -> list[dict]:
        return [
            m
            for m in slot.messages
            if m.get("role") == "error"
            and (m.get("meta") or {}).get("kind") == TRANSIENT_RETRY_KIND
        ]

    async def _run(self, tmp_path, monkeypatch, fail, stream=None):
        monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
        default_stream, prompts = self._answers()
        state = self._make_state(tmp_path, monkeypatch)
        client = self._client(stream or default_stream)
        self._wire_sessions(state, client)
        claims = self._claims_failing(state, client, fail)
        state.sessions.has_session = MagicMock(return_value=False)
        slot = state.get_or_create_slot("s1")
        slot._titled = True
        with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)
        return state, slot, claims, prompts

    @pytest.mark.asyncio
    async def test_a_set_mode_timeout_before_any_reply_retries_and_the_next_answer_lands(
        self, tmp_path, monkeypatch
    ):
        state, slot, claims, prompts = await self._run(
            tmp_path, monkeypatch, lambda n: _timeout() if n == 1 else None
        )

        assert len(claims) == 2, claims
        assert len(prompts) == 1, prompts
        assert any("ok-result" in t for t in self._assistant_texts(slot))
        assert len(self._retry_rows(slot)) == 1
        assert self._terminal_errors(slot) == []
        state.sessions.record_failure.assert_not_awaited()
        assert slot._transient_5xx_retries == 0

    @pytest.mark.asyncio
    async def test_every_attempt_timing_out_ends_on_one_error_row_and_a_fresh_budget(
        self, tmp_path, monkeypatch
    ):
        state, slot, claims, prompts = await self._run(tmp_path, monkeypatch, lambda n: _timeout())

        assert len(claims) == TRANSIENT_RETRIES + 1, claims
        assert prompts == []
        assert len(self._retry_rows(slot)) == TRANSIENT_RETRIES
        [terminal] = self._terminal_errors(slot)
        assert _SET_MODE_TIMEOUT in terminal["content"]
        assert [m for m in slot.messages if m.get("role") == "error"][-1] is terminal
        state.sessions.record_failure.assert_awaited_once()
        # The error row ends the cycle, so a Resume starts a full ladder.
        assert slot._transient_5xx_retries == 0
        assert slot._turn_retries == {}

    @pytest.mark.asyncio
    async def test_a_ladder_ended_by_a_tagged_timeout_leaves_the_next_turn_a_full_ladder(
        self, tmp_path, monkeypatch
    ):
        def _fail(n):
            if n <= TRANSIENT_RETRIES:
                return _timeout()
            if n == TRANSIENT_RETRIES + 1:
                return _session_start_timeout()
            return _timeout() if n == TRANSIENT_RETRIES + 2 else None

        state, slot, claims, prompts = await self._run(tmp_path, monkeypatch, _fail)
        assert len(claims) == TRANSIENT_RETRIES + 1, claims
        assert slot._transient_5xx_retries == 0

        with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
            await _run_chat(state, slot, "again")
            await self._drain_bg(state)

        assert len(claims) == TRANSIENT_RETRIES + 3, claims
        assert len(prompts) == 1, prompts
        assert any("ok-result" in t for t in self._assistant_texts(slot))

    @pytest.mark.asyncio
    async def test_a_spent_ladder_with_a_fallback_chain_ends_on_its_error_row(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ("fallback-model",))
        stream, prompts = self._answers()
        state = self._make_state(tmp_path, monkeypatch)
        client = self._client(stream)
        self._wire_sessions(state, client)
        claims = self._claims_failing(state, client, lambda n: _timeout())
        state.sessions.has_session = MagicMock(return_value=False)
        slot = state.get_or_create_slot("s1")
        slot._titled = True
        slot._transient_5xx_retries = TRANSIENT_RETRIES

        with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)

        assert len(claims) == 1, claims
        assert prompts == []
        [terminal] = self._terminal_errors(slot)
        assert _SET_MODE_TIMEOUT in terminal["content"]
        assert slot._fallback_walked == []

    @pytest.mark.parametrize(
        "make",
        [_session_start_timeout, _mcp_readiness_timeout, _overloaded],
        ids=["session-start", "mcp-readiness", "overloaded"],
    )
    @pytest.mark.asyncio
    async def test_a_timeout_with_its_own_card_is_not_retried(self, tmp_path, monkeypatch, make):
        state, slot, claims, prompts = await self._run(tmp_path, monkeypatch, lambda n: make())

        assert len(claims) == 1, claims
        assert prompts == []
        assert self._retry_rows(slot) == []
        assert len(self._terminal_errors(slot)) == 1
        state.sessions.record_failure.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_timeout_after_the_reply_started_is_not_retried(self, tmp_path, monkeypatch):
        stream, prompts = self._answers(after_text=_timeout())
        state, slot, claims, _ = await self._run(
            tmp_path, monkeypatch, lambda n: None, stream=stream
        )

        assert len(claims) == 1, claims
        assert len(prompts) == 1, prompts
        assert self._retry_rows(slot) == []
        [terminal] = self._terminal_errors(slot)
        assert _SET_MODE_TIMEOUT in terminal["content"]
        state.sessions.record_failure.assert_awaited_once()
