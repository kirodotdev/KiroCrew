"""A chat's live turn stream against its WebSocket frames, on a real gateway.

One gateway (``e2e.test_gateway_boot_matrix._booted``, the packaged fake ACP backend as
its engine, bound to loopback) runs one turn in one dashboard chat. The backend streams
one chunk and holds; reader A opens the stream then. Once released, the backend streams
the rest of its chunks half a second apart; reader B opens after more text has
streamed, and reader C resumes with A's ``response_id`` and a mid-turn
``starting_after``. Beside it, an incognito chat takes a turn of its own.

What it checks: A's deltas, B's deltas, and A's head followed by C's events equal the
``chat_chunk`` text the owner's socket got for the chat, numbered alike for every
reader; no reader gets the incognito chat's text; the stream ends with
``response.completed``; an idle chat is ``404 turn_not_running``; and after the
reply is regenerated (the same crew-log turn number), the first run's cursor is
``410 response_ended``.

A second gateway, its engine the packaged backend behind
``e2e.crew_api_contract_gated_engine`` so a tool call waits for an answer, runs one turn
whose tool call waits on an approval. A live reader sees the call's ``mcp_call`` item
and the approval's ``mcp_approval_request`` item, whose id is the one
``GET /v1/crew/owner/approvals`` lists, before the turn ends; once the owner allows it
through the Owner route, the call ends ``completed`` and the stream ends. What the
engine said of the call, of its approval and of the turn's end is in the stream, on the
Owner approval and, its kind and status alone once the turn ended, in the chat's items.

Gated like the other real-gateway modules (``docs/ci/e2e-gate.md``): ``KIROCREW_E2E``
lifts the skip, and the module runs with ``-n0``.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from e2e import crew_api_contract_gated_engine as gated_engine
from e2e.crew_api_contract_gateway import Gateway
from e2e.test_crew_api_chat_list_events import _dash, _json, _listed_ids
from e2e.test_gateway_boot_matrix import _booted

from kiro_crew.testing.fake_acp_backend import (
    SLOW_HOLD_DIR_ENV,
    slow_hold_path,
    slow_hold_trigger,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(
    not os.environ.get("KIROCREW_E2E"),
    reason="Boots a real gateway. Set KIROCREW_E2E=1 to run.",
)

_TOKEN = "chat-stream"


@pytest.fixture(scope="module")
def hold_dir(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    holds = tmp_path_factory.mktemp("chat-stream-holds")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(SLOW_HOLD_DIR_ENV, str(holds))
        yield holds


@pytest.fixture(scope="module")
def gateway(hold_dir: Path) -> Iterator[Gateway]:
    with _booted("minimal") as (handle, client):
        served = Gateway(handle)
        served.cookie_client = client  # type: ignore[attr-defined]
        yield served


def _url(gateway: Gateway, chat: str) -> str:
    return f"http://127.0.0.1:{gateway._handle.port}/v1/crew/chats/{chat}/stream"


class _Reader:
    """One SSE reader of the stream, filling ``events`` as frames arrive."""

    def __init__(self, session: aiohttp.ClientSession, url: str, **params: str) -> None:
        self.events: list[dict[str, Any]] = []
        self.status = 0
        self.status_ready = asyncio.Event()
        self.task = asyncio.create_task(self._run(session, url, params))

    async def _run(self, session: aiohttp.ClientSession, url: str, params: dict[str, str]):
        async with session.get(url, params=params) as resp:
            self.status = resp.status
            self.status_ready.set()
            if resp.status != 200:
                return
            async for raw in resp.content:
                line = raw.decode()
                if line.startswith("data: "):
                    self.events.append(json.loads(line[6:]))

    async def until(self, count: int) -> None:
        deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
        while len(self.events) < count:
            assert not self.task.done() or len(self.events) >= count, (self.status, self.events)
            assert time.monotonic() < deadline, f"the stream never got there: {self.events}"
            await asyncio.sleep(0.05)  # flake-ok: polls a list another task fills


def _deltas(events: list[dict[str, Any]]) -> str:
    return "".join(e["delta"] for e in events if e["type"] == "response.output_text.delta")


async def _record_chunks(gateway: Gateway, chunks: dict[str, list[str]], ready: asyncio.Event):
    import urllib.request

    client = gateway.cookie_client  # type: ignore[attr-defined]
    request = urllib.request.Request(f"http://localhost:{client._port}/api/ws")
    for handler in client._opener.handlers:
        if isinstance(handler, urllib.request.HTTPCookieProcessor):
            handler.cookiejar.add_cookie_header(request)
    async with aiohttp.ClientSession(headers=dict(request.header_items())) as session:
        async with session.ws_connect(request.full_url) as ws:
            ready.set()
            async for message in ws:
                if message.type == aiohttp.WSMsgType.TEXT:
                    frame = json.loads(message.data)
                    if frame.get("type") == "chat_chunk":
                        data = frame["data"]
                        chunks.setdefault(data["slot"], []).append(data["content"])
                    elif frame.get("type") == "chat_done":
                        chunks.setdefault("done:" + frame["data"]["slot"], []).append("1")


@pytest.mark.asyncio
async def test_every_reader_gets_the_turns_chat_chunk_text(
    gateway: Gateway, hold_dir: Path
) -> None:
    chunks: dict[str, list[str]] = {}
    ready = asyncio.Event()
    recorder = asyncio.create_task(_record_chunks(gateway, chunks, ready))
    await asyncio.wait_for(ready.wait(), FALLBACK_TIMEOUT_SECS)
    headers = {"Authorization": f"Bearer {gateway.owner_credential}"}
    try:
        before = await asyncio.to_thread(_listed_ids, gateway)
        key = (
            await asyncio.to_thread(_dash, gateway, "POST", "/api/chat/slots", {"agent": "default"})
        )["key"]
        hidden = (
            await asyncio.to_thread(
                _dash,
                gateway,
                "POST",
                "/api/chat/slots",
                {"agent": "default", "memory_mode": "incognito"},
            )
        )["key"]
        [chat] = (await asyncio.to_thread(_listed_ids, gateway)) - before
        async with aiohttp.ClientSession(headers=headers) as session:
            idle = await session.get(_url(gateway, chat))
            assert idle.status == 404, idle.status
            assert (await idle.json())["error"]["code"] == "turn_not_running"
            release = Path(slow_hold_path(str(hold_dir), _TOKEN))
            message = f"{slow_hold_trigger(_TOKEN)}\nplease stream for a while"
            await asyncio.to_thread(
                _dash, gateway, "POST", "/api/chat?ws=1", {"slot": key, "message": message}
            )
            await asyncio.to_thread(
                _dash,
                gateway,
                "POST",
                "/api/chat?ws=1",
                {"slot": hidden, "message": "please say hello once"},
            )
            # Open A once the turn runs (404 until the crew-log turn opens).
            deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
            while True:
                a = _Reader(session, _url(gateway, chat))
                await asyncio.wait_for(a.status_ready.wait(), deadline - time.monotonic())
                if a.status == 200:
                    break
                await a.task
                assert time.monotonic() < deadline, "the turn never started"
            await a.until(5)  # created, in_progress, item added, part added, one delta
            release.touch()
            await a.until(10)
            b = _Reader(session, _url(gateway, chat))
            head = list(a.events)
            response_id = head[0]["response"]["id"]
            cursor = head[-1]["sequence_number"]
            c = _Reader(
                session,
                _url(gateway, chat),
                response_id=response_id,
                starting_after=str(cursor),
            )
            await asyncio.wait_for(
                asyncio.gather(a.task, b.task, c.task), FALLBACK_TIMEOUT_SECS * 2
            )
            # chat_done comes after every chat_chunk frame of the turn, and once the chat is
            # free. chat.turn.completed and the stream's end come while the turn still holds
            # the chat, when a regenerate is refused with 409.
            deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
            while not chunks.get("done:" + key):
                assert time.monotonic() < deadline, "the chat_done frame never came"
                await asyncio.sleep(0.05)  # flake-ok: polls a frame list another task fills
            wire = "".join(chunks.get(key, []))

            # The regenerated rerun runs under the same turn number with a new id.
            await asyncio.to_thread(_dash, gateway, "POST", f"/api/chat/slots/{key}/regenerate", {})
            rerun_id = ""
            deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
            while not rerun_id:
                assert time.monotonic() < deadline, "the regenerated turn never opened"
                async with session.get(_url(gateway, chat)) as fresh:
                    if fresh.status == 200:
                        async for raw in fresh.content:
                            line = raw.decode()
                            if line.startswith("data: "):
                                rerun_id = json.loads(line[6:])["response"]["id"]
                                break
                    else:
                        assert fresh.status == 404, fresh.status
                if not rerun_id:
                    await asyncio.sleep(0.1)  # flake-ok: waits for the rerun to open
            assert rerun_id != response_id
            async with session.get(
                _url(gateway, chat),
                params={"response_id": response_id, "starting_after": str(cursor)},
            ) as stale:
                stale_status = stale.status
                stale_code = (await stale.json())["error"]["code"]
            assert (stale_status, stale_code) == (410, "response_ended")
        for slot in (key, hidden):
            await asyncio.to_thread(_dash, gateway, "DELETE", f"/api/chat/slots/{slot}")
    finally:
        recorder.cancel()
        await asyncio.gather(recorder, return_exceptions=True)

    assert wire, chunks
    assert _deltas(a.events) == wire
    assert _deltas(b.events) == wire
    assert c.events == a.events[len(head) :]
    assert [e["sequence_number"] for e in a.events] == list(range(len(a.events)))
    assert b.events == a.events
    assert a.events[-1]["type"] == "response.completed"
    hidden_text = "".join(chunks.get(hidden, []))
    assert hidden_text and hidden_text not in _deltas(a.events)
    print(
        json.dumps(
            {
                "events": len(a.events),
                "deltas": sum(e["type"] == "response.output_text.delta" for e in a.events),
                "resumed_after": cursor,
                "wire_chars": len(wire),
            }
        )
    )


@pytest.fixture(scope="module")
def gated(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Gateway, Path]]:
    target = tmp_path_factory.mktemp("chat-stream-command") / "never-created"

    def launcher(directory: Path) -> Path:
        return gated_engine.launcher(directory, f"touch {target}")

    with _booted("minimal", launcher) as (handle, client):
        served = Gateway(handle)
        served.cookie_client = client  # type: ignore[attr-defined]
        yield served, target


def _done_items(events: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [
        e["item"]
        for e in events
        if e["type"] == "response.output_item.done" and e["item"]["type"] == kind
    ]


async def _finished_items(session: aiohttp.ClientSession, url: str) -> list[dict[str, Any]]:
    """The chat's items once the turn's own rows are among them."""
    deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
    while True:
        async with session.get(url, params={"order": "asc"}) as read:
            body = await read.json() if read.status == 200 else {"data": []}
        if any(item["type"] == "mcp_call" for item in body["data"]):
            return body["data"]
        assert time.monotonic() < deadline, f"the turn's items never came: {read.status}"
        await asyncio.sleep(0.05)  # flake-ok: waits for the turn to end on the gateway


@pytest.mark.asyncio
async def test_a_live_reader_sees_the_tool_call_and_its_approval_before_the_turn_ends(
    gated: tuple[Gateway, Path],
) -> None:
    gateway, target = gated
    headers = {"Authorization": f"Bearer {gateway.owner_credential}"}
    before = await asyncio.to_thread(gateway._chat_ids)
    key = (
        await asyncio.to_thread(_dash, gateway, "POST", "/api/chat/slots", {"agent": "default"})
    )["key"]
    (chat,) = (await asyncio.to_thread(gateway._chat_ids)) - before
    async with aiohttp.ClientSession(headers=headers) as session:
        await asyncio.to_thread(
            _dash, gateway, "POST", "/api/chat?ws=1", {"slot": key, "message": "two [[GATED]]"}
        )
        deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
        while True:
            reader = _Reader(session, _url(gateway, chat))
            await asyncio.wait_for(reader.status_ready.wait(), deadline - time.monotonic())
            if reader.status == 200:
                break
            await reader.task
            assert time.monotonic() < deadline, "the turn never started"
        deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
        while not _done_items(reader.events, "mcp_approval_request"):
            assert not reader.task.done(), reader.events
            assert time.monotonic() < deadline, f"no approval item came: {reader.events}"
            await asyncio.sleep(0.05)  # flake-ok: polls a list another task fills
        waiting = list(reader.events)
        listed = await asyncio.to_thread(gateway._owner_call, "GET", "/v1/crew/owner/approvals")
        (row,) = _json(listed, 200, "approvals")["data"]
        approval_id = row["id"]
        decided = await asyncio.to_thread(
            gateway._owner_call,
            "POST",
            f"/v1/crew/owner/approvals/{approval_id}/decision",
            {"decision": "allow"},
        )
        _json(decided, 200, "the owner's answer")
        await asyncio.wait_for(reader.task, FALLBACK_TIMEOUT_SECS)
        items = await _finished_items(session, _url(gateway, chat).replace("/stream", "/items"))
    await asyncio.to_thread(_dash, gateway, "DELETE", f"/api/chat/slots/{key}")

    terminal = ("response.completed", "response.failed", "response.incomplete")
    assert not [e for e in waiting if e["type"] in terminal]
    added = [e["item"]["type"] for e in waiting if e["type"] == "response.output_item.added"]
    assert added.index("mcp_call") < added.index("mcp_approval_request"), added
    (approval,) = _done_items(waiting, "mcp_approval_request")
    assert approval["id"] == approval_id and approval_id.startswith("apr_")
    assert f"touch {target}" in approval["arguments"]
    events = reader.events
    assert events[: len(waiting)] == waiting
    assert [e["sequence_number"] for e in events] == list(range(len(events)))
    (call,) = _done_items(events, "mcp_call")
    assert call["status"] == "completed" and f"touch {target}" in call["arguments"]
    assert events[-1]["type"] == "response.completed"
    output = [item["type"] for item in events[-1]["response"]["output"]]
    assert output[:2] == ["mcp_call", "mcp_approval_request"], output
    # The gated engine reports the command and runs nothing.
    assert not target.exists()
    print(json.dumps({"events": len(events), "output": output}))

    # What the engine said, in the stream and on the approval; the items keep a part of it.
    said = call["crew"]
    assert said["status"] == "completed", said
    assert said["input"]["command"] == f"touch {target}" and said["input_truncated"] is False
    assert approval["crew"]["tool_call_id"] == said["tool_call_id"] == row["crew"]["tool_call_id"]
    assert approval["crew"]["options"] == row["crew"]["options"] != []
    assert {option["kind"] for option in row["crew"]["options"]} >= {"allow_once"}
    assert row["crew"]["chat"] == chat
    assert events[-1]["response"]["crew"] == {"stop_reason": "end_turn", "message_ids": []}
    (kept,) = [i for i in items if i["type"] == "mcp_call" and i["crew"]["tool_call_id"]]
    names = ("tool_call_id", "kind", "status")
    assert {k: v for k, v in kept["crew"].items() if k != "ts" and v is not None} == {
        name: said[name] for name in names
    }
    print(
        json.dumps({"call": said, "approval": row["crew"], "end": events[-1]["response"]["crew"]})
    )
