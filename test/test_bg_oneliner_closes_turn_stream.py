"""A background one-liner closes its turn's stream before it hands its session on.

``run_bg_oneliner`` stops reading a turn at its completion. The generators under the stream
(the session handle's, the provider's, the client's prompt loop) release what they hold when
they are closed: the client's turn lock among them. A stream that is only dropped waits for
the interpreter to finalize it, and the next turn on that provider waits with it. Every case
here keeps the async generators it starts alive, as a reference cycle does until a later
collection, so only an explicit close runs a ``finally``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.llm_helpers import run_bg_oneliner
from kiro_crew.session_background import _ProviderBgSession
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

_PERSIST = "kiro_crew.dashboard.handlers.usage.persist_token_record_async"


class _Provider:
    """A provider whose stream holds a turn lock across its yields, as the real client's does."""

    def __init__(self, *, close_raises: type[BaseException] | None = None) -> None:
        self.turn_lock = asyncio.Lock()
        self.last_prompt_stats = SimpleNamespace(credits=0.0)
        self.close_raises = close_raises
        self.closed = 0

    async def stream(self, message: str, *, allow_image: bool = True):
        await self.turn_lock.acquire()
        self.last_prompt_stats = SimpleNamespace(credits=1.0)
        try:
            yield SimpleNamespace(kind=EVENT_TEXT_CHUNK, text=f"answer to {message}")
            yield SimpleNamespace(kind=EVENT_COMPLETE, stop_reason="end_turn")
        finally:
            self.closed += 1
            self.turn_lock.release()
            if self.close_raises is not None:
                raise self.close_raises("the stream's own close ended this way")


class _Sessions:
    """The shared background entry: every one-liner takes a handle over its one provider."""

    def __init__(self, provider: Any) -> None:
        self.entry = SimpleNamespace(semaphore=asyncio.Semaphore(1), provider=provider)
        self.recycled = 0

    async def get_bg_session(self, start_priority=None):
        return _ProviderBgSession(self.entry)  # type: ignore[arg-type]

    async def recycle_background(self, **_kw) -> None:
        self.recycled += 1


@contextlib.contextmanager
def _no_generator_finalization() -> Iterator[None]:
    """Keep every async generator started inside alive, as a reference cycle does until a
    later collection: only an explicit close runs its ``finally``."""
    hooks = sys.get_asyncgen_hooks()
    kept: list[object] = []

    def firstiter(agen: object) -> None:
        kept.append(agen)
        if hooks.firstiter is not None:
            hooks.firstiter(agen)

    sys.set_asyncgen_hooks(firstiter=firstiter, finalizer=hooks.finalizer)
    try:
        yield
    finally:
        sys.set_asyncgen_hooks(*hooks)
        kept.clear()


@pytest.mark.asyncio
async def test_a_finished_one_liner_has_closed_its_turns_stream() -> None:
    provider = _Provider()
    with patch(_PERSIST), _no_generator_finalization():
        answer = await run_bg_oneliner(_Sessions(provider), "one", sel_source="title")

        assert answer == "answer to one"
        assert provider.closed == 1
        assert not provider.turn_lock.locked()


@pytest.mark.asyncio
async def test_the_next_one_liner_finds_the_providers_turn_free() -> None:
    provider = _Provider()
    sessions = _Sessions(provider)
    with patch(_PERSIST), _no_generator_finalization():
        await run_bg_oneliner(sessions, "one", sel_source="title")
        assert not provider.turn_lock.locked()
        second = await finished(
            run_bg_oneliner(sessions, "two", sel_source="summary"), "the second one-liner"
        )

    assert second == "answer to two"
    assert provider.closed == 2


@pytest.mark.asyncio
async def test_a_turn_that_fails_in_the_read_loop_is_closed_too() -> None:
    provider = _Provider()
    with patch(_PERSIST), _no_generator_finalization():
        with pytest.raises(ValueError, match="output budget"):
            await run_bg_oneliner(
                _Sessions(provider), "one", sel_source="title", max_output_bytes=1
            )

        assert provider.closed == 1
        assert not provider.turn_lock.locked()


@pytest.mark.asyncio
async def test_the_turn_is_accounted_for_before_its_stream_is_closed() -> None:
    """The close releases the shared permit, and a one-liner queued on it installs its own
    stats as its turn starts: the row is written while this turn still holds the permit."""
    provider = _Provider()
    sessions = _Sessions(provider)
    rows: list[tuple[str, float, int, bool]] = []

    async def _persist(_key, _model, usage, _label, **kw):
        permit_held = sessions.entry.semaphore.locked()
        rows.append((kw["surface"], usage.credits, provider.closed, permit_held))

    with patch(_PERSIST, side_effect=_persist), _no_generator_finalization():
        await run_bg_oneliner(sessions, "one", sel_source="title")

    assert rows == [("bg:title", 1.0, 0, True)]
    assert provider.closed == 1


@pytest.mark.asyncio
async def test_a_stream_whose_close_fails_still_hands_the_session_on() -> None:
    provider = _Provider(close_raises=RuntimeError)
    sessions = _Sessions(provider)
    with patch(_PERSIST), _no_generator_finalization():
        answer = await run_bg_oneliner(sessions, "one", sel_source="title")

    assert answer == "answer to one"
    assert provider.closed == 1
    assert not sessions.entry.semaphore.locked()
    assert sessions.recycled == 1


@pytest.mark.asyncio
async def test_a_cancel_during_the_close_still_hands_the_session_on() -> None:
    provider = _Provider(close_raises=asyncio.CancelledError)
    sessions = _Sessions(provider)
    with patch(_PERSIST), _no_generator_finalization():
        with pytest.raises(asyncio.CancelledError):
            await run_bg_oneliner(sessions, "one", sel_source="title")

    assert provider.closed == 1
    assert not sessions.entry.semaphore.locked()
    assert sessions.recycled == 1


def _line(frame: dict[str, Any]) -> bytes:
    return (json.dumps(frame) + "\n").encode()


@pytest.mark.asyncio
async def test_the_clients_turn_lock_is_free_once_the_one_liner_has_returned() -> None:
    """The same over the real client, whose ``stream_events`` a provider's stream drives: its
    prompt loop holds the turn lock until it is closed."""
    client = AcpClient(acp_backend="kiro")
    reader = asyncio.StreamReader()
    client._process = MagicMock(stdout=reader, returncode=None)
    client._process.stdin.drain = AsyncMock()
    client.ensure_ready = AsyncMock()
    client._send_prompt = AsyncMock(return_value=8)
    provider = SimpleNamespace(stream=client.stream_events, _client=client)
    chunk = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}
    update = {"sessionId": "s1", "update": chunk}
    # The turn's frames wait in the pipe: the answer's text, then the prompt's response.
    reader.feed_data(_line({"jsonrpc": "2.0", "method": "session/update", "params": update}))
    reader.feed_data(_line({"jsonrpc": "2.0", "id": 8, "result": {}}))

    with patch(_PERSIST), _no_generator_finalization():
        answer = await finished(
            run_bg_oneliner(_Sessions(provider), "one", sel_source="title"), "the one-liner"
        )

        assert answer == "ok"
        assert client._turn_lock.locked() is False
