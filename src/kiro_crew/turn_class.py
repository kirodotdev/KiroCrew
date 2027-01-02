"""Which turn class a session's work is in, for the agent budget's line.

A person's own turns are first, and are told apart by the start (a foreground
start, ``agent_budget.priority_of``). Of the rest, two kinds are named here, from
the work ledger's own records (the ledger store's read functions, never a
caller's value):

* a CONDUCTOR's own turns: a session that owns a work ledger (``read_conductor``).
  Its wakes from worker reports and its patrol cycles go ahead of every worker's.
* a WORKER's turns: a session bound to an item (``read_binding``). They stay
  background work, shared fairly between the conductors that own the items, so one
  conductor's 1000 workers cannot starve another conductor's.

Channel messages (Slack and the rest) are not looked at here: they keep the class
their start gives them.

shortcut: a classification is kept :data:`TTL_SECS`, so a session that becomes a
conductor or is bound mid-run reads its new class up to that much later.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import os
import re
import time
from typing import Callable

from kiro_crew.agent_budget import EVERY_SERVER_WEIGHT

logger = logging.getLogger(__name__)

#: How long one classification is kept.
TTL_SECS = 30.0
_CACHE_MAX = 16384

#: session key -> (read at, (priority or None, share or None))
_CACHE: dict[str, tuple[float, tuple[int | None, str | None]]] = {}


def classify_now(session_key: str, *, fresh: bool = False) -> tuple[int | None, str | None]:
    """``(priority, share)`` for *session_key*'s work. Reads disk: off the loop.

    *fresh*: read the ledger even when an answer is kept, and keep the new one.

    ``priority`` is :data:`~kiro_crew.agent_budget.PRIORITY_CONDUCTOR` for a session
    that owns a work ledger, else ``None`` (the start decides). ``share`` is the
    conductor whose work this is: the session itself for a conductor, the binding's
    conductor for a worker, ``None`` otherwise.
    """
    from kiro_crew import work_ledger
    from kiro_crew.agent_budget import PRIORITY_CONDUCTOR
    from kiro_crew.session_ledger_layout import ledger_key

    now = time.monotonic()
    cached = _CACHE.get(session_key)
    if not fresh and cached is not None and now - cached[0] < TTL_SECS:
        return cached[1]
    result: tuple[int | None, str | None] = (None, None)
    try:
        slot = ledger_key(session_key)
        if work_ledger.read_conductor(slot) is not None:
            result = (PRIORITY_CONDUCTOR, slot)
        else:
            binding = work_ledger.read_binding(slot)
            if binding is not None:
                result = (None, binding[0])
    except Exception:  # noqa: BLE001 - an unreadable ledger leaves the start's class
        logger.debug("turn class: could not read the ledger for %s", session_key, exc_info=True)
    _CACHE[session_key] = (now, result)
    while len(_CACHE) > _CACHE_MAX:
        # Classify runs on worker threads: two can trim the same oldest key at once.
        with contextlib.suppress(KeyError, RuntimeError, StopIteration):
            del _CACHE[next(iter(_CACHE))]
    return result


async def classify(session_key: str) -> tuple[int | None, str | None]:
    """:func:`classify_now`, off the loop unless the answer is cached."""
    cached = _CACHE.get(session_key)
    if cached is not None and time.monotonic() - cached[0] < TTL_SECS:
        return cached[1]
    return await asyncio.to_thread(classify_now, session_key)


#: A dashboard chat slot's key, in the spellings a claim carries (``dashboard:``,
#: ``dashboard_``, bare). Only such a key can be a dispatched worker's: a workflow
#: step, a task, a sub-agent or any key form not recognised here is never lean.
_DASHBOARD_CHAT_KEY = re.compile(r"(?:dashboard:)?(?:dashboard_)*chat-\d+-\d+")


def _classify_claim_now(
    session_key: str, backend_override: str | None, reread: bool
) -> tuple[int | None, str | None, str]:
    from kiro_crew.worker_mcp_selection import record_price

    # A kept "no binding" may predate the bind (a dispatch creates, then binds, then
    # seeds): it is read again here, and the kept entry refreshed.
    priority, share = classify_now(session_key, fresh=reread)
    bound = priority is None and share is not None
    return priority, share, (record_price(session_key, backend_override) if bound else "")


def holds_binding(session_key: str) -> bool:
    """Whether *session_key* holds a work-item binding, by one stat of its binding file.
    An unreadable store, or a key binding_path refuses (work_ledger_store.py:251-261),
    reads as unbound; ledger_key never raises (session_ledger_layout.py:245-260)."""
    from kiro_crew import session_ledger, work_ledger

    with contextlib.suppress(OSError, work_ledger.WorkLedgerError):
        return work_ledger.binding_path(session_ledger.ledger_key(session_key)).is_file()
    return False


def binding_on_disk(session_key: str) -> bool:
    """:func:`holds_binding` for a caller that must tell no binding from an unreadable
    store: that one raises ``OSError``."""
    from kiro_crew import session_ledger, work_ledger

    try:
        os.stat(work_ledger.binding_path(session_ledger.ledger_key(session_key)))
    except (FileNotFoundError, work_ledger.WorkLedgerError):
        return False
    return True


def bound_or(read: Callable[[str], bool], session_key: str, unreadable: bool) -> bool:
    """*read* of *session_key* (:func:`binding_on_disk`), *unreadable* for a failed one."""
    try:
        return read(session_key)
    except OSError:
        return unreadable


def own_scope(session_key: str, backend_override: str | None = None) -> bool:
    """Whether the placement keeps *session_key* on a KAS engine of its own: KAS by
    positive identity, an origin the chat placement pools, and a gateway whose KAS
    engine the placement refuses by structure (``limits_off.refused_by_structure``,
    asked for the session's own pin: below the sharing floor, registry mode, or no KAS
    start has read that pin's engine as sharing yet), or a session a fact in memory
    refuses (``fabric_session_verdict.join_refusal``: a working directory of its own, a
    remote workspace, Shared Crew's hard mode; an incognito or temporary chat). The operator's switches off are
    not structure: with them off a session weighs one slot, a Bot pinned to KAS
    included. Memory only, on the loop."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return False
    from kiro_crew import crewmate_harness, limits_off
    from kiro_crew.acp_backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.chat_runtime_sharing_fabric import SHAREABLE_ORIGINS
    from kiro_crew.config import live
    from kiro_crew.messaging.link import telemetry_channel_of
    from kiro_crew.worker_mcp_selection import runs_on

    cfg = live.snapshot()
    pin = crewmate_harness.route_pin(cfg, session_key, backend_override)
    backend = backend_override or (runs_on(cfg, session_key) if cfg is not None else None)
    return (
        backend == ACP_BACKEND_KAS
        and telemetry_channel_of(session_key) in SHAREABLE_ORIGINS
        and (
            limits_off.refused_by_structure(ACP_BACKEND_KAS, unknown_ready=False, pin=pin)
            or _refused_by_a_fact(session_key)
        )
    )


def _refused_by_a_fact(session_key: str) -> bool:
    from kiro_crew import execution_context, fabric_session_verdict, session_environment

    # An incognito or temporary chat keeps its record in memory, and shares no engine.
    live = execution_context.read_live_session_execution(session_key)
    if live is not None and live.memory_mode != "persistent":
        return True
    remote = session_environment.remote_workspace_for(session_key) is not None
    facts = fabric_session_verdict.facts_in_memory(session_key, remote_workspace=remote)
    return bool(fabric_session_verdict.join_refusal(facts))


def _rules_out_lean(session_key: str, backend_override: str | None) -> bool:
    """What rules a claim out of the lean price for free, on the loop: a key that is
    not a dashboard chat slot's, or a backend override that is not KAS."""
    from kiro_crew.acp_backends import ACP_BACKEND_KAS

    if not _DASHBOARD_CHAT_KEY.fullmatch(session_key or ""):
        return True
    # KAS by positive identity: no override, or an override that names KAS, keeps lean.
    return not (backend_override is None or backend_override == ACP_BACKEND_KAS)


async def classify_claim(
    session_key: str, backend_override: str | None = None
) -> tuple[int | None, str | None, str]:
    """:func:`classify` plus the price the claim's record reads
    (``worker_mcp_selection.record_price``). Whether :func:`own_scope` keeps the claim
    apart is asked when the claim is granted (:func:`engine_price`), and whether the
    engine shares chats each time the budget weighs a lean claim.

    At most one thread hop. Lean only for a session bound to a work item (its
    binding, which the class already reads). What rules lean out is decided first,
    on the loop: a conductor's own class (cached), a key that is not a dashboard chat
    slot's, a backend override that is not KAS; such a claim makes the hop
    :func:`classify` makes, none when its class is cached. Every other claim makes
    one hop, which reads the class (again when the kept answer has no binding) and,
    when bound, the record from its one source (the durable record: a persistent
    session has no in-memory carrier). The lean answer is never cached.
    """
    cached = _CACHE.get(session_key)
    fresh = cached[1] if cached is not None and time.monotonic() - cached[0] < TTL_SECS else None
    if (fresh is not None and fresh[0] is not None) or _rules_out_lean(
        session_key, backend_override
    ):
        priority, share = fresh if fresh is not None else await classify(session_key)
        return priority, share, ""

    reread = fresh is not None and fresh[1] is None
    return await asyncio.to_thread(_classify_claim_now, session_key, backend_override, reread)


class _EveryServer(functools.partial[bool]):
    """:func:`own_scope` for a record *price* that keeps every server: sharing, its
    claim weighs ``EVERY_SERVER_WEIGHT`` (``floor``), not one slot."""

    floor = EVERY_SERVER_WEIGHT


def engine_price(
    session_key: str, backend_override: str | None, fixed: bool, price: str = ""
) -> bool | Callable[[], bool]:
    """A claim's own-engine price for the budget: *fixed* (its record's own-engine price),
    else :func:`own_scope`, asked when the claim is granted, from what is known then."""
    from kiro_crew.agent_budget import main_price
    from kiro_crew.config import live
    from kiro_crew.worker_mcp_selection import PRICE_EVERY_SERVER, runs_on

    try:  # no snapshot, or a crewmate pin that cannot start: unknown, today's price
        cfg = live.snapshot()
        backend = backend_override  # ``""`` is Kiro CLI's id, an override, not "unset"
        if backend is None:
            backend = runs_on(cfg, session_key) if cfg else None
    except Exception:  # noqa: BLE001
        backend = None
    if main := main_price(backend):
        return main
    scope = _EveryServer if price == PRICE_EVERY_SERVER else functools.partial
    return fixed or scope(own_scope, session_key, backend_override)


def forget() -> None:
    """Drop every kept classification (tests)."""
    _CACHE.clear()
