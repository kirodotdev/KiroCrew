"""The checks a conductor's bind or dispatch must pass before it is written.

Whether the caller holds a ledger to dispatch from, whether the worker is a slot this
gateway runs, whether a granted bind would nest past the depth cap, whether the worker
is already dispatched for another item, and whether it is a Slack code channel's
worker, which may not conduct.

Served through :mod:`kiro_crew.dashboard.handlers.work_ledger`, which callers and tests
import and patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew import session_ledger, work_ledger
from kiro_crew.dashboard import session_control, session_managers
from kiro_crew.dashboard.handlers.work_ledger_read import worker_holds_open_item
from kiro_crew.dashboard.handlers.work_ledger_refusals import (
    _audit,
    _refuse_404,
    _refuse_409,
    _refuse_503,
)
from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger("kiro_crew.dashboard.handlers.work_ledger")


async def _refuse_dispatch_without_ledger(key: str) -> web.Response | None:
    """``no_ledger`` when *key* owns no ledger, else ``None``.

    The one remedy is ``action=goal``: unlike ``_own_ledger``'s text, it does not
    suggest ``action=create``, which ``work_dispatch`` would send marked again.
    """
    # Strict, as in ``_own_ledger``: an I/O fault on conductor.json is a
    # transient 503, never a false "no ledger, open one with action=goal".
    try:
        record = await asyncio.to_thread(work_ledger.read_conductor, key, strict=True)
    except OSError:
        _audit(key, "work_dispatch", "denied", error="ledger_unreadable")
        return _refuse_503(
            "ledger_unreadable",
            "This session's work ledger could not be read right now (a transient "
            "I/O error). Retry; it was not interpreted as having no ledger. "
            "Nothing was created.",
        )
    if record is not None:
        return None
    _audit(key, "work_dispatch", "denied", error=work_ledger.CODE_NO_LEDGER)
    return _refuse_404(
        work_ledger.CODE_NO_LEDGER,
        "work_dispatch never opens a work ledger, and this session owns none. Open "
        "it with work_ledger_record action=goal, then dispatch again. Nothing was "
        "created.",
    )


def _worker_slot(state: DashboardState, worker_session_key: str) -> Any:
    """The open slot for *worker_session_key* under any spelling it is filed as."""
    folded = session_ledger.ledger_key(worker_session_key)
    for candidate in dict.fromkeys((worker_session_key, folded, f"dashboard_{folded}")):
        try:
            slot = state.get_slot(candidate)
        except Exception:  # pragma: no cover - a slot-table read must not 500
            logger.debug("slot lookup failed for %s", candidate, exc_info=True)
            slot = None
        if slot is not None:
            return slot
    return None


def nests_too_deep(manager_key: str, worker_key: str) -> bool:
    """Whether a conducting *worker_key* would nest too deep under *manager_key*.

    A session that conducts keeps the depth it opened its ledger at, so it may move
    only under a manager whose own ledger sits at least one level above it; a manager
    with no ledger cannot take it. ``False`` when *worker_key* conducts nothing.
    Blocking; an unreadable header raises ``OSError``.
    """
    worker = work_ledger.read_conductor(session_ledger.ledger_key(worker_key), strict=True)
    if worker is None:
        return False
    manager = work_ledger.read_conductor(session_ledger.ledger_key(manager_key), strict=True)
    return manager is None or manager.depth + 1 > worker.depth


async def _refuse_granted_bind_too_deep(
    state: DashboardState, conductor_key: str, worker_session_key: Any
) -> web.Response | None:
    """Refuse a bind a handoff admitted when the worker's own ledger would nest too deep.

    Only a bind admitted through a moved right reaches the check: a creator's bind
    is judged as it always was.
    """
    if not isinstance(worker_session_key, str) or not worker_session_key:
        return None
    slot = _worker_slot(state, worker_session_key)
    if slot is None or not session_managers.bind_granted(slot):
        return None
    try:
        too_deep = await asyncio.to_thread(nests_too_deep, conductor_key, worker_session_key)
    except OSError:
        too_deep = True
    if not too_deep:
        return None
    _audit(conductor_key, "work_ledger_record", "denied", resources="bind", error="depth_exceeded")
    return _refuse_409(
        "depth_exceeded",
        "That worker session conducts its own ledger at a depth this conductor's "
        "ledger is not above, so binding it here would nest its workers past the cap.",
    )


async def _refuse_dispatched_worker(
    conductor_key: str, worker_session_key: Any
) -> web.Response | None:
    """Refuse a ``bind`` whose worker session is still bound to an OPEN item.

    Asked after :func:`_refuse_unowned_worker`, so another conductor's session is
    refused as not-owned whatever its binding says. The binding and item reads run
    in a worker thread: they are store reads, and on the loop thread the store's
    retry on a transient read error is skipped, so a valid rebind would be refused.
    """
    if not isinstance(worker_session_key, str) or not worker_session_key:
        return None
    folded = session_ledger.ledger_key(worker_session_key)
    if await asyncio.to_thread(worker_holds_open_item, folded):
        # ONE OPEN item per worker session. A worker has a single binding file, so a
        # second bind would repoint its only report channel away from an item that
        # is still waiting on it. Once that item is terminal its channel is already
        # dead (reports are refused ``item_closed``), so a rebind loses nothing and
        # is the only way to give a still-running worker its channel back. The
        # predicate is the one slot retention asks, and it fails closed: an
        # unreadable binding or item counts as open. The store re-checks under the
        # worker's binding lock.
        #
        # A report the worker composed before the rebind lands on the new item, because a report
        # resolves its binding when it lands; that is the point of a rebind -- the
        # conductor is handing this worker's next words to the new item.
        _audit(
            conductor_key,
            "work_ledger_record",
            "denied",
            resources="bind",
            error="worker_already_dispatched",
        )
        return _refuse_409(
            "worker_already_dispatched",
            "That worker session is still bound to an open item. A session holds one "
            "open item at a time: close that item first (the session can then be bound "
            "to this one), or create a new session for this item.",
        )
    return None


def _is_code_channel_worker(state: DashboardState, sk: str) -> str:
    """The code-channel session that created *sk*, ``""`` when none.

    ``session_control.code_channel_root`` -- read from persisted facts, so it holds
    whether or not the worker is bound yet and whether or not its conductor is
    still open. ``session_control.LINEAGE_UNAVAILABLE`` when the code-channel
    store could not be read, which no session can be shown not to be.
    """
    slot_key = session_control.caller_slot_key(state, sk)
    slot = state.get_slot(slot_key) if slot_key else None
    return session_control.code_channel_root(state, slot) if slot is not None else ""


def _refuse_code_channel_worker(
    key: str, code_channel_worker: str, resources: str
) -> web.Response | None:
    """``depth_exceeded`` for a code channel's worker (or an unknowable lineage)."""
    if code_channel_worker == session_control.LINEAGE_UNAVAILABLE:
        _audit(
            key,
            "work_ledger_record",
            "denied",
            resources=resources,
            error="code_channel_lineage_unavailable",
        )
        return _refuse_409(
            work_ledger.CODE_DEPTH_EXCEEDED,
            "The Slack code-channel store (slack-code-channels.json) could not be read, "
            "so this session cannot be shown not to be a code-channel worker. Repair "
            "the file and restart the gateway.",
        )
    if code_channel_worker:
        _audit(
            key, "work_ledger_record", "denied", resources=resources, error="code_channel_worker"
        )
        return _refuse_409(
            work_ledger.CODE_DEPTH_EXCEEDED,
            "This session was dispatched from a Slack code channel, and code-channel "
            "dispatch is one level deep: it may work and report, never conduct.",
        )
    return None
