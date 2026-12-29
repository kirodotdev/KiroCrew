"""file_send's channel leg delivers into a direct chat that has no mirror binding.

A channel-born chat records its conversation as the session's origin on every
inbound turn. Its mirror row is a separate record, and ``!unlink`` removes it for
good: the automatic bind declines while the chat's ``mirror_opt_out`` flag is set.
The destination oracle keeps the mirror authoritative whenever one exists and
falls back to the origin only when there is none and the key names one peer, so a
1:1 chat still gets the files its own session sends.

These run the real send ladder; only channel-scope governance and the
restricted-session ceiling are stubbed.
"""

from __future__ import annotations

import dataclasses
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers.files import api_channel_upload_file
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.messaging.link import ChannelLink
from kiro_crew.mirror_admission import sign_mirror_admission

DIRECT_KEY = "discord:kirocrew:direct:42"
THREAD_KEY = "discord:kirocrew:thread:777"
DM = "900"
TELEGRAM_DM = "555"


class _Sessions:
    """The two reads the oracle makes for *key*: its mirror row and its origin."""

    def __init__(
        self, key: str, *, origin: ChannelLink | None, mirror: ChannelLink | None = None
    ) -> None:
        self._key = key
        self._origin = origin
        self._mirror = mirror

    def get_origin_link(self, key: str) -> ChannelLink | None:
        return self._origin if key == self._key else None

    def get_mirror_link(self, key: str) -> ChannelLink | None:
        return self._mirror if key == self._key else None


class _Transport:
    """A document-capable transport whose roster admits only *allowed* conversations."""

    capabilities = type("Caps", (), {"supports_proactive_send": True})()

    def __init__(self, allowed: set[str]) -> None:
        self._allowed = allowed
        self.send_document = AsyncMock(return_value="m1")

    def may_send_to(self, conversation_id: str, thread_id: Any = None, **_: Any) -> bool:
        return conversation_id in self._allowed


@pytest.fixture
def outbox_file(tmp_path):
    outbox = tmp_path / "outbox"
    outbox.mkdir()
    f = outbox / "report.md"
    f.write_text("# weekly numbers\n", encoding="utf-8")
    return f


async def _upload(
    tmp_path, outbox_file, key: str, sessions: _Sessions, transports: dict[str, _Transport]
) -> dict:
    state = MagicMock(spec=DashboardState)
    state.sessions = sessions
    state.get_channel_transport = transports.get
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/channel/upload-file", api_channel_upload_file)
    with (
        patch(
            "kiro_crew.platform.governance_profiles.vet_and_audit",
            lambda *a, **k: type("D", (), {"permitted": True})(),
        ),
        patch(
            "kiro_crew.messaging.upload_gate.uploads_restricted",
            new=AsyncMock(return_value=False),
        ),
        patch("kiro_crew.config.loader.outbox_dir", return_value=outbox_file.parent),
        patch("kiro_crew.config.loader.workspace_root", return_value=tmp_path),
    ):
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/channel/upload-file",
                json={"file_path": str(outbox_file), "filename": "report.md"},
                headers={"X-Session-Key": key},
            )
            assert resp.status == 200
            return await resp.json()


def _signed(key: str, link: ChannelLink) -> ChannelLink:
    """A mirror row as the gateway writes it when a link is authorized."""
    return dataclasses.replace(link, admission=sign_mirror_admission(key, link))


@pytest.mark.asyncio
async def test_a_direct_chat_with_no_mirror_gets_the_file_in_its_own_conversation(
    tmp_path, outbox_file
) -> None:
    """The ``!unlink`` state: the chat is the session's origin, and no mirror row exists."""
    discord = _Transport(allowed={DM})
    sessions = _Sessions(DIRECT_KEY, origin=ChannelLink("discord", channel_id=DM))

    body = await _upload(tmp_path, outbox_file, DIRECT_KEY, sessions, {"discord": discord})

    assert body == {"ok": True, "delivered": True, "channel_type": "discord"}
    discord.send_document.assert_awaited_once()
    assert discord.send_document.call_args.args[0] == DM


@pytest.mark.asyncio
async def test_the_origin_conversation_still_needs_the_recipient_on_the_roster(
    tmp_path, outbox_file
) -> None:
    """The origin is a destination, not a bypass: the ladder's roster check still decides."""
    discord = _Transport(allowed=set())
    sessions = _Sessions(DIRECT_KEY, origin=ChannelLink("discord", channel_id=DM))

    body = await _upload(tmp_path, outbox_file, DIRECT_KEY, sessions, {"discord": discord})

    assert body.get("skipped") == "no_channel_destination"
    discord.send_document.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_mirror_relinked_elsewhere_wins_over_the_origin(tmp_path, outbox_file) -> None:
    """A dashboard re-link pointed the mirror away from the born-in chat: files follow it."""
    discord = _Transport(allowed={DM})
    telegram = _Transport(allowed={TELEGRAM_DM})
    mirror = _signed(DIRECT_KEY, ChannelLink("telegram", channel_id=TELEGRAM_DM))
    sessions = _Sessions(DIRECT_KEY, origin=ChannelLink("discord", channel_id=DM), mirror=mirror)

    body = await _upload(
        tmp_path, outbox_file, DIRECT_KEY, sessions, {"discord": discord, "telegram": telegram}
    )

    assert body == {"ok": True, "delivered": True, "channel_type": "telegram"}
    assert telegram.send_document.call_args.args[0] == TELEGRAM_DM
    discord.send_document.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_refused_mirror_is_not_retried_as_the_origin(tmp_path, outbox_file) -> None:
    """A mirror the ladder refuses is a refusal: the origin is not a second chance."""
    discord = _Transport(allowed={DM})
    telegram = _Transport(allowed=set())
    mirror = _signed(DIRECT_KEY, ChannelLink("telegram", channel_id=TELEGRAM_DM))
    sessions = _Sessions(DIRECT_KEY, origin=ChannelLink("discord", channel_id=DM), mirror=mirror)

    body = await _upload(
        tmp_path, outbox_file, DIRECT_KEY, sessions, {"discord": discord, "telegram": telegram}
    )

    assert body.get("skipped") == "no_channel_destination"
    discord.send_document.assert_not_awaited()
    telegram.send_document.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_room_with_no_mirror_gets_no_file_from_its_origin(tmp_path, outbox_file) -> None:
    """A thread that unlinked opted a whole room out: its origin is not a destination."""
    discord = _Transport(allowed={"777"})
    sessions = _Sessions(THREAD_KEY, origin=ChannelLink("discord", channel_id="777"))

    body = await _upload(tmp_path, outbox_file, THREAD_KEY, sessions, {"discord": discord})

    assert body.get("skipped") == "no_channel_destination"
    discord.send_document.assert_not_awaited()
