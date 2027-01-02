"""The ledger a conductor's write opens, and the store call each action routes to.

Served through :mod:`kiro_crew.dashboard.handlers.work_ledger`, which callers and tests
import and patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew import session_ledger, work_ledger
from kiro_crew.dashboard.handlers.work_ledger_bind_checks import _refuse_code_channel_worker
from kiro_crew.dashboard.handlers.work_ledger_refusals import (
    _audit,
    _refuse_409,
    _refuse_503,
    _refuse_store_error,
)
from kiro_crew.work_ledger import WorkLedgerError
from kiro_crew.work_vocab import WORK_MAX_DEPTH_MIN

logger = logging.getLogger("kiro_crew.dashboard.handlers.work_ledger")


async def _bootstrap(
    key: str, *, code_channel: bool = False, code_channel_worker: str = ""
) -> None | web.Response:
    """Open this session's ledger if it has none, deriving depth from its parent.

    A session that is ITSELF bound to an item is a second-level conductor, so its
    depth is one past its parent's and its ``parent_item`` is the item it was
    dispatched for. An existing ledger is returned untouched. For a new one,
    :func:`work_ledger.child_depth` refuses past the cap, which
    is how a grandchild is stopped from conducting — the refusal surfaces as
    ``depth_exceeded`` (409) at the moment the child tries to open a ledger,
    rather than later when it tries to create an item.

    A Slack code channel's conductor (*code_channel*, admitted through the
    dispatch exemption) opens its ledger at ``WORK_MAX_DEPTH_MIN - 1``, the last
    conducting level under the LOWEST cap ``work_ledger.max_depth`` allows, so
    no later lowering of the cap leaves the channel unable to dispatch.
    ``ensure_conductor`` never rewrites an existing depth, and such a slot could
    not have opened a ledger before the exemption existed.

    The depth is not what keeps its workers from conducting (a raised cap would
    admit one more level): their lineage is. A session a code channel's session
    created (*code_channel_worker*) may not conduct at all, bound or not, at any
    cap: it is refused ``depth_exceeded`` here, at the first goal or create, and
    before an existing ledger is let through.
    """
    worker_refusal = _refuse_code_channel_worker(key, code_channel_worker, "bootstrap")
    if worker_refusal is not None:
        return worker_refusal
    # A ledger that already exists keeps working whatever the cap has become since it
    # opened: lowering ``work_ledger.max_depth`` refuses NEW ledgers and new items past
    # the cap (``child_depth`` below, ``create`` in the store), never a ``goal`` update
    # of a ledger that is already open. An unreadable header reads as absent here, so it
    # falls through to the normal path and its strict re-read.
    if await asyncio.to_thread(work_ledger.read_conductor, key) is not None:
        return None
    depth = WORK_MAX_DEPTH_MIN - 1 if code_channel else 0
    parent_item: str | None = None
    binding = await asyncio.to_thread(work_ledger.read_binding, key)
    if binding is not None:
        parent_key, parent_item = binding
        parent = await asyncio.to_thread(work_ledger.read_conductor, parent_key)
        if parent is None:
            # REFUSE rather than assume depth 0. ``read_conductor`` answers ``None``
            # for an absent record AND for a torn or unreadable one, and treating
            # that as "no parent" would compute ``child_depth(0) == 1`` for a child
            # whose parent is really at depth 1 — then PERSIST that 1, granting one
            # extra generation that no later read corrects. A cap that fails open on
            # an unreadable input is not a cap, so this is the one place the
            # ledger's read-as-absent convention must not be inherited.
            _audit(
                key,
                "work_ledger_record",
                "denied",
                resources="bootstrap",
                error="parent_unreadable",
            )
            return _refuse_409(
                "parent_unreadable",
                "This session is bound to a work item, but its conductor's own "
                "ledger is not readable, so the nesting depth of a ledger opened "
                "here cannot be established. Retry once the parent's record is "
                "readable.",
            )
        try:
            # Off the loop: the cap comes from the config file.
            depth = await asyncio.to_thread(work_ledger.child_depth, parent.depth)
        except WorkLedgerError as exc:
            _audit(key, "work_ledger_record", "denied", resources="bootstrap", error=exc.code)
            return _refuse_store_error(exc)
    try:
        await asyncio.to_thread(_ensure, key, depth, parent_item if binding is not None else None)
    except WorkLedgerError as exc:
        _audit(key, "work_ledger_record", "denied", resources="bootstrap", error=exc.code)
        return _refuse_store_error(exc)
    except OSError:
        logger.warning("work ledger bootstrap failed for %s", key, exc_info=True)
        return _refuse_503("ledger_write_failed", "ledger write failed; try again")
    return None


def _ensure(key: str, depth: int, parent_item: str | None) -> work_ledger.ConductorRecord:
    return work_ledger.ensure_conductor(key, depth=depth, parent_item=parent_item)


def _write(key: str, action: str, cleaned: dict[str, Any], wake_ref: str = "") -> dict[str, Any]:
    """Route one validated action to the store call that owns it."""
    if action == "destroy":
        # Reached only from the hub's own close of a retired peer slot.
        return work_ledger.apply_remote_destroy(
            key,
            str(cleaned.get("item_id") or ""),
            worker_session_key=cleaned.get("worker_session_key"),
            worker_instance_id=cleaned.get("worker_instance_id"),
        )
    if action == "retire":
        # Reached only through ``remote_ingest._commit_retire``: the hub's own
        # ingest (wave 8) and the conductor's ``action=retire``, which the record
        # route hands there before any write, so the pair always comes from the item.
        return work_ledger.apply_remote_retire(
            key,
            str(cleaned.get("item_id") or ""),
            worker_session_key=cleaned.get("worker_session_key"),
            worker_instance_id=cleaned.get("worker_instance_id"),
            reason=cleaned.get("reason"),
        )
    if action == "release":
        # Reached only from the history delete (``release_deleted_worker``), never
        # from the record route: ``release`` is not in :data:`RECORD_ACTIONS`.
        return work_ledger.apply_local_release(
            key,
            str(cleaned.get("item_id") or ""),
            worker_session_key=cleaned.get("worker_session_key"),
        )
    if action == "bind" and cleaned.get("worker_instance_id"):
        # Reached only from the gateway's own remote create, never from the record
        # route: its schema has no ``worker_instance_id``. The peer's slot key is
        # not folded, since no local binding file is written for it.
        return work_ledger.apply_remote_bind(
            key,
            str(cleaned.get("item_id") or ""),
            worker_session_key=cleaned.get("worker_session_key"),
            worker_instance_id=cleaned.get("worker_instance_id"),
        )
    if action == "ask":
        return work_ledger.apply_ask_record(
            key,
            str(cleaned.get("item_id") or ""),
            what=cleaned.get("what"),
            why=cleaned.get("why"),
            options=cleaned.get("options"),
            pick=cleaned.get("pick"),
            pick_why=cleaned.get("pick_why"),
        )
    if action == "accept":
        return work_ledger.apply_acceptance_update(
            key,
            str(cleaned.get("item_id") or ""),
            acceptance=cleaned.get("acceptance"),
        )
    # ``worker_session_key`` is folded exactly as the caller's own key is, so the
    # digest the conductor binds is the digest the worker resolves to.
    worker_key = cleaned.get("worker_session_key")
    if isinstance(worker_key, str) and worker_key:
        worker_key = session_ledger.ledger_key(worker_key)
    return work_ledger.apply_conductor_action(
        key,
        action,
        item_id=cleaned.get("item_id") or None,
        title=cleaned.get("title"),
        acceptance=cleaned.get("acceptance"),
        worker_session_key=worker_key,
        decision=cleaned.get("decision"),
        verdict=cleaned.get("verdict"),
        state=cleaned.get("state"),
        goal=cleaned.get("goal"),
        round_number=cleaned.get("round"),
        fails=cleaned.get("fails"),
        concurrency_cap=cleaned.get("concurrency_cap"),
        new_goal=cleaned.get("new_goal"),
        pending_wake_at=cleaned.get("pending_wake_at"),
        guidance=cleaned.get("guidance") if action == "create" else None,
        wake_ref=wake_ref,
    )
