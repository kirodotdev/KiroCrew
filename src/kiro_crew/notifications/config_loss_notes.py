"""The bell notes that say ``config.json`` lost Bots, or could.

* Something outside this gateway took half of the Bots or more out of the file
  (``config.bots_missing``). One note per loss, with a link to the card in Settings > Security
  that puts the earlier settings back. It is read for the owner once they answer the card, or
  most of the Bots are back.
* A save that would remove every Bot, or every named memory store, was refused
  (``config.owner_marks``). Nothing was lost, so there is no button. Once per run.
* The owner turned the sandbox off where it can run, so an agent can rewrite the file. Once
  each time it goes off, also over restarts.

All three use the channel users cannot mute. They hold counts, times and version ids, never a
path, a Bot's name or a setting.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.config import bots_missing, live, owner_marks

logger = logging.getLogger(__name__)

#: Internal note key. Underscore-prefixed, so a pushed note's meta can never set it.
NOTE_KEY = "_config_loss"
#: Settings > Security at the card with **Put back** and the button that keeps the change.
CARD_URL = "/settings/security?highlight=security.bots-missing"
#: The Sandbox row, as the dashboard links it (``agentSandboxLink.ts``).
SANDBOX_URL = "/developer?tab=config&highlight=key%3Aagent.sandbox"
#: Owner-only WebSocket event: a loss was found or answered, so the card is read again.
WS_EVENT = "bots_missing_changed"

_TOLD_ATTR = "_config_loss_told"
_REFUSAL_TOLD_ATTR = "_config_loss_refusal_told"
_SANDBOX_TOLD_ATTR = "_config_loss_sandbox_told"
#: Set while a new note's record is only in memory: its log rewrite failed, so the next sync
#: writes again rather than leave a restart to read a log without it.
_UNSAVED_ATTR = "_config_loss_unsaved"
#: The kinds of the notes pushed since the last rewrite of the whole log landed: a note's own
#: mark looks only at its own kind. Absent after a restart, so a note read from the log is saved.
_UNSAVED_KINDS_ATTR = "_config_loss_unsaved_kinds"


def _notes(state: Any, kind: str) -> list[dict]:
    return [
        note
        for note in getattr(state, "_notification_log", ())
        if isinstance(record := note.get(NOTE_KEY), dict) and record.get("kind") == kind
    ]


def _open(state: Any, kind: str) -> list[dict]:
    return [note for note in _notes(state, kind) if not note[NOTE_KEY].get("resolved")]


def _push(state: Any, kind: str, record: dict[str, Any], **fields_: Any) -> None:
    from kiro_crew.notifications.bus import NotificationPayload

    note = state.notification_bus.push(
        NotificationPayload(
            source="system",
            channel="system.approval",
            # Not the channel's critical default: no agent turn waits on this.
            priority="default",
            kind="agent",
            group_key=f"config-loss:{kind}",
            **fields_,
        )
    )
    note[NOTE_KEY] = {"kind": kind, "resolved": False, **record}
    setattr(state, _UNSAVED_KINDS_ATTR, {*getattr(state, _UNSAVED_KINDS_ATTR, ()), kind})


def _unsaved(state: Any, kind: str) -> bool:
    return kind in getattr(state, _UNSAVED_KINDS_ATTR, ())


async def _close(state: Any, notes: list[dict]) -> bool:
    """Mark *notes* read and resolved, in one write each; whether any was written.

    One that could not be written stays open, in memory too, so the next sync tries again.
    """
    closed = False
    for note in notes:
        resolved = {NOTE_KEY: {**note[NOTE_KEY], "resolved": True}}
        closed |= await state.ack_notification(note.get("ts"), fields=resolved)
    return closed


async def _save(state: Any) -> None:
    # Unsaved until the rewrite says otherwise, so one that raises counts as unsaved.
    setattr(state, _UNSAVED_ATTR, True)
    saved = await state._rewrite_notifications_async()
    setattr(state, _UNSAVED_ATTR, saved is False)
    if saved is not False:
        # The rewrite writes every note.
        setattr(state, _UNSAVED_KINDS_ATTR, set())


async def _save_again(state: Any) -> None:
    if getattr(state, _UNSAVED_ATTR, False):
        await _save(state)


def _bots(count: int) -> str:
    return f"{count} Bot" if count == 1 else f"{count} Bots"


async def publish_loss(state: Any) -> None:
    """Raise the note for an open loss, and close the ones that are answered.

    The log only says what rang: an agent can write to it, so no loss is ever read from it.
    """
    opened = _open(state, "bots")
    await asyncio.to_thread(bots_missing.end_if_back)
    loss = bots_missing.loss()
    at = loss.at if loss else None
    done = [note for note in opened if note[NOTE_KEY].get("at") != at]
    # Kept apart from the log: the owner can delete the note, and that must not ring again.
    told = getattr(state, _TOLD_ATTR, None)
    rang = any(note[NOTE_KEY].get("at") == at for note in _notes(state, "bots"))
    fresh = loss is not None and told != at and not rang
    if fresh and loss is not None:
        _push(
            state,
            "bots",
            {"at": loss.at},
            title="Bots are missing from your settings",
            body=(
                f"Your settings now have {_bots(loss.now)}; before this change they had "
                f"{loss.before}. Put the earlier settings back, or keep the change if you made it."
            ),
            i18n={"id": "bots_missing", "params": {"count": loss.now, "before": loss.before}},
            url=CARD_URL,
            waits_on_person=True,
        )
    closed = await _close(state, done)
    if fresh:
        await _save(state)
    if fresh or closed or told != at:
        state.broadcast_ws_owners(WS_EVENT, {"open": loss is not None})
    setattr(state, _TOLD_ATTR, at)


async def _publish_refusal(state: Any) -> None:
    kind = await asyncio.to_thread(owner_marks.read, owner_marks.REFUSED_SAVE)
    if kind is None:
        return
    if not getattr(state, _REFUSAL_TOLD_ATTR, False):
        setattr(state, _REFUSAL_TOLD_ATTR, True)
        _refused(state, kind)
        await _save(state)
    # Dropped once the note is in the log: a restart before that tells again.
    if not _unsaved(state, "refused"):
        await asyncio.to_thread(owner_marks.drop, owner_marks.REFUSED_SAVE)


def _refused(state: Any, kind: str) -> None:
    stores = kind == owner_marks.STORES
    _push(
        state,
        "refused",
        {},
        title=(
            "A change that would remove all your memory stores was stopped"
            if stores
            else "A change that would remove all your Bots was stopped"
        ),
        body=(
            f"Your {'memory stores' if stores else 'Bots'} and settings are as they were. If you "
            "did not make this change, look for a script that saves settings."
        ),
        i18n={"id": "stores_loss_stopped" if stores else "bots_loss_stopped"},
    )


def _sandbox_is_off(cfg: Any) -> bool:
    """Off by the owner's choice, on a host that can run one. Blocks on the first call."""
    from kiro_crew import sandbox

    if cfg.agent.sandbox != "off" or cfg.agent.sandbox_allow_no_isolation is True:
        return False
    return sandbox.detect_backend("auto") != "none"


async def _publish_sandbox(state: Any) -> None:
    cfg = live.snapshot()
    if cfg is None:
        return
    off = await asyncio.to_thread(_sandbox_is_off, cfg)
    mark = await asyncio.to_thread(owner_marks.read, owner_marks.SANDBOX_OFF_TOLD)
    if not off:
        setattr(state, _SANDBOX_TOLD_ATTR, False)
        if mark is not None:
            await asyncio.to_thread(owner_marks.drop, owner_marks.SANDBOX_OFF_TOLD)
        await _close(state, _open(state, "sandbox"))
        return
    told = getattr(state, _SANDBOX_TOLD_ATTR, None)
    # The mark stands only for the note of this time off once it is in the log: one left from
    # a time this process saw end, or one whose note is not saved yet, goes.
    if mark is not None and (told is False or (told and _unsaved(state, "sandbox"))):
        await asyncio.to_thread(owner_marks.drop, owner_marks.SANDBOX_OFF_TOLD)
        mark = None
    if not told:
        setattr(state, _SANDBOX_TOLD_ATTR, True)
        logger.warning("The sandbox is off, so an agent can rewrite your Bots and settings.")
        if mark is None:
            _sandbox_note(state)
            await _save(state)
    # An earlier time off whose end could not be written: only the newest note stays open.
    await _close(state, _open(state, "sandbox")[:-1])
    # Marked once the note is in the log: a restart before that rings again.
    if mark is None and not _unsaved(state, "sandbox"):
        await asyncio.to_thread(owner_marks.put, owner_marks.SANDBOX_OFF_TOLD, "told")


def _sandbox_note(state: Any) -> None:
    _push(
        state,
        "sandbox",
        {},
        title="Agents can change your Kiro Crew settings",
        body=(
            "The sandbox is off, so an agent can rewrite your Bots and settings. Turn the "
            "sandbox on to stop that."
        ),
        i18n={"id": "sandbox_off"},
        url=SANDBOX_URL,
    )


async def publish(state: Any) -> None:
    """Called from the heartbeat's config sync, every 30 seconds."""
    for step in (_save_again, publish_loss, _publish_refusal, _publish_sandbox):
        try:
            await step(state)
        except Exception:  # noqa: BLE001 - one note must not keep the others back
            logger.debug("config loss notes: %s failed", step.__name__, exc_info=True)
