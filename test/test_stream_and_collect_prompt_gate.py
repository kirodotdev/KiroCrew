"""``stream_and_collect`` hands a ``prompt_gate`` to the provider before each prompt it sends."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from kiro_crew.acp.client import AcpError
from kiro_crew.llm_helpers import TURN_FALLBACK_ATTR, stream_and_collect, stream_and_collect_json
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

_TRANSIENT = "Prompt error: {'message': 'Internal error: API Error: Internal server error'}"


class _Refused(Exception):
    """A gate's own refusal: not an ``AcpError``, so no retry arm catches it."""


def _provider(calls: list, sent: list, *, fail_first: bool = False) -> AsyncMock:
    """A provider that asks the gate where the real one does: right before it writes."""

    async def _stream(message, **kwargs):
        calls.append(kwargs)
        if (gate := kwargs.get("prompt_gate")) is not None:
            gate()
        sent.append(message)
        if fail_first and len(sent) == 1:
            raise AcpError(_TRANSIENT)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield LLMEvent(kind=EVENT_COMPLETE)

    provider = AsyncMock(stream=_stream, served_model="m")
    setattr(provider, TURN_FALLBACK_ATTR, None)
    return provider


@pytest.mark.parametrize("allow_image", [True, False])
@pytest.mark.asyncio
async def test_a_caller_with_no_gate_calls_the_provider_as_it_did(allow_image):
    """Through ``stream_and_collect_json``, a caller that names no gate."""
    calls: list = []
    sent: list = []
    reply = await stream_and_collect_json(
        _provider(calls, sent), "hi", allow_image=allow_image, parse=lambda text: {"text": text}
    )
    assert reply == {"text": "ok"} and sent == ["hi"]
    assert calls == [{} if allow_image else {"allow_image": False}]


@pytest.mark.parametrize("refuse_on", [1, 2])
@pytest.mark.asyncio
async def test_a_raising_gate_sends_nothing_and_is_not_retried_past(refuse_on):
    """On the first try, and on the retry after a transient error."""
    calls: list = []
    sent: list = []
    asked: list = []

    def _gate() -> None:
        asked.append(1)
        if len(asked) == refuse_on:
            raise _Refused

    assert not issubclass(_Refused, AcpError)
    with patch("kiro_crew.llm_helpers.transient_retry_delay", return_value=0.0):
        with pytest.raises(_Refused):
            await stream_and_collect(
                _provider(calls, sent, fail_first=True), "hi", prompt_gate=_gate
            )
    assert len(asked) == refuse_on and sent == ["hi"] * (refuse_on - 1)
    assert calls == [{"prompt_gate": _gate}] * refuse_on
