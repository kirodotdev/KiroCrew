"""What runs for a member stops when an admin disables them.

The sweep calls :func:`stop_disabled`, and disabling a member wakes the sweep. Each
lease of theirs has its runner stop the agents and commands and take the secrets back
(:data:`ACTION_LEASE_STOP`), then is held as if they had released it, so the folder
stays as long as it would have. A folder shared with others goes on: only the agents
that run on the disabled member's sign-in stop there. A waiting lease leaves the line
when its turn comes (``LeaseService._place_waiting``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.kirocrew_server.pools.store_pools import (
    LEASE_ACTIVE,
    LEASE_HELD,
    LEASE_PLACED,
    RunnerLease,
)

if TYPE_CHECKING:
    from kiro_crew.kirocrew_server.pools.leases import LeaseService

#: Stop work on a lease and leave its folder. Its payload names the ``member`` it is
#: for, and with ``alone`` false only their agents stop; with ``held`` true, only the
#: agents that hold a sign-in themselves (:mod:`.held_sign_ins`).
ACTION_LEASE_STOP = "lease_stop"


def stop_disabled(leases: "LeaseService") -> int:
    """Stop what still runs for disabled members (runs under the store); how many leases."""
    store = leases.ctx.store
    stopped = 0
    for member_id, since in store.disabled_members().items():
        shared: set[str] = set()
        member = store.member(member_id)
        for folder in store.folders_for(member) if member is not None else ():
            if folder.owner_id == member_id and not store.folder_shares(folder.id):
                continue
            shared.add(folder.lease_id)
            lease = store.runner_lease(folder.lease_id) if folder.lease_id else None
            if lease is not None and lease.state in LEASE_PLACED:
                stopped += _ask(leases, lease, member_id, since, alone=False)
        for lease in store.runner_leases(owner_id=member_id, limit=10000):
            if lease.id in shared:
                continue
            if lease.state in (LEASE_ACTIVE, LEASE_HELD):
                stopped += _ask(leases, lease, member_id, since, alone=True)
                _hold(leases, lease)
    return stopped


def _ask(
    leases: "LeaseService", lease: RunnerLease, member_id: str, since: float, *, alone: bool
) -> int:
    """Have the lease's runner stop the member's work, once each time they are disabled."""
    store = leases.ctx.store
    if store.stop_asked(lease.id, ACTION_LEASE_STOP, member_id, since):
        return 0
    payload = {"lease_id": lease.id, "member": member_id, "alone": alone}
    store.enqueue_work(lease.runner_id, lease.id, ACTION_LEASE_STOP, payload, supersede=False)
    leases.queue.notify(lease.runner_id)
    leases.ctx.audit("leases", "lease.stop", lease.id, member=member_id)
    return 1


def _hold(leases: "LeaseService", lease: RunnerLease) -> None:
    """Hold the lease for its own time. The limit on held leases does not end it: the
    member did not choose to let it go. With no hold, the next sweep does what the end
    of one does."""
    until = leases.ctx.clock() + lease.hold_minutes * 60
    held = leases.ctx.store.update_lease(
        lease.id, expect=(LEASE_ACTIVE,), state=LEASE_HELD, hold_until=until
    )
    if held is not None:
        leases.ctx.audit("leases", "lease.hold", lease.id, until=until)


__all__ = ["ACTION_LEASE_STOP", "stop_disabled"]
