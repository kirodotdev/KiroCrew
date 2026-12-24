"""How a gateway shows a lease's secret to a Kiro Crew Server.

``POST /api/v1/leases`` answers ``exec_secret`` once. Every later request that
reaches inside the lease (a command, its output, files, the session channel) sends it back in :data:`LEASE_SECRET_HEADER`, beside the member token.
Shared by the server (``kirocrew_server.pools.lease_access``) and the gateway
(:mod:`.lease_secrets`).
"""

from __future__ import annotations

from typing import Final

LEASE_SECRET_HEADER: Final[str] = "X-Kirocrew-Lease-Secret"
CODE_SECRET_REQUIRED: Final[str] = "lease_secret_required"
SECRET_REQUIRED_MESSAGE: Final[str] = (
    "This runner opens only for the Kiro Crew that asked for it. Start a new chat to use"
    " a runner of your own."
)


def secret_headers(secret: str) -> dict[str, str]:
    """The header that shows ``secret``, or none for a lease that has no secret."""
    return {LEASE_SECRET_HEADER: secret} if secret else {}


__all__ = [
    "CODE_SECRET_REQUIRED",
    "LEASE_SECRET_HEADER",
    "SECRET_REQUIRED_MESSAGE",
    "secret_headers",
]
