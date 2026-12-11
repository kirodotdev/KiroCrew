"""A chat turn that a throttle ends names it on its terminal error card.

The card is the turn's last error row, ``Error: <the provider's words>``. When a
throttle the transport tagged (``AcpError.throttle``) ended the turn, a provider
throttle or Kiro's per-user request limit, before the first token or after the one
post-token continue, the plain card carries ``meta.error_kind == "throttle"`` so a
reader of the slot read (``GET /api/chat/slots/{slot}``) does not match its prose.

Pinned here: the plain card carries no ``kind``, and the field survives the slot read
and the transcript save; a card with a ``kind`` of its own carries no ``error_kind``;
an error without the transport's tag, a 5xx included, carries none even when its text
says "throttling"; a card that follows a Stop or ends a turn the agent started carries
none; and a card that ends a fallback walk reads the error it holds, the last
candidate's, as a cron run's ``last_error_kind`` does.

The errors are built by the real frame parser, so the tags read are the ones a live
frame produces.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from test_dashboard_chat import TestRunChatTransientRetry as _TransientSuite
from test_model_unavailable_settles_turn import _NAMELESS_FRAME
from test_model_unavailable_settles_turn import TestRefusedModelTurn as _WalkSuite

# The wire values a reader keys on, spelled out so a changed value fails here.
_ERROR_KIND = "error_kind"
_THROTTLE = "throttle"

_THROTTLE_FRAME = {
    "code": -32603,
    "message": "Prompt failed",
    "data": {
        "message": "Too many requests, please wait before trying again.",
        "errorType": "ClientThrottleError",
        "retryErrorType": "THROTTLING",
    },
}
_USER_RATE_FRAME = {
    "code": -32603,
    "message": "You're sending requests faster than your rate limit allows.",
    "data": {
        "errorType": "ClientThrottleError",
        "throttleReason": "USER_REQUEST_RATE_EXCEEDED",
        "retryErrorType": "THROTTLING",
    },
}
_FIVE_XX_FRAME = {"code": -32603, "message": "Internal error: API Error: Internal server error"}
# The selected model's own capacity refusal, named as the walk suite's primary.
_PRIMARY_REFUSED_FRAME = {
    "code": -32603,
    "message": "Prompt failed",
    "data": "The model 'claude-test-model' is not available right now.",
}
# Tagged a throttle AND a sign-in failure: the card's sign-in kind says what ended it.
_SIGN_IN_THROTTLE_FRAME = {
    "code": -32603,
    "message": "Prompt failed",
    "data": "HTTP 401: rate limit",
}


def _error(frame: dict):
    from kiro_crew.acp.client import AcpError, _raise_acp_error

    try:
        _raise_acp_error(frame)
    except AcpError as exc:
        return exc
    raise AssertionError("the frame raised nothing")


def _untagged_throttle_text():
    """A transient error whose text reads as a throttle but that carries no tag."""
    from kiro_crew.acp.client import AcpError

    return AcpError("The model provider is throttling requests.", transient=True)


class _FailingStream:
    """Every prompt fails on *make()*; with *output* it streams a line of text first."""

    def __init__(self, make, *, output: bool) -> None:
        self.calls = 0
        self._make = make
        self._output = output

    async def stream(self, msg):
        from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

        self.calls += 1
        if self._output:
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"work so far {self.calls}")
        raise self._make()


def _terminal_card(slot) -> dict:
    errors = [m for m in slot.messages if m.get("role") == "error"]
    assert errors, "the turn left no error row"
    card = errors[-1]
    assert card["content"].startswith("Error:"), card["content"]
    return card


class TestTerminalThrottleErrorKind:
    _make_state = staticmethod(_TransientSuite._make_state)
    _wire_sessions = staticmethod(_TransientSuite._wire_sessions)
    _client = staticmethod(_TransientSuite._client)
    _drain_bg = staticmethod(_TransientSuite._drain_bg)

    async def _run(self, tmp_path, monkeypatch, stream: _FailingStream, slot_ref=None):
        from kiro_crew.dashboard.chat import _run_chat

        # No fallback model, so the ladder ends on the terminal card.
        monkeypatch.setattr("kiro_crew.dashboard.chat_runner._agent_fallback_chain", lambda: ())
        state = self._make_state(tmp_path, monkeypatch)
        self._wire_sessions(state, self._client(stream.stream))
        slot = state.get_or_create_slot("s1")
        slot._titled = True
        if slot_ref is not None:
            slot_ref.append(slot)

        async def _no_wait(_secs):
            return None

        with patch("kiro_crew.dashboard.chat_runner._recovery_delay", side_effect=_no_wait):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)
        return slot

    @pytest.mark.asyncio
    @pytest.mark.parametrize("output", [False, True], ids=["before-output", "after-output"])
    @pytest.mark.parametrize(
        "frame", [_THROTTLE_FRAME, _USER_RATE_FRAME], ids=["provider-throttle", "per-user-limit"]
    )
    async def test_a_turn_that_ends_on_a_throttle_names_it_on_the_card(
        self, tmp_path, monkeypatch, frame, output
    ):
        from kiro_crew.dashboard.chat_persistence import _build_message_entry
        from kiro_crew.dashboard.chat_utils_display import _prepare_messages

        stream = _FailingStream(lambda: _error(frame), output=output)
        slot = await self._run(tmp_path, monkeypatch, stream)

        assert stream.calls > 1, "the turn ended before any retry"
        card = _terminal_card(slot)
        meta = card.get("meta") or {}
        assert meta.get(_ERROR_KIND) == _THROTTLE
        # The card stays plain: no kind of its own.
        assert "kind" not in meta
        # The retry and resume rows above it already name the throttle by their token.
        others = [m for m in slot.messages if m.get("role") == "error"][:-1]
        assert others and all(_ERROR_KIND not in (m.get("meta") or {}) for m in others), others
        # What the slot read serves, and what the transcript save writes, keep it.
        served = _prepare_messages([card], False, live_child="")
        assert (served[-1].get("meta") or {}).get(_ERROR_KIND) == _THROTTLE
        assert (_build_message_entry(card) or {}).get("meta", {}).get(_ERROR_KIND) == _THROTTLE

    @pytest.mark.asyncio
    @pytest.mark.parametrize("output", [False, True], ids=["before-output", "after-output"])
    async def test_a_server_error_carries_no_error_kind(self, tmp_path, monkeypatch, output):
        exc = _error(_FIVE_XX_FRAME)
        assert exc.transient is True and exc.throttle is False
        stream = _FailingStream(lambda: _error(_FIVE_XX_FRAME), output=output)
        slot = await self._run(tmp_path, monkeypatch, stream)

        assert stream.calls > 1, "the turn ended before any retry"
        assert _ERROR_KIND not in (_terminal_card(slot).get("meta") or {})

    @pytest.mark.asyncio
    @pytest.mark.parametrize("output", [False, True], ids=["before-output", "after-output"])
    async def test_throttle_text_without_the_transport_tag_carries_no_error_kind(
        self, tmp_path, monkeypatch, output
    ):
        assert getattr(_untagged_throttle_text(), "throttle", None) is None
        stream = _FailingStream(_untagged_throttle_text, output=output)
        slot = await self._run(tmp_path, monkeypatch, stream)

        # The ladder reads the text as a throttle; the card does not.
        notices = [(m.get("meta") or {}).get("notice") for m in slot.messages]
        assert any(n and n.startswith("transient_throttle_") for n in notices), notices
        assert _ERROR_KIND not in (_terminal_card(slot).get("meta") or {})

    @pytest.mark.asyncio
    async def test_a_stop_during_the_last_attempt_leaves_no_error_kind(self, tmp_path, monkeypatch):
        from kiro_crew.llm_helpers import TRANSIENT_RETRIES

        slot_ref: list = []

        def _throttle_after_a_stop_on_the_last_attempt():
            # The Stop lands while the last attempt runs, so the spent ladder ends on
            # the card rather than on a give-up row.
            if stream.calls == TRANSIENT_RETRIES + 1:
                slot_ref[0]._stop_generation = getattr(slot_ref[0], "_stop_generation", 0) + 1
            return _error(_USER_RATE_FRAME)

        stream = _FailingStream(_throttle_after_a_stop_on_the_last_attempt, output=False)
        slot = await self._run(tmp_path, monkeypatch, stream, slot_ref=slot_ref)

        assert stream.calls == TRANSIENT_RETRIES + 1
        assert _ERROR_KIND not in (_terminal_card(slot).get("meta") or {})

    @pytest.mark.asyncio
    async def test_a_card_with_a_kind_of_its_own_carries_no_error_kind(self, tmp_path, monkeypatch):
        exc = _error(_SIGN_IN_THROTTLE_FRAME)
        assert exc.throttle is True, "the frame must carry the throttle tag"
        stream = _FailingStream(lambda: _error(_SIGN_IN_THROTTLE_FRAME), output=False)
        slot = await self._run(tmp_path, monkeypatch, stream)

        meta = _terminal_card(slot).get("meta") or {}
        assert meta.get("kind"), meta
        assert _ERROR_KIND not in meta


@pytest.mark.asyncio
async def test_a_turn_the_agent_started_carries_no_error_kind(tmp_path):
    """An agent-started turn retries nothing, and no row of its own opens it."""
    from test_dashboard_agent_started_turn import (
        _agent_turn_client,
        _dies,
        _make_slot,
        _make_state,
        _patch_stats,
        _run_agent_turn,
    )

    state, client = _make_state(tmp_path)
    slot = _make_slot()
    _agent_turn_client(state, client, [])
    client.stream_unsolicited = MagicMock(
        side_effect=_dies(_error(_USER_RATE_FRAME), after_text=False)
    )
    with _patch_stats():
        await _run_agent_turn(state, slot)

    assert _ERROR_KIND not in (_terminal_card(slot).get("meta") or {})


class TestFallbackWalkCardErrorKind:
    """A card that ends a fallback walk names a throttle when the error it holds is one."""

    _run = _WalkSuite._run
    _make_state = staticmethod(_WalkSuite._make_state)
    _wire_sessions = staticmethod(_WalkSuite._wire_sessions)
    _drain_bg = staticmethod(_WalkSuite._drain_bg)
    _client = staticmethod(_WalkSuite._client)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("primary", "candidate", "expected"),
        [
            (_THROTTLE_FRAME, _THROTTLE_FRAME, _THROTTLE),
            (_FIVE_XX_FRAME, _THROTTLE_FRAME, _THROTTLE),
            # The candidate's refusal is the error the card holds, and it is no throttle.
            (_THROTTLE_FRAME, _NAMELESS_FRAME, None),
            # The refused primary gives the card a kind of its own.
            (_PRIMARY_REFUSED_FRAME, _THROTTLE_FRAME, None),
        ],
        ids=[
            "both-throttled",
            "server-error-primary",
            "refused-candidate",
            "refused-primary",
        ],
    )
    async def test_a_walk_card_reads_the_error_it_holds(
        self, tmp_path, monkeypatch, primary, candidate, expected
    ):
        slot, calls = await self._run(
            tmp_path,
            monkeypatch,
            primary,
            chain=("fallback-model",),
            fallback_frame=candidate,
        )

        assert "fallback-model" in calls
        assert (_terminal_card(slot).get("meta") or {}).get(_ERROR_KIND) == expected
