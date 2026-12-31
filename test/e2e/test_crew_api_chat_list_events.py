"""The chat list's events against the WebSocket frames, on a real gateway.

One gateway (``e2e.test_gateway_boot_matrix._booted``, the packaged fake ACP backend as
its engine, bound to loopback) runs one scripted chat: it opens, takes one turn, regenerates its reply, is
renamed and closes, beside an incognito chat that takes a turn too. The owner's
WebSocket records every ``slots``, ``chat.turn.completed`` and ``chat_done`` frame; the owner and
an app holding ``chats:list`` read the instance stream of ``GET /v1/crew/events``.

What it checks: the events and the frames report the same open, the same close, the
same turn starts (the first turn and its regenerated rerun) and the same statuses in
the same order (each side coalesces, so one may skip a status the other shows, never
reorder them); the app's stream holds
exactly the owner's lines for the chat it may list and nothing of the incognito chat;
and no line carries the chat's title or message text.

Gated like the other real-gateway modules (``docs/ci/e2e-gate.md``): ``KIROCREW_E2E``
lifts the skip, and the module runs with ``-n0``.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from e2e.crew_api_contract_gateway import Gateway
from e2e.test_gateway_boot_matrix import _booted

from kiro_crew.dashboard import crew_api_chat_rows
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

_TITLE = "Quarterly plan for the lighthouse"
_MESSAGE = "please say hello once"
_CHAT_TYPES = ("chat.created", "chat.updated", "chat.closed", "chat.turn.started")


@pytest.fixture(scope="module")
def hold_dir(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    holds = tmp_path_factory.mktemp("chat-list-event-holds")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(SLOW_HOLD_DIR_ENV, str(holds))
        yield holds


@pytest.fixture(scope="module")
def gateway(hold_dir: Path) -> Iterator[Gateway]:
    with _booted("minimal") as (handle, client):
        served = Gateway(handle)
        served.cookie_client = client  # type: ignore[attr-defined]
        yield served


def _json(reply: Any, status: int, what: str) -> Any:
    assert reply.status == status, f"{what} answered {reply.status}: {reply.body[:300]!r}"
    return json.loads(reply.body) if reply.body else None


def _owner(gateway: Gateway, method: str, target: str, payload: Any = None) -> Any:
    return gateway._owner_call(method, target, payload)


def _app_token(gateway: Gateway) -> str:
    request_id, redeem = gateway._ask("chat-list-events-e2e", "chats:list")
    _json(
        _owner(
            gateway,
            "POST",
            f"/v1/crew/owner/grant-requests/{request_id}/decision",
            {"decision": "approve", "scopes": ["chats:list"]},
        ),
        200,
        "the owner's approval",
    )
    return redeem()


def _events(gateway: Gateway, token: str, since: int, wait: int = 0) -> dict[str, Any]:
    reply = gateway._http(
        "GET",
        f"/v1/crew/events?since={since}&limit=1000&wait={wait}",
        headers={"Authorization": f"Bearer {token}"},
    )
    return _json(reply, 200, "GET /v1/crew/events")


def _latest(gateway: Gateway, token: str) -> int:
    reply = gateway._http(
        "GET", "/v1/crew/events?limit=0", headers={"Authorization": f"Bearer {token}"}
    )
    return int(_json(reply, 200, "GET /v1/crew/events limit 0")["latest_seq"])


def _read_until(
    gateway: Gateway, token: str, since: int, done: Callable[[list[dict[str, Any]]], bool]
) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
    cursor = since
    while not done(seen):
        assert time.monotonic() < deadline, f"the stream never got there: {seen}"
        page = _events(
            gateway, token, cursor, wait=5
        )  # flake-ok: a server long poll, ends on the next event
        seen.extend(page["events"])
        cursor = page["latest_seq"]
    return seen


def _dash(gateway: Gateway, method: str, path: str, payload: Any = None) -> Any:
    """One dashboard request with the owner's session cookie, as the dashboard sends it."""
    import urllib.error
    import urllib.request

    client = gateway.cookie_client  # type: ignore[attr-defined]
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(
        f"http://localhost:{client._port}{path}", data=data, method=method
    )
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with client._opener.open(request, timeout=FALLBACK_TIMEOUT_SECS) as answer:
            body = answer.read()
    except urllib.error.HTTPError as exc:
        raise AssertionError(f"{method} {path} answered {exc.code}: {exc.read()[:300]!r}")
    return json.loads(body) if body else None


def _listed_ids(gateway: Gateway) -> set[str]:
    body = _json(_owner(gateway, "GET", "/v1/crew/chats"), 200, "GET /v1/crew/chats")
    return {row["id"] for row in body["data"]}


def _status(row: dict[str, Any]) -> str:
    """The status ``GET /v1/crew/chats`` gives the sidebar row *row*."""
    return crew_api_chat_rows._status(row)


async def _record_frames(gateway: Gateway, frames: list[dict[str, Any]], ready: asyncio.Event):
    import urllib.request

    import aiohttp

    # The dashboard's own socket takes the session cookie, as a browser tab does.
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
                    if frame.get("type") in ("slots", "chat.turn.completed", "chat_done"):
                        frames.append(frame)


def _deduped(values: list[str]) -> list[str]:
    out: list[str] = []
    for value in values:
        if not out or out[-1] != value:
            out.append(value)
    return out


def _is_subsequence(short: list[str], long: list[str]) -> bool:
    it = iter(long)
    return all(any(item == other for other in it) for item in short)


@pytest.mark.asyncio
async def test_the_events_and_the_frames_tell_one_chats_story_in_one_order(
    gateway: Gateway,
    hold_dir: Path,
) -> None:
    app = await asyncio.to_thread(_app_token, gateway)
    owner = gateway.owner_credential
    frames: list[dict[str, Any]] = []
    ready = asyncio.Event()
    recorder = asyncio.create_task(_record_frames(gateway, frames, ready))
    await asyncio.wait_for(ready.wait(), FALLBACK_TIMEOUT_SECS)
    try:
        owner_start = await asyncio.to_thread(_latest, gateway, owner)
        app_start = await asyncio.to_thread(_latest, gateway, app)
        before = await asyncio.to_thread(_listed_ids, gateway)

        made = await asyncio.to_thread(
            _dash, gateway, "POST", "/api/chat/slots", {"agent": "default"}
        )
        key = made["key"]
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

        # Observe the idle row on both channels before a turn can replace it.
        def created(lines: list[dict[str, Any]]) -> bool:
            return any(
                line["type"] == "chat.created" and line["data"]["chat"] == chat for line in lines
            )

        await asyncio.to_thread(_read_until, gateway, owner, owner_start, created)
        deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
        while not any(
            f["type"] == "slots" and any(row.get("key") == key for row in f["data"]) for f in frames
        ):
            assert time.monotonic() < deadline, "the sidebar never showed the idle chat"
            await asyncio.sleep(0.1)  # flake-ok: polls a frame list another task fills

        release = Path(slow_hold_path(str(hold_dir), "chat-list-events"))
        try:
            for slot in (key, hidden):
                message = _MESSAGE
                if slot == key:
                    message = f"{slow_hold_trigger('chat-list-events')}\n{message}"
                await asyncio.to_thread(
                    _dash, gateway, "POST", "/api/chat?ws=1", {"slot": slot, "message": message}
                )

            # The backend cannot finish and fold away running until it is recorded.
            def running(lines: list[dict[str, Any]]) -> bool:
                return any(
                    line["type"] == "chat.updated"
                    and line["data"]["chat"] == chat
                    and "status" in line["data"]["changed"]
                    and line["data"]["status"] == "running"
                    for line in lines
                )

            await asyncio.to_thread(_read_until, gateway, owner, owner_start, running)
        finally:
            release.touch()

        def turned(lines: list[dict[str, Any]]) -> bool:
            return any(
                line["type"] == "chat.turn.completed" and line["data"]["chat"] == chat
                for line in lines
            )

        await asyncio.to_thread(_read_until, gateway, owner, owner_start, turned)
        # The turn still holds the chat then, and a regenerate is refused with 409:
        # chat_done says that the chat is free.
        deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
        while not any(f["type"] == "chat_done" and f["data"].get("slot") == key for f in frames):
            assert time.monotonic() < deadline, "the chat_done frame never came"
            await asyncio.sleep(0.05)  # flake-ok: polls a frame list another task fills
        # Regenerate the reply: the turn runs again under the same turn number.
        await asyncio.to_thread(_dash, gateway, "POST", f"/api/chat/slots/{key}/regenerate", {})

        def turned_twice(lines: list[dict[str, Any]]) -> bool:
            ends = [
                line
                for line in lines
                if line["type"] == "chat.turn.completed" and line["data"]["chat"] == chat
            ]
            return len(ends) >= 2

        await asyncio.to_thread(_read_until, gateway, owner, owner_start, turned_twice)
        # Let the incognito chat's turn end too, so its frames are in the record.
        deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
        while not any(
            f["type"] == "chat.turn.completed" and f["data"].get("slot") == hidden for f in frames
        ):
            assert time.monotonic() < deadline, "the incognito chat's turn never ended"
            await asyncio.sleep(0.1)  # flake-ok: polls a frame list another task fills
        rename_start = await asyncio.to_thread(_latest, gateway, owner)
        await asyncio.to_thread(
            _dash, gateway, "PATCH", f"/api/chat/slots/{key}/title", {"title": _TITLE}
        )

        def renamed(lines: list[dict[str, Any]]) -> bool:
            return any(
                line["seq"] > rename_start
                and line["type"] == "chat.updated"
                and line["data"]["chat"] == chat
                and "title" in line["data"]["changed"]
                for line in lines
            )

        # An earlier auto-title must not satisfy this rename's barrier.
        # Closing can replace a rename snapshot that still waits to be written.
        await asyncio.to_thread(_read_until, gateway, owner, owner_start, renamed)
        for slot in (key, hidden):
            await asyncio.to_thread(_dash, gateway, "DELETE", f"/api/chat/slots/{slot}")

        def closed(lines: list[dict[str, Any]]) -> bool:
            return any(
                line["type"] == "chat.closed" and line["data"]["chat"] == chat for line in lines
            )

        lines = await asyncio.to_thread(_read_until, gateway, owner, owner_start, closed)
        app_lines = await asyncio.to_thread(_read_until, gateway, app, app_start, closed)
        # The close's event can reach the stream before its slots frame reaches the
        # socket (the frame waits for the broadcast window): wait for that frame too.
        deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS

        def removed() -> bool:
            last = [f for f in frames if f["type"] == "slots"]
            return bool(last) and all(row.get("key") != key for row in last[-1]["data"])

        while not removed():
            assert time.monotonic() < deadline, "the sidebar never dropped the closed chat"
            await asyncio.sleep(0.1)  # flake-ok: polls a frame list another task fills
    finally:
        recorder.cancel()
        await asyncio.gather(recorder, return_exceptions=True)

    mine = [line for line in lines if line["data"].get("chat") == chat]
    kinds = [line["type"] for line in mine if line["type"] in _CHAT_TYPES]

    # What the frames say about the same chat.
    rows = [
        next((row for row in frame["data"] if row.get("key") == key), None)
        for frame in frames
        if frame["type"] == "slots"
    ]
    present = [row is not None for row in rows]
    assert True in present and present[-1] is False, "the frames never showed the chat open"
    frame_statuses = _deduped([_status(row) for row in rows if row is not None])
    frame_turns = [
        f for f in frames if f["type"] == "chat.turn.completed" and f["data"]["slot"] == key
    ]

    # One open first, one close last, one turn start, as the frames have them.
    assert kinds[0] == "chat.created" and kinds[-1] == "chat.closed", kinds
    assert kinds.count("chat.created") == kinds.count("chat.closed") == 1, kinds
    # The first turn and its regenerated rerun: two starts, two ends, in pairs.
    assert kinds.count("chat.turn.started") == len(frame_turns) == 2, (kinds, frame_turns)
    starts = [line for line in mine if line["type"] == "chat.turn.started"]
    ends = [line for line in mine if line["type"] == "chat.turn.completed"]
    assert len(ends) == 2
    for started, ended in zip(starts, ends):
        assert started["data"]["turn"] == ended["data"]["turn"]
        assert mine.index(started) < mine.index(ended)
    assert mine.index(ends[0]) < mine.index(starts[1])
    started, ended = starts[0], ends[0]

    # The statuses, in the frames' order.
    event_statuses = _deduped(
        [
            line["data"]["status"]
            for line in mine
            if line["type"] == "chat.created"
            or (line["type"] == "chat.updated" and "status" in line["data"]["changed"])
        ]
    )
    # Both sides coalesce: the sidebar's frames inside a broadcast window, the events
    # behind a pending write, and a patch-only edit is compared without a frame. So
    # one side may skip a status the other shows, never reorder them.
    assert _is_subsequence(event_statuses, frame_statuses) or _is_subsequence(
        frame_statuses, event_statuses
    ), (event_statuses, frame_statuses)
    assert event_statuses[0] == frame_statuses[0]
    assert "running" in event_statuses, event_statuses
    assert any(
        line["type"] == "chat.updated" and "title" in line["data"]["changed"] for line in mine
    )

    # The app's stream: the same lines for the chat, nothing else of the chat list.
    app_chat = [line for line in app_lines if line["type"] in (*_CHAT_TYPES, "chat.turn.completed")]
    assert {line["data"]["chat"] for line in app_chat} <= {chat} | before
    assert [(line["type"], line["data"]) for line in app_chat if line["data"]["chat"] == chat] == [
        (line["type"], line["data"]) for line in mine
    ]
    text = json.dumps(lines + app_lines)
    assert _TITLE not in text and _MESSAGE not in text and hidden not in text

    # Events per turn, for the PR body: every line of the chat from its turn's start
    # to its turn's end, both included.
    per_turn = mine.index(ended) - mine.index(started) + 1
    print(
        json.dumps(
            {
                "chat_lines": [(line["type"], line["data"].get("changed")) for line in mine],
                "lines_from_turn_start_to_end": per_turn,
                "turn_numbers": [line["data"]["turn"] for line in starts],
                "frame_statuses": frame_statuses,
                "event_statuses": event_statuses,
                "slots_frames": len(rows),
            }
        )
    )
