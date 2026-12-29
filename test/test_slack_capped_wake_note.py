"""When a Slack thread's agent is told that the hourly limit of job turns cut its turn."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_slack_kas_wake_turns import _Provider, _typed_turn_ran_it_unbound, wake  # noqa: F401

from kiro_crew.dashboard import background_stop_notices as notices
from kiro_crew.providers.base import LLMEvent


class _EndsFirst(_Provider):
    """Its turn ends by itself while the cancel is on its way."""

    async def cancel(self, **_kwargs: Any) -> None: ...


class _FailsFirst(_EndsFirst):
    async def stream_unsolicited(self, timeout=None):
        async for event in super().stream_unsolicited(timeout):
            yield LLMEvent("complete", stop_reason="error") if event.kind == "complete" else event


@pytest.mark.parametrize("kind,told", [(_Provider, 1), (_EndsFirst, 0), (_FailsFirst, 0)])
@pytest.mark.asyncio
async def test_only_a_turn_the_limit_cut_is_told_to_the_model(
    wake, monkeypatch, kind, told  # noqa: F811
):
    monkeypatch.setattr(notices, "_tell", tell := AsyncMock())
    w = wake.start(kind([LLMEvent(kind="text_chunk", text="never shown")]))
    w.count_on(cap=1, spent=1)
    await w.fire()
    assert tell.await_count == told
