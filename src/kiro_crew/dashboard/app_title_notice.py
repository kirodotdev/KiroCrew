"""Tell a Sessions New row's app the first automatic title of the session it prepared.

An app that contributes a ``contributes.sessionCreateItems`` row prepares a project
before the session exists (``apps/manifest_session_create.py``). When its route answers
without a ``title``, the session is titled from the person's first message, and an app
that declares ``backend.hooks.on_session_title_ready`` and holds the approved
``session_title_ready`` entry of ``permissions.events`` (or ``"*"``) is handed that title
once, through ``hooks_integration.dispatch_app_event``::

    {"event": "session_title_ready", "item_id": "<row id>",
     "project_dir": "<the directory the create bound>", "title": "<redacted title>"}

**The record.** The browser's row dispatch names the row it ran
(``session_create_item: {app, id}`` on ``POST /api/chat/slots``): a claim from the
person's own dashboard the server only checks for plausibility
(:func:`title_notice_claim` before the mint, :func:`record_title_notice` at it). The
tab the row created then holds ``{app, item_id, project_dir}`` in
``session_title_notice``, written with its metadata line under :data:`META_KEY` and
slot-owned (``history_schema.SLOT_OWNED_META_KEYS``): the first turn's forced full save
puts it on disk and a restart restores it. A fork never copies it.

**When.** :func:`after_title_check` runs once at the end of every chat_done titling
chain (``chat_title.title_then_refresh``) and reads the title state standing then. A
title call in flight, no title yet, or a low-signal title that no call has judged with
the reply in view keep the record for a later chain. A plain fallback a SKIP locked with
the reply in view goes out at once: its early refresh waits for a next message that may
never come. A title the person or the agent set, the placeholder its early refresh kept,
or a project moved since birth drop it.
Anything else is sent, after the record is cleared on disk, so a notice goes out at
most once. "Regenerate title" drops it (:func:`drop_title_notice`).

**Never in the way.** The check runs inside the titling chain, already a background
task; the grant read, the redaction and the dispatch run in a further task. A failure
anywhere is logged and swallowed, and nothing here changes a title or a session.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

#: The metadata-line key the record is saved under.
META_KEY = "session_title_notice"
#: The manifest hook (``backend.hooks.<HOOK>``) and the event it is handed, which is
#: also the ``permissions.events`` entry that grants it.
HOOK = "on_session_title_ready"
EVENT = "session_title_ready"
_RECORD_KEYS = ("app", "item_id", "project_dir")
_RECORD_KEY_SET = frozenset(_RECORD_KEYS)


def _row_named(app: str, item_id: str) -> bool:
    """Whether *app* is an app name and *item_id* a Sessions New row id, by grammar."""
    from kiro_crew.apps.manifest_names import app_name_error
    from kiro_crew.apps.manifest_session_create import (
        MAX_SESSION_CREATE_ID,
        SESSION_CREATE_ID_RE,
    )

    return (
        app_name_error(app) is None
        and len(item_id) <= MAX_SESSION_CREATE_ID
        and SESSION_CREATE_ID_RE.fullmatch(item_id) is not None
    )


def restored_title_notice(raw: object) -> dict[str, str] | None:
    """*raw* as a record, or ``None`` for anything else: the line is agent-writable."""
    if not isinstance(raw, dict) or set(raw) != _RECORD_KEY_SET:
        return None
    app, item_id, project_dir = (raw[key] for key in _RECORD_KEYS)
    if not (isinstance(app, str) and isinstance(item_id, str) and isinstance(project_dir, str)):
        return None
    if not project_dir or not _row_named(app, item_id):
        return None
    return {"app": app, "item_id": item_id, "project_dir": project_dir}


def read_title_notice(state: Any, slot: _ChatSlot, meta: Mapping[str, Any]) -> None:
    """The metadata codec's read of :data:`META_KEY` onto a restored *slot*.

    Only the tab the row created carries the record: a tab joining a conversation
    another live tab holds never takes it from the line, and the live tab's own copy
    stands.
    """
    from kiro_crew.dashboard.chat_utils import slot_history_key

    record = restored_title_notice(meta.get(META_KEY))
    if record is not None:
        key = slot_history_key(slot)
        live = getattr(state, "_slots", None) or {}
        if any(
            other is not slot and slot_history_key(other) == key for other in list(live.values())
        ):
            record = None
    slot.session_title_notice = record


def _declares_row_and_hook(app: str, item_id: str) -> bool:
    """Whether *app* is enabled and its live manifest declares the row and :data:`HOOK`.

    Blocking: it reads the app's record and manifest.
    """
    from kiro_crew.apps.manager import get_app_manifest, is_app_enabled

    if not is_app_enabled(app):
        return False
    manifest = get_app_manifest(app)
    if manifest is None or not manifest.backend.hooks.on_session_title_ready:
        return False
    return any(row.id == item_id for row in manifest.contributes.sessionCreateItems.items)


async def title_notice_claim(body: Mapping[str, Any]) -> tuple[str, str] | None:
    """The ``(app, row id)`` a create's ``session_create_item`` names, when plausible.

    Asked only by a create that resolved a ``project`` from the person's own dashboard.
    Plausible: the create carries no ``title``, the field names an app and a row id by
    grammar, and that app is enabled and declares the row and :data:`HOOK`. Anything
    else is ``None`` and the create goes on as if the field were absent.
    """
    item = body.get("session_create_item")
    if body.get("title") or not isinstance(item, dict):
        return None
    app, item_id = item.get("app"), item.get("id")
    if not isinstance(app, str) or not isinstance(item_id, str) or not _row_named(app, item_id):
        return None
    try:
        declared = await asyncio.to_thread(_declares_row_and_hook, app, item_id)
    except Exception:  # noqa: BLE001 - an unreadable app declares nothing
        logger.debug("Title notice: could not read app %s", app, exc_info=True)
        return None
    return (app, item_id) if declared else None


def record_title_notice(
    slot: _ChatSlot, claim: tuple[str, str] | None, project: str, *, minted: bool
) -> None:
    """Keep *claim* on *slot* when the create *minted* it as a person's chat on *project*.

    *minted* is a new slot on a new conversation (not a tab joining a live one), and
    the slot must be USER origin and hold *project*, the directory the create resolved
    and bound.
    """
    from kiro_crew.dashboard.state import SlotOrigin

    if claim and minted and slot._origin == SlotOrigin.USER and slot.project == project:
        slot.session_title_notice = {"app": claim[0], "item_id": claim[1], "project_dir": project}


async def _cleared_on_disk(state: DashboardState, slot: _ChatSlot) -> bool:
    """Write :data:`META_KEY` as ``None`` on *slot*'s line; whether that committed.

    The turn marker's merge pattern (``chat_turn/turn_marker.py``): fenced to this slot
    incarnation, registered as a guarded history write and awaited to completion. A
    merge cannot delete a key, so the explicit ``None`` is the clear. A closing slot is
    not written; it is marked dirty instead.
    """
    from kiro_crew.dashboard.chat_persistence import register_guarded_history_write
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion

    log = state.conversation_log
    if log is None:
        return False
    name = slot.key

    def still_this_slot(_meta: dict) -> bool:
        return state._slots.get(name) is slot

    if getattr(slot, "is_closing", False):
        slot._dirty = True
        return False
    merge = asyncio.get_running_loop().run_in_executor(
        None,
        functools.partial(
            log.update_metadata_if,
            slot_history_key(slot),
            {META_KEY: None},
            still_this_slot,
            require_existing=True,
        ),
    )
    register_guarded_history_write(slot, merge)
    return bool(await run_to_completion(merge))


async def drop_title_notice(state: DashboardState, slot: _ChatSlot) -> None:
    """Drop *slot*'s record: nothing is ever sent for this session. Never raises.

    Cleared in memory on every live tab on the conversation before the first await, as
    a send clears it, then on disk; a write that fails or is refused marks the slot
    dirty, so its next full save writes the key's absence.
    """
    from kiro_crew.dashboard.transcript_binding import binding_tabs

    held = [tab for tab in binding_tabs(state, slot) if tab.session_title_notice is not None]
    if not held:
        return
    for tab in held:
        tab.session_title_notice = None
    try:
        dropped = await _cleared_on_disk(state, slot)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - the dirty save below retries the clear
        logger.warning("Title notice: could not save the drop for slot %s", slot.key, exc_info=True)
        dropped = False
    if not dropped:
        slot._dirty = True


def _events_granted(app: str) -> bool:
    """Whether *app*'s APPROVED ``permissions.events`` list :data:`EVENT` or ``"*"``.

    The raw approved list, read as ``ws_event_scope._read_declared_events_checked``
    reads it, so an update's added entry counts only once the owner approved it.
    Blocking.
    """
    from kiro_crew.apps.manager import get_app_manifest, staged_app_grants

    def declared() -> list[str] | None:
        manifest = get_app_manifest(app)
        return None if manifest is None else list(manifest.permissions.events)

    approved = staged_app_grants(app, "events", declared)
    return EVENT in approved or "*" in approved


async def _send(record: dict[str, str], title: str) -> None:
    """Hand *title* to the record's app, when it holds the grant. Never raises."""
    from kiro_crew.apps import hooks_integration
    from kiro_crew.apps.app_redaction import redacted_for_app_off_loop

    app = record["app"]
    try:
        if not await asyncio.to_thread(_events_granted, app):
            return
        event = {
            "event": EVENT,
            "item_id": record["item_id"],
            "project_dir": record["project_dir"],
            "title": await redacted_for_app_off_loop(title),
        }
        await hooks_integration.dispatch_app_event(app, HOOK, event)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - a notice never reaches back into the session
        logger.warning("Title notice: could not notify app %s", app, exc_info=True)


async def _send_once(state: DashboardState, slot: _ChatSlot, record: dict[str, str]) -> None:
    """Clear the record on disk, then send the title standing; nothing when it did not commit.

    Every live tab on the conversation loses its copy with it, so no second tab sends.
    A clear that did not commit puts the record back while the slot is the same one,
    holds no record and kept its title epoch (a rename or a regenerate moves it), so
    the next chat_done checks again; otherwise the slot is marked dirty.
    """
    from kiro_crew.dashboard.transcript_binding import binding_tabs

    for tab in binding_tabs(state, slot):
        tab.session_title_notice = None
    epoch, title = slot._title_epoch, slot.title
    try:
        committed = await _cleared_on_disk(state, slot)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - handled as a clear that did not commit
        logger.warning(
            "Title notice: could not save the clear for slot %s", slot.key, exc_info=True
        )
        committed = False
    if not committed:
        if (
            state._slots.get(slot.key) is slot
            and slot.session_title_notice is None
            and slot._title_epoch == epoch
        ):
            slot.session_title_notice = record
        else:
            slot._dirty = True
        return
    task = asyncio.get_running_loop().create_task(_send(record, title))
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


async def after_title_check(state: DashboardState, slot: _ChatSlot) -> None:
    """Send, keep or drop *slot*'s record once a chat_done titling chain ended. Never raises."""
    from kiro_crew.dashboard.chat_title import _TITLE_ORIGIN_AUTO
    from kiro_crew.dashboard.state import NEW_SESSION_TITLE

    record = slot.session_title_notice
    # In flight: that call's own chain checks when it ends. Untitled (no title yet, or
    # only an unlocked fallback): the next chat_done checks again.
    if record is None or slot._title_in_flight or not slot._titled:
        return
    try:
        if slot._title_origin != _TITLE_ORIGIN_AUTO:
            await drop_title_notice(state, slot)
        elif slot._title_low_signal and not slot._title_refresh_mark:
            # The chained early refresh did not reach its attempt (blocked, or paused
            # under the rate limit): a later chain runs it and checks. A mark beside the
            # flag is the turn whose SKIP locked this title, so it is sent now.
            return
        elif slot.title == NEW_SESSION_TITLE or slot.project != record["project_dir"]:
            await drop_title_notice(state, slot)
        else:
            await _send_once(state, slot, record)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - a notice never reaches back into the titling
        logger.warning("Title notice: check failed for slot %s", slot.key, exc_info=True)
