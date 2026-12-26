"""A chat closed and reopened through the Crew API, on a real gateway.

One gateway (``e2e.test_gateway_boot_matrix._booted``, the packaged fake ACP backend as
its engine, bound to loopback). A chat's turn streams and holds; the owner closes the chat
while a reader follows the turn. Then the gateway restarts on the same home, and the chat
is reopened.

What it checks: the reader gets ``response.incomplete`` with status ``cancelled`` and the
stream ends; the chat leaves the chat list, before and after the restart; and the
reopened chat has the same id and its messages.

Gated like the other real-gateway modules (``docs/ci/e2e-gate.md``): ``KIROCREW_E2E``
lifts the skip, and the module runs with ``-n0``.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from e2e.crew_api_contract_gateway import Gateway
from e2e.test_crew_api_chat_list_events import _dash, _json
from e2e.test_crew_api_chat_stream import _Reader, _url
from e2e.test_gateway_boot_matrix import _await_memory_recovery, _booted, _Client

from kiro_crew.testing.fake_acp_backend import SLOW_HOLD_DIR_ENV, slow_hold_trigger
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(
    not os.environ.get("KIROCREW_E2E"),
    reason="Boots a real gateway. Set KIROCREW_E2E=1 to run.",
)

_WORDS = "please stream for a while"


def _served(handle: Any, client: Any) -> Gateway:
    gateway = Gateway(handle)
    gateway.cookie_client = client  # type: ignore[attr-defined]
    return gateway


def _call(gateway: Gateway, method: str, target: str, status: int = 200) -> Any:
    return _json(gateway._owner_call(method, target), status, f"{method} {target}")


async def _followed(session: aiohttp.ClientSession, gateway: Gateway, chat: str) -> _Reader:
    """A reader of the chat's running turn, once the turn has said something."""
    deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
    while True:
        reader = _Reader(session, _url(gateway, chat))
        await asyncio.wait_for(reader.status_ready.wait(), deadline - time.monotonic())
        if reader.status == 200:
            await reader.until(5)
            return reader
        await reader.task
        assert time.monotonic() < deadline, "the turn never started"


async def _close_while_followed(gateway: Gateway, chat: str) -> tuple[dict, list[dict], float]:
    """The answer of a close of *chat* while a reader follows its turn, the reader's
    events, and how long the close took."""
    headers = {"Authorization": f"Bearer {gateway.owner_credential}"}
    async with aiohttp.ClientSession(headers=headers) as session:
        reader = await _followed(session, gateway, chat)
        started = time.monotonic()
        closed = await asyncio.to_thread(_call, gateway, "POST", f"/v1/crew/chats/{chat}/close")
        took = time.monotonic() - started
        await asyncio.wait_for(reader.task, FALLBACK_TIMEOUT_SECS)
    return closed, reader.events, took


def test_a_running_chat_closes_and_reopens_under_its_id_after_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SLOW_HOLD_DIR_ENV, str(tmp_path))
    with _booted("minimal") as (handle, client):
        gateway = _served(handle, client)
        before = gateway._chat_ids()
        new = {"agent": "default"}
        key = _dash(gateway, "POST", "/api/chat/slots", new)["key"]
        (chat,) = gateway._chat_ids() - before
        message = f"{slow_hold_trigger('chat-close')}\n{_WORDS}"
        _dash(gateway, "POST", "/api/chat?ws=1", {"slot": key, "message": message})
        closed, events, took = asyncio.run(_close_while_followed(gateway, chat))
        assert closed["already_closed"] is False
        last = events[-1]
        assert (last["type"], last["response"]["status"]) == ("response.incomplete", "cancelled")
        assert chat not in gateway._chat_ids()

        later = handle.restart()
        client = _Client(later.port, later.token)
        client.diagnostics = later.diagnostics
        _await_memory_recovery(client)
        gateway = _served(later, client)
        assert chat not in gateway._chat_ids()
        assert _call(gateway, "POST", f"/v1/crew/chats/{chat}/close")["already_closed"] is True
        back = _call(gateway, "POST", f"/v1/crew/chats/{chat}/reopen")
        assert (back["id"], back["already_open"]) == (chat, False)
        assert chat in gateway._chat_ids()
        items = _call(gateway, "GET", f"/v1/crew/chats/{chat}/items?order=asc")["data"]
        assert _WORDS in json.dumps(items)
        assert _call(gateway, "POST", f"/v1/crew/chats/{chat}/reopen")["already_open"] is True
        print(json.dumps({"events": len(events), "close_secs": round(took, 2)}))
