"""Queue storage and delivery-ledger operations for dashboard chat slots."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.channel_prompt import PROMPT_ON_CHANNEL_META_KEY
from kiro_crew.dashboard.chat_paste_meta import PASTES_META_KEY
from kiro_crew.history_derivation import TRANSCRIPT_HEADER_MAX_BYTES
from kiro_crew.shared_crew.turn_sender import merge as merge_senders
from kiro_crew.slack.sender_label import SENDER_META_KEY
from kiro_crew.tracing import steps as trace_steps

if TYPE_CHECKING:
    from kiro_crew.shared_crew.turn_sender import Senders
    from kiro_crew.subagent import SubagentDelivery

logger = logging.getLogger(__name__)

# This is well above the slot queue's legitimate in-flight set.  Eviction only
# bounds orphaned bookkeeping; an evicted agent remains recoverable on restart.
MAX_PENDING_SUBAGENT_DELIVERIES = 128

#: Cap on a slot's LIVE in-memory queue, shared by every producer that guards
#: an append against a full queue. One named constant because two bare
#: literals bounding the same population drift: the cron origin-injection path
#: (handlers/messaging.py) evicts the OLDEST entry at this cap, while the
#: MCP-App message path (handlers/mcp_apps.py) refuses the NEWEST — different
#: overflow semantics on purpose (a cron notification is periodic and
#: regenerates; an app message is a one-shot user action whose producer can be
#: told 429) — but the SIZE they guard is the same queue.
MAX_LIVE_QUEUE_ENTRIES = 50

#: How many queued user prompts one session's metadata line carries, and how
#: many a restore admits back. Front-first, because the front is what runs
#: first: an over-cap queue keeps the entries closest to delivery.
MAX_DURABLE_QUEUE_ENTRIES = 32

#: Byte budget for the whole serialized ``queued_prompts`` value. It rides the
#: ONE metadata line, which export, pins and ``/note`` read only up to
#: ``TRANSCRIPT_HEADER_MAX_BYTES`` and treat as unreadable past it, so the budget
#: keeps the queue alone under that ceiling with 16 KiB left for the line's other
#: fields and a pin. Entries are admitted front-first until the budget
#: is spent; a prompt is never truncated, because a shortened prompt replayed as the
#: user's own words is worse than one reported as not carried.
MAX_DURABLE_QUEUE_BYTES = TRANSCRIPT_HEADER_MAX_BYTES - 16 * 1024

#: Bytes of queued prompts a restore admits (:func:`sanitize_restored_queue`). Wider
#: than the writer's budget because a line can carry a queue saved under a larger
#: one: an entry the writer would not keep still comes back live, its card marked as
#: not surviving a restart (:func:`refused_durable_ids`), and the restore leaves the
#: slot owing the save that keeps what fits (:func:`restored_queue_signature`). It is
#: the bound on what one line can make the process retain.
MAX_RESTORED_QUEUE_BYTES = 256_000

#: How many raw entries a restore INSPECTS, as distinct from how many it keeps.
#: A retention cap bounds this gateway's own writes; it does not bound a line
#: that was edited or corrupted outside the gateway into carrying a million
#: entries. The apply phase that calls :func:`sanitize_restored_queue` is
#: loop-affine (``_apply_recent_session``), so a scan proportional to the file's
#: content — even a cheap per-item scan — is startup work the event loop cannot
#: shed, and it blocks chat and heartbeat while it runs. Comfortably above the
#: retention cap so an ordinary line with a few dropped entries still restores
#: everything it should; entries past it are reported as not restored, never
#: silently ignored.
MAX_DURABLE_QUEUE_SCAN = 4 * MAX_DURABLE_QUEUE_ENTRIES

#: Queue-entry keys the durable copy carries. Everything else on an entry is
#: process-local plumbing (retry callbacks, synthetic payloads) or is
#: deliberately excluded — see :func:`durable_queue_entries`.
#:
#: ``_directive_user_origin``, ``_directive_channel_origin``,
#: ``_directive_owner_origin`` and ``_directive_teammate_origin`` are NOT here, and
#: their absence is a security property rather than an omission. They record that
#: an entry's words arrived from an authenticated human (the owner, for the third),
#: and the drain turns that into real authority: ``chat_runner`` reduces the consumed entries' flags into
#: ``producer_is_user_facing``, which admits user-surface and self-arming
#: directives and exempts them from the LINKED containment constraint. The
#: transcript this value is written to is an ordinary readable-writable file in
#: the crew home, not a write-protected one, so anything restored from it is
#: attacker-supplied for the purposes of that decision. Persisting provenance
#: that a later reader cannot distinguish from a hand-edited line would hand
#: human authority to whoever can write the file, so provenance is not carried
#: across a restart at all and restored entries fail closed to non-directive.
#: Marks an entry this process RESTORED rather than accepted. Process-local by
#: construction -- the writer emits only :data:`_DURABLE_QUEUE_KEYS`, so a
#: hand-edited line cannot clear it and cannot forge it either.
#:
#: It exists because dropping provenance is only half a fail-closed rule. A
#: restored entry carries no actor, and "no actor" resolves to ``user`` in the
#: drain -- which is exactly the arm ``model.route`` admits. So the absence has to
#: be readable as "unknown" rather than as "the person's", and this key is what a
#: consumer asks instead of trying to tell the two apart from the actor alone.
RESTORED_QUEUE_KEY = "_restored_from_disk"

#: The Slack channels a channel-origin entry's words were typed in. Turn
#: admission checks the entry's turn against these channels' configured agents.
#: Unlike the provenance flags above, it is a RESTRICTION, never authority: it
#: can only refuse a turn, so it is persisted (under
#: :data:`DURABLE_SOURCE_CHANNELS_KEY`) and a restored entry is still judged by
#: the channel its words came from. A hand edit that adds one only narrows.
SOURCE_CHANNELS_KEY = "_directive_source_channels"
#: Entry key: the drain took the entry off the queue because its chat changed (a new
#: link, mirror or session), not because of a Stop or newer input. For the turn that
#: queued it as its own recovery and still holds it (``_notify_turn_tail``).
ADMISSION_DROPPED_KEY = "_admission_dropped"
#: Entry key: the sender line a recovery's first attempt stamped (``_queue_recovery``).
RECOVERY_SENDER_KEY = "_recovery_sender"
#: Entry key: the agent a queued sub-agent completion, or a verbatim requeue of its
#: turn, reports as (``queue_report.reported_agent``). Gateway-written and
#: process-local: a kinded entry is not durable, and an edit removes it.
REPORT_AGENT_KEY = "_report_agent"
#: Entry key: the chat whose live send queued the entry, set only for the slot's verified
#: creator (``background_tasks.creator_vouches``, asked again when the turn opens). Never
#: durable: the session file is agent-editable, so a stored sender would be forgeable.
LIVE_SENDER_KEY = "_live_sender"
#: Entry key: the opener of the turn whose card this entry passes the answer of on, or a
#: retry of such a turn (``approval_opener``): the approval answers this entry's turn, and
#: no other's. Gateway-written and never durable, as the sender above.
APPROVAL_OPENER_KEY = "_approval_opener"
#: Entry key: what the person typed in the turn that a retry or a Continue goes on with, where
#: the check of Approve for me could not read that turn's prompt to its end
#: (``typed_commands``). Gateway-written and never durable, as the sender above.
TYPED_FOR_CHECK_KEY = "_typed_for_check"
#: Entry key: the ``(server, bot, conversation)`` a channel message came from, so the
#: turn a drain starts may reply there in text without asking
#: (``channel_host.reply_grant``). A merge run ends where it differs. Gateway-written
#: and never durable, as the sender above: a restart or an edit drops it, and the reply
#: asks again.
CHANNEL_REPLIES_KEY = "_channel_replies"
#: Entry key: the card mark this entry carries is an untrusted chat app sender's, no page's
#: (``_run_chat``'s ``_outside_sender``). Gateway-written and never durable, as the sender
#: above: after a restart or an edit its turn is held to what a page's may do.
OUTSIDE_SENDER_KEY = "_outside_sender"
#: Group id a signed-out turn stamps on entries it puts back; the group drains alone.
PUT_BACK_KEY = "_signout_put_back"
#: How many put-back entries share one row: it is theirs only when they drain together.
SHARED_ROW_KEY = "_signout_shared_row"
#: The durable spelling of a put-back entry's group and the ``meta.mid`` of the row
#: it went back under, kept only for an entry with that row to itself: a restored
#: card is sent on its own, so a merged group's cards could never reuse their row.
#: It only names a row the transcript already holds, so a restored entry reuses that
#: row instead of writing its words twice; it grants nothing, and the restored entry
#: still waits for a person.
DURABLE_PUT_BACK_KEY = "put_back"

#: The durable spelling of :data:`SOURCE_CHANNELS_KEY` on a persisted entry.
DURABLE_SOURCE_CHANNELS_KEY = "source_channels"

#: Stands in for a persisted source channel that cannot be read back. Admission
#: refuses a turn that carries it: the channel the words came from is unknown,
#: so the agent it requires cannot be established.
UNREADABLE_SOURCE_CHANNEL = "<unreadable>"


def _named_channels(channels: tuple[str, ...]) -> tuple[str, ...]:
    """The channel ids in *channels* that name a channel."""
    return tuple(ch for ch in channels if isinstance(ch, str) and ch)


def stamp_source_channels(owner: Any, queue_id: str, channels: tuple[str, ...]) -> None:
    """Record *channels* on the queued entry *queue_id*. Called right after the
    append that returned the id, with nothing suspending between the two."""
    clean = _named_channels(channels)
    if not clean:
        return
    for item in getattr(owner, "_queue", None) or ():
        if isinstance(item, dict) and item.get("id") == queue_id:
            item[SOURCE_CHANNELS_KEY] = clean
            return


def stamp_live_sender(owner: Any, queue_id: str, sender_key: str) -> None:
    """Record *sender_key* on the queued entry *queue_id* (:data:`LIVE_SENDER_KEY`)."""
    if not sender_key:
        return
    for item in owner._queue:
        if item.get("id") == queue_id:
            item[LIVE_SENDER_KEY] = sender_key
            return


def stamp_typed_for_check(owner: Any, queue_id: str, typed: "str | None") -> None:
    """Record *typed* on the queued entry *queue_id* (:data:`TYPED_FOR_CHECK_KEY`)."""
    for item in owner._queue if typed is not None else ():
        if item.get("id") == queue_id:
            item[TYPED_FOR_CHECK_KEY] = typed
            return


def stamp_channel_replies(owner: Any, queue_id: str, replies: frozenset) -> None:
    """Record *replies* on the queued entry *queue_id* (:data:`CHANNEL_REPLIES_KEY`)."""
    if not replies:
        return
    for item in owner._queue:
        if item.get("id") == queue_id:
            item[CHANNEL_REPLIES_KEY] = frozenset(replies)
            return


def stamp_outside_sender(owner: Any, queue_id: str) -> None:
    """Mark the queued entry *queue_id* as an untrusted sender's (:data:`OUTSIDE_SENDER_KEY`)."""
    for item in owner._queue:
        if item.get("id") == queue_id:
            item[OUTSIDE_SENDER_KEY] = True
            return


def batch_channel_replies(consumed: list[dict[str, Any]]) -> frozenset:
    """The :data:`CHANNEL_REPLIES_KEY` mark *consumed* shares, or none when its entries
    do not all carry the same one (a merge run never joins two; this holds for any
    other batch too)."""
    from kiro_crew.channel_host.reply_grant import marks

    found = {marks(item.get(CHANNEL_REPLIES_KEY)) for item in consumed}
    return found.pop() if len(found) == 1 else frozenset()


def stamp_approval_opener(owner: Any, queue_id: str, opener: str) -> None:
    """Record *opener* on the queued entry *queue_id* (:data:`APPROVAL_OPENER_KEY`)."""
    if not opener:
        return
    for item in owner._queue:
        if item.get("id") == queue_id:
            item[APPROVAL_OPENER_KEY] = opener
            return


def batch_live_sender(consumed: list[dict[str, Any]]) -> str:
    """The one :data:`LIVE_SENDER_KEY` behind every entry of *consumed* the owner did not
    write; empty when they name two, or one names none."""
    senders = {
        item.get(LIVE_SENDER_KEY, "")
        for item in consumed
        if item.get("_directive_owner_origin") is not True
    }
    return senders.pop() if len(senders) == 1 else ""


def source_channels_of(item: Any) -> tuple[str, ...]:
    """The source channels stamped on a queue entry; empty when none are."""
    raw = item.get(SOURCE_CHANNELS_KEY) if isinstance(item, dict) else None
    if not isinstance(raw, tuple):
        return ()
    return tuple(ch for ch in raw if isinstance(ch, str) and ch)


#: Marks a restored entry the user picked with a card's "run this next" while a
#: turn was running. That click promotes the card and stops the turn, and the
#: turn's end drains the queue with no card named, so the drain reads this mark
#: to run the chosen card instead of holding it like every other restored entry.
#: Process-local for the same reason as :data:`RESTORED_QUEUE_KEY`: the writer
#: never emits it, so a restart forgets the choice and the card waits again.
RESTORED_SEND_CHOSEN_KEY = "_restored_send_chosen"

#: Marks a restored entry :func:`drain_restored_parked_sends` accepted to send: its
#: durable parked work row proves it was admitted, so the startup drain starts it
#: once memory is ready. Process-local like the keys above, and dropped when that
#: drain's attempt ends (:func:`_release_boot_acceptance`).
RESTORED_BOOT_ACCEPTED_KEY = "_restored_boot_accepted"


def is_held_queue_entry(item: dict[str, Any]) -> bool:
    """Whether *item* waits for a person: a restored card nobody chose, and not a
    parked send the startup drain accepted. The slot frame's ``queue_held_depth``
    and the session status count these as no work coming."""
    return bool(item.get(RESTORED_QUEUE_KEY)) and not (
        item.get(RESTORED_SEND_CHOSEN_KEY) or item.get(RESTORED_BOOT_ACCEPTED_KEY)
    )


def holds_sendable_entry(queue: Any) -> bool:
    """Whether *queue* holds an entry a drain sends on its own: any entry that is
    not held (:func:`is_held_queue_entry`). A queue of held cards alone is idle."""
    return any(not is_held_queue_entry(item) for item in queue or ())


def without_notices(queue: Any) -> list[Any]:
    """*queue* less its automation notices: one queued in an idle chat waits for the
    next turn and starts none."""
    from kiro_crew.dashboard.chat_utils_injected_rows import AUTOMATION_NOTICE_KIND

    return [item for item in queue or () if item.get("kind") != AUTOMATION_NOTICE_KIND]


#: Marks the entry a ``session_run_queued`` chose on a running target. The verb
#: promotes it and stops the turn, and the turn's end drain reads this mark to run
#: exactly that entry next, past the child-work hold as the idle Run now does. The
#: mark lives on the entry, so it ends when the entry runs or leaves the queue.
#: Process-local like :data:`RESTORED_SEND_CHOSEN_KEY`: the writer never emits it.
RUN_NOW_CHOSEN_KEY = "_run_now_chosen"


def clear_run_now_choice(slot: Any) -> None:
    """Drop every :data:`RUN_NOW_CHOSEN_KEY` mark on *slot*; a later choice replaces it."""
    for item in getattr(slot, "_queue", None) or ():
        if isinstance(item, dict):
            item.pop(RUN_NOW_CHOSEN_KEY, None)


def run_now_chosen_id(slot: Any) -> str | None:
    """The id of the queued entry :data:`RUN_NOW_CHOSEN_KEY` marks on *slot*, if any.

    An entry a person has since edited carries their stamp and is theirs, so its
    mark does not run it past the hold.
    """
    # Deferred: chat_delivery imports this module.
    from kiro_crew.dashboard.chat_delivery import queue_entry_is_user_origin

    return next(
        (
            item.get("id")
            for item in getattr(slot, "_queue", None) or ()
            if isinstance(item, dict)
            and item.get(RUN_NOW_CHOSEN_KEY)
            and not queue_entry_is_user_origin(item)
        ),
        None,
    )


_DURABLE_QUEUE_KEYS: tuple[str, ...] = (
    "id",
    "content",
    "meta",
    # A tab can hold a card at its last revision across a restart; restoring the
    # counter keeps the next edit above it, so the tab's ordering guard accepts it.
    "edit_rev",
)


def _is_durable_queue_entry(item: Any) -> bool:
    """True when *item* is a queued prompt a restart may hand back.

    The queue holds two populations and only one of them survives its process.
    A plain user prompt is the user's own words, waiting for the running turn
    to end: nothing outside the queue holds it, so losing it loses speech.
    Everything else in the queue is a SYSTEM entry whose meaning is bound to
    live state this process is about to lose:

    - an entry carrying ``_on_consumed`` / ``_on_irreversibly_consumed``
      acknowledges the exact automatic payload that failed, and the callback
      does not survive the restart — replaying the text without it
      acknowledges nothing;
    - an entry carrying a ``payload`` is a synthetic recovery continuation
      (``is_synthetic_payload_item``), which dispatches an action a dead turn
      announced;
    - an entry carrying a ``kind`` is an injection whose producer is gone: a
      cron notification, a subagent completion, a plan approval. Its content
      names an event, and a restart is not that event happening again.

    One kind is the exception: a heartbeat prompt (``HEARTBEAT_PROMPT_KIND``)
    carries a finished task's report, which nothing else delivers into this
    chat, so it is kept as the plain prompt it would be without the kind. The
    writer emits no kind (:data:`_DURABLE_QUEUE_KEYS`) and the reader restores
    none (:func:`sanitize_restored_queue`), so the restored entry is that plain
    prompt: what a heartbeat prompt queued with no kind restores as.
    """
    # circular import: chat_utils_injected_rows imports this module.
    from kiro_crew.dashboard.chat_utils_injected_rows import HEARTBEAT_PROMPT_KIND

    if not isinstance(item, dict):
        return False
    content = item.get("content")
    if not isinstance(content, str) or not content:
        return False
    if item.get("_on_consumed") is not None or item.get("_on_irreversibly_consumed") is not None:
        return False
    if item.get("payload"):
        return False
    kind = item.get("kind")
    if kind and kind != HEARTBEAT_PROMPT_KIND:
        return False
    return True


def durable_queue_entries(queue: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The json-safe copies of *queue* a metadata writer may persist.

    Copies rather than aliases, so a later in-memory mutation cannot rewrite a
    dict a writer is holding. ``meta`` rides along VERBATIM (through one json
    round-trip that also proves the writer can serialize it): it carries the
    admission-time containment snapshot the drain re-validates against, and an
    entry without one fails closed into the full current-constraint set — so
    dropping it would make a restored prompt refusable for a boundary its
    author was never subject to.

    An entry whose ``meta`` cannot be serialized keeps its content and loses
    only the metadata, because the prompt is the part that cannot be
    reconstructed.

    Pure: an over-cap queue is reported by the SAVE that writes the value, not
    from here (see :func:`count_durable_candidates`). This runs on every flush
    tick through ``queue_persist_pending`` and inside a retried snapshot, so a
    warning here would repeat for as long as the queue stayed over the cap.
    """
    out: list[dict[str, Any]] = []
    budget = MAX_DURABLE_QUEUE_BYTES
    queue = list(queue)
    # A decision card's answer was told taken because it was in the saved queue, so an
    # entry put before it later does not push it out: answers are counted first. One
    # still being saved (``_saving``) has only the room behind what waits already.
    taken = [i for i in queue if _is_card_answer(i)]
    rest = [i for i in queue if not _is_card_answer(i)] if taken else queue
    for item in taken + rest:
        if not _is_durable_queue_entry(item):
            continue
        if len(out) >= MAX_DURABLE_QUEUE_ENTRIES:
            continue
        entry: dict[str, Any] = {}
        for key in _DURABLE_QUEUE_KEYS:
            if key not in item:
                continue
            value = item[key]
            if key == "meta":
                try:
                    value = json.loads(json.dumps(value))
                except (TypeError, ValueError):
                    continue
                if not isinstance(value, dict):
                    continue
                # Each paste block repeats a span of ``content``, so keeping
                # them would store the paste twice and could push a long send
                # past the budget. A restored send's row shows the full text
                # instead of chips; no words are lost.
                value.pop(PASTES_META_KEY, None)
                value = _without_card_page(value)
            entry[key] = value
        entry_id = entry.get("id")
        if not isinstance(entry_id, str) or not entry_id:
            continue
        # The source channel rides along as a restriction (SOURCE_CHANNELS_KEY).
        channels = source_channels_of(item)
        if channels:
            entry[DURABLE_SOURCE_CHANNELS_KEY] = list(channels)
        put_back = _durable_put_back(item)
        if put_back:
            entry[DURABLE_PUT_BACK_KEY] = put_back
        # ``_room``: what a steered card answer may still gain (``decision_cards_busy``).
        cost = len(json.dumps(entry)) + item.get("_room", 0)
        if cost > budget:
            continue
        budget -= cost
        out.append(entry)
    if taken:
        place = {i.get("id"): at for at, i in enumerate(queue) if isinstance(i, dict)}
        out.sort(key=lambda entry: place[entry["id"]])
    return out


def _without_card_page(meta: dict[str, Any]) -> dict[str, Any]:
    """*meta* without an answered card's page, which the card's own record still holds.

    A page is up to 128 KB, more than the whole line may carry. The drain takes it back
    from the record (``decision_cards_busy.put_pages_back``).
    """
    from kiro_crew.dashboard.decision_card_face import without_page

    return without_page(meta)


def _is_card_answer(item: Any) -> bool:
    """Whether *item* is a decision card's answer the queue has taken."""
    from kiro_crew.dashboard.chat_utils_injected_rows import DECISION_CARD_ID_META_KEY

    meta = item.get("meta") if isinstance(item, dict) else None
    return isinstance(meta, dict) and bool(
        meta.get(DECISION_CARD_ID_META_KEY) and not item.get("_saving")
    )


def count_durable_candidates(queue: list[dict[str, Any]]) -> int:
    """How many entries in *queue* are user prompts a restart could hand back.

    Paired with ``len(durable_queue_entries(queue))``, the difference is exactly
    how many accepted prompts the bounds refuse to persist. The send that
    accepted them is NOT rejected for it — refusing a queued send would take the
    user's words away at the one moment they cannot be re-typed from the
    transcript — so the count is what makes the shortfall visible instead of
    silent.

    Both halves must come from ONE read of the queue: see
    :func:`durable_queue_view`.
    """
    return sum(1 for item in queue if _is_durable_queue_entry(item))


def warn_if_not_durable(queue: list[dict[str, Any]], entry_id: str, slot_key: str) -> bool:
    """Report an accepted prompt the durable write will not keep. True when kept.

    The bounds refuse to persist an entry past the count cap or the byte budget,
    and the send is still ACCEPTED: refusing a queued send takes the user's words
    away at the one moment they cannot be re-typed from the transcript. That
    leaves the accept as the only place the difference can be told, and it has to
    be told somewhere — an accepted prompt that a restart drops is the exact
    silence this whole change exists to end, so it must not move from the prompt
    to its acknowledgment and stop there.

    So it is told at WARNING in the gateway log, naming the slot, the entry, how
    many candidates the queue holds and how many the write keeps. Both the
    verdict and the reason are read off the writer's OWN output rather than
    re-derived: an entry absent from a full set was refused by the count cap, and
    absent from a short one by the byte budget. The two ceilings interact — a
    large prompt can be refused at position 3 — so anything that re-implemented
    them here would answer differently from the writer for exactly the entries
    this exists to report.
    """
    if not entry_id:
        return False
    snapshot = list(queue)
    kept = durable_queue_entries(snapshot)
    if any(entry.get("id") == entry_id for entry in kept):
        return True
    candidates = count_durable_candidates(snapshot)
    reason = (
        "queue holds the {} durable entries it may".format(MAX_DURABLE_QUEUE_ENTRIES)
        if len(kept) >= MAX_DURABLE_QUEUE_ENTRIES
        else "entry does not fit the {}-byte durable budget".format(MAX_DURABLE_QUEUE_BYTES)
    )
    logger.warning(
        "Slot %s queued prompt %s is accepted but NOT persisted (%s); "
        "%d candidate(s) queued, %d carried, so a restart before it runs drops it",
        slot_key,
        entry_id,
        reason,
        candidates,
        len(kept),
    )
    return False


def refused_durable_ids(queue: list[dict[str, Any]]) -> set[str]:
    """The ids of the queued user prompts the durable write will not keep, read off
    :func:`durable_queue_entries`' own output as :func:`warn_if_not_durable` is."""
    kept = {entry["id"] for entry in durable_queue_entries(queue)}
    return {item["id"] for item in queue if _is_durable_queue_entry(item)} - kept


def durable_queue_view(queue: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """The durable entries of *queue* and its candidate count, from ONE read.

    The shortfall the save reports is ``count - len(entries)``, and that
    subtraction is only true of a single observation. Taking the two halves from
    separate reads of a LIVE queue makes an ordinary prompt that merely arrived
    between them look like one the bounds refused: the operator is then told a
    prompt exceeded the durable bounds when it is simply owed to the next save.
    A list copy is what makes the pair one observation.
    """
    snapshot = list(queue)
    return durable_queue_entries(snapshot), count_durable_candidates(snapshot)


def queue_persist_signature(entries: list[dict[str, Any]]) -> str:
    """A stable identity for one durable queue value.

    The periodic flush compares this against what it last wrote, which is what
    makes durability independent of the call site: a queue mutated in place —
    a reorder, a plan-approval filter, a force-stop clear — drifts from the
    persisted signature and is picked up on the next pass, without every such
    site having to remember to mark the slot dirty.
    """
    return hashlib.sha256(
        json.dumps(entries, sort_keys=True, ensure_ascii=False).encode("utf-8", "replace")
    ).hexdigest()


#: The signature of an empty queue, and the value a fresh slot starts at. A
#: slot with nothing queued owes no write: starting it here rather than at ``""``
#: is what keeps the drift check from making every newborn slot save itself once
#: — a save rewrites the transcript, and an unnecessary one invalidates every
#: cache keyed on the file's mtime (the session-intent summary among them). A
#: queue that WAS persisted and has since emptied still drifts, because its
#: stored signature is that of the non-empty value.
EMPTY_QUEUE_SIGNATURE = queue_persist_signature([])


def restored_queue_signature(source: list[dict[str, Any]]) -> str:
    """The queue witness a restore stamps for a slot whose durable source is *source*.

    ``""`` when the writer keeps fewer of *source*'s entries than it counts as
    candidates, which is a line carrying a queue saved under a larger budget than
    the writer's: ``""`` never equals a queue's signature, so
    ``queue_persist_pending`` is true and the first flush rewrites the line with the
    part that fits. Otherwise the signature of what the writer keeps, so the restore
    owes no write and the first flush re-persists only a queue that changed. Both
    halves come from one read of *source* (:func:`durable_queue_view`).
    """
    kept, candidates = durable_queue_view(source)
    return "" if len(kept) < candidates else queue_persist_signature(kept)


def _restored_source_channels(item: dict[str, Any]) -> tuple[str, ...]:
    """The source-channel restriction of a persisted entry.

    Restored because it can only refuse a turn. A value present but not a list
    of channel ids fails closed to :data:`UNREADABLE_SOURCE_CHANNEL`, which
    admission refuses; an absent key restores no restriction.
    """
    if DURABLE_SOURCE_CHANNELS_KEY not in item:
        return ()
    raw = item.get(DURABLE_SOURCE_CHANNELS_KEY)
    if (
        not isinstance(raw, list)
        or not raw
        or len(raw) > 8
        or not all(isinstance(ch, str) and ch and len(ch) <= 64 for ch in raw)
    ):
        return (UNREADABLE_SOURCE_CHANNEL,)
    return tuple(raw)


def _durable_put_back(item: dict[str, Any]) -> dict[str, Any] | None:
    """The :data:`DURABLE_PUT_BACK_KEY` value of a put-back entry with a row to itself."""
    if isinstance(pending := item.get(DURABLE_PUT_BACK_KEY), dict):
        # Restored and not yet put back under its row: the window has not loaded.
        return dict(pending)
    row = item.get("_responsive_row")
    mid = (row.get("meta") or {}).get("mid") if isinstance(row, dict) else None
    group = item.get(PUT_BACK_KEY)
    if item.get(SHARED_ROW_KEY, 1) != 1:
        return None
    if not (isinstance(group, str) and group and isinstance(mid, str) and mid):
        return None
    return {"group": group, "row": mid}


def _restored_put_back(item: dict[str, Any]) -> dict[str, Any] | None:
    """A persisted entry's :data:`DURABLE_PUT_BACK_KEY` value, when well formed."""
    raw = item.get(DURABLE_PUT_BACK_KEY)
    if not isinstance(raw, dict):
        return None
    group, row = raw.get("group"), raw.get("row")
    if not all(isinstance(v, str) and 0 < len(v) <= 64 for v in (group, row)):
        return None
    return {"group": group, "row": row}


def sanitize_restored_queue(raw: object) -> list[dict[str, Any]]:
    """Validate a persisted ``queued_prompts`` value back into queue entries.

    On-disk metadata is a trust boundary (the file can be edited or corrupted
    outside the gateway), so every field is re-checked instead of trusted, and
    anything the durable writer never emits is dropped rather than carried: a
    restored entry must not arrive wearing a ``kind``, a ``payload``, or a
    callback key, because each of those changes what the drain DOES with it.

    Provenance is dropped for the same reason and matters most:
    ``_directive_user_origin``, ``_directive_channel_origin``,
    ``_directive_owner_origin``, ``_directive_teammate_origin`` and the entry's ``meta`` turn actor are never
    restored. The server-only sound mark is restored only when False, because
    False can add a chime while True could silence a person's words. A restored
    entry is non-directive and actor-less by construction. The drain
    reduces the consumed entries' flags into the authenticated-human authority a
    directive is admitted under, and this line is an ordinary writable file — a
    carried flag would be authority granted to whoever edited it. The writer does
    not emit them either (:data:`_DURABLE_QUEUE_KEYS`); dropping them here is the
    reader's half of the same rule, so a hand-added flag buys nothing.

    ``meta``'s admission-time containment snapshot goes the same way, and the
    asymmetry there is sharper still. The drain's re-check
    (``newly_held_constraints``) treats a constraint the entry recorded as
    already-held as "not a change", so an ABSENT snapshot fails closed against
    every currently-held constraint while a FORGED all-True one reports nothing
    newly held and fails OPEN — a hand-written entry would drain into a linked or
    mirrored slot and republish to an audience its admission never contemplated.
    Stripping the key restores the fail-closed baseline: the entry is re-checked
    against the constraints that hold NOW, the only set this process can vouch
    for. The rest of ``meta`` rides along, because it carries the sender's own
    plumbing (``sendId``, attachments) that decides nothing about audience. One
    key of it decides what answers the entry: ``drains_alone`` makes a turn on a
    chat off Kiro Agent the workflow router's to answer, with a row and no prompt,
    unless ``edit_rev`` says a person edited it (``kas_workflow_turn._router_sent``),
    so a hand-added one can only make that reply a refusal row.

    Capped at :data:`MAX_DURABLE_QUEUE_ENTRIES` entries, the SAME count cap the
    persist path admits, and :data:`MAX_RESTORED_QUEUE_BYTES` of serialized
    content, a byte ceiling at least the writer's, costed against the SAME key
    projection — because the writer's bounds only bound what this gateway wrote,
    and the line it reads back can have been edited or corrupted to carry more.
    Whatever is admitted here is retained in the live slot, re-projected to every
    websocket client and re-serialized by every later save, so an unbounded read
    would let one hand-edited line cost the process memory and work forever, not
    just once at parse time. An entry that does not fit is dropped whole: a
    truncated prompt handed back as the user's own words is worse than one
    reported as not carried.

    A third ceiling, :data:`MAX_DURABLE_QUEUE_SCAN`, bounds how much of the raw
    value is INSPECTED at all: the caller that applies a restored session runs on
    the event loop, so walking every entry of an arbitrarily long list — even to
    reject it — is startup work that blocks chat and the heartbeat.
    """
    if not isinstance(raw, list):
        return []
    # Local import: session_control reaches this module through state, so taking
    # the key at module level would close an import cycle.
    from kiro_crew.dashboard.chat_delivery import (
        SOUND_AUTOMATION_META_KEY,
        TURN_ACTOR_META_KEY,
    )
    from kiro_crew.dashboard.chat_utils_injected_rows import COMPOSER_SEND_META
    from kiro_crew.dashboard.session_control_parts.delivery_containment import (
        CHANNEL_RECIPIENT_META_KEY,
        QUEUED_CONTAINMENT_META_KEY,
        SEND_ORIGIN_META_KEY,
    )

    entries: list[dict[str, Any]] = []
    budget = MAX_RESTORED_QUEUE_BYTES
    skipped = 0
    # Bound the READ, not only the retention: see MAX_DURABLE_QUEUE_SCAN. The
    # unscanned tail is counted as skipped rather than dropped quietly, so the
    # warning below states the real number of prompts not handed back.
    scanned = raw[:MAX_DURABLE_QUEUE_SCAN]
    skipped += len(raw) - len(scanned)
    for index, item in enumerate(scanned):
        if len(entries) >= MAX_DURABLE_QUEUE_ENTRIES:
            # Stop, do not keep walking: the remaining items cannot be admitted,
            # and counting them is all that is left to do.
            skipped += len(scanned) - index
            break
        if not isinstance(item, dict):
            continue
        content = item.get("content")
        if not isinstance(content, str) or not content:
            continue
        entry_id = item.get("id")
        entry: dict[str, Any] = {
            # A missing or invalid id gets a fresh one so the entry stays
            # addressable: every queue mutation the user can reach (promote,
            # edit, delete) is keyed by id.
            "id": entry_id if isinstance(entry_id, str) and entry_id else uuid.uuid4().hex[:12],
            "content": content,
            # Restored entries are plain user prompts by construction; the
            # empty kind is what keeps them out of the system-injection paths.
            "kind": "",
            # PROCESS-LOCAL, and never round-trips: the writer admits only
            # ``_DURABLE_QUEUE_KEYS`` (id, content, meta, edit_rev), so this key cannot be
            # set by editing the line -- which is the whole point of having it.
            # It records that this entry's provenance was established by a
            # previous process and cannot be vouched for by this one, which is
            # what :data:`RESTORED_QUEUE_KEY` is read for.
            RESTORED_QUEUE_KEY: True,
        }
        edit_rev = item.get("edit_rev")
        if isinstance(edit_rev, int) and not isinstance(edit_rev, bool) and edit_rev > 0:
            entry["edit_rev"] = edit_rev
        restriction = _restored_source_channels(item)
        if restriction:
            entry[SOURCE_CHANNELS_KEY] = restriction
        # Put back under its row once the window loads (:func:`relink_restored_put_backs`).
        put_back = _restored_put_back(item)
        if put_back:
            entry[DURABLE_PUT_BACK_KEY] = put_back
        meta = item.get("meta")
        if isinstance(meta, dict):
            # The admission-time containment snapshot is stripped for the same
            # reason the provenance flags are, and the asymmetry it would
            # otherwise leave is sharper: the drain's re-check treats a
            # constraint the entry recorded as already-held at admission as "not
            # a change", so an ABSENT snapshot fails closed against every
            # currently-held constraint while a FORGED all-True one reports
            # nothing newly held and fails OPEN. A hand-written entry could then
            # drain into a linked or mirrored slot and republish to an audience
            # its admission never contemplated. Dropping the key restores the
            # fail-closed baseline: a restored entry is re-checked against the
            # constraints that hold NOW, which is the only set this process can
            # vouch for. The cost is narrow — an unlinked, unmirrored slot has no
            # boolean constraint held, so the ordinary restore is unchanged.
            # The TURN ACTOR goes with it, and for the plainer version of the
            # same argument. It names WHO authored the entry -- an app, a cron, a
            # sub-agent -- and the drain turns that into what the turn is allowed
            # to do: `model.route` admits only an actor of `user`, so an entry
            # whose stamp a file editor removed drains as the person's and gets an
            # owner-scoped model decision spent on an app's prompt. Restored, the
            # stamp is worth exactly what the file is worth, so it is dropped and
            # the drain re-derives what it can from the entry's `kind`, which the
            # writer never emits either. A restored app entry therefore carries no
            # actor at all -- the same fail-closed baseline the flags above get.
            #
            # The SENDING SLOT goes with them, and it is the sharpest of the
            # first three because the value is not merely read, it names a WRITE
            # TARGET: the drain resolves the recipient of its drop notice from
            # this key alone and appends the entry's own text there
            # (`session_control.notify_send_origin_dropped`). Carried back off
            # the line verbatim, an edited stamp turns a file write into a
            # transcript row in a session the editor does not own, with the
            # entry's content as its body. Nothing in the entry can attest to
            # who sent it, so the key is worth exactly what the file is worth
            # and is dropped. The cost is one notice: a relay that outlives a
            # restart and is then dropped reports to nobody, while the RELAY
            # itself still survives -- which is what putting the stamp in
            # ``meta`` rather than a consumption callback buys, since a
            # callback-carrying entry is not persisted at all.
            #
            # The CHANNEL RECIPIENT stamp goes for the same reason with a wider
            # blast radius: it names a conversation on a network surface and the
            # drop notice would carry the entry's text there, so an edited stamp
            # would turn a file write into an outbound channel message.
            #
            # The COMPOSER SEND mark goes too: it lets an entry drain past the
            # sub-agent hold (``releases_past_subagent_hold``), a path that never
            # runs the drain's containment sweep. Restored, a composer send is
            # an ordinary card that waits for the user like every other one.
            restored_meta = {
                k: v
                for k, v in meta.items()
                if k
                not in (
                    QUEUED_CONTAINMENT_META_KEY,
                    TURN_ACTOR_META_KEY,
                    SOUND_AUTOMATION_META_KEY,
                    SEND_ORIGIN_META_KEY,
                    CHANNEL_RECIPIENT_META_KEY,
                    COMPOSER_SEND_META,
                )
            }
            # False can only add a chime, so a person's persisted edit keeps it.
            # True could silence a person's restored words and is never trusted.
            if meta.get(SOUND_AUTOMATION_META_KEY) is False:
                restored_meta[SOUND_AUTOMATION_META_KEY] = False
            entry["meta"] = restored_meta
        try:
            # Costed against the same key projection the WRITER admits
            # (:data:`_DURABLE_QUEUE_KEYS`, which has no ``kind``), not against
            # the entry handed back. Charging the reader for a key the writer
            # never emitted makes the reader's budget the smaller of the two, and
            # a queue persisted just under this ceiling would then drop its tail
            # on the way back in — losing a prompt that WAS durably written,
            # which is the one outcome this whole value exists to prevent.
            cost = len(json.dumps({k: v for k, v in entry.items() if k in _DURABLE_QUEUE_KEYS}))
        except (TypeError, ValueError):
            # ``meta`` came off an untrusted line: a value json cannot re-emit
            # would also break every later save of this slot.
            continue
        if cost > budget:
            skipped += 1
            continue
        budget -= cost
        entries.append(entry)
    if skipped:
        logger.warning(
            "%d persisted queued prompt(s) exceed the durable queue bounds and "
            "are not restored; %d handed back",
            skipped,
            len(entries),
        )
    return entries


def relink_restored_put_backs(slot: Any) -> None:
    """Put each restored put-back entry back under the row it persisted, once the
    window is loaded. An entry whose row the window does not hold stays a plain
    restored card."""
    pending = [item for item in slot._queue if DURABLE_PUT_BACK_KEY in item]
    if not pending:
        return
    # circular import: responsive_chat imports this module.
    from kiro_crew.dashboard.responsive_chat import remember_row

    rows = {
        (row.get("meta") or {}).get("mid"): row
        for row in slot.messages
        if isinstance(row, dict) and row.get("role") == "user"
    }
    for item in pending:
        link = item.pop(DURABLE_PUT_BACK_KEY)
        row = rows.get(link["row"])
        if row is not None:
            item[PUT_BACK_KEY] = link["group"]
            remember_row(slot, item, row)


async def drain_restored_parked_sends(state: Any) -> None:
    """Resume accepted parked sends after slot restore, through the ordinary drain.

    Ordinary restored cards still wait for a person. A durable parked work row
    proves this card was accepted for dispatch; it grants no authority to its
    restored metadata. The drain revalidates containment and admits it afresh.
    """
    from kiro_crew.dashboard.chat_runner import _drain_parked_queues
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.shared_crew import admission_gate, host_hooks
    from kiro_crew.shared_crew.admission import OperationState, ReasonCode
    from kiro_crew.shared_crew.admission_entry import queued_work_ids

    service = admission_gate.installed_service()
    if service is None or not service.enabled:
        return
    await service.ensure_ready()
    await host_hooks.deliver_owed_notes(state)
    accepted: dict[str, frozenset[str]] = {}
    marked: list[dict[str, Any]] = []
    for slot in list(state._slots.values()):
        queue_ids: set[str] = set()
        for entry in list(slot._queue):
            if not entry.get(RESTORED_QUEUE_KEY):
                continue
            for work_id in queued_work_ids([entry]):
                work = await service.current_work(work_id)
                if (
                    work is not None
                    and work.session_key == effective_session_key(slot)
                    and work.extra.get(admission_gate.PARKED_KEY)
                    and work.runtime is None
                    and work.state is OperationState.CANCELLED
                    and work.reason in (None, ReasonCode.CANCELLED_BY_USER)
                ):
                    queue_ids.add(entry["id"])
                    marked.append(entry)
                    break
        if queue_ids:
            accepted[slot.key] = frozenset(queue_ids)
    # Marked once the scan is done: a store read that raises part-way leaves no mark behind.
    for entry in marked:
        entry[RESTORED_BOOT_ACCEPTED_KEY] = True
    from kiro_crew.dashboard.chat_runner import _RESTORED_DRAIN_IDS
    from kiro_crew.memory_startup import memory_startup_preparing

    token = _RESTORED_DRAIN_IDS.set(accepted)
    try:
        keys = list(accepted)
        memory_task = state.memory_startup_task
        if keys and (
            (memory_task is None and memory_startup_preparing())
            or (memory_task is not None and not memory_task.done())
        ):
            task = asyncio.create_task(_drain_after_memory_task_publication(state, keys))
            state._background_tasks.add(task)
            task.add_done_callback(state._background_tasks.discard)
            task.add_done_callback(lambda _done: _release_boot_acceptance(state, keys))
        else:
            try:
                await _drain_parked_queues(state, keys)
            finally:
                _release_boot_acceptance(state, keys)
    finally:
        _RESTORED_DRAIN_IDS.reset(token)


def _release_boot_acceptance(state: Any, keys: list[str]) -> None:
    """End the startup drain's attempt: an accepted card it did not start waits
    for a person like any other restored card, so readers stop counting it as
    work coming. A started card's successor is picked by id, not by this mark."""
    from contextvars import copy_context

    from kiro_crew.dashboard import mate_thread_wakes
    from kiro_crew.dashboard.chat_runner import _RESTORED_DRAIN_IDS

    released = False
    for key in keys:
        slot = state._slots.get(key)
        for item in slot._queue if slot is not None else ():
            released = item.pop(RESTORED_BOOT_ACCEPTED_KEY, False) or released
    if released:
        state.push_slots_update()
    # An accepted card kept its thread busy, and one the drain let go or dropped left no
    # turn end for a report that waited behind it: each such thread's reports go now.
    # Outside the drain's accepted ids, so the report turn's own drain never sends a
    # card the start let go.
    due = [key for key in keys if mate_thread_wakes.has_pending(state, key)]
    if not due:
        return
    outside_the_drain = copy_context()
    outside_the_drain.run(_RESTORED_DRAIN_IDS.set, {})
    loop = asyncio.get_running_loop()
    for key in due:
        loop.call_soon(mate_thread_wakes.schedule_flush, state, key, context=outside_the_drain)


# Startup publishes the memory task after restoring slots; there is no event for that assignment.
_MEMORY_TASK_POLL_SECONDS = 0.1


async def _drain_after_memory_task_publication(state: Any, keys: list[str]) -> None:
    """Hand restored sends to the ordinary memory wait once startup publishes its task."""
    from kiro_crew import shutdown_event
    from kiro_crew.dashboard.chat_runner import _drain_parked_queues
    from kiro_crew.memory_startup import memory_startup_preparing

    while state.memory_startup_task is None and memory_startup_preparing():
        try:
            await asyncio.wait_for(shutdown_event.wait(), timeout=_MEMORY_TASK_POLL_SECONDS)
            return
        except asyncio.TimeoutError:
            pass
    if state.memory_startup_task is not None:
        try:
            await asyncio.shield(state.memory_startup_task)
        except Exception:
            logger.warning("Memory preparation failed; restored sends remain queued", exc_info=True)
            return
    await _drain_parked_queues(state, keys)


def _delivery_key(content: str) -> str:
    """Return a compact identity that survives queue-entry ID replacement."""
    return hashlib.sha256(content.encode("utf-8", "replace")).hexdigest()[:32]


#: Meta keys a queued send's attachment lists ride under, each with the marker
#: word its ``[<marker> N] path`` tokens use. ``files`` is the image-free list
#: ``[attached_file N]`` markers index into, ``dirs`` the folder list
#: ``[attached_dir N]`` markers index into. Defined here, on the queue entry's
#: own module, because every dashboard module that reads them sits downstream.
ATTACHMENT_META_KEYS: tuple[str, ...] = ("files", "dirs")
_ATTACHMENT_MARKERS: dict[str, str] = {"files": "attached_file", "dirs": "attached_dir"}

#: Queue-entry meta key: an earlier attempt of this queued prompt already ran its
#: ``UserPromptSubmit`` fire, so the next attempt's prompt hooks are told it is a
#: replay (``"replay": true``). ``_queue_recovery`` writes it, and Resume's
#: re-send (``turn_failures._unsent_resend``) carries it; the drain unions it
#: into the row's meta, where the next attempt reads it, and an edit
#: that changes the words drops it. Defined here for the same reason as the
#: lists above.
PROMPT_HOOKS_RAN_META = "promptHooksRan"


def _marker_spans(content: str, marker: str, index: int, path: str) -> list[tuple[int, int]]:
    """Every span of the exact ``[<marker> <index>] <path>`` token in *content*.

    The path must end at a whitespace or the end of the text: a bare substring
    test would keep ``/tmp/report.pdf`` alive through ``/tmp/report.pdf.bak``,
    and a bare replace would rewrite the ``[attached_file 2] /tmp/b`` prefix of
    ``[attached_file 2] /tmp/bak`` -- one is a removed attachment drawing a card
    again, the other is a caption silently altered.
    """
    token = f"[{marker} {index}] {path}"
    spans: list[tuple[int, int]] = []
    start = 0
    while True:
        at = content.find(token, start)
        if at < 0:
            return spans
        end = at + len(token)
        if end == len(content) or content[end].isspace():
            spans.append((at, end))
        start = at + 1


def _renumber_marker(content: str, marker: str, old: int, new: int, path: str) -> str:
    """Rewrite each exact ``[<marker> <old>] <path>`` token to index *new*."""
    replacement = f"[{marker} {new}] {path}"
    for at, end in reversed(_marker_spans(content, marker, old, path)):
        content = content[:at] + replacement + content[end:]
    return content


_QUOTE_ATTRIBUTION = {
    "user": "— quoting an earlier message from the user",
    "assistant": "— quoting an earlier message from the assistant",
}


def quote_block(quote: Any) -> str | None:
    """The blockquote a ``meta.quote`` record serializes to, or ``None``.

    Mirrors the dashboard's ``quoteBlock`` (``chat-core/composer/messageQuote.ts``)
    byte for byte: the card the client draws strips exactly this block from
    the head of the row, so a record whose block is absent from the text has
    nothing to point at.
    """
    if not isinstance(quote, dict):
        return None
    text, role = quote.get("text"), quote.get("role")
    # ``role`` is type-gated before the dict lookup: a restored queue file is an
    # untrusted boundary, and an unhashable role must refuse the record, not
    # raise out of the edit that reads it.
    if not isinstance(text, str) or not isinstance(role, str) or role not in _QUOTE_ATTRIBUTION:
        return None
    return "\n".join("> " + line for line in [*text.split("\n"), _QUOTE_ATTRIBUTION[role]])


def prune_quote_meta(meta: Any, content: str) -> None:
    """Drop an entry's ``meta.quote`` when an edit took its block out of *content*.

    The drained row's card is drawn from the record and the record's block is
    stripped from the text; a record whose block the edit removed or changed
    would draw a card over text that does not open with it -- a stale card
    beside raw ``>`` lines. The edit keeps whatever the user wrote; only the
    card's claim is withdrawn.
    """
    if not isinstance(meta, dict) or "quote" not in meta:
        return
    block = quote_block(meta.get("quote"))
    if block is None or not content.startswith(block):
        meta.pop("quote", None)


def prune_attachment_meta(meta: Any, content: str, previous: str) -> str:
    """Reconcile an entry's attachment lists with an edited *content*.

    An edit to a queued message can remove a ``[attached_file N] path`` marker;
    the agent then receives text without that path and never gets the file, so
    a list still naming it would make the drained row show a card for an
    attachment that was never delivered. Each list is filtered in place to the
    entries the edit did not remove (order kept; a list left empty is removed),
    and the surviving markers in the text are renumbered to the filtered list's
    positions. The renumbering is what keeps a spaced path lossless: the
    renderer reads ``files[N-1]`` for marker ``N`` and, when the two disagree,
    falls back to a whitespace-bounded capture of the marker text -- which
    would hand back ``/tmp/My`` for ``/tmp/My Report.pdf``.

    "Removed by the edit" means the exact numbered marker was in *previous*
    (the entry's text before this edit) and is not in *content*. An entry the
    previous text never named is out of the edit's reach and is kept as-is: a
    send can carry a list entry with no marker (a caller that stamps
    ``meta.files`` on markerless text; a path the list redacted while the text
    kept it verbatim, so the two spellings differ), and the edit did not take
    that attachment away from the agent -- dropping it would make the drained
    row lose an attachment the user never touched. Returns the content to
    store; it equals *content* whenever nothing was pruned.
    """
    if not isinstance(meta, dict):
        return content
    for key in ATTACHMENT_META_KEYS:
        raw = meta.get(key)
        if not isinstance(raw, list):
            continue
        marker = _ATTACHMENT_MARKERS[key]
        indexed = [(i + 1, p) for i, p in enumerate(raw) if isinstance(p, str) and p]
        kept = [
            (old, p)
            for old, p in indexed
            if _marker_spans(content, marker, old, p) or not _marker_spans(previous, marker, old, p)
        ]
        if len(kept) == len(indexed):
            continue
        for new, (old, p) in enumerate(kept, start=1):
            if new != old:
                content = _renumber_marker(content, marker, old, new, p)
        if kept:
            meta[key] = [p for _, p in kept]
        else:
            meta.pop(key, None)
    return content


class SlotQueueRepository:
    """Mutate the current facade-owned queue and delivery ledger.

    Every operation receives its owner explicitly.  Replay and cleanup paths
    replace ``_queue`` and ``_subagent_delivery_pending`` wholesale, so keeping
    either container on this repository would split the slot into two states.
    """

    def __init__(
        self,
        *,
        id_provider: Callable[[], str] | None = None,
        timestamp_provider: Callable[[], str] | None = None,
        delivery_key: Callable[[str], str] = _delivery_key,
        max_pending_deliveries: Callable[[], int] | None = None,
    ) -> None:
        self._id_provider = id_provider or (lambda: uuid.uuid4().hex[:12])
        self._timestamp_provider = timestamp_provider or (
            lambda: datetime.now(timezone.utc).isoformat()
        )
        self._delivery_key = delivery_key
        self._max_pending_deliveries = max_pending_deliveries or (
            lambda: MAX_PENDING_SUBAGENT_DELIVERIES
        )

    def queue_append(
        self,
        owner: Any,
        content: str,
        kind: str = "",
        meta: dict | None = None,
        *,
        directive_user_origin: bool = False,
        directive_channel_origin: bool = False,
        directive_owner_origin: bool = False,
        directive_teammate_origin: Senders = (),
        source_channels: tuple[str, ...] = (),
    ) -> str:
        """Append an entry and return its process-local queue ID.

        *source_channels* are on the entry before it joins the queue, so no write
        of the queue can carry the entry without them.
        """
        queue_id = self._id_provider()
        item: dict[str, Any] = {
            "id": queue_id,
            "content": content,
            "kind": kind,
        }
        # Append deliberately retains the producer's metadata object: enqueue
        # sites can finish populating structured facts after constructing it.
        if meta:
            item["meta"] = meta
        if directive_user_origin:
            item["_directive_user_origin"] = True
        if directive_channel_origin:
            item["_directive_channel_origin"] = True
        if directive_owner_origin:
            item["_directive_owner_origin"] = True
        if directive_teammate_origin:
            item["_directive_teammate_origin"] = merge_senders(directive_teammate_origin)
        if _named_channels(source_channels):
            item[SOURCE_CHANNELS_KEY] = _named_channels(source_channels)
        owner._queue.append(item)
        owner._note_enqueue()
        # Its queue wait starts now, timed beside the entry for the reason note_enqueue gives.
        trace_steps.note_queued(queue_id)
        return queue_id

    def note_enqueue(self, owner: Any) -> None:
        """Record queue activity beside, rather than inside, an entry."""
        # Queue dicts are compared wholesale on the wire and in persistence
        # tests; placing the clock there would make their shape time-dependent.
        owner._last_enqueue_ts = self._timestamp_provider()

    def queue_insert(
        self,
        owner: Any,
        index: int,
        content: str,
        kind: str = "",
        payload: str = "",
        meta: dict | None = None,
        on_consumed: Callable[[bool], None] | None = None,
        on_irreversibly_consumed: Callable[[], Awaitable[None] | None] | None = None,
        directive_user_origin: bool = False,
        directive_channel_origin: bool = False,
        directive_owner_origin: bool = False,
        directive_teammate_origin: Senders = (),
        source_channels: tuple[str, ...] = (),
    ) -> str:
        """Insert one entry while preserving retry callbacks and provenance.

        *source_channels* are on the entry before it joins the queue, as for
        :meth:`queue_append`.
        """
        queue_id = self._id_provider()
        item: dict[str, Any] = {
            "id": queue_id,
            "content": content,
            "kind": kind,
            "payload": payload,
        }
        # Insert is the recovery path: its process-local retry entry owns a
        # snapshot, so later producer mutation must not rewrite queued facts.
        if meta:
            item["meta"] = dict(meta)
        if on_consumed is not None:
            item["_on_consumed"] = on_consumed
        if on_irreversibly_consumed is not None:
            item["_on_irreversibly_consumed"] = on_irreversibly_consumed
        if directive_user_origin:
            item["_directive_user_origin"] = True
        if directive_channel_origin:
            item["_directive_channel_origin"] = True
        if directive_owner_origin:
            item["_directive_owner_origin"] = True
        if directive_teammate_origin:
            item["_directive_teammate_origin"] = merge_senders(directive_teammate_origin)
        if _named_channels(source_channels):
            item[SOURCE_CHANNELS_KEY] = _named_channels(source_channels)
        owner._queue.insert(index, item)
        owner._note_enqueue()
        return queue_id

    def queue_pop(self, owner: Any, index: int = 0) -> dict[str, Any]:
        """Remove and return the exact entry at *index*."""
        return owner._queue.pop(index)

    def queue_restore(self, owner: Any, items: list[dict[str, Any]]) -> int:
        """Put popped entries back at the head, in order, as the same dicts.

        Not an enqueue: the entries keep their ids, callbacks and row pointers,
        so the drain treats them as the sends they were. An id already queued is
        skipped. Returns how many went back.
        """
        queued = {item.get("id") for item in owner._queue}
        restored = [item for item in items if item.get("id") not in queued]
        owner._queue[0:0] = restored
        return len(restored)

    def note_pending_subagent_delivery(
        self,
        owner: Any,
        content: str,
        deliveries: list[SubagentDelivery],
    ) -> None:
        """Remember which agents a queued completion still owes delivery."""
        if not content or not deliveries:
            return
        key = self._delivery_key(content)
        owed = owner._subagent_delivery_pending.setdefault(key, [])
        known = {delivery.agent_id for delivery in owed}
        for delivery in deliveries:
            if delivery.agent_id not in known:
                owed.append(delivery)
                known.add(delivery.agent_id)
        # Only the consuming row may settle an entry.  A turn tail can dequeue
        # its successor before the current settlement callback runs, so sweeping
        # merely because content left the queue would lose the successor's debt.
        while len(owner._subagent_delivery_pending) > self._max_pending_deliveries():
            owner._subagent_delivery_pending.pop(next(iter(owner._subagent_delivery_pending)))

    def owes_subagent_delivery(self, owner: Any, contents: list[str]) -> bool:
        """Return whether any named completion has unsettled delivery debt."""
        return any(
            self._delivery_key(content) in owner._subagent_delivery_pending for content in contents
        )

    def take_pending_subagent_deliveries(
        self, owner: Any, contents: list[str]
    ) -> list[SubagentDelivery]:
        """Claim delivery marks in consumed-row order and forget only those rows."""
        claimed: list[SubagentDelivery] = []
        for content in contents:
            claimed.extend(owner._subagent_delivery_pending.pop(self._delivery_key(content), []))
        return claimed

    def queue_remove_by_id(self, owner: Any, queue_id: str) -> str | None:
        """Remove the matching entry and return its content."""
        for index, item in enumerate(owner._queue):
            if item["id"] == queue_id:
                del owner._queue[index]
                return item["content"]
        return None

    def queue_edit_by_id(
        self,
        owner: Any,
        queue_id: str,
        content: str,
        *,
        directive_user_origin: bool = False,
        directive_channel_origin: bool = False,
        directive_owner_origin: bool = False,
        directive_teammate_origin: Senders = (),
    ) -> bool:
        """Edit a user-owned entry without changing its identity or position."""
        for item in owner._queue:
            if item["id"] != queue_id:
                continue
            # Retry callbacks settle the exact automatic payload that failed;
            # moving them to replacement text would acknowledge the wrong work.
            if "_on_consumed" in item or "_on_irreversibly_consumed" in item:
                return False
            # A system-injection entry's kind decides how the drain writes the
            # row (role, provenance meta, mirror suppression) — rewriting only
            # its content would drain the USER'S OWN replacement words as
            # machine-authored: an edited MCP-App entry, for example, would
            # land as an `inject` row labelled with the app, actor `app`, and
            # the linked-thread mirror suppressed, so a human on the mirrored
            # channel never sees what the user typed. Refused, not re-kinded:
            # the entry is not a user prompt to begin with. Scoped to the app
            # kind, a resource wake and the gateway's own prompts (a workflow
            # follow-up, a heartbeat prompt): other system kinds (queued cron
            # text among them) were editable before this endpoint existed, and
            # taking that away is not this feature's call. The frontend withholds
            # the same set: the server-written cards' pencil
            # (`isServerWrittenQueued`), a gateway prompt's whole card
            # (`isNonInteractiveQueued`).
            from kiro_crew.dashboard.chat_delivery import (
                EXPANSIONS_OFF_META_KEY,
                MIRROR_REPLY_ONLY_META_KEY,
                SOUND_AUTOMATION_META_KEY,
            )
            from kiro_crew.dashboard.chat_utils import MCP_APP_MESSAGE_KIND
            from kiro_crew.dashboard.chat_utils_injected_rows import (
                AUTOMATION_STEER_META,
                CARRIED_USER_SEGMENT_META_KEY,
                DECISION_CARD_ID_META_KEY,
                GATEWAY_PROMPT_INJECT_KINDS,
                KAS_MARKER_META_KEY,
                MENTION_TYPED_WORDS_META_KEY,
                RESOURCE_WAKE_KIND,
                TEXT_INJECTED_META_KEY,
                TYPED_ONLY_META_KEY,
            )
            from kiro_crew.dashboard.crew_api_app_chats import GRANT_META_KEY
            from kiro_crew.dashboard.crew_api_chat_stream import without_message_ids

            kind = item.get("kind")
            if (
                kind in (MCP_APP_MESSAGE_KIND, RESOURCE_WAKE_KIND)
                or kind in GATEWAY_PROMPT_INJECT_KINDS
                # A decision card's answer: its row would settle the card with
                # words the card never offered. Cancel opens the card again.
                or (item.get("meta") or {}).get(DECISION_CARD_ID_META_KEY)
            ):
                return False
            # The lists index the OLD text's markers; drop only what this edit
            # removed (named before, unnamed now) and renumber the survivors
            # (prune_attachment_meta). An entry the old text never named is
            # not the edit's to drop.
            previous = item.get("content")
            previous = previous if isinstance(previous, str) else ""
            # The quoted block is another message's words: a marker inside it
            # is not one of this entry's attachments, so it is neither counted
            # as removed nor renumbered. The block comes off both texts for the
            # pruning and goes back unchanged -- an edit that kept it keeps the
            # card; one that changed it falls through to `prune_quote_meta`.
            block = quote_block((item.get("meta") or {}).get("quote"))
            if block and content.startswith(block) and previous.startswith(block):
                body = prune_attachment_meta(
                    item.get("meta"), content[len(block) :], previous[len(block) :]
                )
                item["content"] = block + body
            else:
                item["content"] = prune_attachment_meta(item.get("meta"), content, previous)
            prune_quote_meta(item.get("meta"), item["content"])
            # Replacement words belong to the editor, not the automation that
            # queued them, nor the peer session whose ``session_send`` did (its
            # ``relay`` would draw the editor's words as that session's message),
            # nor the workflow router (its mark would draw them as its notice).
            # Keep actor and authority provenance unchanged; False is a sound-only
            # override that can add a chime but cannot silence one.
            meta = item.get("meta")
            if directive_user_origin and not isinstance(meta, dict):
                meta = {}
                item["meta"] = meta
            if isinstance(meta, dict):
                meta.pop(AUTOMATION_STEER_META, None)
                meta.pop("relay", None)
                meta.pop(KAS_MARKER_META_KEY, None)
                if directive_user_origin:
                    meta[SOUND_AUTOMATION_META_KEY] = False
                # The label summarized the old text; an edited row shows its own.
                if previous != item["content"]:
                    meta.pop("banner", None)
            if item["content"] != previous:
                # The sender line a retry's first attempt stamped names whose words
                # those were; replacement text is the editor's, so the line goes.
                item.pop(RECOVERY_SENDER_KEY, None)
            # An edited card is the editor's to send, even with its words kept: its
            # turn reports as no sub-agent run's agent, and no creator vouches for it.
            item.pop(REPORT_AGENT_KEY, None)
            item.pop(LIVE_SENDER_KEY, None)
            item.pop(APPROVAL_OPENER_KEY, None)
            item.pop(CHANNEL_REPLIES_KEY, None)
            item.pop(OUTSIDE_SENDER_KEY, None)
            if TYPED_FOR_CHECK_KEY in item:
                item[TYPED_FOR_CHECK_KEY] = ""  # it goes on with that turn in other words
            if item["content"] != previous and isinstance(item.get("meta"), dict):
                # A code channel's Slack sender names whose words these are;
                # replacement text is the editor's, so the name goes.
                item["meta"].pop("slack_sender", None)
                item["meta"].pop(SENDER_META_KEY, None)
                # Nor the app's whose grant sent the old text: an app's queue and
                # items leave out the owner's words, and no turn of the editor's
                # answers to the message id the app was given.
                if item["meta"].pop(GRANT_META_KEY, None) is not None:
                    item["meta"] = without_message_ids(item["meta"])
                # The composer said the old text was all typing; nothing says it of this one.
                item["meta"].pop(TYPED_ONLY_META_KEY, None)
                # Nor are they a thread reply that may go unanswered: the editor is owed a reply.
                item["meta"].pop(MIRROR_REPLY_ONLY_META_KEY, None)
                # Nor are the editor's words in the linked thread, so they echo.
                item["meta"].pop(PROMPT_ON_CHANNEL_META_KEY, None)
                # Nor did any prompt hook see them: the edited entry is a new prompt.
                item["meta"].pop(PROMPT_HOOKS_RAN_META, None)
                # They are typed, too, so their mentions expand.
                item["meta"].pop(EXPANSIONS_OFF_META_KEY, None)
                # And they are the editor's own, so a picture they name attaches.
                item["meta"].pop(TEXT_INJECTED_META_KEY, None)
                item["meta"].pop(MENTION_TYPED_WORDS_META_KEY, None)
                item["meta"].pop(CARRIED_USER_SEGMENT_META_KEY, None)
            # ``DRAINS_ALONE_META`` is kept, so the entry drains alone; the edit
            # count below makes it the editor's message rather than the workflow
            # router's (``kas_workflow_turn._router_sent``).
            item["edit_rev"] = int(item.get("edit_rev") or 0) + 1
            if directive_user_origin:
                item["_directive_user_origin"] = True
            else:
                item.pop("_directive_user_origin", None)
            if directive_channel_origin:
                item["_directive_channel_origin"] = True
            else:
                item.pop("_directive_channel_origin", None)
            # The replacement words are the EDITOR's, so the owner mark follows
            # the editor too: an owner's queued entry rewritten by another
            # dashboard user drains without it.
            if directive_owner_origin:
                item["_directive_owner_origin"] = True
            else:
                item.pop("_directive_owner_origin", None)
            if directive_teammate_origin:
                item["_directive_teammate_origin"] = merge_senders(directive_teammate_origin)
            else:
                item.pop("_directive_teammate_origin", None)
            return True
        return False

    def queue_promote_by_id(self, owner: Any, queue_id: str) -> bool:
        """Move the exact matching entry to the front without rebuilding it."""
        for index, item in enumerate(owner._queue):
            if item["id"] == queue_id:
                owner._queue.insert(0, owner._queue.pop(index))
                return True
        return False
