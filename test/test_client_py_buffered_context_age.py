"""The Python client's buffered-context flush keeps the life an app gave an entry.

``inject_context(None, ..., max_age=N)`` buffers an entry until the app sends to
its default slot; ``flush_pending_context`` then POSTs it to
``/api/chat/slots/{slot}/context``, and that route counts ``maxAge`` from its own
POST. So the flush must send what is left of the entry's life, not the whole
``max_age`` again, or a turn reads the entry after the app said it went stale.

The Gateway half is the real route on a real slot and the real turn drain, all
on one manual clock with the client.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_handlers, chat_runner
from kiro_crew.dashboard.chat_handlers import api_chat_slot_context
from kiro_crew.dashboard.chat_turn.turn_context import drain_pending_context
from kiro_crew.dashboard.state_parts import slot_turns

_CLIENT_PKG = Path(__file__).parents[1] / "packages" / "kirocrew-client-py"
_MAX_AGE = 300.0
_FRAME = "[Background context from"


@pytest.fixture
def client_module(monkeypatch):
    """``kirocrew_client.client`` from the in-repo package, which is not installed here."""
    monkeypatch.syspath_prepend(str(_CLIENT_PKG))
    from kirocrew_client import client

    return client


@pytest.fixture
def slot_state(tmp_path: Path, monkeypatch, manual_clock, client_module):
    """A real slot, with the client, the route and the drain on ``manual_clock``.

    The route and the drain run on their facades' globals, and the slot seats an
    entry in ``slot_turns``, so the clock goes on those three and the client.
    """
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    for module in (client_module, chat_handlers, chat_runner, slot_turns):
        manual_clock.install(monkeypatch, module)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s-build")
    slot._titled = True
    return state, slot


@asynccontextmanager
async def _gateway(state, on_context=None):
    @web.middleware
    async def hook(request: web.Request, handler):
        response = await handler(request)
        if on_context is not None and request.path.endswith("/context"):
            on_context()
        return response

    app = web.Application(middlewares=[hook])
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/context", api_chat_slot_context)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    try:
        yield f"http://127.0.0.1:{server.port}"
    finally:
        await server.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("buffered_for", "drained_after", "delivered"),
    [(290, 110, 0), (200, 150, 0), (150, 200, 0), (100, 100, 1), (0, 250, 1)],
)
async def test_a_buffered_entry_reaches_a_turn_only_within_its_max_age(
    slot_state, manual_clock, client_module, buffered_for, drained_after, delivered
):
    state, slot = slot_state
    async with _gateway(state) as base_url:
        async with client_module.KiroCrewClient(base_url=base_url, max_retries=0) as mc:
            await mc.inject_context(None, "build running, 3 of 10 steps", max_age=_MAX_AGE)
            manual_clock.advance(buffered_for)
            assert await mc.flush_pending_context("s-build") == 0
            assert mc.pending_context_count == 0

    manual_clock.advance(drained_after)
    frames = drain_pending_context(slot).count(_FRAME)
    age = buffered_for + drained_after
    assert frames == delivered, (
        f"an entry {age} s old with max_age={_MAX_AGE:g} s reached the turn {frames} time(s), "
        f"expected {delivered}"
    )


@pytest.mark.asyncio
async def test_an_entry_whose_life_runs_out_during_the_flush_is_not_sent(
    slot_state, manual_clock, client_module
):
    """The first POST takes 10 s; the second entry had 5 s left when the flush began."""
    state, slot = slot_state
    async with _gateway(state, on_context=lambda: manual_clock.advance(10)) as base_url:
        async with client_module.KiroCrewClient(base_url=base_url, max_retries=0) as mc:
            await mc.inject_context(None, "deploy queued")
            await mc.inject_context(None, "build running, 9 of 10 steps", max_age=_MAX_AGE)
            manual_clock.advance(_MAX_AGE - 5)
            assert await mc.flush_pending_context("s-build") == 0
            assert mc.pending_context_count == 0

    prefix = drain_pending_context(slot)
    assert prefix.count(_FRAME) == 1
    assert "deploy queued" in prefix
    assert "9 of 10 steps" not in prefix
