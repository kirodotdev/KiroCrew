"""The Crew page's read of a conductor's work ledger (RFC Phase 4, the surfaces).

`handlers/work_ledger.py` serves the CONDUCTOR: it is MCP-only, it resolves which
ledger to read from the caller's own `X-Session-Key`, and its item rows carry
`worker_session_key`. None of those three suit a browser. A page has a cookie
rather than a session key, so it cannot address a ledger at all through that
route, and Phase 4 forbids `worker_session_key` in any Crew page payload.

So this module adds a second read over the SAME store, for the other caller:

* **Masked.** A row is `WorkItem.to_dict()` minus `worker_session_key`, plus the
  derived flags the conductor's read already adds and the joined `alive` state.
  The mask is applied by naming the field to drop, not by listing the fields to
  keep, so a field added to the item later appears on the page instead of
  silently going missing — and the one field that must never appear is the one
  spelled out.
* **Cookie-authenticated.** Deliberately NOT in
  ``server._STRICT_INTERNAL_API_PATHS``: that list is what forces the
  internal-secret path, and a browser caller would fail it. The principal here is
  the dashboard owner, who already reads every session on this gateway, so the
  ledger to show comes from the query string. That is not the thing
  ``handlers/work_ledger.py``'s contract forbids: what it refuses is one AGENT
  session naming another's ledger, which is a privilege claim. A human operator
  naming their own conductor is not.
* **Liveness joined here.** ``alive`` is derived server-side from the worker's
  session key and the key itself is then dropped, which is the only way to answer
  "is this worker running" on a page that may not receive the key.

The conductor's route is not touched, so nothing reading it today can break.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from aiohttp import web

from kiro_crew import session_ledger, work_ledger
from kiro_crew.crew_log.errors import CrewLogError
from kiro_crew.dashboard.conditional_get import conditional_json_response
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.dashboard.handlers.crew_board_flight import BoardAnswer, shared_board
from kiro_crew.dashboard.handlers.work_ledger import (
    _MAX_EVENT_TAIL,
    _audit,
    _board_lock,
    _find_slot,
    _own_ledger,
    _refuse_409,
    _refuse_503,
    _refuse_if_dirty,
    _refuse_store_error,
    _slot_closed,
    _slot_loop_held,
    _slot_looping,
    _slot_open,
    _slot_pending,
    _slot_running,
    _slot_turn_running,
    _tail_events,
)
from kiro_crew.dashboard.session_activity import session_activity, session_execution_active
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.platform.context import redact_via_context
from kiro_crew.work_vocab import ask_is_current, waits_on_person

logger = logging.getLogger(__name__)

#: The one field Phase 4 forbids on a Crew page payload. Named as a mask rather
#: than an allow-list so a later item field reaches the page by default.
_MASKED_ITEM_FIELDS = ("worker_session_key",)

#: Event kinds whose ``text`` IS a worker session key and must therefore be
#: emptied, not just the item field.
#:
#: A ``bind`` line records which session was dispatched, and the key is the whole
#: of its text — so masking only ``WorkItem.worker_session_key`` leaves the key on
#: the page inside the event log, which a per-row check happily passes. The line
#: itself is kept: its ``kind`` and ``ts`` are when dispatch happened, which the
#: timeline needs and which the key is not required to express.
_KEY_BEARING_EVENT_KINDS = frozenset({"bind"})

#: The worker status that asks the conductor a question. The work ledger has no
#: ``request`` event kind (``EVENT_KINDS`` is create / bind / report / decision /
#: verdict / close), so the RFC's ``request`` half of the band waits for Phase 5;
#: this is the half that exists today.
_ASKING_STATUS = "question"

#: The two affordances Phase 4 names for an orphaned item, and the person's dismiss
#: of an item that waits on them.
_BOARD_ACTIONS = ("stop", "take_over", "dismiss")

#: The ``steer`` text a dismiss writes. Fixed words, so nothing from the page lands
#: in the ledger.
DISMISSED_TEXT = "The person dismissed this ask without replying."

# A conductor key arrives in a query string or a body, so it is caller-supplied text
# and not every string can name a ledger directory: `work_ledger.conductor_dir`
# refuses a path separator or a null byte, since either would let the key escape its
# own directory. Both routes below turn that refusal into this 400 rather than
# letting it surface as a 500.
#
# By CATCHING the store's own error rather than re-testing the shape here: the rule
# belongs to `work_ledger`, a copy of it in a handler is a copy that can drift, and a
# rule the store adds later is covered by this without a second edit.
_INVALID_CONDUCTOR = (
    "invalid_conductor",
    "that conductor session key cannot name a work ledger",
)

#: Whether this gateway can perform a take-over, and why not when it cannot.
#:
#: ``False`` because no server-side primitive exists to delegate to, and Phase 4's
#: own instruction is not to invent a second one. Two searches establish it:
#: ``dashboard/session_control.py`` exposes ``create_session``, ``stop_target``,
#: ``close_target``, ``send_to_target`` and ``read_messages`` and nothing that
#: re-owns a session, and ``work_ledger.CONDUCTOR_ACTIONS`` is
#: ``{create, bind, decide, verdict, close, goal}`` with no action that transfers an
#: item to another conductor. So a take-over has neither a session-level nor a
#: store-level operation behind it, and the page renders no take-over control at
#: all while this reads ``False``, rather than a control wired to something
#: invented here.
_TAKE_OVER_AVAILABLE = False
_TAKE_OVER_UNAVAILABLE_CODE = "no_server_primitive"

#: Source label on the SEL line this surface's stop writes.
_STOP_SOURCE = "crew_board"


def _mask_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Blank the text of any event whose text is a session key."""
    masked: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") in _KEY_BEARING_EVENT_KINDS:
            event = {**event, "text": ""}
        masked.append(event)
    return masked


def _parse_ts(raw: Any) -> datetime | None:
    """One stored ISO timestamp, or ``None`` when it is not one.

    Parsed rather than compared as text: two timestamps written in different
    offsets order wrongly as strings, and ordering is exactly what decides whether
    a decision answered a question.
    """
    text = str(raw or "").strip()
    if not text:
        return None
    # Through ``work_ledger.parse_stamp``, which answers aware datetimes only: a
    # peer's stamp may carry no offset, and an aware/naive compare raises.
    stamp = work_ledger.parse_stamp(text.replace("Z", "+00:00"))
    if stamp is None:
        logger.debug("crew board: unparseable timestamp %r", text)
    return stamp


#: Event kinds that answer a worker's question: the conductor's decision, and the
#: person's own steer into that worker.
_ANSWER_KINDS = frozenset({"decision", "steer"})


def _is_outstanding(item: work_ledger.WorkItem, events: list[dict[str, Any]]) -> bool:
    """Whether this item is a question the conductor has not yet answered.

    A bare "has a decision" test is wrong: an item can be decided, sent back, and
    then ask something new, and the old decision must not silence the new question.
    So the newest ``decision`` must be NEWER than the report that asked. A person's
    ``steer`` newer than the ask answers it too: the person outranks the conductor,
    and the worker already has the answer.

    With the report on the tail, an answer recorded after it answers it. Falls back
    to stamps and ``last_report_at`` when the asking report has aged off the event
    tail, and treats an unparseable or missing ask as outstanding — a question the
    page failed to date is one a human should still look at.
    """
    if item.status != _ASKING_STATUS:
        return False
    # Stamps are seconds-precision: with the report on the tail its ORDER decides, as
    # in :func:`answered_since_report`, so an answer in the same second still counts.
    last_report = max(
        (n for n, e in enumerate(events) if isinstance(e, dict) and e.get("kind") == "report"),
        default=None,
    )
    if last_report is not None:
        return not any(
            isinstance(e, dict) and e.get("kind") in _ANSWER_KINDS
            for e in events[last_report + 1 :]
        )
    asked: datetime | None = None
    answered: datetime | None = None
    for event in events:
        stamp = _parse_ts(event.get("ts"))
        if stamp is None:
            continue
        kind = event.get("kind")
        if kind == "report" and event.get("status") == _ASKING_STATUS:
            if asked is None or stamp > asked:
                asked = stamp
        elif kind in _ANSWER_KINDS:
            if answered is None or stamp > answered:
                answered = stamp
    if asked is None:
        asked = _parse_ts(item.last_report_at)
    if answered is None:
        return True
    if asked is None:
        return True
    return answered <= asked


def _project_item(
    row: dict[str, Any], *, alive: str, outstanding: bool, terminal: bool
) -> dict[str, Any]:
    """One masked row: the conductor's row minus the masked field, plus the joins."""
    projected = {k: v for k, v in row.items() if k not in _MASKED_ITEM_FIELDS}
    projected["alive"] = alive
    projected["outstanding"] = outstanding
    projected["terminal"] = terminal
    return projected


#: The most offered answers one item keeps, the cap goal-board draws.
_ASK_OPTIONS_MAX = 6


def _conductor_asks(slot: str, item_ids: set[str]) -> dict[str, list[str]]:
    """The conductor's offered answers per item: goal-board's agentic ``asks`` field.

    ``{item_id: {options: [...]}}`` as the conductor wrote it with ``dashboard_write``,
    read from the slot's own ``agentic`` fold (the value its page is filled from), and
    cut to this board's items and to non-empty strings. FILE I/O -- call off the loop.
    TOTAL: a fold that cannot be read, or holds no ``asks``, answers ``{}``.
    """
    try:
        from kiro_crew.crew_log import projection

        value = projection.read_slot_projection(slot, "agentic").value
        fields = value.get("fields") if isinstance(value, Mapping) else None
        row = fields.get("asks") if isinstance(fields, Mapping) else None
        asks = row.get("value") if isinstance(row, Mapping) else None
    except Exception:
        logger.debug("no conductor asks for this board", exc_info=True)
        return {}
    out: dict[str, list[str]] = {}
    if not isinstance(asks, Mapping):
        return out
    for item_id, entry in asks.items():
        options = entry.get("options") if isinstance(entry, Mapping) else None
        if item_id not in item_ids or not isinstance(options, list):
            continue
        kept = [o for o in options if isinstance(o, str) and o.strip()][:_ASK_OPTIONS_MAX]
        if kept:
            out[item_id] = kept
    return out


def _redact_deep(value: Any) -> Any:
    """Run every STRING in the payload through the egress credential redactor.

    ``title``, ``summary``, ``decision`` and every artifact value are written by an
    AGENT, and nothing between that write and this read inspects them. A worker
    that pasted a token into its own status line would otherwise have it rendered
    verbatim in a browser -- the masking above removes the one field we know is a
    secret, and says nothing about prose that happens to contain one.

    A mapping's KEYS are agent-authored on the same terms as its values: an
    artifact name is a free string the worker chose, capped only in length, and it
    reaches the browser verbatim. So keys are redacted too, and a key that
    redacts onto one already present is suffixed rather than dropped.

    Recursive over the whole payload rather than applied to a named list of prose
    fields, and for the same reason the item mask is a deny-list: a field added to
    ``WorkItem`` later is agent-authored too, and a redactor that must be extended
    per field is one that will be forgotten.

    ``redact_via_context`` rather than ``security.redact``: it is the canonical
    egress shim, so a host with a loaded companion applies that companion's extra
    patterns. It is deliberately fail-closed on a composition error, which surfaces
    as a 500 here -- a host that cannot compose its redaction must not answer with
    un-redacted content instead.

    Each DISTINCT string is redacted once per call: a board repeats the same keys,
    states and words thousands of times, and the redactor is a wide regex sweep.
    The memo is local to this one call, so nothing is kept across replies or users.
    """
    memo: dict[str, str] = {}

    def redact(text: str) -> str:
        hit = memo.get(text)
        if hit is None:
            hit = memo[text] = redact_via_context(text)
        return hit

    return _redact_walk(value, redact)


def _redact_walk(value: Any, redact: Callable[[str], str]) -> Any:
    """The recursive half of :func:`_redact_deep`, with its per-call *redact*."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        redacted: dict[Any, Any] = {}
        for key, item in value.items():
            safe_key = redact(key) if isinstance(key, str) else key
            if safe_key in redacted:
                # Two distinct keys can redact to the same placeholder. Keep both
                # rows rather than let the later one overwrite the earlier.
                suffix = 2
                while f"{safe_key} ({suffix})" in redacted:
                    suffix += 1
                safe_key = f"{safe_key} ({suffix})"
            redacted[safe_key] = _redact_walk(item, redact)
        return redacted
    if isinstance(value, list):
        return [_redact_walk(item, redact) for item in value]
    return value


def task_records(
    slot_key: str,
) -> tuple[work_ledger.ConductorRecord | None, list[work_ledger.WorkItem]]:
    """Return this slot's conductor and work items for gateway-owned readers.

    The slot comes from server state, never caller input. Keeping this read on the
    existing dashboard seam preserves the store's identity boundary.
    """
    return work_ledger.read_conductor(slot_key), work_ledger.list_work_items(slot_key)


def work_item_is_terminal(state: object) -> bool:
    """Whether a stored work-item state is terminal."""
    return state in work_ledger.TERMINAL_ITEM_STATES


def work_item_answered(item: work_ledger.WorkItem) -> bool:
    """Whether the conductor's ``decide`` answered *item*'s last report: the
    ledger's own hand-back rule, so the next move is the worker's again."""
    return work_ledger._decided_after_report(item) is not None


def answered_since_report(item: work_ledger.WorkItem, events: list[dict[str, Any]]) -> bool:
    """Whether *item*'s last report has been answered: the conductor's ``decide``
    (:func:`work_item_answered`), or a ``decision`` / person's ``steer`` event at or
    after that report on the item's event tail -- the answers :func:`_is_outstanding`
    counts, so the conductor row and this board agree that the worker has its answer.

    Stamps are seconds-precision, so when the tail holds the report itself the tail's
    ORDER decides, ahead of the item's stamps: only an answer recorded after the newest
    report answers it, and a decision or steer in the same second just before a new
    question does not. Only a tail without the report falls back to the stamps."""
    last_report = max(
        (n for n, e in enumerate(events) if isinstance(e, dict) and e.get("kind") == "report"),
        default=None,
    )
    if last_report is not None:
        return any(
            isinstance(e, dict) and e.get("kind") in _ANSWER_KINDS
            for e in events[last_report + 1 :]
        )
    if work_item_answered(item):
        return True
    # Through ``work_ledger.parse_stamp``, which answers offset-aware datetimes only:
    # a peer's report stamp may carry no offset, and an aware/naive compare raises.
    reported = work_ledger.parse_stamp(item.last_report_at or "")
    for event in events:
        if not isinstance(event, dict) or event.get("kind") not in _ANSWER_KINDS:
            continue
        raw = event.get("ts")
        stamp = work_ledger.parse_stamp(raw) if isinstance(raw, str) and raw else None
        if stamp is not None and (reported is None or stamp >= reported):
            return True
    return False


def names_person(
    item: work_ledger.WorkItem, events: list[dict[str, Any]], *, running: bool = False
) -> bool:
    """Whether *item*'s worker says it waits on a person: its last report is
    ``blocked`` / ``question`` naming one (:data:`~kiro_crew.work_vocab.WORK_BLOCKED_REASONS`),
    nobody has answered it since (:func:`answered_since_report`), and its worker's
    turn is not *running*. The worker's claim, before the conductor vets it: see
    :func:`awaits_person` for whether the person owns it.

    A running turn means the worker moved on: the conductor messaged it or a loop
    woke it, and neither writes a ledger answer. A tool approval it waits on mid-turn
    has its own approval card, so it is not lost here."""
    return waits_on_person(
        item.status, item.reason, answered=answered_since_report(item, events), running=running
    )


def ask_stands(item: work_ledger.WorkItem, events: list[dict[str, Any]]) -> bool:
    """Whether the conductor's ``ask`` record on *item* still waits for its answer:
    the item carries one, and neither a ``report`` (the record then explains an
    earlier question, :func:`~kiro_crew.work_vocab.ask_is_current`) nor a person's
    ``steer`` (their answer, typed into the worker) follows the newest ``ask`` event
    in *events*. The order decides, as there: stamps have whole-second resolution. A
    ``decide`` or ``close`` clears the record itself.

    A tail without the ``ask`` event (cut short of it, or not sent) leaves the
    stamps to decide what the order cannot: a ``steer`` answers the record only
    when stamped at or after its ``written_at``, and with no ``report`` in the tail
    the record stands unless the item's last report is newer than it. A ``report``
    in such a tail supersedes the record, as in
    :func:`~kiro_crew.work_vocab.ask_is_current`."""
    if not item.ask:
        return False
    in_tail = any(event.get("kind") == "ask" for event in events)
    written = work_ledger.parse_stamp(str(item.ask.get("written_at") or ""))
    for event in reversed(events):
        kind = event.get("kind")
        if kind == "ask":
            return True
        if kind == "report" or (kind == "steer" and in_tail):
            return False
        if kind == "steer":
            raw = event.get("ts")
            stamp = work_ledger.parse_stamp(raw) if isinstance(raw, str) and raw else None
            if stamp is not None and (written is None or stamp >= written):
                return False
    reported = work_ledger.parse_stamp(item.last_report_at or "")
    if reported is None:
        return True
    return written is not None and written >= reported


def awaits_person(
    item: work_ledger.WorkItem, events: list[dict[str, Any]], *, running: bool = False
) -> bool:
    """Whether *item* waits on the PERSON: the conductor relayed a question about it
    and recorded that with an ``ask`` nobody has answered since (:func:`ask_stands`),
    and its worker's turn is not *running* (a running turn means the worker moved on).

    The conductor's record alone decides. A worker's report that names a person
    (:func:`names_person`) is its claim, still the conductor's to vet until the
    record is written; and the record stands whatever the worker last said, so a task
    the conductor asked the person about reads "needs you" when its worker reported
    ``progress``, or a ``blocked`` the conductor already answered. The one test
    behind every "needs you" reader -- the Board's Needs your input, the sidebar's
    crew count, the goal-board facts, the headless run and the warm welcome -- so
    they agree (rfc-delayed-task-brief, section 3.11). The Slack work board reads
    the same record beside its own rule (a worker's person-naming report
    alone waits there too)."""
    return not running and ask_stands(item, events)


def item_person_state(slot_key: str, item: Mapping[str, Any], *, running: bool = False) -> str:
    """One work-item payload on *slot_key*'s ledger, over its own event tail, as the
    warm welcome reads it: ``"waits"`` when it :func:`awaits_person` (so the welcome
    and this board agree), ``"checking"`` when its worker names a person but the
    conductor has not relayed it with a current ``ask`` yet, else ``""``. A tail that
    cannot be read leaves the item's stamps to decide its answer and counts its
    record as not current (``"checking"``), so an old one never reads as waiting; a
    closed item is neither, as on the board. *running* is :func:`item_running`,
    read on the loop beforehand; a remote item reads its stored record here. FILE I/O."""
    if work_item_is_terminal(item.get("state")):
        return ""
    readable = True
    try:
        tail = _tail_events(slot_key, str(item.get("item_id")), _MAX_EVENT_TAIL)
    except Exception:
        logger.debug("no event tail for a warm welcome item", exc_info=True)
        tail, readable = [], False
    stored = work_ledger.WorkItem.from_dict(dict(item))
    remote = work_ledger.remote_liveness(slot_key, stored)
    running = remote[0] if remote is not None else running
    events = [event.to_dict() for event in tail]
    if readable and awaits_person(stored, events, running=running):
        return "waits"
    return "checking" if names_person(stored, events, running=running) else ""


def item_ask_is_current(slot_key: str, item: Mapping[str, Any]) -> bool:
    """:func:`ask_is_current` over *item*'s own event tail on *slot_key*'s ledger.
    A tail that cannot be read hides the record: the welcome then says the reason
    was not written, never shows an old one. FILE I/O."""
    try:
        tail = _tail_events(slot_key, str(item.get("item_id")), _MAX_EVENT_TAIL)
    except Exception:
        logger.debug("no event tail for a warm welcome ask", exc_info=True)
        return False
    return ask_is_current([event.to_dict() for event in tail])


def item_answered(item: Mapping[str, Any], events: list[dict[str, Any]]) -> bool:
    """:func:`answered_since_report` over one work-item payload (a fold's item) and
    *events*, its event tail: whether its last report has been answered, so the move
    is the worker's. For readers that hold the payload, not the ledger's record."""
    return answered_since_report(work_ledger.WorkItem.from_dict(dict(item)), events)


def item_running(state: DashboardState, item: Mapping[str, Any]) -> bool:
    """Whether *item*'s local worker has a model turn in flight.
    A remote item answers False here: :func:`item_person_state` reads its record
    off the loop. Memory reads."""
    stored = work_ledger.WorkItem.from_dict(dict(item))
    if stored.worker_instance_id:
        return False
    running, _closed, _looping, _held = work_ledger.item_liveness(
        "",
        stored,
        running=lambda k: _slot_turn_running(state, k),
        closed=lambda k: _slot_closed(state, k),
        looping=_slot_looping,
        held=_slot_loop_held,
    )
    return running


#: The producers whose pull-request observations the Board draws: the warm
#: welcome's own read only.
_PR_FACT_PRODUCERS = ("warm_brief",)


def pr_facts(slot: str, items: list[work_ledger.WorkItem]) -> dict[str, dict[str, Any]]:
    """Per open item holding a ledger pull request, what code last read about it:
    ``{label, url, reads: {producer: {facts, observed_at}}}`` from the slot's
    ``objects`` fold (``object/observed``, gateway-written only). Never a network
    read. FILE I/O -- call off the loop. TOTAL: ``{}`` when the fold cannot be read."""
    from kiro_crew.dashboard.warm_task_brief_inputs import ledger_ref

    try:
        from kiro_crew.crew_log import projection

        # Request path: a slot with no warm cell answers "not ready" (no PR facts)
        # rather than folding on the loop, and asks one background prime to fold
        # it, so a later poll reads a warm cell.
        try:
            value = projection.read_slot_projection(slot, "objects", cold=False).value
        except projection.SlotFoldNotReady:
            from kiro_crew.crew_log import slot_prime

            slot_prime.schedule(slot, "objects", for_reader=True)
            return {}
        latest = value.get("latest") if isinstance(value, Mapping) else None
    except Exception:
        logger.debug("no pull-request observations for this board", exc_info=True)
        return {}
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(latest, Mapping):
        return out
    for item in items:
        if item.is_terminal:
            continue
        ref = ledger_ref(item.to_dict())
        row = latest.get(ref.url) if ref is not None else None
        if ref is None or not isinstance(row, Mapping):
            continue
        reads = {
            producer: {
                "facts": dict(cell.get("facts") or {}),
                "observed_at": cell.get("observed_at"),
            }
            for producer, cell in row.items()
            if producer in _PR_FACT_PRODUCERS and isinstance(cell, Mapping)
        }
        if reads:
            out[item.item_id] = {
                "label": f"{ref.repo}#{ref.number}",
                "url": ref.url,
                "reads": reads,
            }
    return out


async def own_worker_records(
    slot_key: str,
) -> tuple[work_ledger.ConductorRecord | None, list[work_ledger.WorkItem]]:
    """*slot_key*'s conductor and items, each worker key kept only when it binds BACK.

    The gateway-owned reader behind a code channel's work board, which publishes a
    conductor's own workers into its channel. The slot comes from the channel's
    stored binding, never from a request. The read is one snapshot under the
    board's own lock, like this module's page read, and a board whose cache is
    flagged dirty reads as no board: what it holds may be a mutation the record
    rolled back, and the board's alerts cannot be taken back once posted.

    An item's ``worker_session_key`` is a conductor-written field, so it alone does
    not make a session that conductor's worker: the worker's own binding file must
    name this conductor and this item too. Where it does not, the key is blanked
    and the row reads as not dispatched, so no other session's liveness or deep
    link can reach the board.
    """
    async with _board_lock(slot_key):
        return await asyncio.to_thread(_own_worker_records_locked, slot_key)


def _binds_back(slot_key: str, item: work_ledger.WorkItem) -> bool:
    """Whether *item*'s worker is bound to *item* now: its one binding file names it.

    A worker holds one binding, replaced on each bind, so an older item that still
    names the worker is not what the worker is working on. FILE I/O.
    """
    worker = item.worker_session_key or ""
    return bool(worker) and any(
        work_ledger.read_binding(candidate) == (slot_key, item.item_id)
        for candidate in dict.fromkeys((worker, session_ledger.ledger_key(worker)))
    )


def _own_worker_records_locked(
    slot_key: str,
) -> tuple[work_ledger.ConductorRecord | None, list[work_ledger.WorkItem]]:
    if work_ledger.cache_dirty(slot_key) is not None:
        return None, []
    record = work_ledger.read_conductor(slot_key)
    if record is None:
        return None, []
    items = work_ledger.list_work_items(slot_key)
    for item in items:
        if item.worker_session_key and not _binds_back(slot_key, item):
            item.worker_session_key = None
    for item in items:
        # A person's steer answers a worker's question as a decide does
        # (:func:`answered_since_report`, the Crew page's rule): the board's row
        # reads it from the same snapshot, so the two never disagree on who must
        # act. A read-only mark on this snapshot's copy; the ledger is untouched.
        # It is computed for EVERY asking item and is authoritative, False
        # included: a decide in the same second as a newer question has a stamp
        # equal to the report's, and only the event tail's order tells them apart.
        # ``asks_person`` is the events half of :func:`awaits_person` (the conductor's
        # ``ask`` record still stands), read from the same tail, so a reader of this
        # snapshot calls "needs you" what the Board does.
        answered = asked = False
        if item.status in {"blocked", "question"} or item.ask:
            events = [
                dataclasses.asdict(e)
                for e in work_ledger.read_events(slot_key, item.item_id, limit=_BOARD_EVENT_TAIL)
            ]
            answered = item.status in {"blocked", "question"} and answered_since_report(
                item, events
            )
            asked = not item.is_terminal and ask_stands(item, events)
        setattr(item, "answered_by_event", answered)  # noqa: B010 - a snapshot mark, not a field
        setattr(item, "asks_person", asked)  # noqa: B010 - a snapshot mark, not a field
    return record, items


#: Events per item the work board reads to see whether a report was answered.
_BOARD_EVENT_TAIL = 20


def closed_items(slot_key: str) -> list[dict[str, Any]]:
    """The closed items on thread *slot_key*'s own ledger, as this board reads them.

    The gateway-side reader behind a crewmate's weekly and monthly goal reports:
    the slot comes from the crewmate's own goal binding, never from a request, so
    no caller names a ledger here. Each row is ``{closed_at, title, state,
    summary}`` with ``closed_at`` parsed (rows without one are dropped) and every
    string through the same egress redactor as the board payload. A thread that
    owns no ledger, or whose key does not fold, has closed nothing. Blocking file IO.
    """
    try:
        items = work_ledger.list_work_items(session_ledger.ledger_key(slot_key))
    except (work_ledger.WorkLedgerError, OSError):
        return []
    rows: list[dict[str, Any]] = []
    for item in items:
        if not item.is_terminal:
            continue
        closed = work_ledger.parse_stamp(item.closed_at or "")
        if closed is None:
            continue
        rows.append(
            {
                "closed_at": closed,
                **_redact_deep({"title": item.title, "state": item.state, "summary": item.summary}),
            }
        )
    return rows


def open_item_count(slot_key: str) -> int | None:
    """How many items on thread *slot_key*'s own ledger are still open.

    The gateway-side reader behind a crewmate's daily goal reminder, keyed like
    :func:`closed_items` by the crewmate's own goal binding, never by a request. A
    thread that owns no ledger has none open, and the store skips an item file it
    cannot read. ``None`` only when the store itself raises. Blocking file IO.
    """
    try:
        items = work_ledger.list_work_items(session_ledger.ledger_key(slot_key))
    except (work_ledger.WorkLedgerError, OSError):
        return None
    return sum(1 for item in items if not item.is_terminal)


def _alive_of(state: DashboardState, worker_key: str, *, current: bool = True) -> str:
    """``running`` / ``idle`` / ``closed`` for a worker session key.

    Computed here and the key discarded, because the page may not have the key.
    An item never bound to a session is ``closed``: nothing is running for it.
    An item that is not the worker's *current* one is at most ``idle``: the
    worker's turn is for another item.
    """
    if not worker_key:
        return "closed"
    if current and _slot_running(state, worker_key):
        return "running"
    if _slot_open(state, worker_key) or _find_slot(state, worker_key) is not None:
        return "idle"
    return "closed"


def with_worker_facts(value: Any, state: Any, conductor: str = "") -> Any:
    """*value* with each LOCAL work item stamped ``worker``, ``stale``, ``awaits_person``
    and, when *conductor* names the board's slot, ``orphaned``.

    ``awaits_person`` is :func:`awaits_person` over the item's own event tail, the one
    test the Board and the sidebar count read, so goal-board's "needs you" agrees with
    them and clears when a person's answer lands on the item.

    The page may not see ``worker_session_key`` (``member_dashboard._page_safe`` drops
    it), yet whether that worker is mid-turn is what tells "working" from "waiting".
    So the two facts are derived here from the key, BEFORE the mask, and only the
    derived words travel: ``worker`` is ``running`` / ``idle`` / ``closed``, ``stale``
    is :func:`work_ledger.is_stale`. The word is :func:`_alive_of` and the liveness
    behind ``stale`` is :func:`work_ledger.item_liveness`, both as the Crew page reads
    them, so the two pages cannot disagree.

    ``orphaned`` is :func:`work_ledger.is_orphaned` over whether *conductor*'s slot is
    still open, the Crew page's own read: no main chat is left to read the item's
    reports. With no *conductor* it is not stamped and the page draws the item as it
    did before.

    Only a list whose entries are work items (``item_id`` beside
    ``worker_session_key``) is touched. A remote item has no slot here, so it is left
    as it is and the page draws it as it always did. It gets no ``orphaned`` either:
    without its ``worker`` the page could not tell a running remote worker from a
    stuck one, and stuck would win. Memory reads only.
    """
    if state is None or not isinstance(value, list):
        return value
    conductor_alive = _slot_open(state, conductor) if conductor else None
    out: list[Any] = []
    for raw in value:
        if not (isinstance(raw, Mapping) and "item_id" in raw and "worker_session_key" in raw):
            out.append(raw)
            continue
        item = work_ledger.WorkItem.from_dict(dict(raw))
        if item.worker_instance_id:
            out.append(raw)
            continue
        facts: dict[str, Any] = {}
        if conductor_alive is not None:
            facts["orphaned"] = work_ledger.is_orphaned(item, conductor_slot_exists=conductor_alive)
        running, closed, looping, held = work_ledger.item_liveness(
            "",
            item,
            running=lambda k: _slot_running(state, k),
            closed=lambda k: _slot_closed(state, k),
            looping=_slot_looping,
            held=_slot_loop_held,
        )
        worker_key = item.worker_session_key or ""
        pending = _slot_pending(state, worker_key)
        facts["stale"] = work_ledger.is_stale(
            item,
            worker_running=running or pending,
            worker_closed=closed,
            worker_looping=looping,
            worker_loop_held=held,
        )
        # Idle, and its worker's own loop will wake it (waiting on CI): the page reads
        # it as working, not waiting. A running turn keeps its own live reading.
        facts["looping"] = looping and not running
        facts["worker"] = _alive_of(state, worker_key)
        events = raw.get("events")
        facts["awaits_person"] = not item.is_terminal and awaits_person(
            item,
            [e for e in events if isinstance(e, dict)] if isinstance(events, list) else [],
            running=_slot_turn_running(state, worker_key),
        )
        out.append({**raw, **facts})
    return out


def _remote_alive(running: bool, closed: bool) -> str:
    """``running`` / ``idle`` / ``closed`` for a remote worker, from its stored record."""
    if running:
        return "running"
    return "closed" if closed else "idle"


async def api_work_ledger_board(request: web.Request) -> web.Response:
    """GET /api/crew-board?conductor=KEY — the Crew page's masked read.

    Not spelled under ``/api/work-ledger``: that prefix is in
    ``server._STRICT_INTERNAL_API_PATHS`` and the list matches by prefix, so a
    sub-path would inherit MCP-only auth and refuse every browser call.

    Answers ``no_ledger`` for a session that owns no work ledger, which today
    includes any ad-hoc conductor: only a session dispatched through the
    conductor tooling opens one. That is a real gap, not an error, and the page
    renders it as an empty board rather than a failure.
    """
    # Owner gate FIRST, before the caller's conductor key is even read. A ledger
    # is owned by one human's gateway, and ``_own_ledger`` only establishes that
    # the requested key HAS a ledger -- not that this caller may read it. Without
    # this, a non-owner dashboard token (a member, an app) could name any
    # conductor key and read its goal, items and worker reports.
    denied = await require_owner_dashboard_request(request, "work_ledger_board")
    if denied is not None:
        return denied

    # The authenticated dashboard owner is the CALLER of record for this route,
    # not the conductor whose ledger is read: the owner gate above admitted a
    # human's gateway token, and a ledger key is a URL parameter that same human
    # chose. Auditing the conductor key as caller would attribute the read to the
    # subject being read rather than to the operator who made the request.
    caller = str(request.get("user") or "unknown")

    requested = str(request.query.get("conductor") or "").strip()
    if not requested:
        return web.json_response(
            {
                "error": "a conductor session key is required (?conductor=KEY)",
                "code": "missing_conductor",
            },
            status=400,
        )
    key = session_ledger.ledger_key(requested)
    # Single flight (see crew_board_flight): concurrent reads share one build that
    # started after each of them arrived; nothing is kept afterwards. The owner gate and
    # the request's own validation ran above, so only an admitted caller joins a build.
    #
    # A build that raises is answered here with a code, the way the sibling ledger routes
    # answer the same faults. Left to aiohttp it is a bare 500 that says neither what
    # failed nor whether the Board's next poll can clear it.
    try:
        answer = await shared_board(
            key, requested, lambda: _build_board(request.app["state"], requested, key, caller)
        )
    except work_ledger.WorkLedgerError as exc:
        logger.warning("crew board: the store refused the read of %s", key, exc_info=True)
        return _refuse_store_error(exc)
    except CrewLogError as exc:
        logger.warning("crew board: the crew log fold refused the read of %s", key, exc_info=True)
        return _refuse_409("crew_log_unreadable", f"the crew log could not be read ({exc.code})")
    except OSError:
        logger.warning("crew board: the work ledger of %s could not be read", key, exc_info=True)
        return _refuse_503(
            "ledger_unreadable",
            "the work ledger could not be read right now (a transient I/O error); try again",
        )
    except Exception:  # noqa: BLE001 - any other failure still answers with a code
        logger.exception("crew board: the read of %s failed", key)
        return web.json_response(
            {"error": "the board could not be read", "code": "read_failed"}, status=500
        )
    if answer.status != 200:
        return web.Response(body=answer.body, status=answer.status, content_type="application/json")
    # Record the ALLOWED read, not only denials: an owner gate that logs a grant
    # nowhere leaves an operator unable to prove which conductor ledgers were read
    # and by whom. Safe GET methods skip the dashboard chain's audit middleware, so
    # the grant is logged here or not at all. Caller is the operator; the conductor
    # whose ledger was read is a resource, never the caller. Once per read, shared build or not.
    _audit(caller, "crew_board_read", "ok", resources=f"conductor={key} items={answer.items}")
    return await conditional_json_response(request, answer.body)


def _answer_of(response: web.Response) -> BoardAnswer:
    """A refusal built by a shared helper, as a shareable (status, bytes) pair."""
    return BoardAnswer(response.status, bytes(response.body or b""))  # type: ignore[arg-type]


async def _build_board(state: DashboardState, requested: str, key: str, caller: str) -> BoardAnswer:
    """One build of the board answer: ledger snapshot, liveness join, mask, redaction.

    Takes the gateway state and plain strings, never the request: the build is shared and
    outlives the caller that started it.
    """
    # A cache commit and its record append are two steps, and a read landing
    # between them serves a mutation the record may yet roll back -- or, once an
    # undo has failed, one the record never holds at all. The ledger header, the
    # items and their event tails are read under a single hold, so the payload is
    # one snapshot rather than a stitch of several. The projection below sits
    # outside the hold because it reads only what the hold already captured.
    try:
        async with _board_lock(key):
            record, refusal = await _own_ledger(key, "work_ledger_board", caller)
            if refusal is not None:
                return _answer_of(refusal)
            dirty = await _refuse_if_dirty(key, caller, "work_ledger_board")
            if dirty is not None:
                return _answer_of(dirty)
            items = await asyncio.to_thread(work_ledger.list_work_items, key)
            # Every item's tail in one executor hop: each hop queues behind the
            # shared pool, so the hop count must not grow with the board.
            event_tails = await asyncio.to_thread(
                lambda: {
                    item.item_id: _tail_events(key, item.item_id, _MAX_EVENT_TAIL) for item in items
                }
            )
    except work_ledger.WorkLedgerError as exc:
        if exc.code != work_ledger.CODE_INVALID_VALUE:
            raise
        return _answer_of(
            web.json_response(
                {"error": _INVALID_CONDUCTOR[1], "code": _INVALID_CONDUCTOR[0]},
                status=400,
            )
        )
    assert record is not None

    conductor_alive = _slot_open(state, key)
    conductor_slot = _find_slot(state, key)
    conductor_activity = (
        session_activity(state, conductor_slot) if conductor_slot is not None else ()
    )
    # The worker's transport, not the ledger: a report the harness never delivered.
    # Read outside the board hold because it is not part of the ledger snapshot.
    undelivered = await asyncio.to_thread(
        lambda: {item.item_id: work_ledger.read_undelivered(key, item) for item in items}
    )

    remote_live = await asyncio.to_thread(work_ledger.remote_liveness_map, key, items)
    # A closed item keeps its worker's key after the worker is bound to a newer
    # item, so the worker's busy turn says nothing about it unless the worker is
    # still bound to it (a closed item asked to work again). ``_alive_of`` asks
    # that only of a running worker, so only a running worker's binding is read;
    # any other closed item counts as not current, which reads idle anyway.
    closed_local = [
        item
        for item in items
        if item.is_terminal and item.worker_session_key and not item.worker_instance_id
    ]
    running_closed = [
        item for item in closed_local if _slot_running(state, item.worker_session_key or "")
    ]
    bound_now = await asyncio.to_thread(
        lambda: {item.item_id for item in running_closed if _binds_back(key, item)}
    )
    not_current = {item.item_id for item in closed_local} - bound_now
    rows: list[dict[str, Any]] = []
    for item in items:
        row = item.to_dict()
        row.pop("wake_ref", None)  # the owner's alone (``member_goals.wake_spend``)
        row["orphaned"] = work_ledger.is_orphaned(item, conductor_slot_exists=conductor_alive)
        running, closed, looping, held = work_ledger.item_liveness(
            key,
            item,
            running=lambda k: _slot_running(state, k),
            closed=lambda k: _slot_closed(state, k),
            looping=_slot_looping,
            held=_slot_loop_held,
            remote=remote_live.get(item.item_id) or (False, False),
        )
        worker_key = item.worker_session_key or ""
        pending = False if item.worker_instance_id else _slot_pending(state, worker_key)
        turn_running = running if item.worker_instance_id else _slot_turn_running(state, worker_key)
        row["stale"] = work_ledger.is_stale(
            item,
            worker_running=running or pending,
            worker_closed=closed,
            worker_looping=looping,
            worker_loop_held=held,
        )
        # Idle, and its worker's own loop will wake it (waiting on CI): the Crew panel
        # reads it as running, not waiting. A running turn keeps its own reading.
        row["looping"] = looping and not running
        row["acceptance_concrete"] = work_ledger.is_acceptance_concrete(item.acceptance)
        row["report_undelivered"] = undelivered.get(item.item_id)
        events = [event.to_dict() for event in event_tails[item.item_id]]
        # The conductor's ask record only while it explains the question waiting now:
        # a newer report is a new question it has not vetted, so the card must not
        # show the old what/why/options beside it.
        if row.get("ask") and not ask_is_current(events):
            row.pop("ask")
        # Waits on the PERSON: the one test the sidebar's crew_work count uses too.
        row["awaits_person"] = not item.is_terminal and awaits_person(
            item, events, running=turn_running
        )
        row["events"] = _mask_events(events)
        rows.append(
            _project_item(
                row,
                alive=(
                    _remote_alive(running, closed)
                    if item.worker_instance_id
                    else _alive_of(state, worker_key, current=item.item_id not in not_current)
                ),
                outstanding=_is_outstanding(item, row["events"]),
                terminal=item.is_terminal,
            )
        )

    # The conductor's offered answers, which the conductor mode Board's Needs your input
    # draws as Reply buttons the way goal-board does.
    asks = await asyncio.to_thread(
        _conductor_asks, requested, {item.item_id for item in items if not item.is_terminal}
    )
    # What the warm welcome last read about each item's pull request, with its read time.
    facts_by_item = await asyncio.to_thread(pr_facts, requested, items)
    # Done or stopped: the item states and whether the conductor's patrol is still on.
    from kiro_crew import conductor_patrol
    from kiro_crew.autonudge import get_instance
    from kiro_crew.dashboard import conductor_mode_run

    open_items, accepted, not_done = conductor_mode_run.item_counts(item.state for item in items)
    run = conductor_mode_run.run_facts(
        open_items=open_items,
        accepted=accepted,
        not_done=not_done,
        # The current goal's own creates; a header from before that count says nothing.
        goal_items=(
            None
            if record.goal_items_base == work_ledger.LEGACY_GOAL_BASE
            else record.goal_items_used
        ),
        patrol=conductor_mode_run.patrol_of(
            get_instance(), (conductor_patrol.nudge_slot_for(state, key) or "", key)
        ),
    )

    payload = {
        "conductor": record.to_dict(),
        "conductor_alive": "idle" if conductor_alive else "closed",
        "conductor_working": session_execution_active(conductor_activity),
        "items": rows,
        "asks": asks,
        "pr_facts": facts_by_item,
        "run": run,
        # The ONE capability the page actually reads, because it changes what the
        # page renders: no take-over button is rendered while this is false.
        #
        # Deliberately not accompanied by `stop_available`, `channels_available` or
        # a reason code. Those were sent so Phase 5 and a future take-over could
        # turn features on server-side, but nothing reads them today, and a field
        # with no reader is not forward compatibility -- it is a claim the payload
        # makes and the page ignores. Each belongs in the change that adds its
        # reader.
        "take_over_available": _TAKE_OVER_AVAILABLE,
    }
    # Off the loop: the redaction stack is a wide regex sweep over every string in
    # up to 32 items and their event tails, which is real CPU and would otherwise
    # block the gateway's loop for the duration.
    redacted = await asyncio.to_thread(_redact_deep, payload)
    return BoardAnswer(200, web.json_response(redacted).body, len(rows))  # type: ignore[arg-type]


def _refuse(code: str, message: str, status: int) -> web.Response:
    """One refusal shape for this route, carrying no session key."""
    return web.json_response({"ok": False, "error": message, "code": code}, status=status)


async def _dismiss(
    state: DashboardState, caller: str, key: str, item_id: str, report_id: str
) -> web.Response:
    """The person sets aside *item_id*'s ask without replying.

    Written as one person ``steer`` event (:data:`DISMISSED_TEXT`), the ledger's own
    answer to a report, so every reader of :func:`awaits_person` drops the item and a
    NEWER report brings it back. Nothing reaches the worker. Only while the item still
    waits on the person AND *report_id* (the ask the page showed) is still its newest
    report, judged under the board lock; otherwise ``409 not_waiting``, so a newer ask
    filed after the page's last poll is never dismissed unseen. A store that could not
    be read answers ``503 ledger_unreadable`` and leaves the ask as it was.
    """
    # Through the facade, as every caller outside the family is; deferred because the
    # steer owner reads this module lazily and a module-scope import would close it.
    from kiro_crew.dashboard.handlers.work_ledger import (
        STEER_STORE_UNREADABLE,
        _last_report_id,
        record_person_steer_result,
    )

    def _still_shown(item: work_ledger.WorkItem, events: list[dict[str, Any]]) -> bool:
        return _last_report_id(events) == report_id and awaits_person(item, events)

    landed, why = await record_person_steer_result(
        state, key, item_id, DISMISSED_TEXT, only_while=_still_shown, id_salt=report_id
    )
    if not landed:
        _audit(
            caller,
            "crew_board_action",
            "denied",
            resources=f"conductor={key} item={item_id}:dismiss:{why}",
        )
        if why == STEER_STORE_UNREADABLE:
            return _refuse_503(
                why, "Nothing was skipped: the work ledger could not be read right now; try again."
            )
        return _refuse(
            why or "not_recorded",
            "Nothing was skipped: this ask changed or was answered since the page loaded.",
            409,
        )
    _audit(caller, "crew_board_action", "ok", resources=f"conductor={key} item={item_id}:dismiss")
    return web.json_response({"ok": True, "action": "dismiss", "item_id": item_id})


async def api_work_ledger_board_action(request: web.Request) -> web.Response:
    """POST /api/crew-board/action — act on one orphaned item, or dismiss one ask.

    Body: ``{"conductor": KEY, "item_id": "it_...", "action": "stop"|"take_over"|"dismiss"}``,
    plus ``report_id`` for ``dismiss``. ``dismiss`` is :func:`_dismiss` and needs no
    orphan; the rest of this applies to the two orphan actions.

    The worker session key is resolved HERE, from the store, and never leaves: it
    is not accepted from the body and not returned, which is what lets the page
    drive an affordance whose target it is not allowed to see. The masking on the
    read is what makes this route necessary at all — a browser that cannot learn
    the key cannot reach that session itself.

    Scoped to ORPHANED items, per Phase 4: that is the state the affordances are
    named for, and it is the state in which nothing is left reading the worker's
    reports. Anything else is ``409`` rather than a quiet no-op, so a page working
    from a stale poll is told its view has moved on.

    Delegates the stop to ``chat_handlers.stop_slot_turn``, the single primitive the
    Stop button and ``session_control.stop_target`` both already use — not to
    ``stop_target`` itself, which cannot serve this case: it authorizes through
    ``authorize_target`` → ``caller_slot_key``, and that resolves a caller only by
    walking the LIVE slot table. An orphaned item is by definition one whose
    conductor slot is gone, so a delegation naming the conductor as caller would be
    refused ``caller_unidentified`` on every request this route accepts. The
    authorization it would have performed is done here instead: the owner gate
    below establishes that the caller is the operator, and the ledger lookup
    establishes that the named conductor is one of that operator's own.
    """
    # Owner gate FIRST. This route cancels the turn a worker session is running,
    # so a non-owner dashboard token (a member, an app) naming someone else's
    # conductor key must not reach the store at all -- ``_own_ledger`` answers only
    # whether a ledger exists, which every caller could otherwise probe.
    denied = await require_owner_dashboard_request(request, "work_ledger_board_action")
    if denied is not None:
        return denied

    # Same as the read: the authenticated dashboard owner is the caller of record,
    # not the conductor named in the body. The conductor and item are resources.
    caller = str(request.get("user") or "unknown")

    try:
        body = await request.json()
    except Exception:
        return _refuse("invalid_body", "a JSON object body is required", 400)
    if not isinstance(body, dict):
        return _refuse("invalid_body", "a JSON object body is required", 400)

    requested = str(body.get("conductor") or "").strip()
    item_id = str(body.get("item_id") or "").strip()
    action = str(body.get("action") or "").strip()
    if not requested:
        return _refuse("missing_conductor", "a conductor session key is required", 400)
    if not item_id:
        return _refuse("missing_item_id", "an item_id is required", 400)
    if action not in _BOARD_ACTIONS:
        return _refuse(
            "unknown_action",
            f"unknown action {action!r}; expected one of {sorted(_BOARD_ACTIONS)}",
            400,
        )

    key = session_ledger.ledger_key(requested)
    # Same single hold as the GET, for a sharper reason: this handler goes on to
    # STOP the worker the item names, so a read of uncommitted cache state would
    # end a session the record never bound. The lookup below is pure filtering of
    # the list the hold already returned, so it needs no hold of its own.
    try:
        async with _board_lock(key):
            record, refusal = await _own_ledger(key, "work_ledger_board_action", caller)
            if refusal is not None:
                return refusal
            dirty = await _refuse_if_dirty(key, caller, "work_ledger_board_action")
            if dirty is not None:
                return dirty
            items = await asyncio.to_thread(work_ledger.list_work_items, key)
    except work_ledger.WorkLedgerError as exc:
        if exc.code != work_ledger.CODE_INVALID_VALUE:
            raise
        return _refuse(_INVALID_CONDUCTOR[0], _INVALID_CONDUCTOR[1], 400)
    assert record is not None

    state: DashboardState = request.app["state"]
    item = next((candidate for candidate in items if candidate.item_id == item_id), None)
    if item is None:
        _audit(
            caller,
            "crew_board_action",
            "denied",
            resources=f"conductor={key} item={item_id}:item_not_found",
        )
        return _refuse("item_not_found", "no such item on this conductor's ledger", 404)

    if action == "dismiss":
        report_id = str(body.get("report_id") or "").strip()
        if not report_id:
            return _refuse("missing_report_id", "a dismiss names the report it sets aside", 400)
        return await _dismiss(state, caller, key, item_id, report_id)

    # Read after the item is known to exist, so the two refusals cannot be told
    # apart by timing on a guessed id any more than by their bodies.
    if not work_ledger.is_orphaned(item, conductor_slot_exists=_slot_open(state, key)):
        _audit(
            caller,
            "crew_board_action",
            "denied",
            resources=f"conductor={key} item={item_id}:not_orphaned",
        )
        return _refuse(
            "not_orphaned",
            "this item is not orphaned, so it has no take-over or stop to perform",
            409,
        )

    if action == "take_over":
        _audit(
            caller,
            "crew_board_action",
            "denied",
            resources=f"conductor={key} item={item_id}:take_over_unavailable",
        )
        return _refuse(
            _TAKE_OVER_UNAVAILABLE_CODE,
            "this gateway has no server-side take-over primitive to delegate to",
            501,
        )

    worker_key = item.worker_session_key or ""
    if not worker_key:
        _audit(
            caller,
            "crew_board_action",
            "denied",
            resources=f"conductor={key} item={item_id}:no_worker_bound",
        )
        return _refuse("no_worker_bound", "this item has no bound worker to stop", 409)
    if item.worker_instance_id:
        # A remote worker runs on another crew: its slot is not in this gateway's
        # table, so the local stop below cannot reach it. Said plainly, rather than
        # the "worker closed" a local miss would answer for a worker still running.
        _audit(
            caller,
            "crew_board_action",
            "denied",
            resources=f"conductor={key} item={item_id}:remote_worker",
        )
        return _refuse(
            "remote_worker",
            "this item's worker runs on another crew; stop it from that crew's window",
            409,
        )
    slot = _find_slot(state, worker_key)
    if slot is None:
        _audit(
            caller,
            "crew_board_action",
            "denied",
            resources=f"conductor={key} item={item_id}:worker_closed",
        )
        return _refuse("worker_closed", "this item's worker session is no longer open", 409)

    # Deferred, matching ``session_control.stop_target``'s own import: importing
    # ``chat_handlers`` at module scope closes an import cycle back through
    # ``server``.
    from kiro_crew import crew_pause
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    # ``escalate=False`` for the same reason ``stop_target`` passes it: a browser
    # whose request timed out re-sends it, and an escalation would discard the
    # worker's queue and pending steers for what is a retry rather than a second
    # decision. A repeat that finds the worker running still stops it.
    # A person's Stop: Resume all does not continue this turn.
    result = await crew_pause.stop_for_person(
        slot, stop_slot_turn(state, slot, source=_STOP_SOURCE, escalate=False)
    )

    # The audit outcome comes from the result, not from having reached this line.
    # The delegate answers 200 with ``ok: False`` when it cannot reach the worker's
    # session, and an unreachable worker recorded as ``ok`` is an audit line that
    # disagrees with what happened -- written once, read later, never corrected. The
    # refusal code goes in ``resources`` so the line says which failure it was.
    stopped = bool(result.get("ok", False))
    if stopped:
        _audit(caller, "crew_board_action", "ok", resources=f"conductor={key} item={item_id}:stop")
    else:
        code = str(result.get("code") or "unknown")
        _audit(
            caller,
            "crew_board_action",
            "failure",
            resources=f"conductor={key} item={item_id}:stop:{code}",
        )
    # ALLOW-listed, not masked. The item rows above use a deny-list so a field added
    # to ``WorkItem`` later reaches the page by default; the opposite is right here,
    # because this body belongs to another module. A field it gains later must not
    # reach a browser that is deliberately not allowed to know which session this
    # acted on, so only these three are copied out.
    #
    # ``ok`` is load-bearing, not decoration: the delegate answers 200 with
    # ``ok: False`` when it cannot reach the worker's session, so a page that reads
    # only the status code cannot tell a stopped worker from a running one.
    return web.json_response(
        {
            "ok": stopped,
            "action": "stop",
            "item_id": item_id,
        }
    )
