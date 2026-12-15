"""Dashboard chat: Kiro's per-user limit after output, on an unattended slot.

An unattended slot keeps continuing a turn that streamed output while the next
continue, at the end of the cool-down, goes before ``agent.request_limit_wait_secs``
has passed since the turn's first continue, and only while the request limit gate is
active. Every other turn keeps one continue.
"""

from __future__ import annotations

import random
from unittest.mock import patch

import pytest
from test_dashboard_chat import TestRunChatTransientRetry as _TransientSuite

from kiro_crew.acp import request_limit_gate as rlg
from kiro_crew.agent_sdk import request_limit as sdk_rlg

# Kiro's per-user limit frame, as the gateway log records it (request id changed).
_USER_LIMIT_FRAME = {
    "code": -32000,
    "message": (
        "You're sending requests faster than your rate limit allows. Wait a moment "
        "before trying again, or run fewer sessions at the same time. "
        "(Request ID: 00000000-0000-4000-8000-000000000000)"
    ),
    "data": {
        "errorType": "ClientThrottleError",
        "retryErrorType": "THROTTLING",
        "requestId": "00000000-0000-4000-8000-000000000000",
    },
}
# A model's own capacity throttle: not the per-user limit.
_MODEL_FRAME = {
    "code": -32000,
    "message": "claude-opus-5.5 is experiencing high traffic. Try again, or select another model.",
    "data": {"errorType": "ModelThrottleError", "retryErrorType": "THROTTLING"},
}


@pytest.fixture
def gate():
    installed = rlg.install(rlg.RequestLimitGate(rng=random.Random(3), enabled=lambda: True))
    try:
        yield installed
    finally:
        rlg.uninstall()


class TestUnattendedPostTokenThrottle:
    _make_state = staticmethod(_TransientSuite._make_state)
    _wire_sessions = staticmethod(_TransientSuite._wire_sessions)
    _client = staticmethod(_TransientSuite._client)
    _drain_bg = staticmethod(_TransientSuite._drain_bg)
    _assistant_texts = _TransientSuite._assistant_texts

    @staticmethod
    def _throttled_stream(frame: dict, failures: int, captured: list, on_prompt=None):
        """Each of the first *failures* prompts streams text, then Kiro throttles it.

        *on_prompt* is called with the prompt's number before it streams.
        """
        from kiro_crew.acp.transport_errors import _raise_acp_error
        from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

        async def _stream(msg):
            captured.append(msg)
            if on_prompt is not None:
                on_prompt(len(captured))
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"part-{len(captured)} ")
            if len(captured) <= failures:
                _raise_acp_error(frame, None, backend="kas")
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok-result")
            yield LLMEvent(kind=EVENT_COMPLETE)

        return _stream

    async def _run(
        self,
        tmp_path,
        monkeypatch,
        *,
        unattended: bool,
        frame=None,
        on_prompt=None,
        on_wait=None,
        seen=False,
    ):
        """Run one turn and drain its continues.

        *on_prompt(slot, n)* runs before prompt *n* streams; *on_wait(captured)* runs at
        each recovery wait.
        """
        from kiro_crew.dashboard.chat import _run_chat

        captured: list = []
        state = self._make_state(tmp_path, monkeypatch)
        slot = state.get_or_create_slot("s1")
        hook = None if on_prompt is None else (lambda n: on_prompt(slot, n))
        stream = self._throttled_stream(frame or _USER_LIMIT_FRAME, 2, captured, hook)
        self._wire_sessions(state, self._client(stream))
        slot._titled = True
        if unattended:
            slot._app = "issue-radar"
            slot._human_seen = seen

        async def _wait(_secs):
            if on_wait is not None:
                on_wait(captured)

        with patch("kiro_crew.dashboard.chat_runner._recovery_delay", side_effect=_wait):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)
        return slot, captured

    @staticmethod
    def _resuming_rows(slot) -> int:
        from kiro_crew.dashboard.chat_utils import (
            TRANSIENT_NOTICE_META_KEY,
            TRANSIENT_NOTICE_THROTTLE_RESUMING,
        )

        return sum(
            1
            for m in slot.messages
            if (m.get("meta") or {}).get(TRANSIENT_NOTICE_META_KEY)
            == TRANSIENT_NOTICE_THROTTLE_RESUMING
        )

    @staticmethod
    def _continues(captured: list) -> int:
        return sum(1 for msg in captured if "Continue from where it stopped" in msg)

    @pytest.mark.asyncio
    async def test_an_unattended_turn_continues_again_until_it_completes(
        self, gate, tmp_path, monkeypatch
    ):
        starts: dict[int, float] = {}

        def _note_start(slot, n):
            starts[n] = getattr(slot, "_posttoken_continue_started", 0.0)

        slot, captured = await self._run(
            tmp_path, monkeypatch, unattended=True, on_prompt=_note_start
        )
        assert len(captured) == 3, captured
        assert self._continues(captured) == 2
        assert any("ok-result" in t for t in self._assistant_texts(slot))
        # The window counts from the first continue: a later one does not move it.
        assert starts[2] > 0.0
        assert starts[3] == starts[2]

    @pytest.mark.asyncio
    async def test_an_attended_turn_keeps_one_continue(self, gate, tmp_path, monkeypatch):
        slot, captured = await self._run(tmp_path, monkeypatch, unattended=False)
        assert len(captured) == 2, captured
        assert self._continues(captured) == 1
        assert not any("ok-result" in t for t in self._assistant_texts(slot))

    @pytest.mark.asyncio
    async def test_a_person_seen_app_slot_keeps_one_continue(self, gate, tmp_path, monkeypatch):
        _, captured = await self._run(tmp_path, monkeypatch, unattended=True, seen=True)
        assert len(captured) == 2, captured
        assert self._continues(captured) == 1

    @pytest.mark.asyncio
    async def test_the_window_closes_once_its_time_has_passed(self, gate, tmp_path, monkeypatch):
        def _age_the_window(slot, n):
            if n == 2:
                slot._posttoken_continue_started -= rlg.wait_secs() + 1.0

        _, captured = await self._run(
            tmp_path, monkeypatch, unattended=True, on_prompt=_age_the_window
        )
        assert len(captured) == 2, captured
        assert self._continues(captured) == 1

    @pytest.mark.asyncio
    async def test_a_cool_down_past_the_wait_window_keeps_one_continue(
        self, gate, tmp_path, monkeypatch
    ):
        def _long_stated_wait(slot, n):
            # Kiro states a wait longer than the window: the next continue would go after it.
            if n == 2:
                rlg.note_throttle(rlg.wait_secs() + 60.0)

        slot, captured = await self._run(
            tmp_path, monkeypatch, unattended=True, on_prompt=_long_stated_wait
        )
        assert len(captured) == 2, captured
        assert self._continues(captured) == 1
        # Ended at the throttle: no second "resuming" row, no backoff for a continue.
        assert self._resuming_rows(slot) == 1

    @pytest.mark.asyncio
    async def test_a_cool_down_moved_past_the_window_during_the_wait_ends_the_turn(
        self, gate, tmp_path, monkeypatch
    ):
        def _another_session_throttled(captured):
            # The second continue's wait: another session's throttle moves the cool-down.
            if len(captured) == 2:
                rlg.note_throttle(rlg.wait_secs() + 60.0)

        slot, captured = await self._run(
            tmp_path, monkeypatch, unattended=True, on_wait=_another_session_throttled
        )
        assert len(captured) == 2, captured
        errors = [m for m in slot.messages if m.get("role") == "error"]
        assert "limiting how fast" in errors[-1]["content"]

    @pytest.mark.asyncio
    async def test_a_one_shot_spent_without_a_window_keeps_one_continue(
        self, gate, tmp_path, monkeypatch
    ):
        def _banner_spent_it(slot, n):
            # The provider-budget banner's continue spends the one-shot with no start.
            if n == 1:
                slot._posttoken_retry_used = True

        _, captured = await self._run(
            tmp_path, monkeypatch, unattended=True, on_prompt=_banner_spent_it
        )
        assert len(captured) == 1, captured

    @pytest.mark.asyncio
    async def test_with_the_gate_off_the_turn_keeps_one_continue(self, gate, tmp_path, monkeypatch):
        # agent.request_limit_gate = false
        monkeypatch.setattr(rlg, "gate_enabled", lambda: False)
        _, captured = await self._run(tmp_path, monkeypatch, unattended=True)
        assert len(captured) == 2, captured
        assert self._continues(captured) == 1

    @pytest.mark.asyncio
    async def test_a_cool_down_that_ended_during_the_wait_keeps_the_last_of_the_window(
        self, gate, tmp_path, monkeypatch
    ):
        def _window_nearly_spent(captured):
            # The second continue's wait: the cool-down is over, half a second is left.
            if len(captured) == 2:
                monkeypatch.setattr(sdk_rlg, "cool_left", lambda: 0.0)
                monkeypatch.setattr(rlg, "recovery_left", lambda *_a, **_k: 0.5)

        slot, captured = await self._run(
            tmp_path, monkeypatch, unattended=True, on_wait=_window_nearly_spent
        )
        assert len(captured) == 3, captured
        assert any("ok-result" in t for t in self._assistant_texts(slot))

    @pytest.mark.asyncio
    async def test_a_model_throttle_keeps_one_continue(self, gate, tmp_path, monkeypatch):
        _, captured = await self._run(tmp_path, monkeypatch, unattended=True, frame=_MODEL_FRAME)
        assert len(captured) == 2, captured
        assert self._continues(captured) == 1

    @pytest.mark.asyncio
    async def test_a_genuine_turn_clears_the_window_start(self, gate, tmp_path, monkeypatch):
        from kiro_crew.dashboard.chat_turn.recovery import _refresh_genuine_turn_allowances

        slot, _ = await self._run(tmp_path, monkeypatch, unattended=True)
        assert getattr(slot, "_posttoken_continue_started", 0.0) > 0.0
        await _refresh_genuine_turn_allowances(slot, "next question", _model_access_replay=False)
        assert slot._posttoken_continue_started == 0.0
        assert slot._posttoken_retry_used is False
