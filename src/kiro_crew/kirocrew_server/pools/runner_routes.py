"""The runner-facing pool routes: enrollment, token rotation, drain and scale demand.

* ``POST /runner/v1/register`` with an ``enrollment_token`` (``pcs_pool_...``)
  enrolls a runner into that token's pool (:func:`enroll`, called by the runner
  API's own register route). The token is reusable until it expires or is
  revoked; each runner still gets its own runner token, shown once. An
  ``ephemeral`` runner (or any runner of an ephemeral pool) holds one lease.
* ``POST /runner/v1/rotate`` swaps the caller's runner token for a new one. The
  old one keeps working until the new one is first used and for
  :data:`ROTATE_OVERLAP_SECONDS` more, so a runner that lost the answer goes on
  with it and is asked to rotate again. A poll answers ``rotate: true`` once the
  token is older than :data:`ROTATE_AFTER_SECONDS`.
* ``POST /runner/v1/drain`` marks the caller draining (a scale-in, a SIGTERM):
  nothing new is placed on it and its leases finish. ``{"draining": false}``
  takes it back.
* ``GET /runner/v1/pools/{pool_id}/scale`` answers the pool's demand
  (:func:`~kiro_crew.kirocrew_server.pools.model.demand`) to an autoscaler holding
  the pool's ``pcs_scale_...`` token: the runners it wants, and the runners it
  must not remove because they hold a lease or a hold.
"""

from __future__ import annotations

from typing import Any, Optional

from aiohttp import web

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.api_common import error_response
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools import model
from kiro_crew.kirocrew_server.pools.leases import ONLINE_SECONDS, pool_settings
from kiro_crew.kirocrew_server.pools.store_pools import (
    LEASE_ACTIVE,
    LEASE_HELD,
    LEASE_PLACED,
    LEASE_STARTING,
    LEASE_WAITING,
    TOKEN_ENROLL,
    TOKEN_SCALE,
)
from kiro_crew.kirocrew_server.store import Runner, StoreError
from kiro_crew.kirocrew_server.store_runners import STATUS_RETIRED, TOKEN_OVERLAP_SECONDS

ROTATE_PATH = "/runner/v1/rotate"
DRAIN_PATH = "/runner/v1/drain"
SCALE_PATH = "/runner/v1/pools/{pool_id}/scale"
#: How long a rotated-out runner token keeps working once the new one was used.
ROTATE_OVERLAP_SECONDS = TOKEN_OVERLAP_SECONDS
#: A runner token older than this is asked to rotate at its next poll.
ROTATE_AFTER_SECONDS = 24 * 3600.0


def _json(body: dict[str, Any]) -> web.Response:
    return web.json_response(body, headers={"Cache-Control": "no-store"})


def _error(status: int, code: str, message: str) -> web.Response:
    return error_response(status, code, message)


def _bearer(request: web.Request) -> str:
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" else ""


def enroll(
    ctx: ServerContext,
    secret: str,
    *,
    name: str,
    labels: tuple[str, ...],
    capacity: int,
    info: dict[str, Any],
    facts: object,
    ephemeral: bool,
) -> dict[str, Any]:
    """Enroll a runner with a pool's enrollment token (runs under the store).

    Raises :class:`StoreError` for a token that is not valid or grants too little.
    """
    store = ctx.store
    token = store.use_pool_token(secret, TOKEN_ENROLL)
    if token is None:
        raise StoreError("registration_refused", "the enrollment token is not valid")
    pool = store.pool(token.pool_id)
    if pool is None:
        raise StoreError("registration_refused", "the enrollment token is not valid")
    settings = pool_settings(pool)
    ephemeral = ephemeral or settings.isolation == model.ISOLATION_EPHEMERAL
    runner_id, runner_token = store.enroll_runner(
        token,
        name=name,
        labels=labels,
        capacity=capacity,
        facts=model.runner_facts(facts),
        info=info,
        ephemeral=ephemeral,
    )
    runner = store.runner(runner_id)
    assert runner is not None
    ctx.audit(
        "runner",
        "runner.enroll",
        runner.id,
        name=runner.name,
        pool=pool.id,
        token=token.id,
        ephemeral=ephemeral,
    )
    return {
        "runner_id": runner.id,
        "runner_token": runner_token,
        "labels": list(runner.labels),
        "capacity": runner.capacity,
        "pool_id": pool.id,
        "pool_name": pool.name,
        "ephemeral": runner.ephemeral,
        "rotate_after_seconds": ROTATE_AFTER_SECONDS,
    }


def poll_hints(ctx: ServerContext, runner: Runner) -> dict[str, Any]:
    """What a poll answer tells a pool runner besides its work."""
    if not runner.pool_id:
        return {}
    # A new token it never used is one it never got.
    age = ctx.clock() - (runner.rotated_at or runner.created_at)
    due = runner.token_unused or age >= ROTATE_AFTER_SECONDS
    hints: dict[str, Any] = {"rotate": due, "draining": runner.draining}
    if runner.retiring:
        # Its pool retires a runner after a lease: exit once idle, never serve again.
        hints["retire"] = True
    return hints


def demand_of(ctx: ServerContext, pool_id: str) -> Optional[model.Demand]:
    """The pool's demand now (runs under the store); ``None`` for no such pool."""
    store = ctx.store
    pool = store.pool(pool_id)
    if pool is None:
        return None
    settings = pool_settings(pool)
    counts = store.lease_counts().get(pool_id, {})
    now = ctx.clock()
    # A lease on a copied sandbox has its runner made for it (``cloud_forks``): it
    # asks the pool for none, and that runner serves nobody else.
    copies = set(store.fork_runners().values())
    for fork in store.open_forks(pool_id):
        lease = store.runner_lease(fork.lease_id)
        if lease is not None and counts.get(lease.state):
            counts[lease.state] -= 1
    runners = [
        r
        for r in store.runners()
        if r.pool_id == pool_id and r.status == "active" and r.id not in copies
    ]
    online = [r for r in runners if now - r.last_seen_at <= ONLINE_SECONDS]
    busy = {
        lease.runner_id
        for lease in store.runner_leases(pool_id=pool_id, states=LEASE_PLACED, limit=10000)
    } - copies
    return model.demand(
        settings,
        active=counts.get(LEASE_ACTIVE, 0) + counts.get(LEASE_STARTING, 0),
        held=counts.get(LEASE_HELD, 0),
        waiting=counts.get(LEASE_WAITING, 0),
        online_runners=len(online),
        protected=busy,
        protected_names=[r.name for r in runners if r.id in busy],
        retired_names=[
            r.name for r in store.runners() if r.pool_id == pool_id and r.status == STATUS_RETIRED
        ],
    )


class PoolRunnerApi:
    """The rotate, drain and scale routes; enrollment rides the register route."""

    def __init__(self, ctx: ServerContext, wake: Any) -> None:
        self.ctx = ctx
        self.wake = wake

    def install(self, app: web.Application) -> None:
        app.router.add_post(ROTATE_PATH, self.rotate)
        app.router.add_post(DRAIN_PATH, self.drain)
        app.router.add_get(SCALE_PATH, self.scale)

    async def _runner(self, request: web.Request) -> Optional[Runner]:
        token = _bearer(request)
        store = self.ctx.store
        runner = await store.call(store.runner_for_token, token) if token else None
        if runner is None:
            await store.call(store.bump_counter, "pcs_runner_auth_failures_total")
        return runner

    async def rotate(self, request: web.Request) -> web.StreamResponse:
        runner = await self._runner(request)
        if runner is None:
            return _error(401, "unauthorized", "a valid runner token is required")
        store = self.ctx.store
        secret = await store.call(store.rotate_runner_token, runner.id)
        self.ctx.audit("runner:" + runner.id, "runner.rotate", runner.id)
        return _json(
            {
                "runner_token": secret,
                "overlap_seconds": ROTATE_OVERLAP_SECONDS,
                "rotate_after_seconds": ROTATE_AFTER_SECONDS,
            }
        )

    async def drain(self, request: web.Request) -> web.StreamResponse:
        runner = await self._runner(request)
        if runner is None:
            return _error(401, "unauthorized", "a valid runner token is required")
        try:
            body = await request.json() if request.can_read_body else {}
        except ValueError:
            return _error(400, "invalid_json", "the request body is not JSON")
        draining = body.get("draining", True) if isinstance(body, dict) else True
        if not isinstance(draining, bool):
            return _error(400, "invalid_request", "draining is true or false")
        store = self.ctx.store
        await store.call(store.set_runner_draining, runner.id, draining)
        if draining:
            self.ctx.audit("runner:" + runner.id, "runner.drain", runner.id)
        else:
            self.ctx.audit("runner:" + runner.id, "runner.undrain", runner.id)
        self.wake()
        leases = await store.call(
            store.runner_leases, runner_id=runner.id, states=LEASE_PLACED, limit=1000
        )
        return _json({"draining": draining, "leases": len(leases)})

    async def scale(self, request: web.Request) -> web.StreamResponse:
        pool_id = request.match_info["pool_id"]
        secret = _bearer(request)
        store = self.ctx.store
        token = await store.call(store.use_pool_token, secret, TOKEN_SCALE) if secret else None
        if token is None or not ids.POOL_ID_RE.fullmatch(pool_id) or token.pool_id != pool_id:
            return _error(401, "unauthorized", "a valid scale token for this pool is required")
        found = await store.call(demand_of, self.ctx, pool_id)
        if found is None:
            return _error(404, "not_found", "No such pool.")
        return _json({"pool_id": pool_id, **found.to_public()})
