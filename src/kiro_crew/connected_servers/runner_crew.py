"""A runner chat's own Kiro Crew, seen from the computer the chat was started on.

The runner runs one small gateway for the chat (``connected_servers.lease_gateway``),
so its sessions, board and memory live there and keep going while this computer is
off. This module is that gateway's other end:

* what the chat says about itself on the frames that start work
  (``contract.FIELD_CREW``): its title, agent, approval mode and YOLO, which the
  dashboard answers through :func:`install`, and its governance files;
* word that an approval mode changed (:func:`approvals_changed`), on which the
  dashboard tells the runners of its chats (``dashboard.runner_approvals``);
* word that the gateway serves (:func:`serving`), on which the dashboard lists the
  chat's sessions (``dashboard.runner_crew_rows``);
* :class:`CrewChannel`, a client leg of the session channel that only carries byte
  streams to that gateway and sign-ins for it, with no conversation on it.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import secrets
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import aiohttp

from kiro_crew.connected_servers import session_host_contract as contract

logger = logging.getLogger(__name__)

_CHUNK = 256 * 1024
#: What may wait for one slow reader on this computer before its stream is closed.
_MAX_WAITING = 16 << 20
TOKEN_SECONDS = 20.0
#: The largest governance file a chat brings along.
_MAX_POLICY_BYTES = 512 * 1024

#: ``about(session_key)``: ``{"title", "agent", "mode", "yolo"}`` of a chat, or ``None``.
About = Callable[[str], Optional[dict[str, Any]]]
#: ``serving(session_key, server_id, lease_id)``: the chat's own Kiro Crew is up.
Serving = Callable[[str, str, str], None]

#: ``keeps(session_key, server_id, lease_id)``: the chat's tools stay on this computer.
Keeps = Callable[[str, str, str], Awaitable[bool]]

#: ``rules(session_key)``: what a Kiro chat's agent may do (``contract.CREW_RULES``).
Rules = Callable[[str], Awaitable[Optional[dict[str, Any]]]]

_about: Optional[About] = None
_serving: Optional[Serving] = None
_keeps: Optional[Keeps] = None
_rules: Optional[Rules] = None
_on_approvals: Optional[Callable[[], None]] = None


def install(
    about_chat: Optional[About],
    on_serving: Optional[Serving],
    keeps: Optional[Keeps] = None,
    rules: Optional[Rules] = None,
) -> None:
    """Let the dashboard answer for its chats and hear of the gateways that serve."""
    global _about, _serving, _keeps, _rules
    _about, _serving, _keeps, _rules = about_chat, on_serving, keeps, rules


def on_approvals_changed(callback: Optional[Callable[[], None]]) -> None:
    """Call ``callback``, on any thread, whenever :func:`approvals_changed` is told."""
    global _on_approvals
    _on_approvals = callback


def approvals_changed() -> None:
    """A chat's Trust or YOLO, or the gateway's, may have changed. Any thread."""
    if _on_approvals is not None:
        _on_approvals()


async def tools_stay_here(session_key: str, server_id: str, lease_id: str) -> bool:
    """Whether the chat has its board, sessions or memory on this computer.

    Its tools then run here: a Kiro Crew on the runner starts empty.
    """
    return await _keeps(session_key, server_id, lease_id) if _keeps is not None else False


def about(session_key: str) -> Optional[dict[str, Any]]:
    """What the chat says about itself; ``None`` leaves its tools on this computer."""
    return _about(session_key) if _about is not None else None


async def agent_rules(session_key: str) -> Optional[dict[str, Any]]:
    """What the chat's agent may do; ``None`` keeps its asks waiting for the person."""
    try:
        return await _rules(session_key) if _rules is not None else None
    except Exception:  # noqa: BLE001 -- the message is sent, and its asks wait
        logger.warning("the rules of a runner chat's agent could not be read", exc_info=True)
        return None


def serving(session_key: str, server_id: str, lease_id: str) -> None:
    if _serving is not None:
        with contextlib.suppress(Exception):
            _serving(session_key, server_id, lease_id)


def policy_files() -> dict[str, Any]:
    """This computer's governance files, so the runner answers to the same ceiling.

    Raises ``OSError`` when one exists and cannot be read: a chat never starts under
    a looser ceiling than the person set.
    """
    from kiro_crew.config.paths import config_dir
    from kiro_crew.connected_servers.lease_gateway import POLICY_FILES, PROFILES_DIR

    home = config_dir()
    out: dict[str, Any] = {}
    for name in POLICY_FILES:
        path = home / name
        if path.is_file():
            out[name] = _read(path)
    profiles = home / PROFILES_DIR
    if profiles.is_dir():
        out[PROFILES_DIR] = {
            path.name: _read(path) for path in sorted(profiles.glob("*.json")) if path.is_file()
        }
    return out


def _read(path: Path) -> str:
    raw = path.read_bytes()
    if len(raw) > _MAX_POLICY_BYTES:
        raise OSError(f"{path.name} is too large to bring to the runner")
    return raw.decode("utf-8")


class LeaseEnded(Exception):
    """The lease is over: its runner folder, and the gateway in it, are gone."""


class LeaseAsleep(Exception):
    """The lease holds no runner now. Its chat's next message brings one back."""


def lease_ref(server_id: str, lease_id: str) -> str:
    """How an instance row names a lease (``Instance.runner_lease``)."""
    return f"{server_id}/{lease_id}"


class CrewChannel:
    """Byte streams to one lease's gateway, over one client leg of its session channel."""

    def __init__(self, ref: str) -> None:
        self.server_id, _, self.lease_id = ref.partition("/")
        self._http: Optional[aiohttp.ClientSession] = None
        self._ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self._reader: Optional["asyncio.Task[None]"] = None
        self._streams: dict[str, asyncio.StreamWriter] = {}
        self._asks: dict[str, "asyncio.Future[str]"] = {}
        #: Set once the leg is gone, for whatever reason.
        self.closed = asyncio.Event()
        self.reason = ""

    async def open(self) -> None:
        """Dial the lease, only while it is on a runner: attaching would resume it.

        Raises :class:`LeaseEnded`, :class:`LeaseAsleep` or ``ConnectionError``.
        """
        from kiro_crew.connected_servers import lease_secrets, pool_client, store
        from kiro_crew.connected_servers.client import ServerRefused
        from kiro_crew.connected_servers.runner_session import client_leg

        row = await asyncio.to_thread(store.server, self.server_id)
        conn = await asyncio.to_thread(store.connection, self.server_id)
        if row is None or conn is None:
            raise ConnectionError("this computer is no longer signed in to the Kiro Crew Server")
        try:
            lease = await pool_client.get_lease(row["url"], conn.token, self.lease_id)
        except ServerRefused as exc:
            if exc.status == 404:
                raise LeaseEnded("the runner no longer holds this chat") from exc
            raise ConnectionError(str(exc)) from exc
        state = lease.get("state")
        if state in ("ended", "failed"):
            raise LeaseEnded("the runner no longer holds this chat")
        if state != "active":
            raise LeaseAsleep("the runner is asleep; it wakes when its chat is used")
        secret = await asyncio.to_thread(lease_secrets.recall, row["url"], self.lease_id)
        self._http = aiohttp.ClientSession(trust_env=False)
        try:
            ws = await client_leg(self._http, row["url"], conn.token, self.lease_id, secret)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            await self._http.close()
            raise ConnectionError(f"could not reach {row['name']}") from exc
        self._ws = ws
        self._reader = asyncio.ensure_future(self._read_forever(ws))

    async def close(self) -> None:
        if self._reader is not None:
            self._reader.cancel()
            await asyncio.gather(self._reader, return_exceptions=True)
        self._drop_all("closed")
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
        if self._http is not None:
            await self._http.close()
        self.closed.set()

    def _drop_all(self, reason: str) -> None:
        for writer in list(self._streams.values()):
            writer.close()
        self._streams.clear()
        for ask in self._asks.values():
            if not ask.done():
                ask.set_exception(ConnectionError(reason))
        self._asks.clear()

    async def _send(self, frame: dict[str, Any]) -> None:
        if self._ws is None or self._ws.closed:
            raise ConnectionError("the runner's channel is closed")
        await self._ws.send_str(json.dumps({"type": contract.TYPE_CREW, **frame}))

    async def _read_forever(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        try:
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                with contextlib.suppress(ValueError, RecursionError):
                    frame = json.loads(msg.data)
                    if isinstance(frame, dict):
                        self._on_frame(frame)
        finally:
            self.reason = self.reason or "the runner's channel closed"
            self._drop_all(self.reason)
            self.closed.set()

    def _on_frame(self, frame: dict[str, Any]) -> None:
        kind = frame.get("type")
        if kind == contract.TYPE_ERROR:
            # The runner left, or the server does not take these frames.
            self.reason = str(frame.get("message") or "the server refused the stream")
            self._drop_all(self.reason)
            return
        if kind != contract.TYPE_CREW:
            return
        op = frame.get("op")
        if op == contract.CREW_ABOUT:
            ask = self._asks.pop(str(frame.get("id")), None)
            if ask is not None and not ask.done():
                ask.set_result("")
            return
        if op == contract.CREW_TOKEN:
            ask = self._asks.pop(str(frame.get("id")), None)
            if ask is None or ask.done():
                return
            token = frame.get("token")
            if isinstance(token, str) and token:
                ask.set_result(token)
            else:
                ask.set_exception(ConnectionError(str(frame.get("error") or "no sign-in")))
            return
        name = str(frame.get("channel"))
        writer = self._streams.get(name)
        if writer is None:
            return
        if op == contract.CREW_DATA:
            with contextlib.suppress(ValueError):
                writer.write(base64.b64decode(str(frame.get("data") or "")))
            # Not awaited: one stalled reader must not hold up the other streams.
            if writer.transport.get_write_buffer_size() <= _MAX_WAITING:
                return
        elif op != contract.CREW_CLOSE:
            return
        self._streams.pop(name, None)
        writer.close()

    async def carry(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Carry one local connection to the gateway until either end closes it."""
        name = secrets.token_hex(8)
        self._streams[name] = writer
        try:
            await self._send({"op": contract.CREW_OPEN, "channel": name})
            while chunk := await reader.read(_CHUNK):
                await self._send(
                    {
                        "op": contract.CREW_DATA,
                        "channel": name,
                        "data": base64.b64encode(chunk).decode("ascii"),
                    }
                )
        except (ConnectionError, OSError, RuntimeError):
            pass
        finally:
            if self._streams.pop(name, None) is not None:
                with contextlib.suppress(Exception):
                    await self._send({"op": contract.CREW_CLOSE, "channel": name})
            writer.close()

    async def token(self, query: dict[str, str]) -> str:
        """A sign-in to the gateway's dashboard. Raises ``ConnectionError`` without one."""
        return await self._ask({"op": contract.CREW_TOKEN, "query": query})

    async def tell(self, session: str, about_chat: dict[str, Any]) -> None:
        """Say what the chat ``session`` (its key on the channel) is now, and wait until
        it holds there. Raises ``ConnectionError`` when that is not known."""
        await self._ask(
            {"op": contract.CREW_ABOUT, "session": session, contract.FIELD_CREW: about_chat}
        )

    async def _ask(self, frame: dict[str, Any]) -> str:
        ask_id = secrets.token_hex(8)
        ask: "asyncio.Future[str]" = asyncio.get_running_loop().create_future()
        self._asks[ask_id] = ask
        try:
            await self._send({**frame, "id": ask_id})
            return await asyncio.wait_for(ask, TOKEN_SECONDS)
        except asyncio.TimeoutError as exc:
            raise ConnectionError("the runner did not answer in time") from exc
        finally:
            if ask.done() and not ask.cancelled():
                ask.exception()  # read here: a send that failed first left it unread
            self._asks.pop(ask_id, None)


__all__ = [
    "CrewChannel",
    "LeaseAsleep",
    "LeaseEnded",
    "about",
    "approvals_changed",
    "install",
    "lease_ref",
    "on_approvals_changed",
    "policy_files",
    "serving",
    "tools_stay_here",
]
