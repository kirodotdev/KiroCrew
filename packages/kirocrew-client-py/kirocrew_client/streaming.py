"""Streaming helpers: the four operations that can answer with server-sent events.

The spec describes the event payloads, and OpenAPI 3.1 has no way to say "a
stream of these", so no generator writes this part. It is short: build the same
request the generated operation builds, ask for an event stream, and parse each
``data:`` line with the generated model the spec names for it.

Each helper sends its request once and never retries: sending a message again
would run, and charge for, a second turn. The ``a``-prefixed forms are the
asyncio twins.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, AsyncIterator, Generator, Iterator
from contextlib import aclosing, closing
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from ._errors import CrewApiError, CrewResponseError, StreamClosedError
from ._generated import models as m
from ._transport import AsyncTransport, Transport

T = TypeVar("T", bound=BaseModel)

_DONE = "[DONE]"  # the stock OpenAI stream ends this way; harmless if never sent


def _create(body: m.CreateResponseRequest | dict[str, Any], idempotency_key: str | None) -> dict[str, Any]:
    payload = body.model_dump(mode="json", exclude_unset=True, by_alias=True) if isinstance(body, BaseModel) else dict(body)
    payload["stream"] = True
    return {
        "method": "POST",
        "path": "/v1/responses",
        "path_params": {},
        "query": {},
        "headers": {"Crew-API-Version": None, "Idempotency-Key": idempotency_key},
        "body": payload,
        "body_kind": "json",
        "auth": ["bearer"],
    }


def _resume(response_id: str, starting_after: int | None) -> dict[str, Any]:
    return {
        "method": "GET",
        "path": "/v1/responses/{response_id}",
        "path_params": {"response_id": response_id},
        "query": {"stream": True, "starting_after": starting_after},
        "headers": {"Crew-API-Version": None},
        "body": None,
        "body_kind": None,
        "auth": ["bearer"],
    }


def _instance(conversation: str | None, chat: str | None, bot: list[str] | None, since: int | None) -> dict[str, Any]:
    if conversation is not None and chat is not None:
        raise ValueError("conversation and chat cannot be combined")
    return {
        "method": "GET",
        "path": "/v1/crew/events",
        "path_params": {},
        "query": {"conversation": conversation, "chat": chat, "bot": bot, "since": since},
        "headers": {"Crew-API-Version": None},
        "body": None,
        "body_kind": None,
        "auth": ["bearer"],
    }


def _chat(chat_id: str, response_id: str | None, starting_after: int | None) -> dict[str, Any]:
    return {
        "method": "GET",
        "path": "/v1/crew/chats/{chat_id}/stream",
        "path_params": {"chat_id": chat_id},
        "query": {"response_id": response_id, "starting_after": starting_after},
        "headers": {"Crew-API-Version": None},
        "body": None,
        "body_kind": None,
        "auth": ["bearer"],
    }


def _parse(request: httpx.Request, event: str, data: str, model: type[T]) -> T:
    """One event, or the refusal a stream ends with, or CrewResponseError for a body off the spec.

    /v1/crew/events ends a stream it cannot continue with an ``error`` event whose
    data is the error envelope (410 ``resync_required``, with ``oldest_seq`` and
    ``latest_seq`` in ``CrewApiError.raw``). A Responses stream's ``error`` event
    has no envelope (``{"type": "error", ...}``) and is an event like any other.
    """
    try:
        raw = json.loads(data)
    except json.JSONDecodeError as exc:
        raise CrewResponseError(httpx.Response(200, request=request), f"an event is not JSON: {exc}") from exc
    if event == "error" and isinstance(raw, dict) and isinstance(raw.get("error"), dict):
        try:
            body: m.Error | None = m.Error.model_validate(raw)
        except ValidationError:
            body = None
        raise CrewApiError(httpx.Response(410, json=raw, request=request), raw, body)
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        raise CrewResponseError(httpx.Response(200, request=request), str(exc)) from exc


def _events(t: Transport, parts: dict[str, Any], model: type[T]) -> Generator[T, None, None]:
    request = t.build(**parts)
    for event, data, _id in t.stream(request, m.Error):
        if data == _DONE:
            return
        yield _parse(request, event, data, model)


async def _aevents(t: AsyncTransport, parts: dict[str, Any], model: type[T]) -> AsyncGenerator[T, None]:
    request = await t.build(**parts)
    async for event, data, _id in t.stream(request, m.Error):
        if data == _DONE:
            return
        yield _parse(request, event, data, model)


_TERMINAL = frozenset({"response.completed", "response.failed", "response.incomplete"})


class _Cursor:
    """The last response id and sequence number a chat stream named, and whether it ended."""

    def __init__(self, response_id: str | None, starting_after: int | None) -> None:
        self.response_id = response_id
        self.sequence_number = starting_after
        self.ended = False

    def see(self, event: m.ResponseStreamEvent) -> None:
        if event.response is not None and event.response.id:
            self.response_id = event.response.id
        self.sequence_number = event.sequence_number
        self.ended = self.ended or event.type in _TERMINAL

    def check(self) -> None:
        if not self.ended:
            raise StreamClosedError(self.response_id, self.sequence_number)


def _chat_events(
    t: Transport, chat_id: str, response_id: str | None, starting_after: int | None
) -> Iterator[m.ResponseStreamEvent]:
    cursor = _Cursor(response_id, starting_after)
    with closing(_events(t, _chat(chat_id, response_id, starting_after), m.ResponseStreamEvent)) as events:
        for event in events:
            cursor.see(event)
            yield event
            if cursor.ended:
                return
    cursor.check()


async def _achat_events(
    t: AsyncTransport, chat_id: str, response_id: str | None, starting_after: int | None
) -> AsyncIterator[m.ResponseStreamEvent]:
    cursor = _Cursor(response_id, starting_after)
    async with aclosing(_aevents(t, _chat(chat_id, response_id, starting_after), m.ResponseStreamEvent)) as events:
        async for event in events:
            cursor.see(event)
            yield event
            if cursor.ended:
                return
    cursor.check()


def stream_response(
    t: Transport, body: m.CreateResponseRequest | dict[str, Any], *, idempotency_key: str | None = None
) -> Iterator[m.ResponseStreamEvent]:
    """POST /v1/responses with ``stream: true``; yields each event as it arrives."""
    return _events(t, _create(body, idempotency_key), m.ResponseStreamEvent)


def resume_response(t: Transport, response_id: str, *, starting_after: int | None = None) -> Iterator[m.ResponseStreamEvent]:
    """GET /v1/responses/{id}?stream=true: pick a stream up after event ``starting_after``.

    A stream that starts with ``response.created`` (or at a ``sequence_number`` not
    past ``starting_after``) is the whole stream again, as the server sends for a cursor
    taken after a tool call: drop the text gathered so far and rebuild it from this one.
    """
    return _events(t, _resume(response_id, starting_after), m.ResponseStreamEvent)


def stream_events(
    t: Transport,
    *,
    conversation: str | None = None,
    chat: str | None = None,
    bot: list[str] | None = None,
    since: int | None = None,
) -> Iterator[m.Event]:
    """GET /v1/crew/events as an event stream: one conversation's or one dashboard chat's events when named, else the instance's.

    Pass the last ``seq`` you handled as ``since`` to resume. Naming both ``conversation``
    and ``chat`` raises ``ValueError`` and sends nothing.
    """
    return _events(t, _instance(conversation, chat, bot, since), m.Event)


def stream_chat(
    t: Transport, chat_id: str, *, response_id: str | None = None, starting_after: int | None = None
) -> Iterator[m.ResponseStreamEvent]:
    """GET /v1/crew/chats/{chat_id}/stream: a chat's running turn, for the owner. Resume with ``response_id`` and ``starting_after``.

    Raises ``StreamClosedError`` when the stream ends before the turn's terminal event.
    """
    return _chat_events(t, chat_id, response_id, starting_after)


def astream_response(
    t: AsyncTransport, body: m.CreateResponseRequest | dict[str, Any], *, idempotency_key: str | None = None
) -> AsyncIterator[m.ResponseStreamEvent]:
    """The asyncio form of ``stream_response``."""
    return _aevents(t, _create(body, idempotency_key), m.ResponseStreamEvent)


def aresume_response(
    t: AsyncTransport, response_id: str, *, starting_after: int | None = None
) -> AsyncIterator[m.ResponseStreamEvent]:
    """The asyncio form of ``resume_response``."""
    return _aevents(t, _resume(response_id, starting_after), m.ResponseStreamEvent)


def astream_events(
    t: AsyncTransport,
    *,
    conversation: str | None = None,
    chat: str | None = None,
    bot: list[str] | None = None,
    since: int | None = None,
) -> AsyncIterator[m.Event]:
    """The asyncio form of ``stream_events``."""
    return _aevents(t, _instance(conversation, chat, bot, since), m.Event)


def astream_chat(
    t: AsyncTransport, chat_id: str, *, response_id: str | None = None, starting_after: int | None = None
) -> AsyncIterator[m.ResponseStreamEvent]:
    """The asyncio form of ``stream_chat``."""
    return _achat_events(t, chat_id, response_id, starting_after)
