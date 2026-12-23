"""Sign-ins an agent holds itself stay out of folders someone else can open.

Most agents' sign-ins stay on the server (:mod:`kiro_crew.kirocrew_server.sign_in_relay`).
One that cannot is part of its agent's environment, which any other agent in the same
folder can read. So it goes only to a lease its member alone can run agents on
(:meth:`.session_channel.SessionChannel._sign_in`), and sharing a folder stops the agents
that already hold one there (:func:`stop_held`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping

from kiro_crew.kirocrew_server import sign_in_relay
from kiro_crew.kirocrew_server.pools.disabled_members import ACTION_LEASE_STOP
from kiro_crew.kirocrew_server.pools.store_pools import LEASE_PLACED

if TYPE_CHECKING:
    from kiro_crew.kirocrew_server.pools.leases import LeaseService

_WHY = "would be in this shared folder's sandbox, where other people's agents could read it"


def refusal(harness: str, env: Mapping[str, str]) -> str:
    """What a member reads when their agent cannot start in a shared folder."""
    relay = sign_in_relay.RELAYS.get(harness)
    if relay is None:
        return (
            f"This agent can't run in a shared folder yet: its sign-in {_WHY}."
            " Use another agent here, or run this one in a chat of your own."
        )
    names = ", ".join(sorted(set(env) - set(relay.credentials)))
    return (
        f"Your sign-in for this agent also sets {names}, so it {_WHY}. Share a sign-in"
        " without that, or run this agent in a chat of your own."
    )


def stop_held(leases: "LeaseService", lease_id: str) -> None:
    """Have the runner of a folder that was just shared stop them (runs under the store)."""
    store = leases.ctx.store
    lease: Any = store.runner_lease(lease_id) if lease_id else None
    if lease is None or lease.state not in LEASE_PLACED:
        return
    # An action of its own would have an older runner end the lease; to this one it
    # stops nobody's.
    payload = {"lease_id": lease.id, "member": "", "alone": False, "held": True}
    store.enqueue_work(lease.runner_id, lease.id, ACTION_LEASE_STOP, payload, supersede=False)
    leases.queue.notify(lease.runner_id)


__all__ = ["refusal", "stop_held"]
