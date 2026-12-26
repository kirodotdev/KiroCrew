"""A fake WeCom AI-bot long connection on loopback, plus a media host.

It answers ``aibot_subscribe`` (bot ``BOT_ID`` with ``SECRET`` only), pings, the
send and reply frames and the three upload frames, recording every frame.
:meth:`FakeWeCom.callback` pushes a message callback and returns its req_id;
:meth:`FakeWeCom.kick` tells the connection another one took the bot over.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import uuid
from typing import Any

from aiohttp import WSMsgType, web

from kiro_crew.testing.wait import await_until

BOT_ID = "aib-test"
SECRET = "wecom-test-secret"


def encrypt_media(plain: bytes) -> tuple[bytes, str]:
    """WeCom's media encryption: AES-256-CBC, IV = key[:16], 32-byte PKCS#7; the
    aeskey as base64 without padding, as WeCom sends it."""
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    # A key from the bytes themselves: the same input gives the same frames every run.
    key = hashlib.sha256(plain).digest()
    padder = padding.PKCS7(256).padder()
    padded = padder.update(plain) + padder.finalize()
    # The fake encrypts with the SAME construction the platform uses, or it would
    # not be testing the protocol the server receives.
    # nosemgrep: python.cryptography.security.mode-without-authentication.crypto-mode-without-authentication  # noqa: E501
    enc = Cipher(algorithms.AES(key), modes.CBC(key[:16])).encryptor()
    return enc.update(padded) + enc.finalize(), base64.b64encode(key).decode().rstrip("=")


class FakeWeCom:
    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []
        self.media: dict[str, bytes] = {}
        #: Each media name fetched, in order.
        self.media_gets: list[str] = []
        #: While cleared, a media request waits: a slow download, held open.
        self.media_open = asyncio.Event()
        self.media_open.set()
        #: Media names whose request is held open for good: a download that hangs.
        self.media_hang: set[str] = set()
        self._unhang = asyncio.Event()
        #: When each media request arrived (loop time), by name.
        self.media_at: dict[str, float] = {}
        self.ws: web.WebSocketResponse | None = None
        self.subscribed = asyncio.Event()
        #: How many connections subscribed, over the fake's life.
        self.subscribes = 0
        #: cmd -> errcode the fake answers it with.
        self.refuse: dict[str, int] = {}
        #: While set, every new connection is refused, as an outage would.
        self.down = False
        #: The (bot id, secret) pairs a subscribe is accepted for.
        self.accept = {(BOT_ID, SECRET)}
        #: While cleared, a subscribe is never answered: the socket is closed instead.
        self.ack_subscribe = True
        #: While set, a subscribe is neither answered nor closed.
        self.hang = False
        self._runner: web.AppRunner | None = None
        self.port = 0

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/ws"

    def media_url(self, name: str) -> str:
        return f"http://127.0.0.1:{self.port}/media/{name}"

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/ws", self._socket)
        app.router.add_get("/media/{name}", self._media)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]

    async def stop(self) -> None:
        self._unhang.set()
        if self.ws is not None:
            await self.ws.close()
        if self._runner is not None:
            await self._runner.cleanup()

    def sent(self, cmd: str) -> list[dict[str, Any]]:
        return [f for f in self.frames if f.get("cmd") == cmd]

    async def _media(self, request: web.Request) -> web.Response:
        name = request.match_info["name"]
        self.media_gets.append(name)
        self.media_at[name] = asyncio.get_running_loop().time()
        if name in self.media_hang:
            await self._unhang.wait()
        await self.media_open.wait()
        if name not in self.media:
            # WeCom's link lives about 5 minutes; a dead one is refused.
            return web.Response(status=403)
        return web.Response(body=self.media[name])

    async def _ack(
        self, ws: web.WebSocketResponse, req_id: str, errcode: int = 0, body: Any = None
    ) -> None:
        frame: dict[str, Any] = {
            "headers": {"req_id": req_id},
            "errcode": errcode,
            "errmsg": "ok" if not errcode else "refused",
        }
        if body is not None:
            frame["body"] = body
        await ws.send_json(frame)

    async def _socket(self, request: web.Request) -> web.StreamResponse:
        if self.down:
            return web.Response(status=503)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                break
            frame = json.loads(msg.data)
            self.frames.append(frame)
            cmd, rid = frame.get("cmd"), frame["headers"]["req_id"]
            body = frame.get("body") or {}
            if cmd == "aibot_subscribe" and not self.ack_subscribe:
                break
            if cmd == "aibot_subscribe" and self.hang:
                continue
            if cmd == "aibot_subscribe":
                ok = (body.get("bot_id"), body.get("secret")) in self.accept
                await self._ack(ws, rid, 0 if ok else 40058)
                if not ok:
                    break  # WeCom closes a socket whose subscribe it refused
                self.ws = ws
                self.subscribes += 1
                self.subscribed.set()
            elif cmd in self.refuse:
                await self._ack(ws, rid, self.refuse[cmd])
            elif cmd == "aibot_upload_media_init":
                await self._ack(ws, rid, body={"upload_id": "up-1"})
            elif cmd == "aibot_upload_media_finish":
                await self._ack(ws, rid, body={"media_id": "media-1"})
            else:
                await self._ack(ws, rid)
        if self.ws is ws:
            self.ws = None
            self.subscribed.clear()
        return ws

    async def callback(self, body: dict[str, Any]) -> str:
        await await_until(self.subscribed, what="the client subscribed")
        assert self.ws is not None
        rid = uuid.uuid4().hex[:16]
        await self.ws.send_json(
            {"cmd": "aibot_msg_callback", "headers": {"req_id": rid}, "body": body}
        )
        return rid

    async def kick(self) -> None:
        """WeCom's word that another connection took this bot over."""
        await await_until(self.subscribed, what="the client subscribed")
        assert self.ws is not None
        await self.ws.send_json(
            {
                "cmd": "aibot_event_callback",
                "headers": {"req_id": "kick"},
                "body": {"event": {"eventtype": "disconnected_event"}},
            }
        )

    async def drop(self) -> None:
        """Close the connection as a network break would."""
        await await_until(self.subscribed, what="the client subscribed")
        assert self.ws is not None
        await self.ws.close()


def text_body(msgid: str, text: str, user: str = "alice", **over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "msgid": msgid,
        "aibotid": BOT_ID,
        "chattype": "single",
        "from": {"userid": user},
        "msgtype": "text",
        "text": {"content": text},
    }
    body.update(over)
    return body
