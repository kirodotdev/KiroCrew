"""A gateway for the webhook-connection tests: real routes, real chats, a scripted agent.

``desk`` (declared ``@pytest_asyncio.fixture(name="desk")`` and imported under its function name)
is a :class:`Desk`: a ``DashboardState`` over a real conversation log whose turns run through
the real ``_run_chat``, and an aiohttp app with the webhook, lesson and memory routes. Only
the agent process is scripted (:class:`Agent`). ``test_webhook_send_route.py``,
``test_webhook_session_routes.py`` and ``test_external_turn_memory.py`` import them.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_runner_coverage_helpers import _complete, _quiet_sel, _runner_state
from local_asyncio_helpers import asyncio_with_sleep
from real_data_home import refuse_real_home
from webhooks_api_helpers import wired_fixture  # noqa: F401 - the fixture ``desk`` builds on

from kiro_crew import webhooks
from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, EVENT_TEXT_CHUNK
from kiro_crew.config.loader import _invalidate_config_cache
from kiro_crew.dashboard import handlers
from kiro_crew.dashboard.chat import (
    api_chat,
    api_chat_slot_queue_cancel,
    api_chat_slot_queue_edit,
    api_chat_slot_regenerate,
)
from kiro_crew.dashboard.chat_handlers import api_chat_slot_continue, api_chat_slot_detail
from kiro_crew.dashboard.handlers import (
    cron,
)
from kiro_crew.dashboard.handlers import hooks as H
from kiro_crew.dashboard.handlers import (
    knowledge_agent_context,
    member_goals,
    memory_rate,
    pinned_memory,
    webhook_connections,
)
from kiro_crew.providers.base import LLMEvent
from kiro_crew.testing.wait import async_wait_until, finished

CHAT = "chat-1"
SESSION = f"dashboard:{CHAT}"
SEND = "/api/hooks/send"


class Agent:
    """The scripted agent process: it records each prompt and answers ``done``.

    ``during`` runs inside every turn, as a tool call would. With ``hold`` set a turn
    stays open until ``release`` is set. With ``edits`` set every turn asks to edit a file.
    """

    def __init__(self, client: Any) -> None:
        self.prompts: list[str] = []
        self.during: Callable[[], Awaitable[None]] | None = None
        self.hold = False
        self.edits = False
        self.release = asyncio.Event()
        client.stream = MagicMock(side_effect=self._turn)
        client.stream_command = MagicMock(side_effect=self._turn)

    async def _turn(self, prompt: str, *_args: Any, **_kwargs: Any):
        self.prompts.append(prompt)
        if self.during is not None:
            await self.during()
        if self.edits:
            number = len(self.prompts)
            yield LLMEvent(
                kind=EVENT_PERMISSION_REQUEST,
                title="fs_write",
                tool_kind="edit",
                request_id=f"req-{number}",
                tool_call_id=f"call-{number}",
                tool_name="fs_write",
                raw_tool_params={"path": "notes.txt", "text": "hi"},
                raw_params_trusted=True,
                child_calls_marked=True,
            )
        if self.hold:
            await finished(self.release.wait(), "the test to release the turn")
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done")
        yield _complete()


@web.middleware
async def _identity(request: web.Request, handler: Any) -> web.StreamResponse:
    """What the auth middleware sets: an internal tool call, or the signed-in owner."""
    internal = "X-Internal" in request.headers
    request["internal_auth"] = internal
    request["peer_verified"] = internal and "X-Unattested" not in request.headers
    request["user"] = request.headers.get("X-Test-User", "local-app")
    request["app"] = ""
    return await handler(request)


class Desk:
    """One gateway: ``state``, the ``agent``, and an HTTP ``client`` of its routes."""

    def __init__(self, tmp_path: Path) -> None:
        self.state, provider = _runner_state(tmp_path)
        self.provider = provider
        self.agent = Agent(provider)
        self.client: TestClient

    def app(self) -> web.Application:
        app = web.Application(middlewares=[_identity])
        app["state"] = self.state
        router = app.router
        router.add_post("/api/hooks/agent", H.api_hooks_agent)
        router.add_post(SEND, webhook_connections.api_hooks_send)
        router.add_get("/api/webhooks", H.api_webhooks)
        router.add_post("/api/webhooks/switch", H.api_webhooks_switch)
        router.add_post("/api/webhooks/tokens", H.api_webhook_token_create)
        router.add_patch("/api/webhooks/tokens/{token_id}", H.api_webhook_token_update)
        router.add_delete("/api/webhooks/tokens/{token_id}", H.api_webhook_token_delete)
        router.add_post(
            "/api/webhooks/tokens/{token_id}/rotate", webhook_connections.api_webhook_token_rotate
        )
        router.add_get("/api/webhook-connections", webhook_connections.api_webhook_connections_list)
        router.add_post(
            "/api/webhook-connections", webhook_connections.api_webhook_connection_create
        )
        router.add_post(
            "/api/webhook-connections/rotate", webhook_connections.api_webhook_connection_rotate
        )
        router.add_post(
            "/api/webhook-connections/remove", webhook_connections.api_webhook_connection_remove
        )
        router.add_post("/api/chat", api_chat)
        router.add_get("/api/chat/slots/{slot}", api_chat_slot_detail)
        router.add_post("/api/chat/slots/{slot}/continue", api_chat_slot_continue)
        router.add_post("/api/chat/slots/{slot}/regenerate", api_chat_slot_regenerate)
        router.add_delete("/api/chat/slots/{slot}/queue/{queue_id}", api_chat_slot_queue_cancel)
        router.add_patch("/api/chat/slots/{slot}/queue/{queue_id}", api_chat_slot_queue_edit)
        router.add_post("/api/lessons", handlers.api_lessons_create)
        router.add_delete("/api/lessons", handlers.api_lessons_delete)
        router.add_patch("/api/lessons", handlers.api_lessons_update)
        router.add_put("/api/lessons/trigger", handlers.api_lessons_trigger)
        router.add_put("/api/memory/preferences", handlers.api_memory_preferences)
        router.add_put("/api/memory/semantic", handlers.api_memory_semantic_write)
        router.add_delete("/api/memory/semantic/{key:.+}", handlers.api_memory_semantic_delete)
        router.add_post("/api/memory/consolidate", handlers.api_memory_consolidate)
        router.add_post("/api/memory/rate", memory_rate.api_memory_rate)
        router.add_post("/api/pinned-memory", pinned_memory.api_pinned_memory)
        router.add_post("/api/member/self/notes", member_goals.api_member_self_notes)
        router.add_post(
            "/api/knowledge/agent-document", knowledge_agent_context.add_agent_document_route
        )
        app["knowledge_pipeline"] = MagicMock()
        return app

    def open_chat(self, key: str = CHAT, title: str = "Builds") -> Any:
        """An open chat, titled so that no turn asks a model for a name."""
        slot = self.state.get_or_create_slot(key)
        slot.title = title
        slot._titled = True
        return slot

    async def connect(self, kind: str = "chat", target_id: str = CHAT, **body: Any) -> dict:
        """A connection the owner made in Settings: the answer that carries its token."""
        resp = await self.client.post(
            "/api/webhooks/tokens",
            json={"label": "CI", "target": {"kind": kind, "id": target_id}, **body},
        )
        made = await resp.json()
        assert resp.status == 201, made
        return made

    async def say(self, slot: Any, text: str) -> None:
        """The owner types *text* into *slot*'s chat."""
        resp = await self.client.post("/api/chat", json={"slot": slot.key, "message": text})
        assert resp.status == 200, await resp.text()

    async def send(self, token: str, message: Any = None, **kwargs: Any) -> tuple[int, dict]:
        """``POST /api/hooks/send``: *message* as the JSON body, or raw ``data=``."""
        headers = {"Authorization": f"Bearer {token}", **kwargs.pop("headers", {})}
        if message is not None:
            kwargs["json"] = {"message": message}
        resp = await self.client.post(SEND, headers=headers, **kwargs)
        return resp.status, await resp.json()

    async def as_session(
        self, method: str, path: str, body: Any = None, *, session: str = SESSION, **headers: str
    ) -> tuple[int, dict]:
        """A call one of *session*'s own tools makes."""
        resp = await self.client.request(
            method,
            path,
            json=body,
            headers={"X-Internal": "1", "X-Session-Key": session, **headers},
        )
        return resp.status, await resp.json()

    async def quiet(self, slot: Any) -> None:
        """Wait until *slot* runs no turn and has none queued."""
        await async_wait_until(
            lambda: not slot.running and not slot._queue,
            describe=lambda: (slot.running, list(slot._queue)),
        )


def injected(slot: Any, kind: str = "webhook") -> list[dict]:
    """*slot*'s injected rows of *kind*."""
    return [row for row in slot.messages if (row.get("meta") or {}).get("injectKind") == kind]


def add_bot(name: str, **fields: Any) -> None:
    """Put a Bot called *name* in the test home's config."""
    from kiro_crew.config import loader

    refuse_real_home()
    path = loader.config_dir() / "config.json"
    refuse_real_home(path)  # what is written, when a test patched the resolver
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    raw.setdefault("agents", {})[name] = {"kiro_agent": "kirocrew", **fields}
    path.write_text(json.dumps(raw), encoding="utf-8")
    _invalidate_config_cache()


@pytest_asyncio.fixture(name="desk")
async def desk_fixture(tmp_path, monkeypatch, wired):  # noqa: F811 - the fixture's name
    monkeypatch.setattr(cron, "_sel", lambda: MagicMock())
    # One queued turn costs several fsyncs (transcript saves, event log appends), so a
    # stalled runner disk outlasts any wait on that turn. No ``desk`` test is about
    # durability.
    monkeypatch.setattr(os, "fsync", lambda _fd: None)
    desk = Desk(tmp_path)
    with _quiet_sel():
        async with TestClient(TestServer(desk.app())) as client:
            desk.client = client
            yield desk
            desk.agent.release.set()
            for slot in list(desk.state._slots.values()):
                await desk.quiet(slot)


def stored(token_id: str) -> dict[str, Any]:
    entry = webhooks.token_store().entry_for(token_id)
    assert entry is not None
    return entry


def retry_at_once(monkeypatch) -> None:
    """A chat whose webhook messages cannot be read is tried again as soon as it runs no
    turn, and for as long as the test waits.

    A try while the chat runs a turn starts nothing, so each pause awaits the running
    turns of the chats being tried: the loop idles while that turn's work runs on
    worker threads, and does not spin beside it.
    """
    from kiro_crew.dashboard import webhook_queue

    async def after_running_turns(_seconds: float) -> None:
        turns = {
            slot.task
            for slot in webhook_queue._retrying
            if slot.task is not None and not slot.task.done()
        }
        if turns:
            await asyncio.wait(turns)
        await asyncio.sleep(0)

    monkeypatch.setattr(
        webhook_queue, "RETRY_SECONDS", itertools.repeat(0)
    )  # flake-ok: no end; each pause is after_running_turns, which awaits the work
    monkeypatch.setattr(webhook_queue, "asyncio", asyncio_with_sleep(after_running_turns))
