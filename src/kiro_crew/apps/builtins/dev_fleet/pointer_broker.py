"""The sandboxed Dev Fleet backend's client for the gateway's live-target routes.

The backend cannot read ``live_target.json`` — the file is bind-masked in its
namespace, and that mask is deliberate: the backend's build children share it, and
the pointer decides which code the gateway runs. What it needs from the pointer is
three facts for the fleet view and the removal guards: which checkout is live, which
is staged, and whether a staged cutover can be cancelled. Kiro Crew answers those at
its own route ``GET /api/gateway/live-target``, and holds the removal leases at
``POST``/``PUT``/``DELETE /api/gateway/live-target/removal-lease`` (App Kit seam
level 34). The same answer carries the gateway's service facts, its ``service``
object (level 78), which the fleet view and the restart handshake read. This module
is the client of both routes, installed as
:func:`live.install_pointer_provider` and :func:`live.install_removal_lease_client`
by ``server.main``, and of Dev Fleet's own ``POST /api/apps/dev-fleet/pod-relay``,
installed as :func:`pod_cli.install_relay`: Kiro Crew's sandbox does not let the
backend reach the user service manager pods run under, so its pod reads and its
pinned stops run in the gateway.

Authentication is the App Kit exchange every app backend already has the material
for: ``KIROCREW_PROXY_SECRET`` (the same ``.app_secret`` the gateway signs proxied
requests with) is traded at ``POST /api/apps/dev-fleet/token`` for an app-scoped
token, which the token middleware stamps as ``request["app"] == "dev-fleet"``. The
two routes answer that token only while the app holds their approved exact
``permissions.api`` entries (``=/api/gateway/live-target``,
``=/api/gateway/live-target/removal-lease``), which ``app.json`` declares; nothing
the token reaches writes the pointer.

Failure is loud: :class:`live.PointerUnavailable`, never ``None``. ``None`` means
"nothing is live", and a removal that believed that during a broker outage would
delete the checkout a cutover is staged on. Callers choose how to degrade.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from typing import Any

import aiohttp

from kiro_crew.apps.builtins.dev_fleet import live

logger = logging.getLogger("kirocrew.app.dev-fleet.broker")

#: The gateway's own routes this client calls.
POINTER_ROUTE = "/api/gateway/live-target"
LEASE_ROUTE = f"{POINTER_ROUTE}/removal-lease"
#: Dev Fleet's own in-gateway route that runs a relayable ``kirocrew pod`` call.
POD_RELAY_ROUTE = "/api/apps/dev-fleet/pod-relay"
#: The display TTL of Kiro Crew's own resolver behind the route
#: (``gateway_cutover.cutover._LIVE_TTL``), so the badge is never staler here than
#: the gateway's own answer.
_CACHE_TTL_SECS = 30.0
_REQUEST_TIMEOUT_SECS = 5.0
#: Re-exchange the secret this long before the token's ``expires_in`` runs out, so a
#: read never presents a token that expires while the request is in flight. Several
#: request timeouts, because the deadline is checked before the request is sent.
_TOKEN_REFRESH_MARGIN_SECS = 30.0
#: A refused secret exchange holds the next one for its ``Retry-After``, and at least
#: this backoff over the refusals in a row (1 s doubling to 30 s), never past the max:
#: a large or malformed header must not switch the fleet view off for a day.
_EXCHANGE_BACKOFF_FIRST_SECS = 1.0
_EXCHANGE_BACKOFF_CAP_SECS = 30.0
_EXCHANGE_MAX_WAIT_SECS = 300.0
#: The answers that refuse the secret. Only these hold the next exchange: a 5xx says
#: nothing about the secret, so the next read asks again.
_EXCHANGE_REFUSALS = frozenset({401, 403, 429})


def _exchange_hold_secs(retry_after: str | None, refusals: int) -> float:
    """How long to hold the next exchange after the *refusals*-th refusal in a row."""
    try:
        header = float(retry_after) if retry_after else 0.0
    except ValueError:
        header = 0.0
    if not math.isfinite(header) or header < 0:
        header = 0.0
    backoff = min(_EXCHANGE_BACKOFF_FIRST_SECS * 2 ** min(refusals, 16), _EXCHANGE_BACKOFF_CAP_SECS)
    return min(max(header, backoff), _EXCHANGE_MAX_WAIT_SECS)


class GatewayPointerBroker:
    """Async callable ``(fresh) -> PointerState`` backed by the gateway route.

    ``origin`` is trusted as given and receives the app secret: it must come from
    the spawn env ``apps/backend.py`` builds, whose ``minimal_env`` drops any
    inherited ``KIROCREW_GATEWAY_ORIGIN``.
    """

    def __init__(self, *, origin: str, app_secret: str, app_name: str = "dev-fleet") -> None:
        if not origin:
            raise ValueError("gateway origin must be set")
        self._base = origin
        self._secret = app_secret
        self._app = app_name
        self._token: str | None = None
        #: Wall-clock instant the token must be re-exchanged by; ``inf`` when the
        #: gateway gave no ``expires_in``, which leaves only the 401/403 re-exchange.
        self._token_due = math.inf
        self._exchange_refusals = 0
        self._exchange_not_before = 0.0
        self._cached: live.PointerState | None = None
        self._cached_at = 0.0
        self._lock = asyncio.Lock()
        self._session: aiohttp.ClientSession | None = None

    # -- lifecycle -----------------------------------------------------------
    async def aclose(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    def _client(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=_REQUEST_TIMEOUT_SECS)
            )
        return self._session

    # -- the provider --------------------------------------------------------
    async def __call__(self, fresh: bool) -> live.PointerState:
        now = time.monotonic()
        if not fresh and self._cached is not None and (now - self._cached_at) < _CACHE_TTL_SECS:
            return self._cached
        # One in-flight fetch at a time: the fleet refresher and a request handler
        # asking together should share one round trip, not race two.
        async with self._lock:
            now = time.monotonic()
            if not fresh and self._cached is not None and (now - self._cached_at) < _CACHE_TTL_SECS:
                return self._cached
            state = await self._fetch(fresh)
            self._cached = state
            self._cached_at = time.monotonic()
            return state

    async def _fetch(self, fresh: bool) -> live.PointerState:
        try:
            token = await self._ensure_token()
            payload = await self._get_state(token, fresh)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            raise live.PointerUnavailable(f"gateway live-target route unreachable: {exc}") from exc
        if payload is None:
            # The token was refused: it may have expired or the gateway may have
            # restarted with a new signing key. Re-exchange the secret exactly once.
            self._token = None
            try:
                token = await self._ensure_token()
                payload = await self._get_state(token, fresh)
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
                raise live.PointerUnavailable(
                    f"gateway live-target route unreachable: {exc}"
                ) from exc
            if payload is None:
                raise live.PointerUnavailable("gateway refused the dev-fleet app token")
        return _parse_state(payload)

    async def _ensure_token(self) -> str:
        # Wall-clock time, the clock the gateway on this same host judges ``exp`` by.
        # Monotonic time stops while the host is suspended, so a token would look
        # fresh after a resume the gateway already counts as expired.
        if self._token and time.time() < self._token_due:
            return self._token
        wait = self._exchange_not_before - time.monotonic()
        if wait > 0:
            # No request: an app whose secret went stale must not ask on every read.
            raise live.PointerUnavailable(
                f"app token exchange was refused; next attempt in {math.ceil(wait)}s"
            )
        # Taken before the request, so the deadline can only be early: the gateway
        # mints the token after this instant.
        sent_at = time.time()
        async with self._client().post(
            f"{self._base}/api/apps/{self._app}/token",
            headers={"X-App-Secret": self._secret},
        ) as resp:
            if resp.status != 200:
                if resp.status in _EXCHANGE_REFUSALS:
                    retry_after = resp.headers.get("Retry-After")
                    hold = _exchange_hold_secs(retry_after, self._exchange_refusals)
                    self._exchange_refusals += 1
                    self._exchange_not_before = time.monotonic() + hold
                raise live.PointerUnavailable(f"app token exchange failed with HTTP {resp.status}")
            data = await resp.json(content_type=None)
        token = data.get("token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token:
            raise live.PointerUnavailable("app token exchange returned no token")
        expires_in = data.get("expires_in")
        usable = (
            isinstance(expires_in, (int, float))
            and not isinstance(expires_in, bool)
            and math.isfinite(expires_in)
            and expires_in > 0
        )
        self._exchange_refusals = 0
        self._exchange_not_before = 0.0
        self._token = token
        self._token_due = sent_at + expires_in - _TOKEN_REFRESH_MARGIN_SECS if usable else math.inf
        return token

    async def _get_state(self, token: str, fresh: bool) -> dict[str, Any] | None:
        """``None`` when the token was refused (401/403); raises on transport errors."""
        params = {"token": token}
        if fresh:
            params["fresh"] = "1"
        async with self._client().get(f"{self._base}{POINTER_ROUTE}", params=params) as resp:
            if resp.status in (401, 403):
                return None
            if resp.status != 200:
                raise live.PointerUnavailable(
                    f"gateway live-target route answered HTTP {resp.status}"
                )
            data = await resp.json(content_type=None)
        if not isinstance(data, dict):
            raise live.PointerUnavailable("gateway live-target route returned a non-object")
        return data

    # -- pod CLI relay -------------------------------------------------------
    async def pod_relay(self, args: list[str], timeout: int) -> tuple[int, str, str]:
        """Run one relayable ``kirocrew pod`` call in the gateway: ``(rc, stdout, stderr)``.

        The gateway's ``POST /api/apps/dev-fleet/pod-relay`` runs the same CLI as its
        own child and answers what it printed. A call the gateway could not run, or
        did not answer, comes back as exit ``-1`` with the reason in *stderr*, which
        ``pod_cli`` reads as no answer, never as "no pods".
        """
        url = f"{self._base}{POD_RELAY_ROUTE}"
        for attempt in (0, 1):
            try:
                app_token = await self._ensure_token()
                async with self._client().post(
                    url,
                    params={"token": app_token},
                    json={"args": args, "timeout": timeout},
                    timeout=aiohttp.ClientTimeout(total=timeout + _REQUEST_TIMEOUT_SECS),
                ) as resp:
                    if resp.status in (401, 403) and attempt == 0:
                        self._token = None
                        continue
                    if resp.status != 200:
                        return -1, "", f"the gateway's pod relay answered HTTP {resp.status}"
                    data = await resp.json(content_type=None)
            except (
                aiohttp.ClientError,
                asyncio.TimeoutError,
                OSError,
                live.PointerUnavailable,
            ) as exc:
                return -1, "", f"the gateway's pod relay is unreachable: {exc}"
            rc, stdout, stderr = (
                (data.get("rc"), data.get("stdout"), data.get("stderr"))
                if isinstance(data, dict)
                else (None, None, None)
            )
            if not (
                isinstance(rc, int)
                and not isinstance(rc, bool)
                and isinstance(stdout, str)
                and isinstance(stderr, str)
            ):
                return -1, "", "the gateway's pod relay returned an unexpected shape"
            return rc, stdout, stderr
        return -1, "", "the gateway refused the dev-fleet app token"

    # -- removal leases ------------------------------------------------------
    async def acquire_removal_lease(self, path: str) -> str | None:
        """Ask the gateway to lease *path* for a removal; returns the lease CAPABILITY.

        ``None`` means a cutover is in flight (refused, not an error). Raises
        :class:`live.PointerUnavailable` when the gateway cannot be reached — the caller
        treats that as "not granted", because it cannot prove no cutover is staging the
        path it is about to delete.
        """
        data = await self._lease_call("POST", {"path": path})
        token = data.get("token")
        if not data.get("granted") or not isinstance(token, str) or not token:
            return None
        return token

    async def renew_removal_lease(self, token: str) -> bool:
        """Heartbeat: ``False`` means the lease is gone and must be treated as lost."""
        data = await self._lease_call("PUT", {"token": token})
        return bool(data.get("renewed"))

    async def release_removal_lease(self, token: str) -> None:
        await self._lease_call("DELETE", {"token": token})

    async def _lease_call(self, method: str, body: dict[str, str]) -> dict[str, Any]:
        for attempt in (0, 1):
            try:
                app_token = await self._ensure_token()
                async with self._client().request(
                    method,
                    f"{self._base}{LEASE_ROUTE}",
                    params={"token": app_token},
                    json=body,
                ) as resp:
                    if resp.status in (401, 403) and attempt == 0:
                        self._token = None
                        continue
                    if resp.status != 200:
                        raise live.PointerUnavailable(
                            f"gateway removal-lease route answered HTTP {resp.status}"
                        )
                    data = await resp.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
                raise live.PointerUnavailable(
                    f"gateway removal-lease route unreachable: {exc}"
                ) from exc
            if not isinstance(data, dict):
                raise live.PointerUnavailable("gateway removal-lease route returned a non-object")
            return data
        raise live.PointerUnavailable("gateway refused the dev-fleet app token")


def _parse_service(raw: object) -> live.GatewayService | None:
    """The answer's ``service`` object, or ``None`` when it is absent or of another shape.

    Read apart from the pointer fields and never raised: a service object this client
    cannot read leaves the service state unknown (Restart hidden), while the live and
    staged rows, which the removal guards depend on, keep working.
    """
    if not isinstance(raw, dict):
        return None
    manager = raw.get("manager")
    active = raw.get("active")
    start_id = raw.get("start_id")
    reason = raw.get("reason")
    command = raw.get("manual_restart_command")
    if not (
        (manager is None or isinstance(manager, str))
        and isinstance(active, bool)
        and (start_id is None or isinstance(start_id, str))
        and (reason is None or isinstance(reason, str))
        and isinstance(command, str)
    ):
        logger.warning("gateway live-target route: 'service' is not the expected shape")
        return None
    return live.GatewayService(
        manager=manager,
        active=active,
        start_id=start_id,
        reason=reason,
        manual_restart_command=command,
    )


def _parse_state(payload: dict[str, Any]) -> live.PointerState:
    live_path = payload.get("live")
    staged = payload.get("staged")
    cancel = payload.get("staged_cancel_available")
    previous = payload.get("previous")
    verified = payload.get("live_verified", True)
    if not isinstance(verified, bool):
        raise live.PointerUnavailable("gateway live-target route: 'live_verified' is not a bool")
    if live_path is not None and not isinstance(live_path, str):
        raise live.PointerUnavailable("gateway live-target route: 'live' is not a string")
    if staged is not None and not isinstance(staged, str):
        raise live.PointerUnavailable("gateway live-target route: 'staged' is not a string")
    if previous is not None and not isinstance(previous, str):
        raise live.PointerUnavailable("gateway live-target route: 'previous' is not a string")
    return live.PointerState(
        live=live_path or None,
        staged=staged or None,
        staged_cancel_available=bool(cancel),
        previous=previous or None,
        live_verified=verified,
        service=_parse_service(payload.get("service")),
    )


def unconfigured_provider(reason: str) -> live.PointerProvider:
    """A provider that reports *reason* as an outage on every read.

    Installed when the backend has no gateway port to call, so each pointer read fails
    with the named reason rather than a bare "no provider".
    """

    async def _provider(fresh: bool) -> live.PointerState:
        raise live.PointerUnavailable(reason)

    return _provider


def unconfigured_lease_client(reason: str) -> live.RemovalLeaseClient:
    """The lease counterpart of :func:`unconfigured_provider`: every lease is refused
    (as an outage, which ``live.removal_lease`` reads as "not granted")."""

    async def _acquire(path: str) -> str | None:
        raise live.PointerUnavailable(reason)

    async def _renew(token: str) -> bool:
        raise live.PointerUnavailable(reason)

    async def _release(token: str) -> None:
        raise live.PointerUnavailable(reason)

    return (_acquire, _renew, _release)


__all__ = (
    "LEASE_ROUTE",
    "POINTER_ROUTE",
    "GatewayPointerBroker",
    "unconfigured_lease_client",
    "unconfigured_provider",
)
