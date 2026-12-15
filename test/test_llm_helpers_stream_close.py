"""``stream_and_collect`` closes the provider's stream on the task that read it.

A turn that ends on its completion event leaves the stream suspended at a yield.
Left to the garbage collector, the finalizer closed it from whatever code was
running when the collection happened, and a concurrent workflow reported
``ValueError: async generator already executing`` at an unrelated line.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from kiro_crew.llm_helpers import stream_and_collect
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent


class _Provider:
    def __init__(self) -> None:
        self.closed = False

    async def stream(self, message: str) -> AsyncIterator[LLMEvent]:
        try:
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok")
            yield LLMEvent(kind=EVENT_COMPLETE, text="")
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="never read")
        finally:
            self.closed = True


@pytest.mark.asyncio
async def test_a_completed_turn_closes_its_stream_before_returning(runtime_fabric_on):
    provider = _Provider()

    text = await stream_and_collect(provider, "q", retry_transient=False)  # type: ignore[arg-type]

    assert text == "ok"
    assert provider.closed


class _Throttled:
    """Throttles *fails* prompts, then answers."""

    def __init__(self, fails: int) -> None:
        self.fails = fails
        self.sent = 0

    async def stream(self, message: str) -> AsyncIterator[LLMEvent]:
        from kiro_crew.acp.client import AcpError

        self.sent += 1
        if self.sent <= self.fails:
            raise AcpError("ThrottlingException: Too many requests")
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield LLMEvent(kind=EVENT_COMPLETE, text="")


@pytest.mark.asyncio
async def test_a_wide_fanout_step_outlasts_a_long_throttle(monkeypatch):
    from kiro_crew import llm_helpers
    from kiro_crew.acp.client import AcpError
    from kiro_crew.llm_helpers_parts import backend_errors

    # A throttle waits on the throttle curve, so both curves are zeroed.
    waits: list[float] = []
    for name in ("throttle_retry_delay", "transient_retry_delay"):
        monkeypatch.setattr(llm_helpers, name, lambda n: waits.append(n) or 0.0)
    fails = backend_errors._TRANSIENT_RETRIES + 2
    with pytest.raises(AcpError):
        await stream_and_collect(_Throttled(fails), "q")  # type: ignore[arg-type]

    provider = _Throttled(fails)
    text = await stream_and_collect(
        provider,  # type: ignore[arg-type]
        "q",
        transient_retries=backend_errors.WIDE_FANOUT_TRANSIENT_RETRIES,
    )
    assert text == "ok" and provider.sent == fails + 1
    assert len(waits) == backend_errors._TRANSIENT_RETRIES + fails


def test_the_retry_wait_is_capped(runtime_fabric_on):
    from kiro_crew.llm_helpers_parts import backend_errors

    cap = backend_errors.TRANSIENT_DELAY_CAP
    assert backend_errors.transient_retry_delay(1) < 3
    assert cap <= backend_errors.transient_retry_delay(10) <= cap * 1.25


def test_the_throttle_wait_keeps_its_ladder_and_is_capped(runtime_fabric_on):
    from kiro_crew.llm_helpers_parts import backend_errors

    cap = backend_errors.TRANSIENT_DELAY_CAP
    for attempt, base in ((1, 6.0), (2, 12.0), (3, 24.0)):
        assert base <= backend_errors.throttle_retry_delay(attempt) <= base * 1.25
    assert cap <= backend_errors.throttle_retry_delay(10) <= cap * 1.25


def test_off_the_retry_waits_keep_mains_uncapped_ladders(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.llm_helpers_parts import backend_errors

    assert backend_errors.transient_retry_delay(10) >= 2.0 * 2**9
    assert backend_errors.throttle_retry_delay(10) >= 6.0 * 2**9
