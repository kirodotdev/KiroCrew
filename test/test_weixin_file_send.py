"""``file_send``'s Weixin leg: ``WeixinTransport.send_document`` and its iLink calls.

Driven through the real ``POST /api/channel/upload-file`` handler and the real
destination oracle, whose send-ladder step (``_resolve_mirror_target``) is
stubbed to answer the link and transport under test, with a real
:class:`WeixinTransport` over a real :class:`WeixinClient`. Only the wire is
faked: the client's iLink ``_post`` and its CDN ``upload_cdn_object``. Every
upload is read back through the inbound decoder, so a file the peer could not
decrypt fails here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard import upload_destination
from kiro_crew.dashboard.handlers.files import api_channel_upload_file
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.messaging.link import ChannelLink
from kiro_crew.messaging.outbound_files import OutboundFile
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.weixin.client import (
    EP_GET_UPLOAD_URL,
    EP_SEND_MESSAGE,
    ITEM_FILE,
    ITEM_IMAGE,
    ITEM_TEXT,
    ContextTokenStore,
    WeixinClient,
)
from kiro_crew.weixin.media import decrypt_aes_ecb, media_ref, parse_aes_key
from kiro_crew.weixin.media_upload import UPLOAD_MEDIA_TYPE_FILE, UPLOAD_MEDIA_TYPE_IMAGE
from kiro_crew.weixin.transport import WeixinTransport

PEER = "wxid_peer"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
PDF = b"%PDF-1.4\n%%EOF\n"


class _Wire:
    """The iLink posts and CDN uploads one :class:`WeixinClient` makes."""

    def __init__(self) -> None:
        self.posts: list[tuple[str, dict[str, Any]]] = []
        self.uploads: list[bytes] = []

    async def post(self, endpoint: str, payload: dict[str, Any], *, timeout_ms: int) -> dict:
        self.posts.append((endpoint, payload))
        if endpoint == EP_GET_UPLOAD_URL:
            return {"ret": 0, "upload_param": "up-param"}
        return {"ret": 0}

    async def upload(self, url: str, data: bytes, *, proxy: str | None = None) -> str:
        self.uploads.append(data)
        return "download-param"

    def sent_items(self) -> list[dict[str, Any]]:
        return [p["msg"]["item_list"][0] for e, p in self.posts if e == EP_SEND_MESSAGE]


@pytest.fixture
def wire() -> _Wire:
    return _Wire()


@pytest.fixture
def transport(wire: _Wire, tmp_path: Path) -> WeixinTransport:
    client = WeixinClient(token="t")
    client._post = wire.post  # type: ignore[method-assign]
    client.upload_cdn_object = wire.upload  # type: ignore[method-assign]
    ctx = ContextTokenStore(str(tmp_path / "home"))
    ctx.set("acct", PEER, "ctx-1")
    return WeixinTransport(client, account_id="acct", ctx_store=ctx, allowed_user_ids=[PEER])


@pytest.fixture
def outbox(tmp_path: Path) -> Iterator[Path]:
    box = tmp_path / "outbox"
    box.mkdir()
    (box / "shot.png").write_bytes(PNG)
    (box / "report.pdf").write_bytes(PDF)
    with (
        patch("kiro_crew.config.loader.outbox_dir", return_value=box),
        patch("kiro_crew.config.loader.workspace_root", return_value=tmp_path),
    ):
        yield box


async def _upload(
    transport: WeixinTransport, path: Path, *, description: str = "", filename: str = ""
) -> tuple[int, dict[str, Any]]:
    """POST the endpoint ``file_send`` calls, for a session mirrored to the peer's DM."""
    state = MagicMock(spec=DashboardState)
    state.sessions = MagicMock()
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/channel/upload-file", api_channel_upload_file)
    with patch(
        "kiro_crew.dashboard.chat_runner._resolve_mirror_target",
        return_value=(ChannelLink("weixin", channel_id=PEER), transport),
    ):
        async with TestClient(TestServer(app)) as http:
            resp = await http.post(
                "/api/channel/upload-file",
                json={
                    "file_path": str(path),
                    "filename": filename or path.name,
                    "description": description,
                },
                headers={"X-Session-Key": f"weixin:{PEER}"},
            )
            return resp.status, await resp.json()


def _decrypted(wire: _Wire, item: dict[str, Any], field: str) -> bytes:
    (ciphertext,) = wire.uploads
    _, aes_key = media_ref(item, field)
    return decrypt_aes_ecb(ciphertext, parse_aes_key(aes_key))


@pytest.mark.asyncio
async def test_a_weixin_dm_resolves_to_the_transports_document_verb(
    transport: WeixinTransport,
) -> None:
    state = MagicMock(sessions=MagicMock())
    with patch(
        "kiro_crew.dashboard.chat_runner._resolve_mirror_target",
        return_value=(ChannelLink("weixin", channel_id=PEER), transport),
    ):
        target = await upload_destination.resolve_channel(
            state, f"weixin:{PEER}", persisted_probe=lambda _key: None
        )
    assert isinstance(target, upload_destination.ChannelTarget)
    assert target.deliver == transport.send_document


@pytest.mark.asyncio
async def test_a_pdf_goes_as_one_file_message_then_its_description(
    transport: WeixinTransport, wire: _Wire, outbox: Path
) -> None:
    status, body = await _upload(transport, outbox / "report.pdf", description="weekly numbers")

    assert status == 200 and body == {"ok": True, "delivered": True, "channel_type": "weixin"}
    (ticket,) = [p for e, p in wire.posts if e == EP_GET_UPLOAD_URL]
    assert ticket["media_type"] == UPLOAD_MEDIA_TYPE_FILE and ticket["to_user_id"] == PEER
    file_item, caption = wire.sent_items()
    assert file_item["type"] == ITEM_FILE
    assert file_item["file_item"]["file_name"] == "report.pdf"
    assert file_item["file_item"]["len"] == str(len(PDF))
    assert _decrypted(wire, file_item, "file_item") == PDF
    assert caption == {"type": ITEM_TEXT, "text_item": {"text": "weekly numbers"}}
    # iLink needs the peer's latest context token on every bot message.
    for endpoint, payload in wire.posts:
        if endpoint == EP_SEND_MESSAGE:
            assert payload["msg"]["to_user_id"] == PEER
            assert payload["msg"]["context_token"] == "ctx-1"


@pytest.mark.asyncio
async def test_a_png_goes_as_a_picture(
    transport: WeixinTransport, wire: _Wire, outbox: Path
) -> None:
    status, body = await _upload(transport, outbox / "shot.png")

    assert status == 200 and body["delivered"] is True
    (ticket,) = [p for e, p in wire.posts if e == EP_GET_UPLOAD_URL]
    assert ticket["media_type"] == UPLOAD_MEDIA_TYPE_IMAGE
    (item,) = wire.sent_items()
    assert item["type"] == ITEM_IMAGE
    assert _decrypted(wire, item, "image_item") == PNG


@pytest.mark.asyncio
async def test_a_peer_the_dm_policy_refuses_gets_nothing_uploaded(
    transport: WeixinTransport, wire: _Wire
) -> None:
    document = OutboundFile(path="/x/report.pdf", data=PDF, alt="", mime="application/pdf")
    with pytest.raises(RuntimeError):
        await transport.send_document("wxid_stranger", document)
    assert wire.posts == [] and wire.uploads == []


@pytest.mark.asyncio
async def test_a_credential_in_the_sent_name_is_refused_whatever_filename_says(
    transport: WeixinTransport, wire: _Wire, outbox: Path
) -> None:
    # WeChat shows the file's own basename, so that is the name the verb screens.
    leaky = outbox / (github_classic(seed=144) + ".pdf")
    leaky.write_bytes(PDF)

    status, body = await _upload(transport, leaky, filename="report.pdf")

    assert status == 502 and "delivered" not in body
    assert wire.posts == [] and wire.uploads == []


@pytest.mark.asyncio
async def test_a_file_send_retries_once_without_a_stale_context_token(
    transport: WeixinTransport, wire: _Wire
) -> None:
    """The file message echoes the stored token like a text send does, so a
    stale-token ``-2`` is handled the same way: the same item, once more, no token."""
    real_post = wire.post

    async def post(endpoint: str, payload: dict[str, Any], *, timeout_ms: int) -> dict:
        resp = await real_post(endpoint, payload, timeout_ms=timeout_ms)
        if endpoint == EP_SEND_MESSAGE and len(wire.sent_items()) == 1:
            return {"ret": -2, "errmsg": ""}
        return resp

    transport._client._post = post  # type: ignore[method-assign]
    document = OutboundFile(path="/x/report.pdf", data=PDF, alt="", mime="application/pdf")

    client_id = await transport.send_document(PEER, document, caption="weekly numbers")

    file_sends = [p["msg"] for e, p in wire.posts if e == EP_SEND_MESSAGE][:2]
    assert [m.get("context_token") for m in file_sends] == ["ctx-1", None]
    assert file_sends[0]["item_list"] == file_sends[1]["item_list"]
    assert {m["client_id"] for m in file_sends} == {client_id}
    assert len(wire.uploads) == 1, "the retry resends the message, not the upload"
    (caption,) = [p["msg"] for e, p in wire.posts if e == EP_SEND_MESSAGE][2:]
    assert caption["item_list"][0]["text_item"]["text"] == "weekly numbers"
    assert "context_token" not in caption, "the dead token was dropped before the caption"
