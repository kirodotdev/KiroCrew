"""Members' harness sign-ins, put on their agents' model requests by the server.

An agent on a runner signs in without holding a credential (:mod:`kiro_crew.kirocrew_server.
sign_in_relay`): its session host is sent a **grant** in the credential's place
(:meth:`ModelRelay.grant`), and passes the agent's model requests here with it::

    <any method> /runner/v1/leases/{id}/model/<mount>/<path>

A grant names a lease, a chat, a member and a harness, under this server's own mark, and
is of no use but here: the request must also come from the runner that holds the lease.
What it allows is read each time, so an ended lease, a removed sign-in, a disabled member
or a folder's sharing taken back stops it at once.

On a lease someone else may run agents on too, a grant runs a model only while something
its member asked of the chat is under way (:class:`RunningTurns`): a turn, or opening it.
In a lease without a container of its own, as in a cloud sandbox, another member's agent
may be able to act as the runner; so it could spend a member's account at most beside a
turn of theirs, and never take the credential away.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
from typing import Any, Awaitable, Callable, Mapping, Optional

import aiohttp
from aiohttp import web

from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.kirocrew_server import (
    harness_sign_ins,
    ids,
    member_secrets,
    model_passage,
    sign_in_relay,
)
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools.store_pools import LEASE_PLACED, RunnerLease
from kiro_crew.kirocrew_server.store import Member

logger = logging.getLogger(__name__)

_CONTEXT = "model-grant"
#: The regions Kiro runs in. An account's key works in one of them, and nothing in the
#: key says which.
KIRO_REGIONS = ("us-east-1", "eu-central-1", "us-gov-east-1", "us-gov-west-1")
_PROBE_TIMEOUT = aiohttp.ClientTimeout(total=10)
_MAX_KNOWN_REGIONS = 4096
#: Leases whose requests are kept; one that ended unanswered goes as others come.
_MAX_LEASES = 4096

EnvFor = Callable[[str, str], Awaitable[Optional[dict[str, str]]]]
Admits = Callable[[RunnerLease, Member, None], Awaitable[bool]]


class RunningTurns:
    """What each member's clients asked of each lease's chats and is not answered yet.

    Read off the frames that pass: a turn is a ``session/prompt``, and an agent also
    reads its account's models while it opens the conversation.
    """

    def __init__(self) -> None:
        #: Lease -> (chat, client, the request's id) -> member, and the host leg it went to.
        self._leases: dict[str, dict[tuple[str, str, str], tuple[str, int]]] = {}
        self._legs: dict[str, int] = {}

    def asked(self, lease_id: str, frame: Mapping[str, Any]) -> None:
        """A client's stamped frame is on its way to the host."""
        msg = frame.get("msg")
        if isinstance(msg, dict) and msg.get("method") in contract.ENV_METHODS and "id" in msg:
            key = (str(frame["session"]), str(frame["client"]), json.dumps(msg["id"]))
            turns = self._leases.setdefault(lease_id, {})
            if len(self._leases) > _MAX_LEASES:
                self.forget(next(iter(self._leases)))
            turns[key] = (str(frame["member"]), self._legs.get(lease_id, 0))

    def came(self, lease_id: str, frame: Mapping[str, Any]) -> None:
        """A host's frame came: the answer to a request ends it."""
        turns = self._leases.get(lease_id)
        if not turns:
            return
        msg = frame.get("msg")
        if isinstance(msg, dict) and "id" in msg and "method" not in msg:
            turns.pop((str(frame.get("session")), str(frame.get("to")), json.dumps(msg["id"])), "")
        elif frame.get("type") == contract.TYPE_STATE and isinstance(frame.get("sessions"), dict):
            # What a host that dialed again does not run ended while it was away.
            leg, sessions = self._legs.get(lease_id, 0), frame["sessions"]
            for key, (_member, sent_on) in list(turns.items()):
                said = sessions.get(key[0])
                if sent_on != leg and not (isinstance(said, dict) and said.get("running")):
                    del turns[key]
        if not turns:
            self._leases.pop(lease_id, None)

    def dialed(self, lease_id: str) -> None:
        """The lease's host opened a new leg."""
        if lease_id in self._leases:
            self._legs[lease_id] = self._legs.get(lease_id, 0) + 1
        else:
            self._legs.pop(lease_id, None)

    def running(self, lease_id: str, session: str, member_id: str) -> bool:
        turns = self._leases.get(lease_id, {})
        return any(key[0] == session and m == member_id for key, (m, _leg) in turns.items())

    def forget(self, lease_id: str) -> None:
        self._leases.pop(lease_id, None)
        self._legs.pop(lease_id, None)


class ModelRelay:
    """Grants, and the route that takes them."""

    def __init__(self, ctx: ServerContext, *, env_for: EnvFor, admits: Admits) -> None:
        self.ctx = ctx
        self.env_for = env_for
        self.admits = admits
        self.turns = RunningTurns()
        self._http: Optional[aiohttp.ClientSession] = None
        #: A Kiro key's digest -> its region.
        self._regions: dict[str, str] = {}

    def install(self, app: web.Application) -> None:
        app.router.add_route("*", contract.MODEL_PATH + "{mount}{path:.*}", self.handle)

    async def close(self) -> None:
        if self._http is not None:
            await self._http.close()

    # -- grants -----------------------------------------------------------------------------
    def grant(
        self, lease_id: str, session: str, member_id: str, harness: str, env: Mapping[str, str]
    ) -> dict[str, str]:
        """``env`` with a key in place of each credential.

        The same sign-in gives the same key, and another one another, so a host restarts
        its harness for a changed sign-in and for nothing else.
        """
        box = harness_sign_ins.box_of(self.ctx)
        version = box.mark(json.dumps(dict(env), sort_keys=True), "sign-in-version")[:16]
        said = json.dumps([lease_id, session, member_id, harness, version]).encode("utf-8")
        text = base64.urlsafe_b64encode(said).decode("ascii")
        key = f"{text}.{box.mark(text, _CONTEXT)}"
        return {name: key for name in env}

    def _opened(self, key: str) -> Optional[tuple[str, str, str, str]]:
        """The lease, chat, member and harness ``key`` names, when this server made it."""
        text, _, mark = key.partition(".")
        good = harness_sign_ins.box_of(self.ctx).mark(text, _CONTEXT)
        if not hmac.compare_digest(mark.encode("utf-8"), good.encode("ascii")):
            return None
        lease_id, session, member_id, harness, _version = json.loads(base64.urlsafe_b64decode(text))
        return lease_id, session, member_id, harness

    async def _sign_in(self, request: web.Request) -> tuple[str, dict[str, str]]:
        """The harness and sign-in a request goes on with; :class:`_Refused` without."""
        store = self.ctx.store
        token = request.headers.get(contract.MODEL_RUNNER_HEADER, "")
        runner = await store.call(store.runner_for_token, token) if token else None
        if runner is None:
            raise _Refused(401, "a valid runner token is required")
        lease_id = request.match_info["lease_id"]
        named = self._opened(request.headers.get(contract.MODEL_GRANT_HEADER, ""))
        if named is None or named[0] != lease_id or not ids.LEASE_ID_RE.fullmatch(lease_id):
            raise _Refused(403, "This sign-in is not for this chat.")
        _lease, session, member_id, harness = named
        if sign_in_relay.MOUNTS.get(request.match_info["mount"]) != harness:
            raise _Refused(403, "This sign-in is for another agent.")
        lease = await store.call(store.runner_lease, lease_id)
        if lease is None or lease.runner_id != runner.id or lease.state not in LEASE_PLACED:
            raise _Refused(403, "This chat's runner has ended.")
        member = await store.call(store.member, member_id)
        if member is None or not member.is_active or not await self.admits(lease, member, None):
            raise _Refused(403, contract.NOT_SHARED_MESSAGE)
        mount = request.match_info["mount"]
        if mount not in sign_in_relay.RELAYS[harness].between_turns and not self.turns.running(
            lease_id, session, member_id
        ):
            if not await store.call(member_secrets.alone, self.ctx, lease, member_id):
                raise _Refused(403, "In a shared folder an agent works only during its turn.")
        env = await self.env_for(member_id, harness)
        if not env or not sign_in_relay.relays(harness, env):
            raise _Refused(401, "This agent's sign-in is no longer on the server.")
        return harness, env

    # -- requests ---------------------------------------------------------------------------
    async def handle(self, request: web.Request) -> web.StreamResponse:
        try:
            harness, env = await self._sign_in(request)
        except _Refused as exc:
            return model_passage.refusal(exc.status, str(exc))
        if self._http is None:
            self._http = model_passage.session()
        mount, prefix = request.match_info["mount"], contract.MODEL_PATH.format(
            lease_id=request.match_info["lease_id"]
        )
        path, _, query = request.raw_path[len(prefix) + len(mount) :].partition("?")
        region = await self._region(env) if harness == "kas" else ""
        url = sign_in_relay.provider_url(mount, path, request.headers, region)
        if url is None:
            return model_passage.refusal(404, "The server does not pass this on.", kind="not_found")
        try:
            body = await model_passage.body_of(request)
        except model_passage.TooLarge:
            return model_passage.refusal(413, "The request is too large.", kind="invalid_request")
        headers = model_passage.onward(
            request.headers,
            (
                *sign_in_relay.CREDENTIAL_HEADERS,
                contract.MODEL_RUNNER_HEADER.lower(),
                contract.MODEL_GRANT_HEADER.lower(),
            ),
        )
        headers.update(sign_in_relay.credential_header(harness, env, request.headers))
        try:
            async with self._http.request(
                request.method,
                url + (f"?{query}" if query else ""),
                data=body or None,
                headers=headers,
                allow_redirects=False,
            ) as came:
                return await model_passage.answer(request, came)
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            logger.warning("model request for %s: no answer (%s)", harness, type(exc).__name__)
            return model_passage.refusal(
                502, "The agent's provider is not reachable from the server.", kind="api_error"
            )

    async def _region(self, env: Mapping[str, str]) -> str:
        """The region of a Kiro key, asked of each at first, as Kiro's engine does."""
        key = next(iter(env.values()))
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        known = self._regions.get(digest)
        if known is not None:
            return known
        asked = [asyncio.ensure_future(self._is_region(r, key)) for r in KIRO_REGIONS]
        try:
            for one in asyncio.as_completed(asked):
                region = await one
                if region:
                    if len(self._regions) >= _MAX_KNOWN_REGIONS:
                        self._regions.clear()
                    self._regions[digest] = region
                    return region
        finally:
            for task in asked:
                task.cancel()
            await asyncio.gather(*asked, return_exceptions=True)
        # A key no region knows: the first one says so to the agent.
        return KIRO_REGIONS[0]

    async def _is_region(self, region: str, key: str) -> str:
        assert self._http is not None
        url = sign_in_relay.provider_url("kiro-management", "/", {}, region)
        assert url is not None
        try:
            async with self._http.post(
                url,
                data=b"{}",
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/x-amz-json-1.0",
                    "TokenType": "API_KEY",
                    "X-Amz-Target": "KiroControlPlaneBearerService.GetProfile",
                },
                timeout=_PROBE_TIMEOUT,
                allow_redirects=False,
            ) as came:
                return region if came.status == 200 else ""
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return ""


class _Refused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


__all__ = ["KIRO_REGIONS", "ModelRelay", "RunningTurns"]
