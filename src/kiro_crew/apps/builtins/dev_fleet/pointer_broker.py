"""The sandboxed Dev Fleet backend's client for the gateway's live-target routes.

The backend cannot read ``live_target.json`` — the file is bind-masked in its
namespace, and that mask is deliberate: the backend's build children share it, and
the pointer decides which code the gateway runs. What it needs from the pointer is
three facts for the fleet view and the removal guards: which checkout is live, which
is staged, and whether a staged cutover can be cancelled. The gateway answers those
at its core route ``GET /api/gateway/live-target``, and holds the removal leases at
``POST``/``PUT``/``DELETE /api/gateway/live-target/removal-lease``; this module is
the client of both, installed as :func:`live.install_pointer_provider` and
:func:`live.install_removal_lease_client` by ``server.main``, and of Dev Fleet's own
``POST /api/apps/dev-fleet/pod-relay``, installed as
:func:`service_manager.install_relay`: Kiro Crew's sandbox does not let the backend
reach the user service manager pods run under, so its pod reads and its pinned
teardowns run in the gateway.

Authentication is the App Kit exchange every app backend already has the material
for: ``KIROCREW_PROXY_SECRET`` (the same ``.app_secret`` the gateway signs proxied
requests with) is traded at ``POST /api/apps/dev-fleet/token`` for an app-scoped
token, which the token middleware stamps as ``request["app"] == "dev-fleet"``. The
two routes answer that token only while the app holds their approved exact
``permissions.api`` entries (``=/api/gateway/live-target``,
``=/api/gateway/live-target/removal-lease``), which its manifest declares; nothing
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

#: The gateway's core routes this client calls.
POINTER_ROUTE = "/api/gateway/live-target"
LEASE_ROUTE = f"{POINTER_ROUTE}/removal-lease"
#: Dev Fleet's own in-gateway route that runs one relayed service-manager call.
POD_RELAY_ROUTE = "/api/apps/dev-fleet/pod-relay"
#: Same display TTL the gateway-local resolver uses, so the badge is never staler
#: through the broker than it was when the backend read the file itself.
_CACHE_TTL_SECS = live._LIVE_TTL
_REQUEST_TIMEOUT_SECS = 5.0
#: Re-exchange the secret this long before the token's ``expires_in`` runs out, so a
#: read never presents a token that expires while the request is in flight. Several
#: request timeouts, because the deadline is checked before the request is sent.
_TOKEN_REFRESH_MARGIN_SECS = 30.0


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
        self._cached: live.PointerState | None = None
        #: The ``service`` object of the last pointer read (App Kit level 78), or None.
        self._service: dict[str, Any] | None = None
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
        state = _parse_state(payload)
        service = payload.get("service")
        self._service = service if isinstance(service, dict) else None
        return state

    async def service_facts(self, fresh: bool = False) -> dict[str, Any] | None:
        """The gateway's service facts from its pointer read, cached as that read is.

        ``{manager, active, start_id, reason, manual_restart_command}``, or ``None``
        when the gateway's answer carried none. Raises
        :class:`live.PointerUnavailable` when the gateway cannot be read.
        """
        await self(fresh)
        return self._service

    async def _ensure_token(self) -> str:
        # Wall-clock time, the clock the gateway on this same host judges ``exp`` by.
        # Monotonic time stops while the host is suspended, so a token would look
        # fresh after a resume the gateway already counts as expired.
        if self._token and time.time() < self._token_due:
            return self._token
        # Taken before the request, so the deadline can only be early: the gateway
        # mints the token after this instant.
        sent_at = time.time()
        async with self._client().post(
            f"{self._base}/api/apps/{self._app}/token",
            headers={"X-App-Secret": self._secret},
        ) as resp:
            if resp.status != 200:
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

    # -- service-manager relay ----------------------------------------------
    async def pod_relay(self, op: str, args: dict[str, Any], timeout: int) -> dict[str, Any]:
        """Run one relayed service-manager call in the gateway: its JSON answer.

        The gateway's ``POST /api/apps/dev-fleet/pod-relay`` answers ``{ok, value}``
        or ``{ok: false, error_type, error}``. A call the gateway could not run, or
        did not answer, comes back as ``error_type: "relay"``, which
        :mod:`service_manager` raises as a pod error, never as "no service manager".
        """
        url = f"{self._base}{POD_RELAY_ROUTE}"
        for attempt in (0, 1):
            try:
                app_token = await self._ensure_token()
                async with self._client().post(
                    url,
                    params={"token": app_token},
                    json={"op": op, "args": args},
                    timeout=aiohttp.ClientTimeout(total=timeout),
                ) as resp:
                    if resp.status in (401, 403) and attempt == 0:
                        self._token = None
                        continue
                    data = await resp.json(content_type=None)
                    status = resp.status
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
                return _relay_failure(f"the gateway's pod relay is unreachable: {exc}")
            except live.PointerUnavailable as exc:
                return _relay_failure(f"the gateway's pod relay is unreachable: {exc}")
            if status != 200 or not isinstance(data, dict) or not isinstance(data.get("ok"), bool):
                # A refusal from the route itself (disabled app, bad request) is never
                # read as the service manager's own answer.
                error = data.get("error") if isinstance(data, dict) else None
                return _relay_failure(
                    f"the gateway's pod relay answered HTTP {status}"
                    + (f": {error}" if isinstance(error, str) and error else "")
                )
            if not data["ok"] and data.get("error_type") not in ("absent", "pod", "error"):
                return _relay_failure(str(data.get("error") or "the gateway's pod relay failed"))
            return data
        return _relay_failure("the gateway refused the dev-fleet app token")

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


def _relay_failure(error: str) -> dict[str, Any]:
    return {"ok": False, "error_type": "relay", "error": error}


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
    )


def unconfigured_provider(reason: str) -> live.PointerProvider:
    """A provider that reports *reason* as an outage on every read.

    Installed when the backend has no gateway port to call. It exists so the
    backend's identity ("I am the sandboxed process; I do not read the pointer
    myself") is established even when the broker cannot be built — leaving the
    provider unset would make ``live`` fall back to reading the masked file
    locally, which answers the empty mask stub as "nothing is live".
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
    "POD_RELAY_ROUTE",
    "POINTER_ROUTE",
    "GatewayPointerBroker",
    "unconfigured_lease_client",
    "unconfigured_provider",
)
