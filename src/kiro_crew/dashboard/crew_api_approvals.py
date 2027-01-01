"""The host owner's tool approvals without a dashboard: list them, read one, answer one.

Handlers for ``GET /v1/crew/owner/approvals``, ``GET /v1/crew/owner/approvals/{approval_id}``
and ``POST /v1/crew/owner/approvals/{approval_id}/decision``. They are served only through
:func:`kiro_crew.dashboard.crew_api_owner.owner_route` and additionally require the host
owner: a Shared Crew teammate, an app token and a loopback internal caller get 403.

The gateway keeps an approval in memory, in one of two places, under the id its caller
chose, which can recur:

* ``coordinator``: a background approval (a cron job, a subagent, a task run) in
  ``state._pending_approvals``, named by the record's ``instance``.
* ``native``: a chat turn's own tool prompt in its slot's ``_approval_futures``, named by
  the ``mid`` of the permission row the slot registered it with.

:class:`ApprovalIndex` gives each such request one ``apr_`` id, the first time an Owner
route sees it, or a ``POST /v1/responses`` turn reads its own tool prompt
(:func:`record_raised`). An answer goes to the request the id was given to, through the
resolvers the dashboard uses, and never to a later request under the same caller id.

The id, its state, its times, why it expired and its session are also kept on disk
(:mod:`crew_api_approval_records`). List and read answer only after the record is
written, returning 503 if the write fails. A decision answers 200 after it reaches
the waiting tool, and a failed record write is logged without changing that response.
The tool name, reason and arguments are not kept on disk. After a restart, a row still
``pending`` on disk reads ``expired`` with reason ``gateway_restart``, whether its
request was still waiting or had ended without its ending being written. An ending
written to the file keeps its state. These old approvals cannot be answered.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

from aiohttp import web

from kiro_crew.dashboard import crew_api_approval_records as record_file
from kiro_crew.dashboard import crew_api_owner_remote
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal

if TYPE_CHECKING:
    from kiro_crew.dashboard.deferred_approvals import YesHolds

logger = logging.getLogger(__name__)
_T = TypeVar("_T")

NAMESPACE = "default"

# shortcut: proposals to be confirmed (the Crew API RFC, "Routes outside the 59"). The
# record keeps this many approvals; past it the oldest answered or expired ones are
# dropped, never a pending one or one whose request is in the list a sync is given.
MAX_RECORDS = 1000
#: The longest tool name and reason a record keeps.
TOOL_MAX = 200
REASON_MAX = 500
#: The longest argument text a record keeps once its request has ended, so the
#: ``MAX_RECORDS`` rows kept hold at most 2,000,000 characters of it.
ARGUMENTS_MAX = 2000
#: The longest argument text served for a pending request. The approval card itself
#: takes the input whole, so this is a proposal: the 1 MB the dashboard already caps a
#: stored tool input at (``chat_utils._MAX_TOOL_FIELD``), counted here in characters,
#: so one call's argument cannot grow a list reply without bound. A longer input is
#: served cut, with ``truncated`` true.
PENDING_ARGUMENTS_MAX = 1_000_000
LIMIT_DEFAULT = 20
LIMIT_MAX = 100
_STATES = ("pending", "allowed", "denied", "expired")
_BODY_MAX = 1024
#: Why a row still pending on disk reads ``expired`` after a gateway restart.
RESTARTED = "gateway_restart"
#: Why a request reads ``expired`` when ``POST /v1/responses/{response_id}/cancel``
#: cancelled the turn that was waiting on it.
TURN_CANCELLED = "turn_cancelled"
_UNAVAILABLE = (503, "instance_unavailable", "the approval record is unavailable")

#: Where a request lives: ``(origin, slot key, instance)``.
Target = tuple[str, str, str]


@dataclass(frozen=True)
class LiveApproval:
    """One request that is waiting now, as the gateway holds it."""

    target: Target
    request_id: str
    future: Any
    tool: str
    reason: str
    arguments: str
    client_id: str | None
    #: The tool's name as the engine's trusted identity gave it, or ``""``. ``tool``
    #: falls back to the call's title, which the model can write.
    tool_name: str = ""
    #: The whole input's length when ``arguments`` was cut to ``PENDING_ARGUMENTS_MAX``;
    #: ``None`` reads as ``len(arguments)``.
    arguments_length: int | None = None
    #: The engine's id of the call it is for, and the options it offered, for display
    #: (``crew_tool_data.ApprovalAsk``).
    tool_call_id: str | None = None
    options: list[dict[str, Any]] | None = None
    options_truncated: bool | None = None
    tool_call_id_truncated: bool | None = None
    #: The chat's history key when it was seen: a chat cleared since is another chat.
    history_key: str = ""
    #: What its card warns of (:func:`_marks`).
    marks: dict[str, Any] | None = None


def _cut(value: object, limit: int) -> str:
    return str(value or "")[:limit]


def _pending_arguments(value: object) -> dict[str, Any]:
    """A pending request's input, cut to ``PENDING_ARGUMENTS_MAX``, with its whole length."""
    text = str(value or "")
    return {"arguments": text[:PENDING_ARGUMENTS_MAX], "arguments_length": len(text)}


def _app_of(slot: Any) -> str | None:
    app = getattr(slot, "_app", "")
    return app if isinstance(app, str) and app else None


def _history_key(slot: Any) -> str:
    """The key the chat list names *slot*'s chat by, or ``""`` for no slot."""
    if slot is None:
        return ""
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    key = slot_history_key(slot)
    return key if isinstance(key, str) else ""


def _marks(card: Mapping[str, Any]) -> dict[str, Any] | None:
    """What the request's card warns of beside the tool, or ``None`` for nothing.

    *card* is its permission row's meta or its coordinator record, which carry the same
    fields. Why the safety check flagged a call is not here: those words quote the call,
    so only the chat's own cards show them (``person_ask.flag_card_mark``).
    """
    undone = card.get("soft_confirm_why") or card.get("deny_override_irreversible")
    marks = {
        "safety_flagged": card.get("safety_flagged") == "1",
        "aws_first_use": bool(card.get("aws_first_use")),
        "cannot_be_undone": _cut(undone, REASON_MAX) or None,
    }
    return marks if any(marks.values()) else None


def live_approvals(state: Any) -> list[LiveApproval]:
    """The requests waiting now. Run on the event loop: it reads live registries.

    The text of every field was redacted when the gateway stored it. An MCP
    elicitation shares a slot's registry but is the server's question, not a tool
    approval, so it is left out; so is a native request with no permission row to
    name it by.
    """
    # Imported here: chat_handlers imports the handlers package at module scope.
    from kiro_crew.dashboard.chat_handlers import _pending_elicitation_ids
    from kiro_crew.dashboard.crew_tool_data import ask_of
    from kiro_crew.dashboard.state import row_mid

    live: list[LiveApproval] = []
    slots = dict(state._slots)
    for request_id, record in list(state._pending_approvals.items()):
        future = state._approval_futures.get(request_id)
        instance = record.get("instance")
        if future is None or future.done() or not isinstance(instance, str) or not instance:
            continue
        slot_key = str(record.get("slot") or "")
        live.append(
            LiveApproval(
                target=("coordinator", slot_key, instance),
                request_id=request_id,
                future=future,
                tool=_cut(record.get("tool"), TOOL_MAX),
                reason=_cut(record.get("tool_purpose"), REASON_MAX),
                **_pending_arguments(record.get("tool_input")),
                client_id=_app_of(slots.get(slot_key)),
                history_key=_history_key(slots.get(slot_key)),
                marks=_marks(record),
            )
        )
    for slot in slots.values():
        waiting = [(rid, f) for rid, f in slot._approval_futures.items() if not f.done()]
        if not waiting:
            # Nothing waits here, so no row is read: reading a restored session's
            # rows loads its transcript from disk on the event loop.
            continue
        elicitations = _pending_elicitation_ids(slot)
        for request_id, future in waiting:
            mid = slot.approval_instance(request_id)
            if request_id in elicitations or not mid:
                continue
            meta: dict[str, Any] = {}
            for row in reversed(slot.messages):
                if row_mid(row) == mid:
                    try:
                        parsed = json.loads(row.get("cls") or "")
                    except (TypeError, ValueError):
                        parsed = None
                    meta = parsed if isinstance(parsed, dict) else {}
                    break
            ask = ask_of(future, meta.get("tool_call_id"))
            live.append(
                LiveApproval(
                    target=("native", slot.key, mid),
                    request_id=request_id,
                    future=future,
                    tool=_cut(meta.get("tool_name") or meta.get("tool_title"), TOOL_MAX),
                    reason=_cut(meta.get("tool_purpose"), REASON_MAX),
                    **_pending_arguments(meta.get("tool_input")),
                    client_id=_app_of(slot),
                    tool_name=_cut(meta.get("tool_name"), TOOL_MAX),
                    tool_call_id=ask.tool_call_id,
                    options=ask.options,
                    options_truncated=ask.options_truncated,
                    tool_call_id_truncated=ask.tool_call_id_truncated,
                    history_key=_history_key(slot),
                    marks=_marks(meta),
                )
            )
    return live


def _ending(future: Any) -> tuple[str, str | None]:
    """The state and expiry reason of a request that ended outside these routes.

    The future says whether the tool ran, not who decided: the dashboard's answer
    and a Stop both settle it as a rejection. An unanswered wait cancels it, and so
    does a turn cancelled under it; both are reported as ``timeout``.
    """
    if future.cancelled() or not future.done() or future.exception() is not None:
        return "expired", "timeout"
    result = future.result()
    if result is True or (isinstance(result, str) and not result.startswith("rejected")):
        return "allowed", None
    return "denied", None


async def _to_thread_to_end(step: Callable[[], _T], what: str) -> _T:
    """Run one read or write of the record file in a worker thread, and wait for it.

    However often the waiter is cancelled, it waits until the worker ends, so the
    caller keeps the file lock that long.
    A cancelled waiter then raises ``CancelledError``, also when the step failed.
    """
    work = asyncio.create_task(asyncio.to_thread(step))
    cancelled = False
    while not work.done():
        try:
            # ``wait`` neither cancels the worker's task nor raises its error.
            await asyncio.wait((work,))
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        if work.exception() is not None:
            # The file's text is not logged: only that the step failed.
            logger.warning("Owner approval record %s failed after its wait was cancelled", what)
        raise asyncio.CancelledError
    return work.result()


def _end(record: dict[str, Any], **ending: Any) -> None:
    """Record *ending* on *record* and keep only the first ``ARGUMENTS_MAX`` of its input.

    Nobody decides an ended request, so the rest is not needed; ``arguments_length``
    keeps the whole input's length, and the row says the input was cut.
    """
    record.update(ending)
    record["arguments"] = record["arguments"][:ARGUMENTS_MAX]


class ApprovalIndex:
    """The approvals Owner routes have seen: this gateway process's, and the rows an
    earlier process stored. Event-loop only."""

    def __init__(
        self,
        clock: Callable[[], float] = time.time,
        closing: Callable[[], bool] = lambda: False,
    ):
        self._clock = clock
        #: Whether the gateway is closing its sessions. A request cut by that is left
        #: pending, so the next process reads it as ended by the restart.
        self._closing = closing
        #: The writes started when a request ended, held until they finish.
        self._writes: set[asyncio.Task[None]] = set()
        #: A bounded wait before an exit must not cancel the drain it leaves running.
        self._exit_write: asyncio.Task[None] | None = None
        self._records: dict[str, dict[str, Any]] = {}
        #: The futures of the requests waiting in this process, read when one ends.
        self._watched: dict[Target, Any] = {}
        #: Whether the rows of earlier processes were read, and the rows last written.
        self._loaded = False
        self._saved: list[dict[str, Any]] | None = None
        self._file_lock = asyncio.Lock()

    def adopt(self, rows: list[dict[str, Any]]) -> None:
        """Adopt stored rows: pending becomes expired/gateway_restart even after an
        unwritten ending, while a written ending keeps its state.
        """
        now = int(self._clock())
        for row in rows:
            record = {
                **row,
                "namespace": NAMESPACE,
                # No request of this process: nothing waiting can match it.
                "origin": "",
                "instance": "",
                "request_id": "",
                "tool": "",
                "tool_name": "",
                "reason": "",
                "arguments": "",
                "arguments_length": 0,
                "client_id": None,
                "decided_by": None,
            }
            if record["state"] == "pending":
                record.update(state="expired", expired_reason=RESTARTED, decided_at=now)
            self._records.setdefault(record["id"], record)
        self._loaded = True

    async def load(self) -> None:
        """Read the earlier rows once.

        A file whose content is not valid is moved aside, never deleted, and the
        index starts empty: the requests waiting now stay answerable, and an id from
        before reads as unknown. An id is 128 random bits and owes nothing to the file,
        so an empty start cannot give an earlier id out again. A file that cannot be
        read is left in place and this raises, so the next call reads it again. It
        also raises when a file whose content is not valid cannot be moved.
        """
        if self._loaded:
            return
        async with self._file_lock:
            if not self._loaded:
                self.adopt(await _to_thread_to_end(self._read_or_set_aside, "read"))

    def _read_or_set_aside(self) -> list[dict[str, Any]]:
        path = record_file.record_path()
        try:
            return record_file.load(path)
        except OSError:
            # Not read, so not known to be damaged: it may be a good record.
            logger.warning("Owner approval record %s could not be read; it was left in place", path)
            raise
        except (ValueError, RecursionError):  # RecursionError: JSON nested too deep
            aside = record_file.set_aside(path, self._clock())
        logger.warning("Owner approval record was not valid; it was moved to %s", aside)
        return []

    async def store(self) -> None:
        """Write the rows if they changed since the last write. Raises when it cannot."""
        async with self._file_lock:
            rows = [{k: r[k] for k in record_file.FIELDS} for r in self._records.values()]
            if rows != self._saved:
                await _to_thread_to_end(
                    lambda: record_file.save(record_file.record_path(), rows), "write"
                )
                self._saved = rows

    def _cut_by_closing(self, state: str) -> bool:
        """Whether an unanswered ending is the gateway closing, not a timeout."""
        return state == "expired" and self._closing()

    def _ended(self, approval_id: str, future: Any) -> None:
        """Record how the request under *approval_id* ended, whoever answered it.

        A done callback of the request's own future: it reads the ending and changes
        nothing about it. Any failure here is logged and the ending stands. If the
        process ends before the ending is written, the row still pending on disk reads
        ``expired`` with reason ``gateway_restart`` on the next start.
        """
        try:
            record = self._records.get(approval_id)
            if record is None or record["state"] != "pending":
                return
            state, reason = _ending(future)
            if self._cut_by_closing(state):
                return
            _end(record, state=state, expired_reason=reason, decided_at=int(self._clock()))
            task = asyncio.get_running_loop().create_task(self._store_ending(approval_id))
            self._writes.add(task)
            task.add_done_callback(self._writes.discard)
        except Exception:
            logger.warning("Owner approval record %s missed its ending", approval_id)

    async def finish_writes(self) -> None:
        """Wait for the writes that endings started, then for the rows as they are now.

        Endings log their own failures. The second step is for an answer a route
        already delivered whose own write has not finished: ``store`` waits for that
        write under the file lock, or makes it. It raises when it cannot.
        """
        if self._writes:
            await asyncio.gather(*self._writes, return_exceptions=True)
        if self._loaded:
            await self.store()

    def unwritten(self) -> int:
        """How many rows the file does not have as they are now."""
        saved = {row["id"]: row for row in self._saved or []}
        return sum(
            {k: r[k] for k in record_file.FIELDS} != saved.get(r["id"])
            for r in self._records.values()
        )

    async def _store_ending(self, approval_id: str) -> None:
        try:
            await self.store()
        except Exception:
            logger.warning("Owner approval record %s was not written at its ending", approval_id)

    def observe(self, live: list[LiveApproval]) -> dict[Target, tuple[str, str | None]]:
        """Watch *live* and return how each watched request that left it ended.

        Run on the event loop, in the same step as :func:`live_approvals`.
        """
        now = {item.target for item in live}
        ended = {t: _ending(f) for t, f in self._watched.items() if t not in now}
        self._watched = {item.target: item.future for item in live}
        return ended

    def sync(
        self, live: list[LiveApproval], ended: dict[Target, tuple[str, str | None]]
    ) -> dict[str, dict[str, Any]]:
        """Bring the records up to *live* in one step on the event loop."""
        records = self._records
        now = int(self._clock())
        waiting = {item.target: item for item in live}
        known: set[Target] = set()
        settled: list[tuple[dict[str, Any], Any]] = []
        for record in records.values():
            target: Target = (record["origin"], record["slot"], record["instance"])
            known.add(target)
            if record["state"] != "pending" or target in waiting:
                continue
            state, reason = ended.get(target, ("expired", "timeout"))
            if self._cut_by_closing(state):
                continue
            _end(record, state=state, expired_reason=reason, decided_at=now)
        for target, item in waiting.items():
            if target in known:
                continue
            approval_id = "apr_" + secrets.token_hex(16)
            records[approval_id] = {
                "id": approval_id,
                "namespace": NAMESPACE,
                "origin": target[0],
                "slot": target[1],
                "instance": target[2],
                "request_id": item.request_id,
                "tool": item.tool,
                "tool_name": item.tool_name,
                "reason": item.reason,
                "arguments": item.arguments,
                "arguments_length": (
                    len(item.arguments) if item.arguments_length is None else item.arguments_length
                ),
                "client_id": item.client_id,
                "tool_call_id": item.tool_call_id,
                "options": item.options,
                "options_truncated": item.options_truncated,
                "tool_call_id_truncated": item.tool_call_id_truncated,
                "history_key": item.history_key,
                "marks": item.marks,
                "state": "pending",
                "created_at": now,
                "decided_at": None,
                "expired_reason": None,
                "decided_by": None,
            }
            # The one place a request's ending is watched, whichever surface answers it.
            item.future.add_done_callback(functools.partial(self._ended, approval_id))
            if item.future.done():
                settled.append((records[approval_id], item.future))
        # The row of a request in *live* is kept even once it has ended: ``record_raised``
        # returns the row of each prompt it listed, one that ended meanwhile included.
        done = [
            key
            for key, record in records.items()
            if record["state"] != "pending"
            and (record["origin"], record["slot"], record["instance"]) not in waiting
        ]
        for key in done[: max(0, len(records) - MAX_RECORDS)]:
            del records[key]
        # A done future's callback runs on a later step of the loop, which can come after
        # the caller's ``store`` took its rows, so a request that ended before its record
        # was made gets its ending here, as ``_ended`` gives one.
        for record, future in settled:
            state, reason = _ending(future)
            if not self._cut_by_closing(state):
                _end(record, state=state, expired_reason=reason, decided_at=now)
        return records

    def settle(
        self, approval_id: str, state: str, principal: str, via: str = "api"
    ) -> dict[str, Any]:
        """Record the route's answer before yielding the event loop.

        *via* is the route that carried it: ``api`` for the Owner route, ``embed``
        for the embed page's (``crew_api_embed_decision``)."""
        record = self._records[approval_id]
        _end(
            record,
            state=state,
            decided_at=int(self._clock()),
            decided_by={"kind": "owner", "principal": principal, "via": via},
        )
        return record

    def turn_cancelled(self, approval_id: str) -> None:
        """Record that the cancel route ended the request, before yielding the event loop."""
        _end(
            self._records[approval_id],
            state="expired",
            expired_reason=TURN_CANCELLED,
            decided_at=int(self._clock()),
        )


def gateway_approval_index(state: Any) -> ApprovalIndex:
    """The gateway's own index, created on the event loop, one per *state*."""
    index = state.__dict__.get("_crew_api_approval_index")
    if index is None:

        def closing() -> bool:
            # The final drain of ``close_all``, not an update's pause, which can resume.
            return getattr(getattr(state, "sessions", None), "final_drain_started", False) is True

        index = state.__dict__["_crew_api_approval_index"] = ApprovalIndex(closing=closing)
    return index


#: The longest a planned restart waits for approval records still being written: the
#: bound ``restart_resume.record_running_slots`` gives its own record write.
RESTART_WRITE_WAIT_SECS = 5.0


async def finish_writes_before_restart(state: Any) -> None:
    """The wait a planned restart makes before it cuts the turns."""
    await finish_writes_before_exit(state, RESTART_WRITE_WAIT_SECS, "restart")


async def finish_writes_before_exit(state: Any, wait_secs: float | None, occasion: str) -> None:
    """Let the records of endings and answers already made reach the file before the
    process ends.

    Called by a planned restart (*occasion* ``restart``), and by the gateway's
    graceful stop once its sessions and its web server are closed (``stop``, with
    the bound that stop gives a durable write,
    ``gateway_shutdown_budget.PERSISTENCE_DRAIN_GRACE_SECS``; not measured for this
    file). The stop's wait is spent inside the stop's own limit
    (``GRACEFUL_SHUTDOWN_SECS``), not added to it, and it runs only when the stop
    reaches that step: a stop whose earlier steps use the whole limit is cut there
    and makes no wait. A process that is killed runs neither. In both cases a row
    whose write had not landed at exit
    reads ``expired`` with reason ``gateway_restart`` on the next start. Waits at
    most *wait_secs* and never raises: the exit goes on without the write, and the
    warning says how many rows the file does not have. With nothing to write it
    returns without touching the file.
    """
    index = getattr(state, "__dict__", {}).get("_crew_api_approval_index")
    if index is None:
        return

    def missed() -> None:
        logger.warning(
            "Owner approval records were not all written before the %s: %d not written",
            occasion,
            index.unwritten(),
        )

    async def drain() -> None:
        try:
            await index.finish_writes()
        except Exception:
            missed()

    if index._exit_write is None or index._exit_write.done():
        index._exit_write = asyncio.create_task(drain())
    try:
        await asyncio.wait_for(asyncio.shield(index._exit_write), wait_secs)
    except Exception:
        missed()


#: The fields of a background request in ``state._pending_approvals``
#: (``interaction_coordinator.ApprovalCoordinator.request``) that ``background_request``
#: serves: which job asked, the task run, the card marks, and the request's own id,
#: instance and time. The tool, its input, its purpose and the session are left out:
#: the approval row already carries them (``tool``, ``arguments``, ``reason``,
#: ``conversation``). ``person_only`` and ``yolo_answers`` are left out too: only a trust
#: grant's sweep reads them. So is ``job_id``: ``requester`` names the job.
BACKGROUND_REQUEST_FIELDS = (
    "id",
    "instance",
    "source",
    "requester",
    "ts",
    "aws_first_use",
    "soft_confirm",
    "soft_confirm_why",
    "session_allow",
    "deny_override_rule",
    "deny_override_reason",
    "deny_override_family",
    "deny_override_detail",
    "deny_override_command",
    "deny_override_irreversible",
    "deny_override_session_only",
    "deny_override_once_only",
    "run_task_id",
    "task_index",
)


def _background_request(state: Any, record: dict[str, Any]) -> dict[str, Any] | None:
    """The request a pending background approval names, as the gateway holds it.

    Only for a ``coordinator`` record that is still pending and whose request is the
    one waiting under its id now (the same ``instance``), so a request that recurs
    under the same ``id`` never shows another request's fields. ``None`` for every
    other record.
    """
    if record["origin"] != "coordinator" or record["state"] != "pending":
        return None
    live = getattr(state, "_pending_approvals", {}).get(record.get("request_id"))
    if not isinstance(live, dict) or live.get("instance") != record["instance"]:
        return None
    return {name: live[name] for name in BACKGROUND_REQUEST_FIELDS if name in live}


async def _chat_list(state: Any) -> Any:
    """What :func:`_chat` reads the owner's chat list with, or ``None`` when it cannot be
    read: an approval is answered without its chat then."""
    from kiro_crew.dashboard.crew_api_chats import _Context

    try:
        owner_id = str(getattr(state, "owner_id", "") or "")
        return await asyncio.to_thread(_Context, None, owner_id)
    except Exception as exc:
        logger.warning("Owner approval chats not read: %s", type(exc).__name__)
        return None


def _chat(
    state: Any, chats: Any, record: dict[str, Any], seen: dict[str, dict[str, Any]]
) -> str | None:
    """The ``chat_`` id ``GET /v1/crew/chats`` lists the chat of *record* under, or
    ``None``: no chat raised it, the list leaves the chat out, the chat was cleared or
    closed since, or a gateway before this one saw the request. *seen* keeps each slot's
    row for the rest of one answer. On the loop."""
    from kiro_crew.dashboard import crew_api_chat_rows

    history = str(record.get("history_key") or "")
    slot = state._slots.get(record["slot"]) if chats is not None and history else None
    if slot is None:
        return None
    try:
        row = seen.get(record["slot"])
        if row is None:
            row = seen[record["slot"]] = state.serialize_slot(slot)
        listed = crew_api_chat_rows.listed(row, slot, chats.is_owner(), shared=chats.shared)
        if not listed or row.get("history_key") != history:
            return None
        return crew_api_chat_rows.chat_id(chats.key, history)
    except Exception as exc:
        logger.warning("Owner approval chat not read: %s", type(exc).__name__)
        return None


def _approval(
    record: dict[str, Any],
    state: Any,
    chats: Any,
    seen: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """A stored record in the contract's ``OwnerApproval`` shape. *chats* is what
    :func:`_chat_list` gave, and *seen* the slots' rows this answer has read so far."""
    return {
        "id": record["id"],
        "object": "approval",
        "namespace": record["namespace"],
        # The session the request was raised in; null for one with no session (a cron job's).
        "conversation": record["slot"] or None,
        "client_id": record["client_id"],
        "tool": record["tool"],
        "reason": record["reason"],
        "arguments": {
            "input": record["arguments"],
            "length": record["arguments_length"],
            "truncated": len(record["arguments"]) < record["arguments_length"],
        },
        "state": record["state"],
        "created_at": record["created_at"],
        "decided_at": record["decided_at"],
        "expired_reason": record["expired_reason"],
        "decided_by": record["decided_by"],
        "background_request": _background_request(state, record),
        # Kept in memory only, so null for a request a gateway before this one saw.
        "crew": {
            "tool_call_id": record.get("tool_call_id"),
            "tool_call_id_truncated": record.get("tool_call_id_truncated"),
            "options": record.get("options"),
            "options_truncated": record.get("options_truncated"),
            "marks": record.get("marks"),
            "chat": _chat(state, chats, record, {} if seen is None else seen),
        },
    }


def _error(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


def _records(state: Any) -> tuple[ApprovalIndex, dict[str, dict[str, Any]]]:
    """Read live requests, observe their endings and sync without yielding the loop."""
    index = gateway_approval_index(state)
    live = live_approvals(state)
    return index, index.sync(live, index.observe(live))


async def record_raised(state: Any, slot_key: str) -> list[tuple[dict[str, Any], Any]]:
    """Give the requests waiting now their records and write them, as a list does.

    A ``POST /v1/responses`` turn calls this when it reads its own tool prompt, so the
    prompt has its ``apr_`` id when it is raised and the turn can announce it
    (``crew_api_responses``). Returns, once the records are written, the record of each
    prompt waiting on *slot_key*, with that request's future. A prompt that waited when
    this was called keeps its record even when it is answered while the record file is
    first read, and the record holds that ending when it is first written. Raises when
    the record file cannot be read or written.
    """
    index = gateway_approval_index(state)
    # Listed before the first read of the file yields the loop: an answer given meanwhile
    # ends the request, and an ended request is not listed.
    early = [item for item in live_approvals(state) if item.target[:2] == ("native", slot_key)]
    await index.load()
    # Early prompts come first in their own order, each refreshed when still listed.
    fresh = {item.target: item for item in live_approvals(state)}
    live = [fresh.pop(item.target, item) for item in early] + list(fresh.values())
    records = index.sync(live, index.observe(live))
    by_target = {(r["origin"], r["slot"], r["instance"]): r for r in records.values()}
    raised = [
        (by_target[item.target], item.future)
        for item in live
        if item.target[:2] == ("native", slot_key)
    ]
    await index.store()
    return raised


async def _file_step(step: Callable[[], Any], what: str) -> bool:
    """Run one read or write of the record file; ``False`` when it failed."""
    try:
        await step()
    except Exception:
        # The file's text is not logged: only that the step failed.
        logger.warning("Owner approval record %s failed", what)
        return False
    return True


async def list_approvals(request: web.Request) -> web.Response:
    """Approvals in one state (``pending`` when none is named), oldest first."""
    if (denied := await _host_owner_refusal(request, "crew_api.approvals.list")) is not None:
        return denied
    query = request.query
    wanted = query.get("state", "pending")
    raw_limit = query.get("limit", str(LIMIT_DEFAULT))
    if wanted not in _STATES:
        return _error(400, "invalid_request", "state must be pending, allowed, denied or expired")
    if len(raw_limit) > len(str(LIMIT_MAX)) or not (
        raw_limit.isascii() and raw_limit.isdigit() and 1 <= int(raw_limit) <= LIMIT_MAX
    ):
        return _error(400, "invalid_request", f"limit must be 1 to {LIMIT_MAX}")
    index = gateway_approval_index(request.app["state"])
    if not await _file_step(index.load, "read"):
        return _error(*_UNAVAILABLE)
    chats = await _chat_list(request.app["state"])
    _, records = _records(request.app["state"])
    # The answer is built before the write yields the loop, and sent only after it.
    # The record is in the order the ids were given, which is oldest first.
    rows = [
        r
        for r in records.values()
        if r["state"] == wanted
        and ("conversation" not in query or r["slot"] == query["conversation"])
        and ("client_id" not in query or r["client_id"] == query["client_id"])
    ]
    if "after" in query:
        ids = [r["id"] for r in rows]
        if query["after"] not in ids:
            return _error(400, "invalid_request", "after names no approval in this list")
        rows = rows[ids.index(query["after"]) + 1 :]
    limit = int(raw_limit)
    seen: dict[str, dict[str, Any]] = {}
    data = [_approval(r, request.app["state"], chats, seen) for r in rows[:limit]]
    if not await _file_step(index.store, "write"):
        return _error(*_UNAVAILABLE)
    return web.json_response(
        {
            "object": "list",
            "data": data,
            "first_id": data[0]["id"] if data else None,
            "last_id": data[-1]["id"] if data else None,
            "has_more": len(rows) > limit,
        }
    )


async def read_approval(request: web.Request) -> web.Response:
    """One approval by its ``apr_`` id, in whatever state it is."""
    if (denied := await _host_owner_refusal(request, "crew_api.approvals.read")) is not None:
        return denied
    index = gateway_approval_index(request.app["state"])
    if not await _file_step(index.load, "read"):
        return _error(*_UNAVAILABLE)
    chats = await _chat_list(request.app["state"])
    _, records = _records(request.app["state"])
    record = records.get(request.match_info["approval_id"])
    body = _approval(record, request.app["state"], chats) if record is not None else None
    if not await _file_step(index.store, "write"):
        return _error(*_UNAVAILABLE)
    if body is None:
        return _error(404, "not_found", "no such approval")
    return web.json_response(body)


def _waiting_background(state: Any, record: dict[str, Any]) -> dict[str, Any] | None:
    """The background request *record* names, if it is still the one waiting."""
    request_id = record["request_id"]
    pending = state._pending_approvals.get(request_id)
    future = state._approval_futures.get(request_id)
    # A settled future can still have its record until the waiting task wakes
    # and removes it; that request is answered and takes no second answer.
    if (
        not isinstance(pending, dict)
        or pending.get("instance") != record["instance"]
        or str(pending.get("slot") or "") != record["slot"]
        or future is None
        or future.done()
    ):
        return None
    return pending


def _is_waiting_override(state: Any, record: dict[str, Any]) -> bool:
    """Whether *record* is a security-rule override card that still waits.

    Only a request still waiting has a card to check; any other answer is a 409 from
    :func:`_answer`, and reading the rows of a restored session would load them."""
    from kiro_crew.dashboard.deny_override import is_deny_override_card
    from kiro_crew.dashboard.interaction_coordinator import is_override_record

    if record["origin"] == "coordinator":
        return is_override_record(_waiting_background(state, record))
    slot = state._slots.get(record["slot"])
    future = slot._approval_futures.get(record["request_id"]) if slot is not None else None
    return (
        future is not None
        and not future.done()
        and is_deny_override_card(slot.messages, record["request_id"])
    )


def _answer(
    state: Any,
    request: web.Request | None,
    record: dict[str, Any],
    allow: bool,
    yes_holds: YesHolds | None = None,
) -> bool:
    """Answer the request *record* names, if it is still the one waiting.

    Run on the event loop with no await, so the request checked is the request
    answered. Both branches settle through the Shared Crew decision registry, as
    the dashboard's routes do, so the first answer wins.
    """
    from kiro_crew.shared_crew import decisions

    request_id, slot_key, instance = record["request_id"], record["slot"], record["instance"]
    if record["origin"] == "coordinator":
        if _waiting_background(state, record) is None:
            return False
        _hold_to(state._approval_futures.get(request_id), allow, yes_holds)
        reply = decisions.resolve_state_approval(
            state, request, request_id, allow, "approved" if allow else "rejected", ""
        )
    else:
        slot = state._slots.get(slot_key)
        future = slot._approval_futures.get(request_id) if slot is not None else None
        if (
            slot is None
            or future is None
            or future.done()
            or slot.approval_instance(request_id) != instance
        ):
            return False
        _hold_to(future, allow, yes_holds)
        # ``deny`` refuses this one call and lets the turn go on.
        reply = decisions.resolve_pinned_slot_approval(
            state, request, slot, request_id, future, approved=allow, rejected_once=not allow
        )
    return reply is not None and reply[0] == 200


def _hold_to(future: Any, allow: bool, yes_holds: YesHolds | None) -> None:
    if allow and future is not None and yes_holds is not None:
        from kiro_crew.dashboard import deferred_approvals

        deferred_approvals.yes_holds_while(future, yes_holds)


async def stop_turn_refusing_its_approvals(
    state: Any,
    request: web.Request | None,
    slot_key: str,
    stop: Callable[[], Awaitable[Any]],
    refused: Callable[[ApprovalIndex, dict[str, Any]], None] | None = None,
    still: Callable[[], bool] | None = None,
) -> None:
    """Refuse every tool prompt the turn in the session *slot_key* waits on, then run
    *stop*: how the cancel route stops a turn.

    These are the requests a Stop ends too. A background request that names the
    session (a subagent's) is left waiting, as a Stop leaves it. Each request it
    refuses reads ``expired`` with reason ``turn_cancelled``. The
    refusal, its record and the start of *stop* are one step on the event loop. So
    no answer can allow a request this has recorded: the dashboard's answer finds
    it settled, and the decision route finds its record not pending. And the turn
    cannot ask again before *stop* reaches it. *refused* is called in that step
    with the index and each record refused, and must not raise: the turn's event
    stream is told through it. A request something else settled
    first keeps the ending it was given. The records are written once *stop*
    returns, or sooner by a turn that announces the ending on its conversation's
    event stream; a process that ends before that write reads them
    ``gateway_restart``.

    When the record file cannot be read nothing is refused here, and *stop* ends
    the requests as it does for any other caller.

    *still* says whether what was to be stopped still runs. It is asked once the file
    is read, in the step that refuses and stops; ``False`` does neither.
    """
    index = gateway_approval_index(state)
    ended = False
    loaded = await _file_step(index.load, "read")
    if still is not None and not still():
        return
    if loaded:
        _, records = _records(state)
        for record in list(records.values()):
            if (
                record["origin"] == "native"
                and record["slot"] == slot_key
                and record["state"] == "pending"
                and _answer(state, request, record, False)
            ):
                index.turn_cancelled(record["id"])
                ended = True
                if refused is not None:
                    refused(index, record)
    try:
        await stop()
    finally:
        if ended:
            # The requests are refused already, so a failed write changes no answer.
            await _file_step(index.store, "write for a cancelled turn")


async def decide_approval(request: web.Request) -> web.Response:
    """Answer one pending approval with ``allow`` or ``deny``. The first answer wins."""
    if (denied := await _host_owner_refusal(request, "crew_api.approvals.decide")) is not None:
        return denied
    if request.content_length is None or request.content_length > _BODY_MAX:
        return _error(400, "invalid_request", "the body is missing its length or too large")
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or set(body) != {"decision"}:
        return _error(400, "invalid_request", 'the body must be {"decision": ...}')
    if body["decision"] not in ("allow", "deny"):
        return _error(400, "invalid_request", "decision must be allow or deny")
    remote = crew_api_owner_remote.admitted(request)
    grants: Any = None
    if remote is not None:
        from kiro_crew.dashboard import local_authorization as la

        # Made off the loop and before the answer: it reads the gateway's signing key.
        grants = await asyncio.to_thread(la.gateway_local_authorization)
    # Token auth set this subject; _host_owner_refusal proved it is the host owner's, or
    # names the owner's own remote credential.
    refusal, record = await answer(
        request,
        request.match_info["approval_id"],
        body["decision"] == "allow",
        principal=str(request["user"]),
        operation="crew_api.approvals.decide",
        still_allowed=(
            None if remote is None else lambda: not crew_api_owner_remote.stopped(remote, grants)
        ),
        yes_holds=None if remote is None else crew_api_owner_remote.yes_holds(remote, grants),
    )
    if refusal:
        return _error(*refusal)
    state = request.app["state"]
    return web.json_response(_approval(record, state, await _chat_list(state)))


async def answer(
    request: web.Request,
    approval_id: str,
    allow: bool,
    *,
    principal: str,
    operation: str,
    via: str = "api",
    still_allowed: Callable[[], bool] | None = None,
    yes_holds: YesHolds | None = None,
) -> tuple[tuple[int, str, str] | None, dict[str, Any]]:
    """Answer the approval *approval_id* for the owner *principal*; the first answer wins.

    Returns the refusal as ``(status, code, message)``, or ``None`` with the settled
    record. The caller has already proved who *principal* is. *via* and *operation*
    name the route in the record's ``decided_by`` and in the audit row.
    *still_allowed*, when given, is called with no await between it and the answer:
    ``False`` refuses with 401 ``token_revoked``. The embed route passes its grant's
    in-memory stop, so a pause or revoke that lands while the record is read is seen.
    *yes_holds*, when given, is asked again if the yes is used later, for a call whose
    turn went on without it (``deferred_approvals.yes_holds_while``).
    """
    state = request.app["state"]
    if not await _file_step(gateway_approval_index(state).load, "read"):
        return _UNAVAILABLE, {}
    index, records = _records(state)
    record = records.get(approval_id)
    if record is None:
        return (404, "not_found", "no such approval"), {}
    refusal: tuple[int, str, str] | None = None
    if record["state"] != "pending":
        # Answered, expired, or replaced under its caller id: an instance never waits
        # twice, so whatever waits under that caller id now is another request's.
        refusal = (409, "approval_already_resolved", "this approval is not pending")
    elif allow and _is_waiting_override(state, record):
        # The resolver refuses it too; this names why.
        refusal = (
            403,
            "approval_requires_dashboard",
            "a security-rule override is allowed from the dashboard only; deny works here",
        )
    if refusal is None and still_allowed is not None and not still_allowed():
        refusal = (401, "token_revoked", "the grant no longer works.")
    if refusal is None and not _answer(state, request, record, allow, yes_holds):
        refusal = (409, "approval_already_resolved", "this approval is not pending")
    outcome = "allowed" if allow and refusal is None else "denied"
    if refusal is None:
        record = index.settle(approval_id, outcome, principal, via)
    # The answer already reached the request, so a failed write changes no response.
    await _file_step(index.store, f"write for {record['id']}")

    def audit() -> None:
        from kiro_crew.sel import sel

        # The resolver writes the decision's own audit row; this one names the route.
        sel().log_api_access(
            caller=principal,
            operation=operation,
            outcome=outcome,
            source="crew-api",
            resources=f"approval={approval_id}",
            error=refusal[1] if refusal else "",
        )

    try:
        await asyncio.to_thread(audit)
    except Exception:
        logger.warning("Owner approval API audit failed")
    return refusal, record
