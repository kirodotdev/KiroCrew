"""A background one-liner queued on the shared ``_bg`` permit bills only its own turn.

On a backend without a shared background runtime, every one-liner holds a
``_ProviderBgSession`` over the one ``_bg`` provider, and their turns take that
entry's permit one at a time. Each turn installs fresh billing stats once it is
sent. A one-liner that never ran a turn of its own (cut while it waits, or refused
once it holds the permit) bills nothing, so the turn another one-liner ran in the
meantime is billed once.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.llm_helpers import run_bg_oneliner
from kiro_crew.session_background import _ProviderBgSession
from kiro_crew.testing.wait import await_until, until_parked

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

_PERSIST = "kiro_crew.dashboard.handlers.usage.persist_token_record_async"
_CREDITS = {"first": 1.0, "second": 2.0, "third": 4.0}


class _Provider:
    """The one ``_bg`` provider: a turn installs its own stats once it is sent."""

    def __init__(self, refuse: str) -> None:
        self.last_prompt_stats = SimpleNamespace(credits=0.5)
        self.refuse = refuse
        self.started = {p: asyncio.Event() for p in _CREDITS}
        self.finish = {p: asyncio.Event() for p in _CREDITS}

    async def stream(self, message: str, *, allow_image: bool = True):
        if message == self.refuse:
            raise RuntimeError("backend refused the prompt")
        self.last_prompt_stats = SimpleNamespace(credits=_CREDITS[message])
        self.started[message].set()
        await self.finish[message].wait()
        yield SimpleNamespace(kind=EVENT_TEXT_CHUNK, text=message)
        yield SimpleNamespace(kind=EVENT_COMPLETE, stop_reason="end_turn")


class _Sessions:
    def __init__(self, provider: _Provider) -> None:
        self.entry = SimpleNamespace(semaphore=asyncio.Semaphore(1), provider=provider)

    async def get_bg_session(self, start_priority=None):
        return _ProviderBgSession(self.entry)  # type: ignore[arg-type]

    async def recycle_background(self, **_kw) -> None:
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize("cut", ["cancelled while queued", "refused once it holds the permit"])
async def test_a_queued_one_liner_that_runs_no_turn_bills_nothing(cut):
    provider = _Provider(refuse="third" if cut.startswith("refused") else "")
    sessions = _Sessions(provider)
    rows: list[tuple[str, float]] = []

    async def _persist(_key, _model, usage, _label, **kw):
        rows.append((kw["surface"], usage.credits))

    with patch(_PERSIST, side_effect=_persist):
        first = asyncio.ensure_future(run_bg_oneliner(sessions, "first", sel_source="title"))
        await await_until(provider.started["first"], what="the first turn started")
        # Both take their handle while the first turn runs, and queue in this order.
        second = asyncio.ensure_future(run_bg_oneliner(sessions, "second", sel_source="summary"))
        await until_parked(sessions.entry.semaphore, count=1)
        third = asyncio.ensure_future(run_bg_oneliner(sessions, "third", sel_source="auto_tag"))
        await until_parked(sessions.entry.semaphore, count=2)
        provider.finish["first"].set()
        await await_until(provider.started["second"], what="the second turn started")
        if cut == "cancelled while queued":
            third.cancel()
        provider.finish["second"].set()
        results = await await_until(
            asyncio.gather(first, second, third, return_exceptions=True),
            what="all three one-liners ended",
        )

    assert results[:2] == ["first", "second"]
    assert isinstance(results[2], (asyncio.CancelledError, RuntimeError)), results[2]
    assert rows == [
        ("bg:title", 1.0),
        ("bg:summary", 2.0),
    ], f"a one-liner billed a turn it did not run: {rows}"
