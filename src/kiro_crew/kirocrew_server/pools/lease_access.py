"""Who may work in a lease: its owner, holding the secret the lease was handed out with.

``POST /api/v1/leases`` answers the lease's secret (``pcs_lx_``) once, and the
gateway that asked keeps it. A member token names the person; the secret names
the gateway the lease belongs to. Everything that reaches inside the lease (a
command and its output, files in and out, the session channel) takes
both, so a member token on its own opens none of its owner's running workspaces.

Seeing, holding, resuming and ending a lease take no secret: the portal and an
administrator do those. A shared folder's lease has no secret: the server asks for it
itself, and ``folders.admit_for`` says who opens it.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.connected_servers.lease_secret_contract import (
    CODE_SECRET_REQUIRED,
    LEASE_SECRET_HEADER,
    SECRET_REQUIRED_MESSAGE,
)
from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.api_common import ApiError, call, ctx_of, member_of, not_found
from kiro_crew.kirocrew_server.pools.store_pools import RunnerLease

#: The OpenAPI parameter every route that reaches inside a lease takes.
SECRET_PARAMETER = {
    "name": LEASE_SECRET_HEADER,
    "in": "header",
    "required": False,
    "schema": {"type": "string"},
    "description": "The exec_secret POST /leases answered; required when the lease's"
    " needs_secret is true.",
}


def opens(lease: RunnerLease, request: web.Request) -> bool:
    """Whether ``request`` carries ``lease``'s secret, compared in constant time."""
    if not lease.needs_secret:
        return True
    secret = request.headers.get(LEASE_SECRET_HEADER, "")
    return bool(secret) and ids.same_digest(lease.exec_digest, ids.secret_digest(secret))


async def owned_lease(request: web.Request) -> RunnerLease:
    """The lease the path names, when the caller owns it (never an admin) and holds its secret."""
    return await lease_opened(request, request.match_info["lease_id"])


async def lease_opened(request: web.Request, lease_id: str) -> RunnerLease:
    """``lease_id``'s lease, on the same terms as :func:`owned_lease`."""
    ctx = ctx_of(request)
    member = member_of(request)
    lease = (
        await call(ctx, ctx.store.runner_lease, lease_id)
        if ids.LEASE_ID_RE.fullmatch(lease_id)
        else None
    )
    if lease is None or lease.owner_id != member.id:
        raise not_found("lease")
    if not opens(lease, request):
        raise ApiError(403, CODE_SECRET_REQUIRED, SECRET_REQUIRED_MESSAGE)
    return lease


__all__ = ["SECRET_PARAMETER", "lease_opened", "opens", "owned_lease"]
