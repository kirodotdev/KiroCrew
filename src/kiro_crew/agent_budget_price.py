"""What one session or claim costs the agent budget, in slots (:mod:`kiro_crew.agent_budget`).

The per-session cost table, the own-engine price a claim carries, and main's price for a
claim off the sharing backend. The lowest layer of the agent budget's family: it imports
nothing from :mod:`kiro_crew.agent_budget`, which serves every name here.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from kiro_crew.agent_budget_records import _Held

#: Measured PSS of one more active session. On a test host, workflow steps on
#: shared engines (2 a step's engine, 8 engines, light steps): 64 at once held
#: 9.35 GiB against 1.43 idle, about 127 MB each; 16 at once 430 MB each, the
#: engines' own baseline spread over fewer steps.
SESSION_COST_MB = 128
#: Measured cost of one more LEAN session (a dispatched worker carrying only
#: kirocrew-core and kirocrew-work, on shared KAS engines): the most a worker took at
#: any hold of three 32 GB host runs (200 to 1000 workers), 19.5 MB of
#: PSS 60 s after its step's last start; 18.6 MB of host memory at 100 workers,
#: 11.8 at 1000. 20 / 128 is exact in binary, so sums of weights are exact.
LEAN_SESSION_COST_MB = 20
#: What a held lean slot weighs, in slots.
LEAN_WEIGHT = LEAN_SESSION_COST_MB / SESSION_COST_MB
#: What one KAS engine costs, in whole slots: the one price of an engine, whoever pays it.
#: A session on an engine of its own weighs it (a dedicated engine measured about 317 MB,
#: main's chat with no custom MCP server about 340), a founding charges it to the room, and
#: the lease table's ceiling divides host memory by it. An 8 GB host's respawn found engines
#: at 347-578 MiB within 15 s (median 509) with about two sessions on each; those sessions
#: pay :data:`SESSION_COST_MB` of their own, so 384 + 2 x 128 covers them.
ENGINE_COST_MB = 3 * SESSION_COST_MB
#: What a held own-engine slot weighs, in slots.
OWN_ENGINE_WEIGHT = ENGINE_COST_MB / SESSION_COST_MB
#: A sharing session mounting every server of its spec: a Bot worker peaked at 198 MB.
EVERY_SERVER_WEIGHT = 2.0
#: What each MCP server a lean worker was given adds: that Bot worker's 198 MB less a lean
#: session's 20, over the 11 servers it mounted. Exact in binary, as the lean cost is.
SERVER_COST_MB = 16


def lean_weight(price: str) -> float:
    """What a slot at *price* (``worker_mcp_selection.lean_price``) weighs, 0 for a price
    that is not lean; never more than a session that keeps every server."""
    from kiro_crew.worker_mcp_selection import PRICE_LEAN

    name, _, servers = price.partition("+")
    if name != PRICE_LEAN:
        return 0.0
    extra = int(servers or 0) * SERVER_COST_MB / SESSION_COST_MB
    return min(EVERY_SERVER_WEIGHT, LEAN_WEIGHT + extra)


#: An own-engine price: fixed, or asked each time the claim is weighed.
OwnEngine = bool | Callable[[], bool]


def _engine(own_engine: OwnEngine) -> bool:
    """Whether *own_engine* prices an engine now; a callable that raises does."""
    if not callable(own_engine):
        return bool(own_engine)
    try:
        return bool(own_engine())
    except Exception:  # noqa: BLE001 - an unreadable price is never below an engine
        return True


@dataclass(frozen=True)
class _MainPrice:
    """A price that is never an engine of its own: its claim weighs *floor* slots."""

    floor: float

    def __call__(self) -> bool:
        return False


def main_price(backend: object) -> OwnEngine:
    """The price of a claim whose session runs on *backend*, outside the sharing one
    (KAS, ``chat_runtime_sharing_fabric.SHARING_ON_BY_DEFAULT``), on a gateway whose memory
    limits are lifted: main's ``agent.subagent_cost_gb`` in slots (4 at the default),
    a whole process, on a gateway whose chats share. ``False`` (today's price) anywhere
    else: an unknown backend, a Claude or Codex gateway (main's own guards stand there,
    where their chats share no process)."""
    from kiro_crew import limits_off
    from kiro_crew.agent_sdk.chat_runtime_sharing_fabric import SHARING_ON_BY_DEFAULT
    from kiro_crew.config import live
    from kiro_crew.subagent import _spawn_memory_floor_and_cost as cost_of

    lifts = limits_off.gateway_lifted(limits_off.HOST_MEMORY) and limits_off.shares_processes()
    if not isinstance(backend, str) or backend in SHARING_ON_BY_DEFAULT or not lifts:
        return False
    cost_gb = cost_of(live.adopted().agent)[1]  # the adopted config: no load on the loop
    return _MainPrice(max(1.0, math.ceil(cost_gb * 1024 / SESSION_COST_MB)))


def _priced(held: _Held, own_engine: OwnEngine) -> _Held:
    """*held*, keeping a callable *own_engine* when it gave an engine's weight."""
    if callable(own_engine) and held.weight == OWN_ENGINE_WEIGHT:
        held.price = own_engine
    return held


def shared_session_price_gb(host: object) -> float | None:
    """What a sub-agent joining *host* (its parent's runtime) costs, or ``None``.

    On a KAS engine, one more session: :data:`SESSION_COST_MB`, the figure this
    budget charges it too. The engine is already paid for and dedupes the declared
    servers it may, so the spawn gate's dedicated projection less a saving (about
    0.65 GiB) deferred every shared start at 16 GiB or less (a test host).
    ``None`` for any other host: its own price stands.
    """
    from kiro_crew.acp_backends import ACP_BACKEND_KAS

    if getattr(host, "acp_backend", None) == ACP_BACKEND_KAS:
        return SESSION_COST_MB / 1024
    return None
