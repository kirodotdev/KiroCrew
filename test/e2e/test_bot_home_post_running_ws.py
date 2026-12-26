"""A Bot home channel post's turn reaches the owner's dashboard socket as running, on a real gateway.

One gateway (``e2e.test_gateway_boot_matrix._booted``, the packaged fake ACP backend as
its engine, bound to loopback, bot messaging on by default) runs the seeded Bot. The
owner opens the Bot's home channel and posts in it through the Crew API, as the Bot
page does. The post starts a turn in the Bot's own chat; its text holds the fake
backend's stream (``[[SLOW_HOLD:<token>]]``) until the test releases it, so the turn
is in flight for as long as the test needs, and nothing but the turn's own start can
publish it. The owner's dashboard socket declares the slot list capabilities a
current tab declares (``slot_patch`` and ``slot_diff.1``) and records every frame.

What it checks: while the turn is held, the socket has been sent a slot list
(``slots`` or ``slots_diff``) whose row for the Bot's chat reads ``running: true``;
once released, the turn ends.

Gated like the other real-gateway modules (``docs/ci/e2e-gate.md``): ``KIROCREW_E2E``
lifts the skip, and the module runs with ``-n0``.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.parse
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from e2e.crew_api_contract_gateway import Gateway
from e2e.test_crew_api_chat_events import _backend_on_this_interpreter
from e2e.test_crew_api_chat_list_events import _json, _owner
from e2e.test_gateway_boot_matrix import _booted

from kiro_crew.dashboard.websocket_hub import SLOT_DIFF_CAPABILITY
from kiro_crew.testing.fake_acp_backend import SLOW_HOLD_DIR_ENV, slow_hold_path
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(
    not os.environ.get("KIROCREW_E2E"),
    reason="Boots a real gateway. Set KIROCREW_E2E=1 to run.",
)

#: How long the held turn is watched for a running row before the test fails.
_RUNNING_WAIT_SECS = 10.0


@pytest.fixture(scope="module")
def hold_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("home-post-hold")


@pytest.fixture(scope="module")
def gateway(hold_dir: Path) -> Iterator[Gateway]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(SLOW_HOLD_DIR_ENV, str(hold_dir))
        with _booted("minimal", _backend_on_this_interpreter) as (handle, client):
            served = Gateway(handle)
            served.cookie_client = client  # type: ignore[attr-defined]
            yield served


def _until(what: str, read: Any, timeout: float = FALLBACK_TIMEOUT_SECS) -> Any:
    """Poll *read* until it answers something truthy; fail naming *what*."""
    deadline = time.monotonic() + timeout
    while True:
        got = read()
        if got:
            return got
        assert time.monotonic() < deadline, f"{what} never happened: {got!r}"
        time.sleep(0.2)  # flake-ok: polls a server route


def _bot_messaging_ready(gateway: Gateway) -> bool:
    reply = _owner(gateway, "GET", "/v1/crew/bot-messaging/status")
    return reply.status == 200 and json.loads(reply.body).get("connected") is True


def _rows(frame: dict[str, Any]) -> list[dict[str, Any]]:
    """The slot rows a ``slots`` or ``slots_diff`` frame carries."""
    if frame.get("type") == "slots":
        return list(frame.get("data") or [])
    if frame.get("type") == "slots_diff":
        return [r["row"] for r in (frame.get("data") or {}).get("rows") or []]
    return []


def _bot_chat_rows(frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every row of a Bot's own chat (``member-<slug>``) the slot lists carried, in order."""
    return [
        row
        for frame in frames
        for row in _rows(frame)
        if str(row.get("key", "")).startswith("member-")
    ]


def _turn_ended(frame: dict[str, Any]) -> bool:
    return frame.get("type") == "chat.turn.completed" and str(
        (frame.get("data") or {}).get("slot", "")
    ).startswith("member-")


@pytest.mark.asyncio
async def test_a_home_post_s_turn_shows_running_on_the_socket_before_it_ends(
    gateway: Gateway, hold_dir: Path
) -> None:
    await asyncio.to_thread(
        _until, "bot messaging connecting", lambda: _bot_messaging_ready(gateway)
    )
    slug, _name = gateway.owner_bot
    home = _json(
        await asyncio.to_thread(
            _owner,
            gateway,
            "PUT",
            f"/v1/crew/bot-messaging/bots/{urllib.parse.quote(slug, safe='')}/home",
            {},
        ),
        200,
        "PUT bots/{bot}/home",
    )
    conversation = urllib.parse.quote(str(home["id"]))
    frames: list[dict[str, Any]] = []
    ready = asyncio.Event()
    recorder = asyncio.create_task(_record_frames(gateway, frames, ready))
    token = f"home-post-running-{uuid.uuid4().hex}"
    release = Path(slow_hold_path(str(hold_dir), token))
    try:
        await asyncio.wait_for(ready.wait(), FALLBACK_TIMEOUT_SECS)
        await _post_and_see_running(gateway, conversation, frames, release, token)
        deadline = time.monotonic() + FALLBACK_TIMEOUT_SECS
        while not any(_turn_ended(f) for f in frames):
            assert time.monotonic() < deadline, "the Bot's turn end frame never came"
            await asyncio.sleep(0.1)  # flake-ok: polls a frame list another task fills
    finally:
        release.touch()
        recorder.cancel()
        await asyncio.gather(recorder, return_exceptions=True)


async def _post_and_see_running(
    gateway: Gateway, conversation: str, frames: list[dict[str, Any]], release: Path, token: str
) -> None:
    """Post the held prompt, then wait for a slot list after the connect snapshot that
    shows the Bot's chat running; release the turn on every exit."""
    # The connect snapshot came before the post, so it cannot carry this turn.
    snapshot = len(frames)
    assert not any(row.get("running") is True for row in _bot_chat_rows(frames))
    try:
        _json(
            await asyncio.to_thread(
                _owner,
                gateway,
                "POST",
                f"/v1/crew/bot-messaging/conversations/{conversation}/messages",
                {"text": f"[[SLOW_HOLD:{token}]] summarise the open issues"},
            ),
            201,
            "the owner's home post",
        )
        deadline = time.monotonic() + _RUNNING_WAIT_SECS
        while not any(row.get("running") is True for row in _bot_chat_rows(frames[snapshot:])):
            seen = {
                "rows": [(r["key"], r.get("running")) for r in _bot_chat_rows(frames)],
                "frames": [f.get("type") for f in frames],
            }
            assert time.monotonic() < deadline, (
                "no slot list showed the Bot's chat running while its turn was held: "
                f"{json.dumps(seen)}"
            )
            await asyncio.sleep(0.1)  # flake-ok: polls a frame list another task fills
        # Still held: the running row came from the turn's start, not from its end.
        assert not release.exists()
        assert not any(_turn_ended(f) for f in frames)
    finally:
        release.touch()


async def _record_frames(gateway: Gateway, frames: list[dict[str, Any]], ready: asyncio.Event):
    """Every frame of the owner's dashboard socket, opened with a current tab's capabilities.

    *ready* is set once the connect snapshot (the first ``slots`` frame) is recorded.
    """
    import urllib.request

    import aiohttp

    client = gateway.cookie_client  # type: ignore[attr-defined]
    caps = urllib.parse.quote(f"slot_patch,{SLOT_DIFF_CAPABILITY}")
    request = urllib.request.Request(f"http://localhost:{client._port}/api/ws?caps={caps}")
    for handler in client._opener.handlers:
        if isinstance(handler, urllib.request.HTTPCookieProcessor):
            handler.cookiejar.add_cookie_header(request)
    async with aiohttp.ClientSession(headers=dict(request.header_items())) as session:
        async with session.ws_connect(request.full_url) as ws:
            async for message in ws:
                if message.type == aiohttp.WSMsgType.TEXT:
                    frame = json.loads(message.data)
                    frames.append(frame)
                    # Ready once the connect snapshot is in: a post sent before it
                    # could start the turn in time for the snapshot to carry it.
                    if frame.get("type") == "slots":
                        ready.set()
