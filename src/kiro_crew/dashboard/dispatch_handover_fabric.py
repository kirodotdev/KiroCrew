"""Finish a one-item ``work_dispatch`` whose caller died between its steps.

``work_dispatch`` opens a worker for one item in four calls, made by the
``kirocrew-dashboard`` MCP server: create the item, open the session, bind, seed. With
the runtime fabric on that server runs under the shared MCP daemon, so a daemon that
dies between two calls cuts the dispatches of every conductor. The item then named a
worker that never got its task, and the conductor only heard "may or may not have
executed". The session create therefore carries the seed, and the gateway looks once,
:data:`HANDOVER_SECS` later: a worker that still holds no message is bound (when it was
not) and sent its seed here, as a batch start sends it.

In memory only, and no ledger field: after a gateway restart the orphan sweep reports
the item, as on main. Fabric-only.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

#: How long after the session opened its dispatch may still be going through its own
#: steps. Each call of a live one takes seconds, under load up to about half a minute.
HANDOVER_SECS = 120.0


def watch(
    state: Any,
    caller: str,
    body: dict[str, Any],
    result: dict[str, Any],
    *,
    fence: bool | None,
    attested: str,
) -> None:
    """Look after the dispatch *body* opened a session for, when it is one."""
    item_id, seed = str(body.get("ledger_item_id") or ""), body.get("dispatch_seed")
    worker = str(result.get("target") or "")
    if not (item_id and worker and isinstance(seed, str) and seed):
        return
    from kiro_crew.dashboard import work_dispatch_batch as batch

    batch.spawn(_look(state, caller, item_id, worker, seed, fence, attested))


async def _look(
    state: Any,
    caller: str,
    item_id: str,
    worker: str,
    seed: str,
    fence: bool | None,
    attested: str,
) -> None:
    await asyncio.sleep(HANDOVER_SECS)
    try:
        await finish(state, caller, item_id, worker, seed, fence, attested)
    except Exception:  # noqa: BLE001 - the conductor was told to check, and still can
        logger.warning("work_dispatch: item %r could not be finished", item_id, exc_info=True)


async def finish(
    state: Any,
    caller: str,
    item_id: str,
    worker: str,
    seed: str,
    fence: bool | None,
    attested: str = "",
) -> bool:
    """Bind and seed *worker* for *item_id* when its dispatch stopped before that.

    ``False`` with nothing done when nothing is owed: the item closed, it has another
    worker, or this one holds a message already (its seed, or one its conductor sent).
    The bind and the send each check that again under the worker's own lock.
    """
    from kiro_crew import session_ledger
    from kiro_crew.dashboard import work_dispatch_batch as batch
    from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric

    ledger_key = session_ledger.ledger_key
    if batch._stopping() or not batch._unseeded_slot(state, ledger_key(worker)):
        return False
    key = ledger_key(caller)
    item = await asyncio.to_thread(fabric.work_ledger.read_work_item, key, item_id, strict=True)
    if item is None or item.is_terminal:
        return False
    if not item.worker_session_key:
        _write, bind = fabric._batch_writers(state, key, attested)
        refused = await bind(item_id, worker)
        if refused:
            logger.warning("work_dispatch: item %r not bound: %s", item_id, refused)
            return False
    elif ledger_key(item.worker_session_key) != ledger_key(worker):
        return False
    sent = await fabric.send_seed(state, caller, item_id, worker, seed, fence, again=True)
    if sent:
        logger.warning(
            "work_dispatch: item %r was opened but not seeded by its dispatch; seeded now", item_id
        )
    return sent
