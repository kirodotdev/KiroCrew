"""The lease folders a returning runner still keeps after their leases ended.

A lease that fails ``runner_lost`` queues no ``lease_end``: its runner was gone.
A runner that comes back would keep that folder, and its containers, for good.
So each poll lists the folders the runner keeps (``leases``), and the answer's
``stale_leases`` names any that no live lease placed on it owns, each with
``purge`` when its pool's ``cleanup.purge`` is on; the agent clears them as it
would at ``lease_end``.

Contract: ``docs/system-specs/modules/kirocrew-server.md`` section 4, Runner pools.
"""

from __future__ import annotations

from typing import Any, Iterable

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools import model
from kiro_crew.kirocrew_server.pools.store_pools import LEASE_PLACED, LEASE_WAITING
from kiro_crew.kirocrew_server.store import Runner

#: The most folder ids one poll may list; more are read on the next poll.
MAX_LISTED = 256


def listed(body: dict[str, Any]) -> list[str]:
    """The lease folders a poll says the runner keeps."""
    raw = body.get("leases")
    if not isinstance(raw, list):
        return []
    return [i for i in raw[:MAX_LISTED] if isinstance(i, str)]


def stale(ctx: ServerContext, runner: Runner, kept: Iterable[str]) -> list[dict[str, Any]]:
    """The folders ``runner`` keeps that no live lease of its own holds (runs under the store)."""
    from kiro_crew.kirocrew_server.pools.leases import pool_settings

    store = ctx.store
    copies = store.fork_runners()
    out: list[dict[str, Any]] = []
    for lease_id in sorted(set(kept))[:MAX_LISTED]:
        if not ids.LEASE_ID_RE.fullmatch(lease_id):
            continue
        lease = store.runner_lease(lease_id)
        if lease is not None and lease.runner_id == runner.id and lease.state in LEASE_PLACED:
            continue
        if lease is not None and lease.state == LEASE_WAITING and copies.get(lease.id) == runner.id:
            # A copied sandbox holds its lease's folder before the lease is placed on it.
            continue
        kept_for = store.suspension(lease_id) if lease is not None and lease.live else None
        if kept_for is not None and kept_for.runner_id == runner.id:
            # Its sandbox is suspended with the folder in it (``suspend``).
            continue
        pool = store.pool(lease.pool_id) if lease is not None and lease.pool_id else None
        settings = pool_settings(pool) if pool is not None else model.PoolSettings()
        entry: dict[str, Any] = {"lease_id": lease_id}
        if settings.cleanup.purge:
            entry["purge"] = True
        out.append(entry)
    return out


__all__ = ["MAX_LISTED", "listed", "stale"]
