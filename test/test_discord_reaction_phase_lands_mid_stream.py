"""Discord: the phase reaction keeps up with a streamed answer.

Every text chunk the renderer receives asks the shared ladder
(``messaging/status_reactions.py``) for ``thinking``. The ladder debounces an
intermediate phase for ``DEFAULT_DEBOUNCE_SECS``, and a repeat of the phase
already waiting must not restart that wait: a model streams a chunk every few
tenths of a second, so a wait that restarts on every chunk never ends while the
answer streams. The person would then read the previous phase (the receipt, or
a finished tool's mark) on their message for the whole answer.

The test drives the real ``DiscordRenderer`` with the production ladder timings
on a virtual clock, and counts the reaction routes the client is asked for.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from channel_turn_fakes import FakeDiscordClient
from loop_clock_helpers import FakeClock, fake_clock

from kiro_crew.discord.client import DISCORD_OK, DiscordApiResult
from kiro_crew.discord.renderer import DiscordRenderer
from kiro_crew.discord.transport import DISCORD_CAPABILITIES
from kiro_crew.messaging.status_reactions import DEFAULT_DEBOUNCE_SECS

_CHANNEL = "chan1"
_MSG = "msg1"
_BASE = f"/channels/{_CHANNEL}/messages/{_MSG}/reactions/"
_QUEUED = _BASE + "%F0%9F%91%80/@me"  # 👀
_THINKING = _BASE + "%F0%9F%A4%94/@me"  # 🤔
_TOOL = _BASE + "%F0%9F%94%A7/@me"  # 🔧
_BROWSING = _BASE + "%F0%9F%8C%90/@me"  # 🌐

# Well inside the debounce, and slower than a real model stream.
_CHUNK_GAP = DEFAULT_DEBOUNCE_SECS / 4
_CHUNKS = 50


class ReactionClient(FakeDiscordClient):
    """The shared fake Discord client, recording every reaction route."""

    def __init__(self) -> None:
        super().__init__()
        self.api_calls: list[tuple[str, str]] = []

    async def api_json(self, method: str, path: str, *_a: Any, **_kw: Any) -> DiscordApiResult:
        self.api_calls.append((method, path))
        return DiscordApiResult(outcome=DISCORD_OK, data={})

    def count(self, method: str, route: str) -> int:
        return self.api_calls.count((method, route))


_SETTLE_PASSES = 64


async def _settle(renderer: DiscordRenderer) -> None:
    """Yield until every reaction task the ladder has spawned has finished.

    Bounded, because the virtual clock freezes ``loop.time()`` and no timeout
    could fire: a task that never finishes fails here by name instead of
    hanging the run.
    """
    ladder = renderer._ladder
    pending: list[asyncio.Task[None]] = []
    for _ in range(_SETTLE_PASSES):
        pending = [t for t in (ladder._tasks if ladder is not None else ()) if not t.done()]
        if not pending:
            return
        await asyncio.sleep(0)
    assert not pending, pending


async def _advance(renderer: DiscordRenderer, clock: FakeClock, seconds: float) -> None:
    await clock.advance(seconds)
    await _settle(renderer)


async def _stream(renderer: DiscordRenderer, clock: FakeClock) -> None:
    for i in range(_CHUNKS):
        await renderer.on_text_chunk(f"word{i} ")
        await _advance(renderer, clock, _CHUNK_GAP)


def _renderer(client: ReactionClient) -> DiscordRenderer:
    return DiscordRenderer(
        client,  # type: ignore[arg-type]
        _CHANNEL,
        DISCORD_CAPABILITIES,
        session_key="discord:u1",
        react_message_id=_MSG,
    )


@pytest.mark.asyncio
async def test_thinking_lands_while_the_first_answer_streams() -> None:
    client = ReactionClient()
    with fake_clock() as clock:
        renderer = _renderer(client)
        try:
            await renderer.on_turn_start()
            await _settle(renderer)
            assert client.count("PUT", _QUEUED) == 1

            await _stream(renderer, clock)

            assert client.count("PUT", _THINKING) == 1, client.api_calls
            assert client.count("DELETE", _QUEUED) == 1, client.api_calls
            await renderer.on_done()
        finally:
            await renderer.close()


@pytest.mark.asyncio
async def test_the_finished_tools_mark_goes_while_the_answer_streams() -> None:
    client = ReactionClient()
    with fake_clock() as clock:
        renderer = _renderer(client)
        try:
            await renderer.on_turn_start()
            await renderer.on_tool_call("t1", "Running: ls -la", "other")
            await _advance(renderer, clock, DEFAULT_DEBOUNCE_SECS * 4)
            assert client.count("PUT", _TOOL) == 1, client.api_calls

            await _stream(renderer, clock)

            assert client.count("DELETE", _TOOL) == 1, client.api_calls
            assert client.count("PUT", _THINKING) == 1, client.api_calls
            await renderer.on_done()
        finally:
            await renderer.close()


@pytest.mark.asyncio
async def test_a_burst_of_different_phases_still_collapses_to_one_swap() -> None:
    """A real transition still restarts the wait, so a tool burst costs one swap."""
    client = ReactionClient()
    with fake_clock() as clock:
        renderer = _renderer(client)
        try:
            await renderer.on_turn_start()
            await _settle(renderer)
            for i in range(5):
                await renderer.on_tool_call(f"t{i}", "Running: ls", "other")
                await renderer.on_tool_call(f"w{i}", "WebFetch", "fetch")
                await _advance(renderer, clock, DEFAULT_DEBOUNCE_SECS / 7)
            await _advance(renderer, clock, DEFAULT_DEBOUNCE_SECS * 2)

            puts = [path for method, path in client.api_calls if method == "PUT"]
            assert puts == [_QUEUED, _BROWSING], client.api_calls
            await renderer.on_done()
        finally:
            await renderer.close()
