"""The session channel, server side: a runner's session host and the clients attached to it.

The protocol is :mod:`kiro_crew.connected_servers.session_host_contract`. A runner
serving a ``workspace`` lease keeps one host leg open
(``GET /runner/v1/leases/{id}/host``); each client of that lease opens a client
leg (``GET /api/v1/leases/{id}/session``). The server copies the host's frames
to every client, or to the one a frame names in ``to``, and passes each client
frame to the host stamped with the client's socket id and member id. A frame
that starts harness work (``session/new``, ``session/load``, ``session/prompt``)
also gets the sender's harness sign-in, ``env``
(:mod:`kiro_crew.kirocrew_server.harness_sign_ins`); nothing else does, and a
client's own ``env`` is dropped. Where the harness can work without it, a key that only
names the sign-in goes in its place (:mod:`.model_relay`). The same frames carry the sender's ``secrets``
(:mod:`kiro_crew.kirocrew_server.member_secrets`), empty where someone else may
run agents on the lease too. ``mcp`` frames (the agent's tool servers,
which run on the client's computer) pass under the same admission as ``acp``
ones, and the host is told when a client leg closes (``left``). ``crew`` frames
(streams to a chat's own Kiro Crew on the runner) name no session and never keep a
lease placed; every ``state`` frame passed on says this server knows them.

Who may attach and which frames go through is :attr:`SessionChannel.admit`: by
default only the lease's owner, every frame. A caller that lets more people in
passes its own rule. A refused frame is answered with an error frame, never
dropped in silence, and a member who lost the right to attach is **shut out**: their
leg stays open, so each message they send is answered at once, but it gets no host
frame (:meth:`SessionChannel.recheck`, called when a folder's shares change). A
lease handed out with a secret also takes it here (:mod:`.lease_access`).

The host leg counts as activity: while the host reports a session running, or work
going in the chat's own Kiro Crew there (a session, a check-in loop), the lease's
last activity is refreshed, so a turn that runs while every client is offline is
not held or saved under it. A client's harness work counts too: it
refreshes an active lease and takes a held one back (:meth:`SessionChannel._keep_placed`).
On a lease whose cloud sandbox is suspended (:mod:`.suspend`) a client may stay
attached, and harness work it sends brings the sandbox back: the frame waits, with
the ones after it, until the host's leg is there again (:mod:`.session_wake`). Pairing is in memory, so one server
process holds every pair (kirocrew-server.md, "One node per database").
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from aiohttp import WSMsgType, web

from kiro_crew.acp.structured_error_data import SESSION_HOST_REFUSAL_DATA
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.connected_servers.lease_secret_contract import (
    CODE_SECRET_REQUIRED,
    SECRET_REQUIRED_MESSAGE,
)
from kiro_crew.kirocrew_server import ids, member_secrets, sign_in_relay
from kiro_crew.kirocrew_server.api_common import (
    ApiError,
    ctx_of,
    error_response,
    member_of,
    not_found,
)
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools import fork_leases, held_sign_ins
from kiro_crew.kirocrew_server.pools.lease_access import opens
from kiro_crew.kirocrew_server.pools.model_relay import ModelRelay
from kiro_crew.kirocrew_server.pools.session_wake import Wakes
from kiro_crew.kirocrew_server.pools.store_pools import (
    LEASE_ACTIVE,
    LEASE_HELD,
    LEASE_PLACED,
    LEASE_WORKSPACE,
    RunnerLease,
)
from kiro_crew.kirocrew_server.store import Member, Runner

logger = logging.getLogger(__name__)

#: A host leg that is replaced is closed with this code.
CLOSE_REPLACED = 4409
#: The lease's last activity is refreshed at most this often while the host runs a turn.
TOUCH_SECONDS = 60.0
_WS_LIMIT = contract.MAX_FRAME_BYTES + 4096
#: Frames kept for a lease whose sandbox is coming back.
_MAX_WAITING = 64
#: The frames a client may send.
_CLIENT_TYPES = (
    contract.TYPE_HELLO,
    contract.TYPE_ACP,
    contract.TYPE_MCP,
    contract.TYPE_CREW,
)
_SESSION_KEY_RE = re.compile(r"[A-Za-z0-9._-]{1,%d}" % contract.MAX_SESSION_KEY_CHARS)
_ENDED_MESSAGE = "This chat's runner has ended."
_BACKLOG_MESSAGE = "This chat's sandbox is still coming back. Try again in a moment."
_CUT_MESSAGE = (
    "This chat's sandbox reached its time limit and was suspended, which stopped the agent."
    " Send a message to go on."
)
_OLD_RUNNER_MESSAGE = (
    "This chat's runner has an older Kiro Crew, which cannot use a sign-in that stays on the"
    " server. Update the runner to the server's version, then send again."
)
_STAMPED = (
    "client",
    "member",
    "to",
    contract.FIELD_ENV,
    contract.FIELD_RELAYED,
    contract.FIELD_SECRETS,
    contract.FIELD_COPIES,
)

#: ``admit(lease, member, frame)``: forward the frame (True) or refuse it. ``frame`` is
#: None when the member asks to attach at all.
Admit = Callable[[RunnerLease, Member, Optional[dict[str, Any]]], Awaitable[bool]]
#: ``env_for(member_id, harness)``: the member's sign-in for a harness, or None.
EnvFor = Callable[[str, str], Awaitable[Optional[dict[str, str]]]]


async def owner_only(lease: RunnerLease, member: Member, frame: Optional[dict[str, Any]]) -> bool:
    """The default admission: the lease's owner, every frame."""
    del frame
    return lease.owner_id == member.id


@dataclass
class _Client:
    ws: web.WebSocketResponse
    member: Member
    #: The member lost the right to attach: no host frame reaches this leg.
    shut_out: bool = False
    #: It opened only to reach the chat's own Kiro Crew: no conversation is copied to it.
    crew_only: bool = False
    spoke: bool = False


@dataclass
class _Lease:
    host: Optional[web.WebSocketResponse] = None
    runner_id: str = ""
    #: Whether the host keeps a sign-in it is only given the name of.
    relays: bool = False
    clients: dict[str, _Client] = field(default_factory=dict)
    touched: float = 0.0
    #: The secrets last handed to the host, by id, so each change is audited once.
    secret_ids: tuple[str, ...] = ()
    #: Client frames kept while the lease's sandbox comes back, with their client;
    #: ``None`` when it is not on its way.
    waiting: Optional[list[tuple[str, str]]] = None


class SessionChannel:
    """Host legs and client legs, per lease."""

    def __init__(
        self,
        ctx: ServerContext,
        leases: Any,
        *,
        env_for: Optional[EnvFor] = None,
        admit: Admit = owner_only,
    ) -> None:
        self.ctx = ctx
        self.leases = leases
        self.admit = admit
        self.env_for = env_for or self._profile_env
        self._leases: dict[str, _Lease] = {}
        self.wakes = Wakes(ctx, leases)
        self.models = ModelRelay(ctx, env_for=self.env_for, admits=admit)

    def _slot(self, lease_id: str) -> _Lease:
        slot = self._leases.get(lease_id)
        if slot is None:
            slot = self._leases[lease_id] = _Lease()
        return slot

    def _drop_if_idle(self, lease_id: str) -> None:
        slot = self._leases.get(lease_id)
        if slot is not None and slot.host is None and not slot.clients:
            self._leases.pop(lease_id, None)

    async def _profile_env(self, member_id: str, harness: str) -> Optional[dict[str, str]]:
        from kiro_crew.kirocrew_server import harness_sign_ins

        store = self.ctx.store
        return await store.call(harness_sign_ins.env_for, self.ctx, member_id, harness)

    async def _secrets(
        self, lease: RunnerLease, slot: _Lease, member: Member
    ) -> list[dict[str, Any]]:
        """What ``member``'s agents on ``lease`` start with; audited when it changes."""
        store = self.ctx.store
        found = await store.call(member_secrets.for_lease, self.ctx, lease, member.id)
        given = tuple(str(s["id"]) for s in found)
        if given != slot.secret_ids:
            slot.secret_ids = given
            if given:
                await store.call(
                    self.ctx.audit, member, "secret.mount", lease.id, secrets=list(given)
                )
        return found

    async def _copyable(self, lease: RunnerLease) -> bool:
        """As it is placed now: the row this leg was opened with may name no runner yet."""
        store = self.ctx.store
        now = await store.call(store.runner_lease, lease.id)
        return now is not None and await store.call(fork_leases.copyable, store, now)

    # -- the runner's host leg ------------------------------------------------------------
    async def host(self, request: web.Request) -> web.StreamResponse:
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        store = self.ctx.store
        runner: Optional[Runner] = None
        if scheme.lower() == "bearer" and token.strip():
            runner = await store.call(store.runner_for_token, token.strip())
        if runner is None:
            return _plain(401, "unauthorized", "a valid runner token is required")
        lease_id = request.match_info["lease_id"]
        lease = (
            await store.call(store.runner_lease, lease_id)
            if ids.LEASE_ID_RE.fullmatch(lease_id)
            else None
        )
        if (
            lease is None
            or lease.kind != LEASE_WORKSPACE
            or lease.runner_id != runner.id
            or lease.state not in LEASE_PLACED
        ):
            return _plain(404, "not_found", "No such workspace lease on this runner.")
        ws = web.WebSocketResponse(autoping=True, heartbeat=25.0, max_msg_size=_WS_LIMIT)
        if not ws.can_prepare(request).ok:
            return _plain(426, "upgrade_required", "Open this path as a WebSocket.")
        await ws.prepare(request)
        slot = self._slot(lease.id)
        old = slot.host
        slot.host, slot.runner_id = ws, runner.id
        slot.relays = contract.RELAYS_HEADER in request.headers
        self.models.turns.dialed(lease.id)
        if old is not None and not old.closed:
            with contextlib.suppress(Exception):
                await old.close(code=CLOSE_REPLACED, message=b"replaced")
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                        break
                    continue
                await self._from_host(lease, slot, msg.data)
        finally:
            if slot.host is ws:
                slot.host = None
                if self.wakes.asleep(lease.id):
                    # A turn cut short would otherwise wait on an answer for good.
                    waiting = {client_id for client_id, _raw in slot.waiting or ()}
                    for client_id, client in list(slot.clients.items()):
                        if client_id not in waiting and not client.shut_out:
                            await _send(client.ws, _error(contract.CODE_NOT_RUNNING, _CUT_MESSAGE))
                await self._broadcast(
                    slot, _error(contract.CODE_HOST_ABSENT, "The runner's session host left.")
                )
            self._drop_if_idle(lease.id)
        return ws

    async def _from_host(self, lease: RunnerLease, slot: _Lease, raw: str) -> None:
        frame = _parse(raw)
        if frame is None:
            return
        self.models.turns.came(lease.id, frame)
        if frame.get("type") == contract.TYPE_STATE:
            sessions = frame.get("sessions")
            running = isinstance(sessions, dict) and any(
                isinstance(s, dict) and s.get("running") for s in sessions.values()
            )
            if running or frame.get(contract.FIELD_CREW_BUSY) is True:
                await self._touch(lease, slot)
            frame["clients"] = len(slot.clients)
            frame[contract.TYPE_CREW] = True
        target = frame.pop("to", None)
        text = json.dumps(frame)
        if isinstance(target, str):
            client = slot.clients.get(target)
            if client is not None and not client.shut_out:
                await _send(client.ws, text)
            return
        await self._broadcast(slot, text, talk=frame.get("type") == contract.TYPE_ACP)

    async def _touch(self, lease: RunnerLease, slot: _Lease) -> None:
        now = time.monotonic()
        if now - slot.touched < TOUCH_SECONDS:
            return
        slot.touched = now
        with contextlib.suppress(Exception):
            await self.leases.touch(lease)

    async def _keep_placed(self, lease: RunnerLease, slot: _Lease, member: Member) -> bool:
        """Harness work a client sends is activity on the lease; False when it has ended.

        A client leg outlives an idle hold, so a chat used again on the same leg
        takes its held lease back here (as attaching does); otherwise it would
        run held until the hold ran out and ended the lease and its folder.
        """
        store = self.ctx.store
        try:
            current = await store.call(store.runner_lease, lease.id)
            if current is None or not current.live:
                return False
            if current.state == LEASE_HELD:
                await self.leases.resume(current, member)
                slot.touched = time.monotonic()
                return True
        except Exception:  # noqa: BLE001 -- the frame still goes; the sweep decides
            logger.info("lease %s: resume for a prompt failed", lease.id, exc_info=True)
            return True
        await self._touch(lease, slot)
        return True

    async def _broadcast(self, slot: _Lease, text: str, *, talk: bool = False) -> None:
        for client in list(slot.clients.values()):
            if not client.shut_out and not (talk and client.crew_only):
                await _send(client.ws, text)

    # -- who may still be attached ----------------------------------------------------------
    async def _admits(
        self, lease: RunnerLease, client: _Client, frame: Optional[dict[str, Any]] = None
    ) -> bool:
        """:attr:`admit` for the member as they are now, not as they were when they attached."""
        store = self.ctx.store
        current = await store.call(store.member, client.member.id)
        if current is None or not current.is_active:
            return False
        client.member = current
        return await self.admit(lease, current, frame)

    async def recheck(self, lease: RunnerLease) -> None:
        """Shut out the attached clients that may not open ``lease``, telling each.

        One that may again is disconnected: it dials back in and is replayed what it
        missed.
        """
        slot = self._leases.get(lease.id)
        if slot is None:
            return
        await self._recheck(lease, slot, list(slot.clients.items()))

    async def recheck_member(self, member_id: str) -> None:
        """The same for what one member has open, on every lease."""
        store = self.ctx.store
        for lease_id, slot in list(self._leases.items()):
            theirs = [(i, c) for i, c in slot.clients.items() if c.member.id == member_id]
            lease = await store.call(store.runner_lease, lease_id) if theirs else None
            if lease is not None:
                await self._recheck(lease, slot, theirs)

    async def _recheck(
        self, lease: RunnerLease, slot: _Lease, clients: list[tuple[str, _Client]]
    ) -> None:
        for client_id, client in clients:
            if not await self._admits(lease, client):
                await self._shut_out(slot, client_id, client)
            elif client.shut_out:
                with contextlib.suppress(Exception):
                    await client.ws.close()

    async def _refuse(
        self, lease: RunnerLease, slot: _Lease, client_id: str, client: _Client
    ) -> None:
        """Answer a client that may not open ``lease``: it ended, or is not shared with them."""
        store = self.ctx.store
        current = await store.call(store.runner_lease, lease.id)
        if not client.shut_out and (current is None or not current.live):
            # A folder whose lease ended is opened on a new one, so this says nothing
            # about who it is shared with.
            await _send(client.ws, _error(contract.CODE_NOT_RUNNING, _ENDED_MESSAGE))
            return
        await self._shut_out(slot, client_id, client)

    async def _shut_out(self, slot: _Lease, client_id: str, client: _Client) -> None:
        if not client.shut_out:
            client.shut_out = True
            await self._host_left(slot, client_id)
        await _send(client.ws, _error(contract.CODE_NOT_SHARED, contract.NOT_SHARED_MESSAGE))

    async def _host_left(self, slot: _Lease, client_id: str) -> None:
        """The host stops routing tool calls to the client and fails the ones it held."""
        if slot.host is not None:
            await _send(slot.host, json.dumps({"type": contract.TYPE_LEFT, "client": client_id}))

    # -- a client leg ---------------------------------------------------------------------
    async def client(self, request: web.Request) -> web.StreamResponse:
        ctx = ctx_of(request)
        member = member_of(request)
        lease_id = request.match_info["lease_id"]
        store = ctx.store
        found: Optional[RunnerLease] = (
            await store.call(store.runner_lease, lease_id)
            if ids.LEASE_ID_RE.fullmatch(lease_id)
            else None
        )
        if found is None or found.kind != LEASE_WORKSPACE:
            raise not_found("lease")
        lease: RunnerLease = found
        if not await self.admit(lease, member, None):
            raise not_found("lease")
        allowed = opens(lease, request)
        if allowed and lease.state == LEASE_HELD:
            try:
                lease = await self.leases.resume(lease, member)
            except Exception:  # noqa: BLE001 -- answered below as not running
                logger.info("lease %s: resume for a client failed", lease.id, exc_info=True)
        ws = web.WebSocketResponse(autoping=True, heartbeat=25.0, max_msg_size=_WS_LIMIT)
        if not ws.can_prepare(request).ok:
            raise ApiError(426, "upgrade_required", "Open this path as a WebSocket.")
        await ws.prepare(request)
        if not allowed:
            # A frame, not a 403: a chat shows a frame's message, and only redials on a 403.
            await _close_with(ws, CODE_SECRET_REQUIRED, SECRET_REQUIRED_MESSAGE)
            return ws
        if lease.state != LEASE_ACTIVE and not self.wakes.asleep(lease.id):
            await _close_with(
                ws,
                contract.CODE_NOT_RUNNING,
                "The lease is not on a runner; wait until it is active.",
            )
            return ws
        slot = self._slot(lease.id)
        if len(slot.clients) >= contract.MAX_CLIENTS_PER_LEASE:
            await _close_with(ws, contract.CODE_TOO_MANY, "Too many clients are attached.")
            self._drop_if_idle(lease.id)
            return ws
        client_id = "k-" + secrets.token_hex(8)
        slot.clients[client_id] = _Client(ws, member)
        await store.call(ctx.audit, member, "lease.session_attach", lease.id)
        try:
            if slot.host is None:
                await _send(
                    ws,
                    _error(
                        contract.CODE_HOST_ABSENT, "The runner's session host is not connected yet."
                    ),
                )
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                        break
                    continue
                await self._from_client(lease, slot, client_id, member, msg.data)
        finally:
            slot.clients.pop(client_id, None)
            await self._host_left(slot, client_id)
            self._drop_if_idle(lease.id)
        return ws

    async def _from_client(
        self,
        lease: RunnerLease,
        slot: _Lease,
        client_id: str,
        member: Member,
        raw: str,
        *,
        kept: bool = False,
    ) -> None:
        """Pass one client frame on; ``kept`` is one that waited for the sandbox."""
        client = slot.clients.get(client_id)
        frame = _parse(raw)
        if client is None:
            return
        if frame is None or frame.get("type") not in _CLIENT_TYPES:
            await _send(
                client.ws, _error(contract.CODE_BAD_FRAME, "Send hello, acp, mcp or crew frames.")
            )
            return
        client.crew_only = frame["type"] == contract.TYPE_CREW and (
            client.crew_only or not client.spoke
        )
        client.spoke = True
        for key in _STAMPED:
            frame.pop(key, None)
        if frame["type"] in (contract.TYPE_ACP, contract.TYPE_MCP):
            session = frame.get("session")
            if not isinstance(session, str) or not _SESSION_KEY_RE.fullmatch(session):
                await _send(
                    client.ws,
                    _error(contract.CODE_BAD_FRAME, f"An {frame['type']} frame names its session."),
                )
                return
        if frame["type"] == contract.TYPE_ACP and slot.waiting is not None and not kept:
            if len(slot.waiting) < _MAX_WAITING:
                slot.waiting.append((client_id, raw))
            else:
                await _send(client.ws, _error(contract.CODE_TOO_MANY, _BACKLOG_MESSAGE))
            return
        asked = None if frame["type"] == contract.TYPE_HELLO else frame
        if not await self._admits(lease, client, asked):
            if asked is not None and await self._admits(lease, client):
                text = _error(contract.CODE_BAD_FRAME, "This shared folder does not take that.")
                await _send(client.ws, text)
            else:
                await self._refuse(lease, slot, client_id, client)
            return
        member = client.member
        if frame["type"] in (contract.TYPE_ACP, contract.TYPE_MCP):
            msg = frame.get("msg")
            method = msg.get("method") if isinstance(msg, dict) else None
            if method in contract.ENV_METHODS:
                if self.wakes.asleep(lease.id) and not kept:
                    slot.waiting = [(client_id, raw)]
                    self.wakes.start(self._bring_back(lease, slot, member))
                    return
                if not await self._keep_placed(lease, slot, member):
                    await _send(client.ws, _error(contract.CODE_NOT_RUNNING, _ENDED_MESSAGE))
                    return
                frame[contract.FIELD_SECRETS] = await self._secrets(lease, slot, member)
                frame[contract.FIELD_COPIES] = await self._copyable(lease)
                problem = await self._sign_in(lease, member, frame)
                if problem:
                    await _send(client.ws, _failed(frame, problem))
                    return
        client.shut_out = False
        frame["client"], frame["member"] = client_id, member.id
        if slot.host is None:
            await _send(
                client.ws,
                _error(contract.CODE_HOST_ABSENT, "The runner's session host is not connected."),
            )
            return
        if frame.get(contract.FIELD_RELAYED) and not slot.relays:
            # Never the credential in its place: whoever can act as the runner could ask
            # for it this way.
            await _send(client.ws, _failed(frame, _OLD_RUNNER_MESSAGE))
            return
        self.models.turns.asked(lease.id, frame)
        await _send(slot.host, json.dumps(frame))

    async def _sign_in(self, lease: RunnerLease, member: Member, frame: dict[str, Any]) -> str:
        """Add ``member``'s sign-in for the frame's harness, by name where that will do.

        Answers why it cannot be used on this lease, or nothing.
        """
        harness = frame.get("harness")
        env = await self.env_for(member.id, harness) if isinstance(harness, str) else None
        others = member_secrets.variables(frame[contract.FIELD_SECRETS])
        if env and sign_in_relay.relays(str(harness), env, others):
            env = self.models.grant(lease.id, frame["session"], member.id, str(harness), env)
            frame[contract.FIELD_RELAYED] = True
        elif env and not await self.ctx.store.call(
            member_secrets.alone, self.ctx, lease, member.id
        ):
            return held_sign_ins.refusal(str(harness), env)
        frame[contract.FIELD_ENV] = env or {}
        return ""

    async def _bring_back(self, lease: RunnerLease, slot: _Lease, member: Member) -> None:
        """Resume the lease's sandbox, then pass on what its clients sent meanwhile."""
        problem = await self.wakes.bring_back(
            lease, member, lambda: slot.host is not None, lambda: bool(slot.clients)
        )
        try:
            while slot.waiting:
                client_id, raw = slot.waiting.pop(0)
                client = slot.clients.get(client_id)
                if client is None:
                    continue
                if problem:
                    await _send(client.ws, _error(contract.CODE_NOT_RUNNING, problem))
                else:
                    await self._from_client(lease, slot, client_id, client.member, raw, kept=True)
        finally:
            slot.waiting = None

    def install(self, app: web.Application) -> None:
        app.router.add_get(contract.HOST_PATH, self.host)
        self.models.install(app)


def _parse(raw: Any) -> Optional[dict[str, Any]]:
    if not isinstance(raw, str) or len(raw) > contract.MAX_FRAME_BYTES:
        return None
    try:
        frame = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return frame if isinstance(frame, dict) else None


def _error(code: str, message: str) -> str:
    return json.dumps({"type": contract.TYPE_ERROR, "code": code, "message": message})


def _failed(frame: dict[str, Any], message: str) -> str:
    """The answer to a client's request that its harness never got, as the host says it."""
    request = frame["msg"]
    if "id" not in request:
        return _error(contract.CODE_HARNESS, message)
    error = {"code": -32000, "message": message, "data": SESSION_HOST_REFUSAL_DATA}
    msg = {"jsonrpc": "2.0", "id": request["id"], "error": error}
    return json.dumps({"type": contract.TYPE_ACP, "session": frame["session"], "msg": msg})


async def _send(ws: web.WebSocketResponse, text: str) -> None:
    if ws.closed:
        return
    with contextlib.suppress(Exception):
        await ws.send_str(text)


async def _close_with(ws: web.WebSocketResponse, code: str, message: str) -> None:
    await _send(ws, _error(code, message))
    with contextlib.suppress(Exception):
        await ws.close()


def _plain(status: int, code: str, message: str) -> web.Response:
    return error_response(status, code, message)


async def client_session(request: web.Request) -> web.StreamResponse:
    """The ``GET /leases/{id}/session`` route: the server's :class:`SessionChannel`."""
    from kiro_crew.kirocrew_server.pools.api import leases_of

    channel = getattr(leases_of(ctx_of(request)), "sessions", None)
    if not isinstance(channel, SessionChannel):
        raise ApiError(503, "unavailable", "Runner pools are not running on this server.")
    return await channel.client(request)


__all__ = ["CLOSE_REPLACED", "SessionChannel", "TOUCH_SECONDS", "client_session", "owner_only"]
