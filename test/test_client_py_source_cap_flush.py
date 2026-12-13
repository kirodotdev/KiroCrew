"""The Python client's buffered-context flush against the real ``/context`` route.

``POST /api/chat/slots/{slot}/context`` refuses an entry whose ``source`` bucket
already holds ``_MAX_CONTEXT_PER_SOURCE`` live entries with 429
``capacity_reached``. Like the whole-queue ``context_not_queued`` refusal, only a
turn drains that bucket, and ``send_message`` flushes the buffer right before
sending that turn. So the flush must not re-buffer the refused entry and raise:
that blocks the very send that would drain the bucket, and every later send too.

The Gateway half is the real route on a real slot; ``/api/chat`` is a stand-in
turn that drains the slot's queue the way a turn's prompt build does.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard.chat_handlers import _MAX_CONTEXT_PER_SOURCE, api_chat_slot_context
from kiro_crew.dashboard.chat_turn.turn_context import drain_pending_context

_SENDS = ("what changed?", "and now?", "anything else?")
_CLIENT_PKG = Path(__file__).parents[1] / "packages" / "kirocrew-client-py"


@pytest.fixture
def client_cls(monkeypatch):
    """``KiroCrewClient`` from the in-repo package, which is not installed here."""
    monkeypatch.syspath_prepend(str(_CLIENT_PKG))
    from kirocrew_client import KiroCrewClient

    return KiroCrewClient


@asynccontextmanager
async def _gateway(state):
    counts = {"context_posts": 0, "chat_posts": 0, "drained_frames": 0}

    @web.middleware
    async def count(request: web.Request, handler):
        if request.path.endswith("/context"):
            counts["context_posts"] += 1
        return await handler(request)

    async def chat(request: web.Request) -> web.Response:
        body = await request.json()
        counts["chat_posts"] += 1
        prefix = drain_pending_context(state._slots[body["slot"]])
        counts["drained_frames"] += prefix.count("[Background context from")
        return web.json_response({"ok": True, "queued": True})

    app = web.Application(middlewares=[count])
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/context", api_chat_slot_context)
    app.router.add_post("/api/chat", chat)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    try:
        yield f"http://127.0.0.1:{server.port}", counts
    finally:
        await server.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "buffered",
    [_MAX_CONTEXT_PER_SOURCE + 1, 2 * _MAX_CONTEXT_PER_SOURCE, 4 * _MAX_CONTEXT_PER_SOURCE],
)
async def test_a_full_source_bucket_does_not_block_the_send_that_drains_it(
    tmp_path: Path, monkeypatch, client_cls, buffered: int
):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s-watch")
    slot._titled = True

    async with _gateway(state) as (base_url, counts):
        async with client_cls(base_url=base_url, max_retries=3, retry_base_delay=0) as mc:
            mc.set_default_slot("s-watch")
            # An app's watcher buffers one event per change between two sends.
            for i in range(buffered):
                await mc.inject_context(None, f"build {i} changed state", source="watch-check")

            sends_failed = 0
            dropped_per_send = []
            for text in _SENDS:
                try:
                    await mc.send_message("s-watch", text)
                except Exception:
                    sends_failed += 1
                dropped_per_send.append(mc.last_flush_dropped)

    assert sends_failed == 0, (
        f"{sends_failed} of {len(_SENDS)} sends raised: the per-source cap refusal was re-buffered "
        "and raised, so the turn that drains the bucket never went out"
    )
    assert counts["chat_posts"] == len(_SENDS), "every send must reach /api/chat"
    assert counts["drained_frames"] == _MAX_CONTEXT_PER_SOURCE, "the seated entries reach a turn"
    # One POST per buffered entry: a refusal only a turn can clear is not retried.
    assert (
        counts["context_posts"] == buffered
    ), f"{counts['context_posts']} /context POSTs for {buffered} entries"
    assert mc.pending_context_count == 0
    assert dropped_per_send == [buffered - _MAX_CONTEXT_PER_SOURCE] + [0] * (
        len(_SENDS) - 1
    ), "the first send counts the refused entries as dropped; later ones drop nothing"
