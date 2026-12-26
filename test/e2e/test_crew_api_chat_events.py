"""A dashboard chat's own event stream against the WebSocket frames, on a real gateway.

One gateway (``e2e.test_gateway_boot_matrix._booted``, the packaged fake ACP backend as
its engine, bound to loopback) runs one scripted turn in a chat whose stream the owner
opened first: a tool call, the agent's plan, then a tool that asks for approval, which
the owner answers through the Owner approval route, then the reply. A second chat takes
a turn with a tool call at the same time. The owner's WebSocket records every frame.

What it checks: the chat's stream reports the same tool calls, plan updates, approval
and turn end as the frames of that chat's slot, in the same order; nothing of the second
chat reaches it; and no line carries a title, a tool's name, input or output, the
plan's text or the reply.

Gated like the other real-gateway modules (``docs/ci/e2e-gate.md``): ``KIROCREW_E2E``
lifts the skip, and the module runs with ``-n0``.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from e2e.crew_api_contract_gateway import Gateway
from e2e.test_crew_api_chat_list_events import _dash, _json, _owner
from e2e.test_gateway_boot_matrix import _booted

import kiro_crew
from kiro_crew import platform_compat
from kiro_crew.testing.harness import fake_acp_backend_launcher
from kiro_crew.testing.scripted_replies import SCRIPT_ENV
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(
    not os.environ.get("KIROCREW_E2E"),
    reason="Boots a real gateway. Set KIROCREW_E2E=1 to run.",
)

_PROMPT = "chat stream scripted turn"
_REPLY = "The lighthouse plan is drafted."
_PLAN_TEXT = "Measure the tower"
_SECRET_INPUT = "keeper-cabin-door"
_TOOLS = [
    {"title": "Read the survey", "kind": "read", "input": {"path": _SECRET_INPUT}},
    {
        "title": "Plan",
        "name": "todo_list",
        "output": {
            "items": [
                {
                    "Json": {
                        "description": "",
                        "tasks": [
                            {"id": "1", "task_description": _PLAN_TEXT, "completed": True},
                            {"id": "2", "task_description": "Paint it", "completed": False},
                        ],
                    }
                }
            ]
        },
    },
    {"title": "Order paint", "kind": "execute", "input": {"command": "order"}, "ask": True},
]


def _backend_on_this_interpreter(directory: Path) -> Path:
    """The fake backend, run by the interpreter running this test, on its ``kiro_crew``.

    The script reader imports ``kiro_crew``, and the gateway starts its agent with a
    ``PATH`` and ``PYTHONPATH`` of its own, on which the backend's ``python3``
    shebang can find an interpreter that cannot import it, or another checkout's
    copy: the script is then ignored. Windows already runs the backend with
    ``sys.executable`` (``fake_acp_backend_launcher``).
    """
    if platform_compat.IS_WINDOWS:
        return fake_acp_backend_launcher(directory)
    src = Path(kiro_crew.__file__).resolve().parent.parent
    wrapper = directory / "kiro-backend"
    wrapper.write_text(
        f"#!/bin/sh\nPYTHONPATH={shlex.quote(str(src))} exec {shlex.quote(sys.executable)} "
        f'{shlex.quote(str(fake_acp_backend_launcher(directory)))} "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o700)
    return wrapper


@pytest.fixture(scope="module")
def gateway(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Gateway]:
    script = tmp_path_factory.mktemp("chat-events-script") / "replies.json"
    script.write_text(
        json.dumps({"replies": [{"when": _PROMPT, "text": _REPLY, "tools": _TOOLS}]}),
        encoding="utf-8",
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(SCRIPT_ENV, str(script))
        with _booted("minimal", _backend_on_this_interpreter) as (handle, client):
            served = Gateway(handle)
            served.cookie_client = client  # type: ignore[attr-defined]
            yield served


def _chat_events(gateway: Gateway, chat: str, since: int | None, wait: int = 0) -> Any:
    cursor = "" if since is None else f"&since={since}"
    return gateway._owner_call("GET", f"/v1/crew/events?chat={chat}{cursor}&limit=1000&wait={wait}")


def _read_until(
    gateway: Gateway, chat: str, done: Callable[[list[dict[str, Any]]], bool]
) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
    cursor = 0
    while not done(seen):
        assert time.monotonic() < deadline, f"the stream never got there: {seen}"
        page = _json(
            _chat_events(gateway, chat, cursor, wait=5),  # flake-ok: a server long poll
            200,
            "GET /v1/crew/events?chat=",
        )
        seen.extend(page["events"])
        cursor = page["latest_seq"]
    return seen


def _has(kind: str) -> Callable[[list[dict[str, Any]]], bool]:
    return lambda lines: any(line["type"] == kind for line in lines)


def _from_frames(frames: list[dict[str, Any]], key: str) -> list[tuple[Any, ...]]:
    """What the frames of slot *key* say, in the stream's terms and order."""
    out: list[tuple[Any, ...]] = []
    called: set[str] = set()
    done: set[str] = set()
    for frame in frames:
        data = frame.get("data")
        if not isinstance(data, dict) or data.get("slot") != key:
            continue
        kind = frame["type"]
        tool = data.get("tool_call_id")
        if kind == "tool_call" and tool and tool not in called:
            called.add(tool)
            out.append(("tool.called", tool))
        elif kind == "tool_result" and data.get("final") is True and tool and tool not in done:
            done.add(tool)
            out.append(("tool.completed", tool))
        elif kind == "todo_update":
            todo = data.get("todo") or {}
            out.append(("plan.updated", todo.get("completed", 0), todo.get("total", 0)))
        elif kind == "approval_resolved":
            out.append(("approval.decided",))
        elif kind == "chat.turn.completed":
            out.append(("turn.completed", data.get("result")))
    return out


def _from_events(lines: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    out: list[tuple[Any, ...]] = []
    for line in lines:
        kind, data = line["type"], line["data"]
        if kind in ("tool.called", "tool.completed"):
            out.append((kind, data["tool_call_id"]))
        elif kind == "plan.updated":
            out.append((kind, data["completed"], data["total"]))
        elif kind == "approval.decided":
            out.append((kind,))
        elif kind == "turn.completed":
            out.append((kind, data["result"]))
    return out


@pytest.mark.asyncio
async def test_one_scripted_turn_matches_its_frames_in_order_and_nothing_else(
    gateway: Gateway,
) -> None:
    frames: list[dict[str, Any]] = []
    ready = asyncio.Event()
    recorder = asyncio.create_task(_record_frames_all(gateway, frames, ready))
    await asyncio.wait_for(ready.wait(), FALLBACK_TIMEOUT_SECS)
    try:
        before = await asyncio.to_thread(_listed, gateway)
        key = (await asyncio.to_thread(_dash, gateway, "POST", "/api/chat/slots", {}))["key"]
        [mine] = (await asyncio.to_thread(_listed, gateway)) - before
        other = (await asyncio.to_thread(_dash, gateway, "POST", "/api/chat/slots", {}))["key"]
        [theirs] = (await asyncio.to_thread(_listed, gateway)) - before - {mine}
        # Both streams start empty on their first open, before either turn.
        for chat in (mine, theirs):
            page = _json(await asyncio.to_thread(_chat_events, gateway, chat, None), 200, "open")
            assert page["latest_seq"] == 0, page
        await asyncio.to_thread(
            _dash, gateway, "POST", "/api/chat?ws=1", {"slot": key, "message": _PROMPT}
        )
        await asyncio.to_thread(
            _dash, gateway, "POST", "/api/chat?ws=1", {"slot": other, "message": "[[TOOL]] hi"}
        )
        lines = await asyncio.to_thread(_read_until, gateway, mine, _has("approval.requested"))
        [requested] = [line for line in lines if line["type"] == "approval.requested"]
        approval = requested["data"]["approval_id"]
        _json(
            await asyncio.to_thread(
                _owner,
                gateway,
                "POST",
                f"/v1/crew/owner/approvals/{approval}/decision",
                {"decision": "allow"},
            ),
            200,
            "the owner's answer",
        )
        lines = await asyncio.to_thread(_read_until, gateway, mine, _has("turn.completed"))
        their_lines = await asyncio.to_thread(_read_until, gateway, theirs, _has("turn.completed"))
        deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
        while not any(
            f["type"] == "chat.turn.completed" and (f.get("data") or {}).get("slot") == key
            for f in frames
        ):
            assert time.monotonic() < deadline, "the chat's turn end frame never came"
            await asyncio.sleep(0.1)  # flake-ok: polls a frame list another task fills
    finally:
        recorder.cancel()
        await asyncio.gather(recorder, return_exceptions=True)

    types = [line["type"] for line in lines]
    assert types[0] == "turn.started" and types[-1] == "turn.completed", types
    assert types.index("approval.requested") < types.index("approval.decided")
    assert types[-2] == "message.created", types
    turns = {line["data"]["turn"] for line in lines if "turn" in line["data"]}
    assert len(turns) == 1, turns
    # The same facts, in the frames' order.
    assert _from_events(lines) == _from_frames(frames, key), (lines, frames)
    assert [kind for kind, *_ in _from_events(lines)].count("tool.called") == 3
    # Nothing of the other chat: its tool call ids are its own.
    their_tools = {
        line["data"]["tool_call_id"] for line in their_lines if "tool_call_id" in line["data"]
    }
    my_tools = {line["data"]["tool_call_id"] for line in lines if "tool_call_id" in line["data"]}
    assert their_tools and not their_tools & my_tools
    text = json.dumps(lines + their_lines)
    for words in (_PROMPT, _REPLY, _PLAN_TEXT, _SECRET_INPUT, "Read the survey", "Order paint"):
        assert words not in text, words
    print(json.dumps({"events": [(line["type"], line["data"]) for line in lines]}))


def _listed(gateway: Gateway) -> set[str]:
    body = _json(_owner(gateway, "GET", "/v1/crew/chats"), 200, "GET /v1/crew/chats")
    return {row["id"] for row in body["data"]}


async def _record_frames_all(gateway: Gateway, frames: list[dict[str, Any]], ready: asyncio.Event):
    """Every frame of the owner's dashboard socket."""
    import urllib.request

    import aiohttp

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
                    frames.append(json.loads(message.data))
