"""A dispatched worker no person has opened: the background work the gateway skips for it.

A conductor's ``work_dispatch`` opens a chat, binds it to a work item and seeds it;
nobody may ever look at it. For such a chat the gateway does not spend the model on
anyone's behalf: no session summary until a person opens it, and no memory
consolidation (``HistoryConsolidator.quiet_worker``; the item's report is the
record). Its title is the one the dispatch gave (``session_create`` locks it), so
the auto-titler never runs for it either.

"Bound" is the worker's binding file (``work_ledger.read_binding``), the record the
ledger itself trusts. "Opened" is a person's dashboard focusing the chat (an owner
``slot_focused`` frame, :func:`note_person_opened`). A person's own chats have no
binding, so nothing here changes them.

All of it is Runtime Fabric behaviour (``edition_locks.runtime_fabric_on``): with
the fabric off no worker is quiet, as on main, so every entry point here answers
as if no chat were bound and installs nothing.

shortcut: "opened" is kept in memory only, so after a gateway restart a worker a
person had opened is quiet again until it is opened again; persist it on the
slot's metadata line if that ever loses a summary someone relies on.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.dashboard import owed_tabs
from kiro_crew.edition_locks import runtime_fabric_on

logger = logging.getLogger(__name__)


#: Past this many opened chats, or noted bindings, those of closed chats are forgotten;
#: one opened again is noted again.
_MAX_OPENED = 4096


def _opened(state: Any) -> set[str]:
    opened = getattr(state, "_person_opened_slots", None)
    return opened if isinstance(opened, set) else set()


def _bound(state: Any) -> set[str]:
    bound = getattr(state, "_work_bound_slots", None)
    return bound if isinstance(bound, set) else set()


def _keep_open(state: Any, keys: set[str]) -> None:
    """Drop from *keys* every chat that is closed: one opened again is noted again."""
    slots = getattr(state, "_slots", None)
    if isinstance(slots, dict):
        keys.intersection_update(slots)


def has_binding(slot_key: str) -> bool:
    """Whether *slot_key* is bound to a work item. Reads disk: off the loop.

    The key is the gateway's own slot or session key, never a caller's value, and
    nothing is written: the binding file is the record the ledger itself trusts.
    """
    from kiro_crew import work_ledger
    from kiro_crew.session_ledger_layout import ledger_key

    try:
        return work_ledger.read_binding(ledger_key(slot_key)) is not None
    except Exception:
        logger.debug("binding read failed for %s", slot_key, exc_info=True)
        return False


def note_bound(state: Any, slot_key: str) -> None:
    """Remember that *slot_key* was bound, so later checks need no disk read."""
    if not runtime_fabric_on():
        return
    bound = getattr(state, "_work_bound_slots", None)
    if isinstance(bound, set) and slot_key:
        if len(bound) >= _MAX_OPENED:
            _keep_open(state, bound)
        bound.add(slot_key)


def note_released(state: Any, slot_key: str) -> None:
    """Forget *slot_key*'s binding once it is released: a later chat may reuse the key."""
    _bound(state).discard(slot_key)


def _bound_worker_keys() -> set[str]:
    """Every worker slot key a binding file names. Reads disk: off the loop."""
    import json

    from kiro_crew.work_ledger import bindings_dir

    keys: set[str] = set()
    try:
        files = list(bindings_dir().glob("*.json"))
    except OSError:
        return keys
    for path in files:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        key = raw.get("worker_slot_key") if isinstance(raw, dict) else None
        if isinstance(key, str) and key:
            keys.add(key)
    return keys


async def startup_seed(app: Any) -> None:
    """Install the consolidator's worker check, and load the bound workers a restart
    brings back off the loop; returns at once."""
    state = app.get("state") if hasattr(app, "get") else None
    if state is None or not runtime_fabric_on():
        return

    consolidator = getattr(state, "consolidator", None)
    if consolidator is not None:
        from kiro_crew.quiet_consolidation_fabric import install_worker_check  # noqa: PLC0415

        install_worker_check(consolidator, has_binding)

    async def seed() -> None:
        try:
            keys = await asyncio.to_thread(_bound_worker_keys)
        except Exception:
            logger.debug("bound worker seed failed", exc_info=True)
            return
        _bound(state).update(keys)  # not pruned: the restore may still be opening chats

    task = asyncio.ensure_future(seed())
    tasks = getattr(state, "_background_tasks", None)
    if isinstance(tasks, set):
        tasks.add(task)
        task.add_done_callback(tasks.discard)


def _shown(state: Any) -> set[str]:
    """The slots some connected dashboard shows now."""
    from kiro_crew.dashboard.slot_retention import foreground_slot_keys  # noqa: PLC0415 -- cycle

    return foreground_slot_keys(state)


async def unopened_worker(state: Any, slot: Any) -> bool:
    """True for a chat bound to a work item that no person has opened."""
    key = getattr(slot, "key", "")
    if not key or not runtime_fabric_on() or key in _opened(state):
        return False
    if key in _shown(state):  # focused before its slot was there
        note_person_opened(state, key)
        return False
    if key in _bound(state):
        return True
    if not await asyncio.to_thread(has_binding, key):
        return False
    note_bound(state, key)
    return True


def note_shown_are_open(state: Any) -> None:
    """The open-tab restore is done: each chat a dashboard shows was opened by its person.

    A dashboard that reconnects reports its chat before the restore has built the slot, and
    does not report it again while the chat stays on screen."""
    for key in _shown(state):
        note_person_opened(state, key)


def note_person_opened(state: Any, slot_key: object) -> None:
    """A person's dashboard focused *slot_key*: from now on it is an ordinary chat.

    The first time, a worker that was quiet gets the summary it skipped, so the
    person sees it with everything else. Called on the loop; never raises.
    """
    if not runtime_fabric_on():
        return
    opened = getattr(state, "_person_opened_slots", None)
    if not isinstance(opened, set) or not isinstance(slot_key, str) or not slot_key:
        return
    if slot_key in opened:
        return
    slot = state.get_slot(slot_key) if hasattr(state, "get_slot") else None
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key, session_key_for

    # Forwarded first: a focus can arrive before the open-tab restore built the slot.
    consolidator = getattr(state, "consolidator", None)
    if consolidator is not None:
        from kiro_crew.quiet_consolidation_fabric import (  # noqa: PLC0415
            note_person_opened as _opened_by_person,
        )

        _opened_by_person(
            consolidator,
            effective_session_key(slot) if slot is not None else session_key_for(slot_key),
            lambda: {effective_session_key(s) for s in list(state._slots.values())},
        )
    if slot is None:  # marked opened once its slot is there
        owed_tabs.when_built(state, slot_key, lambda: note_person_opened(state, slot_key))
        return
    opened.add(slot_key)
    if len(opened) > _MAX_OPENED:
        _keep_open(state, opened)
    if getattr(slot, "running", False):
        return  # a running turn summarizes at its own end

    async def summarize_if_worker() -> None:
        if slot_key not in _bound(state) and not await asyncio.to_thread(has_binding, slot_key):
            return
        from kiro_crew.dashboard.chat_summary import generate_session_summary

        # A chat a restart brought back carries no stop reason: the state a pass a person
        # asks for is let through in, and opening it is that ask.
        restored = not getattr(slot, "_last_stop_reason", "")
        await generate_session_summary(state, slot, force=restored)

    tasks = getattr(state, "_background_tasks", None)
    try:
        task = asyncio.get_running_loop().create_task(summarize_if_worker())
    except RuntimeError:
        return
    if isinstance(tasks, set):
        tasks.add(task)
        task.add_done_callback(tasks.discard)
