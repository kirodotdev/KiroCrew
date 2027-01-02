"""What waits in the chats of a Bot whose remote credential ended: only what the owner typed stays.

For :mod:`remote_woken`. A message counts as the owner's by the mark the gateway itself put on
its queue entry (``_directive_owner_origin``), never by its text. That mark is in memory alone,
and a session can edit the saved queue. So before the Bot is paused the record of woken Bots
names both what the owner typed (``kept``) and what goes (``done``), see :func:`at_end`.

After a restart an entry that ``kept`` names runs at Resume and one that ``done`` names goes. Any
other came in during the pause: it stays as a card, and the owner's press sends it.
"""

from __future__ import annotations

import asyncio
import hashlib
import sys
import uuid
from collections.abc import Callable, Collection, Iterable
from functools import partial
from typing import Any, Final, NamedTuple

from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY, RESTORED_SEND_CHOSEN_KEY

#: What a dropped piece was (a wire value, ``CrewPausedNoticeCard.tsx``).
TURN, WORKER_TURN, MESSAGE, REPORT = "turn", "worker", "message", "report"
#: How many pieces a notice names, how much of each it shows, and how much is scanned for that.
LISTED_MAX: Final = 50
_SHOWN_CHARS: Final = 80
_SCANNED_CHARS: Final = 1000
#: The rows that open a turn; a message that still waits is a ``queued`` row.
_OPENERS: Final = frozenset({"user", "inject", "nudge", "subagent"})
#: Names this start of the gateway: a click is in memory alone, so none outlasts it.
_START = uuid.uuid4().hex
_Names = Collection[str]


class Dropped(NamedTuple):
    """A piece of work that goes: what it was, its text, and an identity a retry finds again."""

    kind: str
    text: str
    ident: str


def _ident(*parts: Any) -> str:
    return hashlib.sha256("\0".join(map(str, parts)).encode("utf-8", "replace")).hexdigest()[:16]


async def turn_of(state: Any, chats: Collection[str], key: str) -> Dropped:
    """The turn of *key*, one of the Bot's *chats* or a worker of it, that an end drops: what it was
    asked, else the name of its chat. That row names it too, so a later turn there is another."""
    await read_rows(state, [key])
    return _turn(state, chats, key)


def _turn(state: Any, chats: Collection[str], key: str) -> Dropped:
    slot = state.get_slot(key)
    rows = getattr(slot, "messages", None) or []
    asked = (row for row in reversed(rows) if row.get("role") in _OPENERS and row.get("content"))
    row: dict[str, Any] = next(asked, {})
    text = row.get("content") or getattr(slot, "title", "") or ""
    opened = (row.get("meta") or {}).get("mid") or row.get("ts") or ""
    return Dropped(TURN if key in chats else WORKER_TURN, str(text), _ident(TURN, key, opened))


def listed(gone: list[Dropped], already: int = 0) -> list[dict[str, str]]:
    """*gone* as a notice that names *already* pieces adds it, up to :data:`LISTED_MAX`: one
    short line each, credentials masked before the cut."""
    from kiro_crew.crew_timeline import _SEED_RE
    from kiro_crew.member_goals import scrub_text

    out = []
    for kind, text, _ident in gone[: max(0, LISTED_MAX - already)]:
        sent = _SEED_RE.match(text)  # the line that names the sending session is no content
        text = text[sent.end() if sent else 0 :].strip()
        words = scrub_text(text[:_SCANNED_CHARS]).split()
        if len(text) > _SCANNED_CHARS:
            words = words[:-1] or words  # the scan may have cut a secret in two there
        line = " ".join(words)
        cut = len(line) > _SHOWN_CHARS
        out.append({"kind": kind, "text": line[: _SHOWN_CHARS - 1] + "…" if cut else line})
    return out


def _name(entry: dict[str, Any]) -> str:
    """The name of *entry* in the record: its id, and a hash of its text."""
    text = str(entry.get("content") or "").encode("utf-8", "replace")
    return f"{entry.get('id')}:{hashlib.sha256(text).hexdigest()}"


def _delivery(entry: dict[str, Any]) -> str:
    """The id a webhook's inbox keeps *entry* under, ``""`` for any other message."""
    from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY

    return str((entry.get("meta") or {}).get(DELIVERY_ID_META_KEY) or "")


def _is_owners(entry: dict[str, Any], kept: Collection[str]) -> bool:
    restored = bool(entry.get(RESTORED_QUEUE_KEY))
    return entry.get("_directive_owner_origin") is True or (restored and _name(entry) in kept)


def _piece(slot: Any, kind: str, entry: dict[str, Any]) -> Dropped:
    """*entry* of *slot* as a piece. A restart reads a report back as a message, so its identity
    does not say which it is."""
    name = _delivery(entry) or _name(entry)
    return Dropped(kind, str(entry.get("content") or ""), _ident("queued", slot.key, name))


def _stays(slot: Any, entry: dict[str, Any], done: Collection[str]) -> bool:
    """Whether *entry* stays in *slot* once the Bot is paused; *done*: what the record counted."""
    if entry.get(RESTORED_QUEUE_KEY):
        return _piece(slot, MESSAGE, entry).ident not in done
    return entry.get("_directive_owner_origin") is True


def _void(slot: Any, stays: Callable[[dict[str, Any]], bool]) -> list[Dropped]:
    """What waits in *slot* and goes: every report, and each message but those that *stays* names."""
    from kiro_crew.dashboard import stop_report_hold

    reports = [*slot._held_reports, *stop_report_hold._reports(slot)]
    gone = [e for e in slot._queue if e not in reports and not stays(e)]
    return [_piece(slot, kind, e) for kind, es in ((REPORT, reports), (MESSAGE, gone)) for e in es]


def runs_later(slot: Any) -> bool:
    """Whether what waits in *slot* starts a turn by itself. What a person's Stop holds does not."""
    from kiro_crew.dashboard import limit_continue, stop_report_hold

    if slot._pending_synthesis and not stop_report_hold.holds(slot):
        return True
    waits = [entry for entry in slot._queue if not _stays(slot, entry, ())]
    return bool(waits or limit_continue.armed_resume_iso(slot))


def _slots(state: Any, keys: Iterable[str]) -> list[Any]:
    return [slot for key in keys if (slot := state.get_slot(key)) is not None]


def limited(state: Any, keys: Iterable[str]) -> list[str]:
    """Those of *keys* whose turn waits for the usage limit to reset: nothing goes on with them."""
    from kiro_crew.dashboard import limit_continue

    return [slot.key for slot in _slots(state, keys) if limit_continue.armed_resume_iso(slot)]


def at_end(
    state: Any, chats: _Names, keys: _Names, kept: _Names
) -> tuple[list[str], list[Dropped]]:
    """What waits in the Bot's *chats* and its workers (*keys* names them all) when the credential
    ends: the names of what the owner typed, and what goes. *kept*: the names the record has. A
    restored entry that it does not name goes."""
    slots, owners = _slots(state, keys), partial(_is_owners, kept=kept)
    names = sorted(_name(entry) for slot in slots for entry in slot._queue if owners(entry))
    void = [one for slot in slots for one in _void(slot, owners)]
    return names, void + [_turn(state, chats, key) for key in limited(state, keys)]


def loaded(state: Any) -> bool:
    """Whether the reports kept over a restart were read back: before that they cannot go."""
    return getattr(state, "_mate_wakes_taken_back", False) is True


async def read_rows(state: Any, keys: Iterable[str]) -> None:
    """Read the rows of each restored chat of *keys* off the loop, before anything here does."""
    from kiro_crew.dashboard.state import load_window_off_loop

    for slot in _slots(state, keys):
        await load_window_off_loop(slot)


def _inboxes(state: Any) -> dict[str, dict[str, str]]:
    """Per chat, what :func:`read_inboxes` read: the text of each webhook message, by its id."""
    return vars(state).setdefault("_remote_ended_inboxes", {})


async def read_inboxes(state: Any, keys: Iterable[str]) -> None:
    """Read the webhook messages that wait in an inbox of each chat of *keys*, behind the one in
    its queue, before anything here drops what waits. Not one whose turn ran, as the chat's file
    says, its chat closed or not. Raises when an inbox or that file cannot be read."""
    from kiro_crew.channel_host.deliver import _ids_on_disk
    from kiro_crew.dashboard import webhook_inbox, webhook_wake_inbox
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key, slot_transcript_key

    for key in keys:
        found = await webhook_inbox.held_for(key) | await webhook_wake_inbox.held_for(key)
        gone = {one for chat, one in _webhooks(state) if chat == key}
        if found and (log := getattr(state, "conversation_log", None)) is not None:
            slot = state.get_slot(key)
            name = slot_transcript_key(key) if slot is None else slot_history_key(slot)
            gone |= await asyncio.to_thread(_ids_on_disk, log, name, {*found})
        _inboxes(state)[key] = {one: text for one, text in found.items() if one not in gone}


def to_reread(state: Any) -> set[str]:
    """The chats that are let go and whose inboxes were not read since: these hand nothing in."""
    return vars(state).setdefault("_remote_ended_rereads", set())


def _in_inbox(state: Any, key: str) -> dict[str, str]:
    """Those of the chat *key*, closed or not, without the ones in its queue, where the entry says
    what becomes of it, and the ones whose turn started, as ``webhook_settle`` knows them."""
    from kiro_crew.channel_host.deliver import _holds_delivery

    found = _inboxes(state).get(key, {})
    if not found or (slot := state.get_slot(key)) is None:
        return found
    there = {_delivery(entry) for entry in slot._queue}
    there |= {one for one in found if _holds_delivery(slot.messages, one)}
    return {one: text for one, text in found.items() if one not in there}


def _webhooks(state: Any) -> set[tuple[str, str]]:
    """``(chat, delivery id)`` of each dropped webhook message its inbox may still hold."""
    return vars(state).setdefault("_remote_ended_webhooks", set())


async def saved(state: Any, keys: Collection[str]) -> bool:
    """Whether what went is off the disk, so that no restart brings it back: out of the chats
    *keys*, the record of the reports and the webhooks' inboxes. Asked again, it tries again."""
    from kiro_crew.dashboard import mate_pending_writer, webhook_inbox, webhook_wake_inbox

    gone = [await asyncio.to_thread(state.flush_slot_now, slot) for slot in _slots(state, keys)]
    for one in [one for one in _webhooks(state) if one[0] in keys]:
        gone.append(
            await webhook_inbox.drop_card(*one) and await webhook_wake_inbox.drop_card(*one)
        )
        if gone[-1]:
            _webhooks(state).discard(one)
    return await mate_pending_writer.all_written(state) and False not in gone


def _clicks(state: Any, chat: str) -> list[str]:
    """The clicks that wait for *chat*'s next turn, those first that later ones pushed out."""
    from kiro_crew.dashboard import mate_thread_wakes as wakes

    pushed = wakes._user_action_drops(state).get(chat, 0)
    return ["[User action]"] * pushed + wakes._user_actions(state).get(chat, [])


def _clicks_gone(state: Any) -> dict[str, int]:
    """How many clicks were dropped in each chat: two equal ones are still two pieces."""
    return vars(state).setdefault("_remote_ended_clicks", {})


def waiting(state: Any, chats: _Names, keys: _Names, done: _Names) -> list[Dropped]:
    """What :func:`drop_rest` takes away, without the wakes that name no sender: those are
    cancelled, and no notice counts them."""
    from kiro_crew.dashboard import mate_thread_wakes as wakes

    out = []
    for chat in chats:
        for held in (wakes._pending(state), wakes._delivering(state)):
            for worker, one in held.get(chat, {}).items():
                title, reply = str(one.get("title") or ""), str(one.get("reply") or "")
                out.append(Dropped(REPORT, reply or title, _ident(REPORT, worker, title, reply)))
        for n, text in enumerate(_clicks(state, chat), _clicks_gone(state).get(chat, 0)):
            out.append(Dropped(MESSAGE, text, _ident("click", _START, chat, n)))
    for slot in _slots(state, keys):
        out += _void(slot, partial(_stays, slot, done=done))
    out += [_turn(state, chats, key) for key in limited(state, keys)]
    return out + _from_inboxes(state, keys)


def _from_inboxes(state: Any, keys: Collection[str]) -> list[Dropped]:
    return [
        Dropped(MESSAGE, text, _ident("queued", key, one))
        for key in keys
        for one, text in _in_inbox(state, key).items()
    ]


def drop_inboxes(state: Any, keys: Collection[str]) -> list[Dropped]:
    """Drop what :func:`read_inboxes` found for the chats *keys*; what it was."""
    gone = _from_inboxes(state, keys)
    for key in keys:
        _drop_webhooks(state, key, list(_in_inbox(state, key)))
        _inboxes(state).pop(key, None)
    return gone


def drop_rest(
    state: Any, chats: _Names, keys: _Names, done: _Names, kept: _Names = ()
) -> list[Dropped]:
    """Take what goes from the Bot's *chats* and its workers, of which *keys* names every one;
    what it was. *done* and *kept*: what the record says, if it still stands. No await: nothing
    can start in between."""
    gone = waiting(state, chats, keys, done)
    for chat in chats:
        _drop_reports(state, chat)
    drop_inboxes(state, keys)
    for slot in _slots(state, keys):
        _drop_queued(state, slot, done, kept)
    return gone


def _drop_webhooks(state: Any, key: str, ids: list[str]) -> None:
    """No inbox of the chat *key* hands in its messages *ids* any more."""
    from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY

    _webhooks(state).update((key, one) for one in ids)
    for name in ("webhook_inbox", "webhook_wake_inbox"):
        if (inbox := sys.modules.get(f"kiro_crew.dashboard.{name}")) is not None:
            inbox.note_dropped(key, [{"meta": {DELIVERY_ID_META_KEY: one}} for one in ids])


def _drop_reports(state: Any, root: str) -> None:
    """The workers' reports and the clicks that wait for the Bot's next turn, and each wake that
    names no sender. The wakes of the owner's programs and of the apps stay: the gateway keeps
    them under the sender's name, and asks again whether that one may wake the Bot."""
    from kiro_crew import members
    from kiro_crew.apps.execution import APP_NAME_RE
    from kiro_crew.dashboard import mate_thread_wakes as wakes
    from kiro_crew.dashboard.crew_api_owner_bot_wake import is_owner_entry
    from kiro_crew.dashboard.handlers.guide_turn_origin import take_answered_cards

    _clicks_gone(state)[root] = _clicks_gone(state).get(root, 0) + len(_clicks(state, root))
    wakes._user_actions(state).pop(root, None)
    wakes._user_action_drops(state).pop(root, None)
    take_answered_cards(state, root)  # else the next click's turn passes for an answer to them
    if slug := members.slug_from_dm_slot_key(root):
        wakes.forget_reports_of(state, slug)
    nobodys = {
        name: list(refs)
        for name, refs in wakes.app_wakes(state).get(root, {}).items()
        if not (is_owner_entry(name) or APP_NAME_RE.fullmatch(name))
    }
    wakes._take_app_refs(state, root, nobodys)


def _drop_queued(state: Any, slot: Any, done: Collection[str], kept: Collection[str]) -> None:
    """As a rewind drops the messages behind it: each sender and each open card is told."""
    from kiro_crew.dashboard import (
        decision_cards_busy,
        limit_continue,
        session_control,
        steer_retract,
        stop_report_hold,
    )
    from kiro_crew.dashboard.chat_utils import _remove_queued_by_id
    from kiro_crew.dashboard.queue_removal import save_removal

    stop_report_hold.discard(state, slot)  # the sub-agents' reports, and the turn that sums them up
    limit_continue.cancel(slot.key)  # a turn that waits for the usage limit to reset
    gone = [entry for entry in slot._queue if not _stays(slot, entry, done)]
    slot._queue[:] = [entry for entry in slot._queue if _stays(slot, entry, done)]
    for entry in slot._queue:
        if entry.get(RESTORED_QUEUE_KEY) and _name(entry) in kept:
            entry[RESTORED_SEND_CHOSEN_KEY] = True  # Resume sends it, as without a restart
    if gone:
        slot._dirty = True
        save_removal(state, slot, gone)
    _drop_webhooks(state, slot.key, [one for entry in gone if (one := _delivery(entry))])
    for entry in gone:
        _remove_queued_by_id(slot.messages, entry["id"])
        steer_retract.settle_cancelled_requeue(state, slot, entry)
        session_control.notify_send_origin_discarded(
            state,
            entry_meta=entry.get("meta"),
            target_slot=slot,
            text=entry.get("content") or "",
            cause=session_control.SEND_DISCARD_QUEUE_CANCEL,
        )
        state.broadcast_ws("queue_cancel", {"slot": slot.key, "queue_id": entry["id"]})
    decision_cards_busy.reopen_discarded(state, [entry.get("meta") for entry in gone])
