"""Batch dispatch: one ``work_dispatch`` call creates many items and the gateway starts them.

A conductor that dispatches one item per tool call spends one model step (about 1.8 s)
and one turn of the shared ``kirocrew-dashboard`` lane (about 3 s) per item, and its
own turn ends long before 1000 (a real run stopped at 810). ``work_dispatch`` with
``items`` sends ONE call: a template (title, acceptance, seed with ``{{name}}``
placeholders) and per-item values. ``POST /api/work-ledger/dispatch`` creates every
item at once, returns, and hands the session starts to :class:`_Starts`, which runs
up to :data:`BATCH_START_WIDTH` of them at once across every batch, each in the order
the dispatch path always used: open the session, bind the item, then seed it. Nothing
of that runs in the MCP lane.

Nothing fails silently. A start that fails is written on its item: a failed
``note_start``, ``session_create`` or ``bind`` records a ``decide`` naming the step and
the error (the item stays open with no worker, which the board summary lists as
``unbound``), and a failed seed files the gateway's ``blocked`` report on the bound
item, which wakes the conductor. Items still waiting to start are counted as
``starting`` by the summary.
When that write is refused too, the reason is kept in memory (``unfinished``).
A gateway restart drops the queue; its items read ``unbound`` and ``work_dispatch``
with ``retry_unbound=true`` starts them again from the stored template. Once the gateway
is stopping the queue starts nothing more, and a start in flight that has not bound yet
ends not started (its new session closed); a bind whose commit crosses the stop is
started and keeps today's path. After the restart :func:`restart_unstarted` starts each
live conductor's unstarted items by the same rule, including one the conductor meant to
leave unstarted but did not close; a pass the tool gate refuses tells the conductor's
chat once. A start a gateway kill cut between its bind and its seed is carried on by the
orphan sweep (:func:`carry_on`) unless a deny or hold the conductor's tool gate holds
now refuses it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import re
import weakref
from collections import Counter, deque
from contextvars import ContextVar
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Iterable

from kiro_crew.atomic_write import atomic_write, fsync_dir

logger = logging.getLogger(__name__)

#: Items one batch call may carry.
MAX_BATCH_ITEMS = 1000

#: A placeholder: ``{{name}}``, a short identifier.
_PLACEHOLDER = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]{0,31})\}\}")

#: Longest per-item value.
MAX_VALUE_CHARS = 2000

#: Most characters one call renders, over every field of every item.
MAX_BATCH_CHARS = 16_000_000

#: Template fields copied to the session, as ``session_create`` takes them
#: (``skills`` as its ``trigger_skills``, checked there against the child's scope;
#: ``mcp_servers`` the same for every item, checked there against each child's spec).
SESSION_FIELDS: tuple[str, ...] = (
    "agent",
    "agent_kind",
    "model",
    "reasoning_effort",
    "skills",
    "mcp_servers",
)

#: Whether the owner's crew did not write the seed (``outside_text.sender_is_outside`` of
#: the dispatching turn). Kept with the batch: a start sends it after that turn may have
#: ended, when the conductor's idle chat answers for no turn.
OUTSIDE_FIELD = "outside_text"

#: What a stored batch's session holds: its :data:`SESSION_FIELDS`, the harness and folder
#: a one-item dispatch picked, and whose words its seeds are.
STORED_FIELDS: tuple[str, ...] = (*SESSION_FIELDS, "backend", "folder_id", OUTSIDE_FIELD)

#: A retried item's session from an earlier start, beside its stored spec (:func:`last_made`).
MADE_FIELD = "made"

#: The stored template of each batch, under the conductor's board.
BATCH_DIR = "dispatch"


#: Every batch start on a board, one item id a line, written before its create.
STARTS_FILE = "starts.log"


def note_start(board: Path, item_id: str) -> None:
    """Record one start of *item_id* under *board*, synced to disk. BLOCKING.

    ``append_line`` needs its appends serialized: every caller holds
    :meth:`_Starts.record_lane`.
    """
    from kiro_crew.atomic_write import append_line

    append_line(board / BATCH_DIR / STARTS_FILE, item_id, fsync=True)


def note_made(board: Path, item_id: str, worker: str) -> None:
    """Record that a start of *item_id* opened session *worker*. BLOCKING.

    ``<item> <worker>`` beside the starts, serialized as :func:`note_start` is. A gateway
    that exits before the bind leaves the session open and the item unbound, and the next
    start then binds that session instead of opening a second one.
    """
    from kiro_crew.atomic_write import append_line

    append_line(board / BATCH_DIR / STARTS_FILE, f"{item_id} {worker}", fsync=True)


def last_made(starts: Counter[str]) -> dict[str, str]:
    """``{item: the session its last recorded start opened}`` of :func:`start_counts`."""
    return {item: worker for item, _, worker in (k.partition(" ") for k in starts) if worker}


def start_counts(board: Path, *, damaged_ok: bool = False) -> Counter[str]:
    """How many starts *board*'s record holds per item, in the order first recorded (a
    :func:`note_made` line is a key of its own). BLOCKING. A record that is not UTF-8
    raises, or with *damaged_ok* loses only its damaged lines."""
    errors = "replace" if damaged_ok else "strict"
    try:
        text = (board / BATCH_DIR / STARTS_FILE).read_text(encoding="utf-8", errors=errors)
    except FileNotFoundError:
        return Counter()
    return Counter(line for line in text.splitlines() if line)


def spent_decision(limit: int) -> str:
    """The decide on an item the restart pass will not start again."""
    return (
        f"This item was started {limit} times (the conductor's own retries count too), so "
        "the gateway will not start it again after a restart; dispatch it again "
        "(work_dispatch retry_unbound=true) or close it."
    )


#: Refusals the conductor's own ``retry_unbound`` meets too: closing is all that is left.
_CLOSE_ONLY = frozenset(
    {
        "code channel",
        "channel session",
        "not recognised",
        "restricted",
        "denied",
        "member_scope_denied",
    }
)


def unstarted_decision(why: str) -> str:
    """The decide on an item the restart pass did not start because *why* refused it."""
    if why in _CLOSE_ONLY:
        return f"The gateway did not start this item after its restart ({why}); close it."
    return (
        f"The gateway did not start this item after its restart ({why}); start it with "
        "work_dispatch retry_unbound=true or close it."
    )


#: The ``meta.kind`` of the notice a refused restart pass writes in the conductor's chat.
RESTART_NOTICE_KIND = "batch_restart_unstarted"

#: The tool gate's answers as a person reads them; any other answer is shown as written.
_REFUSAL_WORDS = {
    "needs a person": "starting them needs your approval, and neither YOLO nor Trust is on "
    "in this chat",
    "hook": "a PreToolUse hook has to run on that call first",
    "denied": "a rule denies work_dispatch in this chat",
    "held": "a Bot rule holds work_dispatch in this chat",
    "gate error": "the tool check could not answer",
}


#: The tool gate's answers by their reason in the notice's ``notice_args``; another
#: close-only refusal reads ``close_only``, and any other answer ``other``.
_NOTICE_REASONS = {
    "needs a person": "needs_person",
    "hook": "hook",
    "denied": "denied",
    "held": "held",
    "gate error": "gate_error",
}


def notice_reason(why: str) -> str:
    """*why* as one reason of ``gateway_notice.BATCH_RESTART_UNSTARTED_REASONS``."""
    if why in _NOTICE_REASONS:
        return _NOTICE_REASONS[why]
    return "close_only" if why in _CLOSE_ONLY else "other"


def unstarted_notice(count: int, why: str) -> str:
    """The one notice a restart pass refused for *why* writes in the conductor's chat.

    The English the chat's mirrors and the model read; the dashboard words the row
    from its token (:func:`_tell_unstarted`).
    """
    items = "1 work item" if count == 1 else f"{count} work items"
    head = (
        f"Kiro Crew restarted and did not start {items} this chat dispatched: "
        f"{_REFUSAL_WORDS.get(why, why)}."
    )
    if why in _CLOSE_ONLY:
        return f"{head} Close them on the Crew board."
    return (
        f"{head} To start them, ask this chat to run work_dispatch with "
        "retry_unbound=true, or close them on the Crew board."
    )


async def _tell_unstarted(state: Any, slot: Any, count: int, why: str, own: str = "") -> None:
    """One notice row in the conductor's chat for a refused restart pass. Best-effort.

    Shown once per text and reason (``session_notice_marks``, kept on the chat's
    metadata line), so a restart loop over the same refusal does not repeat it. It
    starts no turn: the conductor reads its items' decides at its next board read.
    The row carries its notice token with the count and the reason, which the
    dashboard words in the reader's language. *own* words carry none: the dashboard
    then shows them as they are.
    """
    text = own or unstarted_notice(count, why)
    try:
        from kiro_crew.dashboard import gateway_notice as gn
        from kiro_crew.dashboard.session_notice_marks import _session_notice_is_new
        from kiro_crew.dashboard.state import append_and_surface, load_window_off_loop

        await load_window_off_loop(slot)
        if own or _session_notice_is_new(slot, text, RESTART_NOTICE_KIND, why):
            token = gn.GATEWAY_NOTICE_BATCH_RESTART_UNSTARTED
            named = gn.gateway_notice_meta(token, count=count, reason=notice_reason(why))
            meta = {"kind": RESTART_NOTICE_KIND, **({} if own else named)}
            append_and_surface(state, slot, "notice", text, "msg msg-warn", meta=meta)
    except Exception:  # noqa: BLE001 - the decides on the items still say it
        logger.debug("batch dispatch: the restart notice was not written", exc_info=True)


def _stopping() -> bool:
    """Whether the gateway is stopping: a start begun now would not outlive it."""
    from kiro_crew import shutdown_event

    return shutdown_event.is_set()


class BatchError(ValueError):
    """A batch the route refuses as a whole (``code``, message)."""

    def __init__(self, message: str, code: str = "invalid_value") -> None:
        super().__init__(message)
        self.code = code


def _value(raw: Any) -> str | int:
    if isinstance(raw, bool) or not isinstance(raw, (str, int)):
        raise BatchError("every per-item value must be a string or an integer")
    if isinstance(raw, str) and len(raw) > MAX_VALUE_CHARS:
        raise BatchError(f"a per-item value is over {MAX_VALUE_CHARS} characters")
    return raw


def render(template: Any, values: dict[str, Any]) -> Any:
    """*template* with every ``{{name}}`` replaced from *values*.

    Strings are rendered inside lists and objects too, so an acceptance can name a
    per-item path. A string that is exactly one placeholder takes the value's own type,
    so ``"pr": "{{pr}}"`` with an integer value stays an integer. A placeholder with no
    value raises :class:`BatchError` naming it.
    """
    if isinstance(template, str):
        whole = _PLACEHOLDER.fullmatch(template)
        if whole is not None:
            name = whole.group(1)
            if name not in values:
                raise BatchError(f"no value for {{{{{name}}}}}")
            return values[name]

        def _sub(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in values:
                raise BatchError(f"no value for {{{{{name}}}}}")
            return str(values[name])

        return _PLACEHOLDER.sub(_sub, template)
    if isinstance(template, list):
        return [render(v, values) for v in template]
    if isinstance(template, dict):
        return {k: render(v, values) for k, v in template.items()}
    return template


_NODE_COST = 32  # characters per list, object and element: about what render allocates


def placeholder_counts(template: Any, counts: Counter[str] | None = None) -> Counter[str]:
    """``{{name}}`` -> count in :func:`render`'s order; ``""`` -> every other character,
    plus :data:`_NODE_COST` for each list, object and element render allocates."""
    counts = Counter() if counts is None else counts
    if isinstance(template, (dict, list)):
        counts[""] += _NODE_COST
        pairs = template.items() if isinstance(template, dict) else ((0, v) for v in template)
        for key, value in pairs:
            counts[""] += _NODE_COST + (len(key) if isinstance(key, str) else 0)
            placeholder_counts(value, counts)
        return counts
    counts[""] += len(str(template))
    for match in _PLACEHOLDER.finditer(str(template)):
        counts[""] -= len(match.group(0))
        counts[match.group(1)] += 1
    return counts


def plan(body: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any] | str]]:
    """``(template, per-item specs)`` for a batch *body*; an unrenderable item is its error.

    Raises :class:`BatchError` for a batch that is wrong as a whole.
    """
    items = body.get("items")
    if not isinstance(items, list) or not items:
        raise BatchError("items must be a non-empty list of objects")
    if len(items) > MAX_BATCH_ITEMS:
        raise BatchError(f"at most {MAX_BATCH_ITEMS} items per call (got {len(items)})")
    for name in ("title", "seed", "agent"):
        if not isinstance(body.get(name), str) or not body[name]:
            raise BatchError(f"{name} is required")
    if not isinstance(body.get("session_title") or "", str):  # optional, but text when given
        raise BatchError("session_title must be a string")
    if not isinstance(body.get("acceptance"), dict):
        raise BatchError("acceptance must be an object")
    if body.get("backend") or body.get("folder"):
        raise BatchError(
            "backend and folder are taken by a one-item work_dispatch only",
            code="unsupported_in_batch",
        )
    template = {
        k: body[k]
        for k in ("title", "acceptance", "seed", "session_title", *SESSION_FIELDS)
        if body.get(k) not in (None, "")
    }
    # Each field's cap is the one it meets later (an acceptance's is one crew-log line,
    # which that step counts in bytes; characters here bound the memory).
    from kiro_crew.crew_log.schema import MAX_ENTRY_BYTES
    from kiro_crew.dashboard.handlers import work_ledger as routes
    from kiro_crew.dashboard.session_control_parts.session_messaging import MAX_SEND_MESSAGE_CHARS
    from kiro_crew.validation_parts.input_bounds import MAX_LONG_STRING

    caps = dict(
        title=routes.work_ledger.MAX_TITLE_CHARS,
        acceptance=MAX_ENTRY_BYTES,
        seed=MAX_SEND_MESSAGE_CHARS,
    )
    caps["session_title"] = MAX_LONG_STRING  # the create scrubs it, then cuts it to 200
    try:  # the template is every item's, so a template too deep to walk refuses the call
        shapes = {name: placeholder_counts(template[name]) for name in caps if name in template}
    except RecursionError:
        raise BatchError("acceptance is nested too deeply") from None

    def _size(shape: Counter[str], values: dict[str, Any]) -> int:  # nothing is built
        return sum(c * len(str(values[n])) if n else c for n, c in shape.items())

    blank_seed = not _PLACEHOLDER.sub("", template["seed"]).strip()
    names = {name for shape in shapes.values() for name in shape if name}

    def _check(raw: Any) -> dict[str, Any]:
        """The item's values, or the item's own :class:`BatchError`; nothing is built."""
        if not isinstance(raw, dict):
            raise BatchError("an item must be an object of values")
        for value in raw.values():  # every value is checked; only the named ones are kept
            _value(value)
        values = {n: raw[n] for n in names if n in raw}
        missing = next((n for s in shapes.values() for n in s if n and n not in values), "")
        if missing:  # render's own error, before it builds the whole leaves ahead of it
            raise BatchError(f"no value for {{{{{missing}}}}}")
        for name, shape in shapes.items():  # each field's size, before it is built
            if _size(shape, values) > caps[name]:
                raise BatchError(f"{name} would be over {caps[name]} characters")
        if blank_seed and not any(str(values[n]).strip() for n in shapes["seed"] if n):
            raise BatchError("seed is empty after its values are filled in")  # send refuses it
        return values

    # One answer per item, read by both the call bound and the render: an item refused
    # on its own counts nothing toward the bound and keeps its own error.
    checked: list[dict[str, Any] | str] = []
    for index, raw in enumerate(items):
        try:
            checked.append(_check(raw))
        except BatchError as exc:
            checked.append(f"item {index}: {exc}")
    accepted = [values for values in checked if not isinstance(values, str)]
    total = sum(_size(shape, values) for values in accepted for shape in shapes.values())
    if total > MAX_BATCH_CHARS:
        raise BatchError(f"at most {MAX_BATCH_CHARS} characters rendered per call (got {total})")
    specs: list[dict[str, Any] | str] = []
    for values in checked:
        if isinstance(values, str):
            specs.append(values)
            continue
        spec = {
            "title": str(render(template["title"], values)),
            "acceptance": render(template["acceptance"], values),
            "seed": str(render(template["seed"], values)),
        }
        if template.get("session_title"):
            spec["session_title"] = str(render(template["session_title"], values))
        specs.append(spec)
    return template, specs


def redacted(specs: list[dict[str, Any] | str]) -> list[dict[str, Any] | str]:
    """*specs* with the credentials and exfiltration URLs out of each text. BLOCKING.

    The seed's own delivery chain (``sanitize_outbound``), applied before the specs are
    stored, so the file and the transcript hold the same text.
    """
    from kiro_crew.dashboard.chat_delivery import sanitize_outbound

    texts = ("title", "session_title", "seed")
    return [
        (
            spec
            if isinstance(spec, str)
            else {**spec, **{k: sanitize_outbound(spec[k]) for k in texts if k in spec}}
        )
        for spec in specs
    ]


def store_specs(
    board: Path, batch_id: str, template: dict[str, Any], started: dict[str, Any]
) -> None:
    """Keep the batch's session template and each item's titles and seed. BLOCKING.

    Written before the items are created, under the ids they are then created with,
    and once more after them when some create was refused, to the ones that exist.
    Read again only by ``retry_unbound``: the queue is in memory, so after a gateway
    restart this file is where an unstarted item's seed still is. A seed no item
    records is never started. The acceptance is not kept: the item holds it, and a
    start reads none. *started* is :func:`redacted`'s. Synced to disk with its name, so
    no item outlives its seed.
    """
    directory = board / BATCH_DIR
    directory.mkdir(parents=True, exist_ok=True)
    session = {k: template[k] for k in STORED_FIELDS if k in template}
    kept = {i: {k: v for k, v in s.items() if k != "acceptance"} for i, s in started.items()}
    payload = {"session": session, "items": kept}
    atomic_write(directory / f"{batch_id}.json", json.dumps(payload), fsync=True)
    fsync_dir(directory)
    fsync_dir(board)


def stored_specs(
    board: Path, closed: frozenset[str] = frozenset(), unreadable: list[str] | None = None
) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    """Every stored item spec of the batches under *board* (the conductor's ledger
    directory): ``{item_id: (session, spec)}``. BLOCKING. A batch whose every item is
    in *closed* is removed instead: nothing starts a closed item, while a bound one can
    start again once its worker is released, and an id not yet created may be next.
    The id of a batch whose file cannot be read is added to *unreadable*."""
    found: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    directory = board / BATCH_DIR
    if not directory.is_dir():
        return found
    for path in sorted(directory.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            session, items = payload.get("session") or {}, payload.get("items") or {}
            if not all(isinstance(v, dict) for v in (session, items, *items.values())):
                raise ValueError("not a stored batch")
        except FileNotFoundError:  # another pass removed a finished batch
            continue
        except (OSError, ValueError, AttributeError):
            logger.warning("batch dispatch: unreadable batch file %s", path)
            if unreadable is not None:
                unreadable.append(path.stem)
            continue
        if set(items) <= closed:
            try:
                path.unlink(missing_ok=True)  # another pass may have removed it
            except OSError:
                logger.warning("batch dispatch: could not remove finished batch %s", path)
            continue
        for item_id, spec in items.items():
            found[str(item_id)] = (session, spec)
    return found


#: Batch starts (open, bind, seed) that run at once across every batch of the gateway.
#: A start is the gateway's own work, about 0.2 s; the turn its seed queues is admitted
#: by the agent budget and placed by the engine allocator (at most
#: ``runtime_ownership_leases_fabric.START_BURST`` starts connecting per engine), as
#: every other session's turn is, and those bound what runs. Four, as that burst and
#: the start-build lane (``cpu_lane.START_BUILD_WIDTH``).
BATCH_START_WIDTH = 4


class _Starts:
    """The gateway's queue of session starts, :data:`BATCH_START_WIDTH` at a time across
    every batch, first come first served.

    Keyed by conductor so the board summary can tell a queued start from a lost one.
    One start of an item runs at a time (:meth:`one_start`), the board's start record
    is appended by one start at a time (:meth:`record_lane`), and a start holds a seat
    from its seat check until its create returns (:meth:`hold_seat`).
    """

    def __init__(self) -> None:
        self._queued: dict[str, set[str]] = {}
        self._lane: asyncio.Semaphore | None = None
        self._record: asyncio.Lock | None = None
        #: (conductor, item) -> set when that item's running start ends.
        self._starting: dict[tuple[str, str], asyncio.Event] = {}
        #: conductor -> seats its starts hold between their seat check and their create.
        self._seats: Counter[str] = Counter()
        #: Starts parked until a session closes or a held seat goes (:meth:`seat_changed`).
        self._seat_waiters: list[asyncio.Future[None]] = []
        #: The open slots a pass of the slot list last showed (:meth:`slots_are`).
        self._slots_seen: frozenset[str] = frozenset()
        #: conductor -> item -> why its start ended, when the decide was refused too.
        self.failed: dict[str, dict[str, str]] = {}

    def queued(self, key: str) -> frozenset[str]:
        return frozenset(self._queued.get(key, ()))

    def add(self, key: str, item_ids: list[str]) -> None:
        if item_ids:  # an empty entry would never be dropped (:meth:`done`)
            self._queued.setdefault(key, set()).update(item_ids)
        for item_id in item_ids:
            self.forget(key, item_id)

    def forget(self, key: str, item_id: str) -> None:
        """Drop *item_id*'s kept reason, and *key*'s entry once it holds none."""
        kept = self.failed.get(key, {})
        kept.pop(item_id, None)
        if not kept:
            self.failed.pop(key, None)

    def done(self, key: str, item_id: str) -> None:
        held = self._queued.get(key)
        if held is not None:
            held.discard(item_id)
            if not held:
                self._queued.pop(key, None)

    def lane(self) -> asyncio.Semaphore:
        """The start lane: every batch start is background work, so one line, in order,
        and a freed place goes to the start that waited longest."""
        if self._lane is None:
            from kiro_crew.cpu_lane import PriorityCountingSemaphore

            self._lane = PriorityCountingSemaphore(BATCH_START_WIDTH)
        return self._lane

    def record_lane(self) -> asyncio.Lock:
        if self._record is None:
            self._record = asyncio.Lock()
        return self._record

    @contextlib.asynccontextmanager
    async def one_start(self, key: str, item_id: str) -> AsyncIterator[None]:
        """Run the block once no other start of *item_id* runs: a second start of it
        (the route's ``retry_unbound`` beside the start pass) then reads the first
        one's bind."""
        pair = (key, item_id)
        while pair in self._starting:
            await self._starting[pair].wait()
        ended = self._starting[pair] = asyncio.Event()
        try:
            yield
        finally:
            self._starting.pop(pair, None)
            ended.set()

    def seats(self, key: str | None = None) -> int:
        """Seats held by starts not yet created: *key*'s, or every conductor's."""
        return self._seats[key] if key is not None else sum(self._seats.values())

    def hold_seat(self, key: str) -> Callable[[], None]:
        """Count one seat for *key* until the returned release runs (idempotent)."""
        self._seats[key] += 1
        held = [True]

        def release() -> None:
            if held[0]:
                held[0] = False
                self._seats[key] -= 1
                if self._seats[key] <= 0:
                    del self._seats[key]
                self.seat_changed()

        return release

    def seat_changed(self) -> None:
        """A seat may be free: every parked start looks again, now."""
        waiters, self._seat_waiters = self._seat_waiters, []
        for waiter in waiters:
            if not waiter.done():
                waiter.set_result(None)

    def slots_are(self, slots: Iterable[str]) -> None:
        """The slots open now: a change since the last call is a seat change. Read only while
        a start is parked."""
        if self._seat_waiters and (now := frozenset(slots)) != self._slots_seen:
            self._slots_seen = now
            self.seat_changed()

    async def next_seat_change(self, bound: float) -> None:
        """Return at the next :meth:`seat_changed`, or after *bound* seconds."""
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._seat_waiters.append(waiter)
        try:
            await asyncio.wait_for(waiter, bound)
        except asyncio.TimeoutError:
            pass
        finally:
            if waiter in self._seat_waiters:
                self._seat_waiters.remove(waiter)


STARTS = _Starts()

#: Most kept reasons a reply names, and the most characters of each.
UNFINISHED_SHOWN, UNFINISHED_CHARS = 20, 300


def unfinished(
    key: str, open_ids: "set[str] | None" = None, closed: "frozenset[str]" = frozenset()
) -> dict[str, Any]:
    """*key*'s kept reasons (:attr:`_Starts.failed`) for a reply: a count, some reasons.

    Only ids in *open_ids* when given. Ids in *closed* are dropped; an id the caller's
    snapshot does not show is kept, since its reason may be newer than the snapshot.
    ``{}`` when none is shown.
    """
    for item_id in closed & set(STARTS.failed.get(key, {})):
        STARTS.forget(key, item_id)
    kept = {
        i: why for i, why in STARTS.failed.get(key, {}).items() if open_ids is None or i in open_ids
    }
    shown = list(kept.items())[:UNFINISHED_SHOWN]
    named = {item_id: why[:UNFINISHED_CHARS] for item_id, why in shown}
    return {"unfinished_total": len(kept), "unfinished": named} if kept else {}


#: The running start tasks, held so the loop does not drop one mid-batch.
_TASKS: set["asyncio.Task[None]"] = set()


#: Whether the chat that dispatched the running starts was clean as it called
#: (``send_to_target``'s ``sender_clean``). Never stored: a restart's passes read False.
SENDER_CLEAN: ContextVar[bool] = ContextVar("work_dispatch_sender_clean", default=False)

#: The chat whose own YOLO the running starts' workers follow (:func:`yolo_lender`). Never
#: stored: a restart's passes read None, as a restart drops the link of a created chat.
YOLO_LENDER: ContextVar["weakref.ref[Any] | None"] = ContextVar(
    "work_dispatch_yolo_lender", default=None
)


def spawn(coro: Any, sender_clean: bool = False, lender: "weakref.ref[Any] | None" = None) -> None:
    """Run *coro* (a :func:`start_items`) in the background, holding its task."""
    clean_token = SENDER_CLEAN.set(sender_clean)  # the task takes a copy
    lender_token = YOLO_LENDER.set(lender)
    try:
        task = asyncio.ensure_future(coro)
    finally:
        YOLO_LENDER.reset(lender_token)
        SENDER_CLEAN.reset(clean_token)
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def yolo_lender(state: Any, asked: Any, caller: str) -> "weakref.ref[Any] | None":
    """The chat behind *asked* (``yolo_lineage.ask``) while the turn that asked still runs.

    Read as the starts are queued: they open their chats after that turn may have ended.
    """
    from kiro_crew.dashboard import yolo_lineage

    if asked is None or yolo_lineage._asking(state, caller) != (asked.creator, asked.turn):
        return None
    return weakref.ref(asked.creator)


def _link_yolo(state: Any, worker: str, slot: Any) -> None:
    """Link *slot*, the chat a start opened as *worker*, to its :data:`YOLO_LENDER`.

    The link ``yolo_lineage.note_created`` writes for one create, without its check that
    the asking turn still runs, which :func:`yolo_lender` made. ``creator_of`` judges
    both chats at every read.
    """
    from kiro_crew.dashboard import chat_yolo, yolo_lineage

    lender = YOLO_LENDER.get()
    if lender is None or lender() is None or slot is None or state.get_slot(worker) is not slot:
        return
    slot._yolo_creator = lender
    chat_yolo.set_creator_reader(lambda session: yolo_lineage.creator_of(state, session))
    chat_yolo.linked()


def queued_item_ids(key: str) -> frozenset[str]:
    """Item ids of *key*'s board whose session start is still queued in this gateway."""
    return STARTS.queued(key)


def scope_fence(key: str, state: Any, scope: Any = None) -> tuple[bool | None, str]:
    """The session-control scope gate for history key *key*, as the HTTP route applies it.

    *scope* is the route's ``member_request_scope``. With none (the restart pass) it
    is read in that reader's order: the record, then a cron job's. BLOCKING.

    ``(fence, "")``: ``None`` for an owner / Global caller (fenced inline as on the
    route), ``True`` for a crew member admitted to a member-open surface. ``(None,
    code)`` for a caller the route would refuse.
    """
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.handlers._shared import MemberScope, _cron_execution_from_registry
    from kiro_crew.execution_context import read_session_execution

    if scope is None:  # no attestation: *key* is this gateway's own slot key
        ok, execution = True, None
        try:
            execution = read_session_execution(key)
        except (OSError, ValueError):
            ok = key.startswith("cron:")
        found, cron = _cron_execution_from_registry(state, key)
        if found:
            ok, execution = cron is not None, cron
        store = execution.store.legacy_name if execution else ""
        scope = MemberScope(key, ok and found is not False, store)
    if not scope.verified:
        return None, "member_identity_unavailable"
    store = scope.store or ""
    if not store:
        return None, ""
    if sc.member_admitted_to_scoped_surface(key, store):
        return True, ""
    return None, "member_scope_denied"


def _say(exc: BaseException) -> str:
    code = getattr(exc, "code", "") or type(exc).__name__
    message = getattr(exc, "message", "") or str(exc)
    return f"{code}: {message}"[:400]


async def start_items(
    state: Any,
    key: str,
    session: dict[str, Any],
    queue: list[tuple[str, dict[str, Any]]],
    *,
    fence: bool | None,
    write: Any,
    bind: Any,
) -> None:
    """Open, bind and seed each queued item, up to :data:`BATCH_START_WIDTH` at once in
    the queue's order, writing every failure on it.

    *write* is ``(action, fields) -> error text or ""``, the conductor's own record
    write as *key*; *bind* is ``(item_id, worker) -> error text or ""``, the record
    route's bind with its ownership checks. An item's fault is written on it; a raise
    that ends one start (a cancel, the process ending) ends the batch: no start begins
    after it, and it is raised once the batch's other starts in flight end.
    """
    from kiro_crew import cpu_lane
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.setup_failure_report import record_setup_failure
    from kiro_crew.start_priority import StartPriority

    record = write

    async def logged(action: str, fields: dict[str, Any]) -> str:
        why = await record(action, fields)
        if why:
            item = fields.get("item_id")
            logger.warning("batch dispatch: the %s on item %r was refused: %r", action, item, why)
        return why

    write = logged

    async def start_queued(item_id: str, spec: dict[str, Any]) -> None:
        # Nobody waits on a batch's starts: their gateway work yields to a person's turn,
        # each start for its own ``cpu_lane.THREAD_HOLD_TOTAL_SECS``.
        cpu_lane.set_priority(StartPriority.BACKGROUND)
        try:
            while True:
                # Outside the lane: one conductor at its own cap must not hold every
                # other conductor's starts.
                # A start that binds the session an earlier one opened needs no new seat.
                made = _unseeded_slot(state, str(spec.get(MADE_FIELD) or ""))
                seated = not made and await _wait_for_a_seat(state, key)
                async with STARTS.lane():
                    # Another start of this creator may have taken the seat while this
                    # one queued for the lane: a busy seat is waited for, not refused.
                    try:
                        if seated and _seat_refusal(state, key) is not None:
                            continue
                    except Exception:  # noqa: BLE001 - the create's own gate still decides
                        logger.debug("batch dispatch: seat check failed", exc_info=True)
                    seat = STARTS.hold_seat(key)  # no await since the check: it holds
                    try:
                        # Before anything is made: a cancel here leaves no half-made
                        # start. It begins once no person's turn is being built (at most
                        # THREAD_HOLD_MAX_SECS later); the create's builds take their own.
                        leave = await cpu_lane.background_place()
                        leave()
                        async with STARTS.one_start(key, item_id):
                            await _start_one(
                                state,
                                key,
                                session,
                                item_id,
                                spec,
                                fence=fence,
                                write=write,
                                bind=bind,
                                sc=sc,
                                record_setup_failure=record_setup_failure,
                                seat=seat,
                            )
                    finally:
                        seat()
                break
        except Exception:  # noqa: BLE001 - one item's fault must not stop the rest
            logger.exception("batch dispatch: starting item %s failed", item_id)
            await write(
                "decide",
                {
                    "item_id": item_id,
                    "decision": "work_dispatch could not start this item "
                    "(an internal error; see the gateway log). Dispatch it again.",
                },
            )
        finally:
            STARTS.done(key, item_id)

    left = deque(queue)

    async def lane_worker() -> None:  # its own task: a create's context marks are its own
        try:
            while left:
                await start_queued(*left.popleft())
        except BaseException:
            left.clear()  # the batch ends: no start begins after this one's raise
            raise

    await _run_to_end([lane_worker() for _ in range(min(BATCH_START_WIDTH, len(left)))])


async def _run_to_end(runs: list[Awaitable[None]]) -> None:
    """Run *runs* as tasks until each ends, then raise the first one's raise or cancel.

    Cancelled, it cancels them and waits for each to end, so every ``finally`` of theirs
    has run when the cancel reaches the caller.
    """
    tasks = [asyncio.ensure_future(run) for run in runs]
    if not tasks:
        return
    try:
        await asyncio.wait(tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    for task in tasks:
        if task.cancelled() or task.exception() is not None:
            await task  # its own cancel or raise, unchanged


#: How long a start that has no seat waits for one to free before it looks again unasked
#: (a cap raised in the settings frees no seat, and says so to nobody), and how long it waits
#: in all before it tries the create anyway (whose refusal is then written on the item).
SEAT_RECHECK_SECS = 30.0
SEAT_WAIT_MAX_SECS = 3600.0


def _seat_refusal(state: Any, key: str) -> str | None:
    """Why a session for *key* cannot open now (its own or the gateway's slot cap),
    counting the seats batch starts hold until their create returns
    (:meth:`_Starts.hold_seat`)."""
    from kiro_crew import fabric_slot_directory
    from kiro_crew.dashboard.session_control_parts.caller_access import caller_slot_key
    from kiro_crew.dashboard.state import (
        MAX_LIVE_SLOTS,
        creator_slot_cap_refusal,
        live_slot_cap,
        max_slots_per_creator,
    )
    from kiro_crew.worker_mcp_selection import arriving_as

    caller = caller_slot_key(state, key) or key
    with arriving_as(caller):  # a worker runs where its conductor's Bot or the gateway runs
        if state.live_slot_count() + STARTS.seats() >= live_slot_cap(MAX_LIVE_SLOTS):
            return "the gateway's live-session cap"
        refusal = creator_slot_cap_refusal(state, caller)
        held = STARTS.seats(key)
        if refusal is None and held and not fabric_slot_directory.creator_cap_lifted():
            if state.creator_slot_count(caller) + held >= max_slots_per_creator():
                return "its own live-session cap, with its starts in flight"
        return refusal


async def _wait_for_a_seat(state: Any, key: str) -> bool:
    """Wait while *key* holds as many live sessions as its cap allows.

    ``True`` once a seat is free; ``False`` when it stopped looking (the gateway is
    stopping, the check failed, or :data:`SEAT_WAIT_MAX_SECS` passed), and the
    create's own gate then decides.

    A batch opens sessions faster than its conductor closes finished ones, and a
    create refused for the cap is not one to retry blindly: the refused create has
    already spent its item's exemption from the session-create window, so its retry
    is paced at that window's 20 per 5 minutes. Waiting here keeps the create from
    being refused at all; the seat frees as the conductor closes accepted workers, and the
    close wakes this wait (``start_waits_push_fabric``).
    """
    from kiro_crew.agent_budget import AGENT_BUDGET
    from kiro_crew.start_waits_fabric import SEAT

    loop = asyncio.get_running_loop()
    end = loop.time() + SEAT_WAIT_MAX_SECS
    while (left := end - loop.time()) > 0:
        try:
            if _seat_refusal(state, key) is None:
                return True
        except Exception:  # noqa: BLE001 - the create's own gate still decides
            logger.debug("batch dispatch: seat check failed", exc_info=True)
            return False
        if _stopping():
            return False
        with AGENT_BUDGET.waits.note(key, SEAT):
            await STARTS.next_seat_change(min(SEAT_RECHECK_SECS, left))
    return False


def _unseeded_slot(state: Any, worker: str) -> bool:
    """Whether *worker* is open here and holds no turn: a start may still bind it."""
    from kiro_crew.dashboard import worker_orphans

    slots = getattr(state, "_slots", None)
    slot = slots.get(worker) if worker and isinstance(slots, dict) else None
    return slot is not None and worker_orphans._never_seeded(slot)


async def _start_one(
    state: Any,
    key: str,
    session: dict[str, Any],
    item_id: str,
    spec: dict[str, Any],
    *,
    fence: bool | None,
    write: Any,
    bind: Any,
    sc: Any,
    record_setup_failure: Any,
    seat: Callable[[], None] = lambda: None,
) -> None:
    """One start: open, bind, seed. *seat* releases the seat the start holds, once the
    create has returned (its session, or none, is counted from then)."""

    def _failed(step: str, why: str) -> dict[str, Any]:
        return {
            "item_id": item_id,
            "decision": (
                f"work_dispatch stopped at step {step}: {why}. The item has no worker; "
                "dispatch it again (work_dispatch retry_unbound=true) or close it; the "
                "gateway starts it again after a restart unless you close it."
            )[:2000],
        }

    from kiro_crew.dashboard import yolo_lineage
    from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric
    from kiro_crew.fabric_session_create import (
        release_ledger_exempt,
    )

    # Under one_start, so a start of this item queued twice (the route's retry_unbound
    # beside the start pass) reads the first one's bind here and opens nothing.
    if _stopping():
        return
    try:
        unstarted = await asyncio.to_thread(fabric.batch_item_unstarted, key, item_id, strict=True)
    except (fabric.WorkLedgerError, OSError) as exc:
        await write("decide", _failed("item_read", _say(exc)))
        return
    if not unstarted:
        return
    # Before the create, so a start that takes the gateway down still counts.
    async with STARTS.record_lane():
        noted = await asyncio.to_thread(fabric.batch_note_start, key, item_id)
    if not noted:
        logger.warning("batch dispatch: item %r not started: its start was not recorded", item_id)
        await write("decide", _failed("note_start", "its start could not be recorded on the board"))
        return
    await sc.prewarm_enabled_check()
    worker = str(spec.get(MADE_FIELD) or "")
    if worker and not await asyncio.to_thread(fabric.serves_none, worker):
        worker = ""
    if worker in (getattr(state, "unrestored_slot_keys", None) or ()):
        # Open, but the start could not read it: built now, so no second one is opened.
        from kiro_crew.dashboard import owed_tabs

        await owed_tabs.wait_for_tab(state, worker, owed_tabs.WORK_WAIT_SECONDS)
    if not _unseeded_slot(state, worker):
        worker = ""
    picked = folder = str(session.get("folder_id") or "")
    try:  # filed in the caller's folder, as a one-item create is; a failed read files none
        caller = None if picked else state.get_slot(sc.caller_slot_key(state, key))
        folder = picked or str(getattr(caller, "folder_id", "") or "")
    except Exception:  # noqa: BLE001
        folder = ""
    try:
        if not worker:
            # This start's own: the starts run side by side in one request's context.
            opened = yolo_lineage.capture()
            created = await sc.create_session(
                state,
                caller_session_key=key,
                title=str(spec.get("session_title") or spec.get("title") or ""),
                agent=str(session.get("agent") or ""),
                agent_kind=str(session.get("agent_kind") or ""),
                folder_id=folder,
                folder_inherited=bool(folder) and not picked,
                model=str(session.get("model") or ""),
                reasoning_effort=session.get("reasoning_effort"),
                trigger_skills=session.get("skills"),
                mcp_servers=session.get("mcp_servers"),
                backend=session.get("backend"),
                caller_fenced=fence,
                ledger_item_id=item_id,
            )
            worker = str(created.get("target") or "")
            if worker:
                _link_yolo(state, worker, opened.opened)
                async with STARTS.record_lane():
                    await asyncio.to_thread(fabric.batch_note_made, key, item_id, worker)
    except Exception as exc:  # noqa: BLE001 - written on the item
        seat()
        release_ledger_exempt(state, key, item_id)
        if not _stopping():
            await write("decide", _failed("session_create", _say(exc)))
        return
    seat()  # the session it made is counted from here
    if not worker:
        await write("decide", _failed("session_create", "the reply named no session"))
        return
    if _stopping():
        # The last check before the bind: once the bind commits, the item is started.
        try:
            await fabric.close_unused(state, key, worker)
        except Exception:  # noqa: BLE001 - an unbound, unseeded session is left: named
            logger.info("batch dispatch: could not close %s while stopping", worker)
            why = f"the gateway was stopping and its session {worker} could not be closed"
            await write("decide", _failed("session_create", why))
        return
    try:
        why = await bind(item_id, worker)
    except Exception as exc:  # noqa: BLE001 - written on the item
        why = _say(exc)
    if why:  # a refused or raised bind may still have landed: read the item back
        lk = fabric.session_ledger.ledger_key
        try:
            got = await asyncio.to_thread(
                fabric.work_ledger.read_work_item, lk(key), item_id, strict=True
            )
        except (fabric.WorkLedgerError, OSError):
            why += f"; whether it landed could not be read, so its session {worker} is left open"
            await write("decide", {"item_id": item_id, "decision": f"work_dispatch bind: {why}"})
            return
        why = "" if got is not None and got.worker_session_key == lk(worker) else why
    if why:
        logger.warning("batch dispatch: the bind of item %r was refused: %r", item_id, why)
        try:
            await fabric.close_unused(state, key, worker)
        except Exception:  # noqa: BLE001 - the decide below names it
            why += f"; its session {worker} could not be closed"
        await write("decide", _failed("bind", why))
        return
    try:
        seed = str(spec.get("seed") or "")
        outside = session.get(OUTSIDE_FIELD)
        if not await fabric.send_seed(
            state, key, item_id, worker, seed, fence, outside_text=outside
        ):
            logger.info("batch dispatch: item %r closed before its seed; not sent", item_id)
    except Exception as exc:  # noqa: BLE001 - the bound item carries it
        text = f"its seed was not delivered ({_say(exc)})"
        if not await fabric.tell_unsent(state, key, item_id, worker, text, record_setup_failure):
            await write("decide", {"item_id": item_id, "decision": f"work_dispatch: {text}"[:2000]})


async def _session_refusal(state: Any, sk: str) -> str:
    """Why the work ledger's entry gate refuses *sk* for its session's own state; ``""``.

    The route's own calls in the route's order (``work_ledger_caller._caller_key``),
    minus the two that read the request (the internal secret and the header), plus
    the batch route's code-channel refusal. Fails closed.
    """
    from kiro_crew.dashboard import session_control
    from kiro_crew.dashboard.handlers import work_ledger as routes
    from kiro_crew.dashboard.handlers._shared import is_restricted_session_key
    from kiro_crew.history import is_incognito_transcript

    try:
        refusal = await routes._recognize_session(
            state, sk, "work_dispatch_batch", blocks_persisted_mode=is_incognito_transcript
        )
        if refusal is not None:
            return "not recognised"
        if is_restricted_session_key(state, sk):
            return "restricted"
        await session_control.load_code_channel_lineage()
        why, _slot, _admission, via_code_channel = routes.caller_admission_with_route(state, sk)
    except Exception:  # noqa: BLE001 - an answer that could not be had starts nothing
        logger.warning("batch dispatch: the entry gate could not judge a session", exc_info=True)
        return "gate error"
    if why:
        return "channel session"
    return "code channel" if via_code_channel else ""


#: The conductor's own call the start pass stands in for: ``work_dispatch`` with
#: ``retry_unbound``, as its MCP server names it.
_DISPATCH_SERVER, _DISPATCH_TOOL = "kirocrew-dashboard", "work_dispatch"


def _dispatch_event() -> Any:
    """One permission event shaped like the conductor's ``retry_unbound`` call.

    The fields an ACP permission event carries for that call; every decider reads
    them by name, and the ACP type itself stays behind the agent-SDK boundary.
    """
    from types import SimpleNamespace

    title = f"@{_DISPATCH_SERVER}/{_DISPATCH_TOOL}"
    return SimpleNamespace(
        kind="permission_request",
        title=title,
        wire_title=title,
        tool_kind="other",
        tool_name=_DISPATCH_TOOL,
        mcp_server_name=_DISPATCH_SERVER,
        raw_tool_params={"retry_unbound": True},
        mcp_identity_trusted=True,
        raw_params_trusted=True,
    )


def _pre_tool_hook_applies(state: Any, slot: Any, sk: str) -> bool:
    """Whether a PreToolUse script hook could meet the conductor's call; never run here.

    No matcher of the pass's own: any enabled PreToolUse hook in the Hooks page's
    store, the agent spec's own hooks (user level, or a crewmate's session spec) or
    the user's hook files is a yes, whatever it matches. So is a source this pass
    cannot read or tie to the conductor: no store, an unreadable spec, a spec the
    turn reads for another agent (the turn's own ``resolve_session_agent_bindings``),
    a project spec, a session folder's hooks. BLOCKING.
    """
    from kiro_crew.agent_sdk.agent_specs import agent_spec_absent
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_USER_LEVEL_AGENT_SPECS_ONLY
    from kiro_crew.agent_sdk.spec_hooks import crew_fired_spec_hooks, user_hook_files
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.loader_agents import resolve_agent_bindings
    from kiro_crew.config.paths import spec_dir_for
    from kiro_crew.dashboard.chat_handlers import configured_backend_for_session
    from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE
    from kiro_crew.session_agent_selection import resolve_session_agent_bindings

    agent = str(getattr(slot, "agent", "") or "")
    store = getattr(state, "_hook_store", None)
    if store is None:
        return True
    try:
        cfg = KiroCrewConfig.load()
        project, kind = getattr(slot, "project", None), getattr(slot, "agent_kind", "")
        turn_agent = resolve_session_agent_bindings(
            resolve_agent_bindings, cfg, sk, agent or None, project or None, agent_kind=kind or ""
        ).kiro_agent
        if (turn_agent or agent) != agent:
            return True
        # A project spec (a backend that reads one) or a session folder's hooks (an
        # agent with no user-level spec) needs the session's directory: not read here.
        if configured_backend_for_session(sk, cfg) not in ACP_BACKENDS_USER_LEVEL_AGENT_SPECS_ONLY:
            return True
        if agent_spec_absent(spec_dir_for(agent), agent):
            return True
        spec_hooks = crew_fired_spec_hooks(agent, session_key=sk)[0]
    except Exception:  # noqa: BLE001 - the decider blocks an unreadable spec too
        return True
    return any(
        hook.enabled and hook.event == HOOK_EVENT_PRE_TOOL_USE
        for hook in (*store.list_all(), *spec_hooks, *user_hook_files())
    )


async def _tool_gate_refusal(
    state: Any, slot: Any, sk: str, *, answers: list[Any] | None = None
) -> str:
    """Why the conductor's own ``work_dispatch`` would not run unattended now; ``""``.

    Main's own deciders, in the approval decider's order: the held Bot rules and the
    person rule, the PreToolUse gate as an unattended turn, any PreToolUse script
    hook that would run (:func:`_pre_tool_hook_applies`), then Trust or YOLO
    (``chat_runner._slot_is_trusted``, private: the decider's own check). Anything
    but an approval that needs no person starts nothing, and a raise is a refusal.
    """
    from kiro_crew import mate_held_rules, person_ask
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.hooks import TOOL_DENY, hook_gate_kwargs, unattended_turn, uncounted_gate

    agent = str(getattr(slot, "agent", "") or "")
    if not agent:
        return "no agent"
    event = _dispatch_event()
    try:
        if await asyncio.to_thread(mate_held_rules.held_for, event, session_key=sk, agent=agent):
            return "held"
        # Every person-only source a person's turn asks, the irreversible cloud
        # command one included: the pass is never looser than that turn.
        if await person_ask.needs_person(event, soft_confirm=True):
            return "needs a person"
        app = str(getattr(slot, "_app", "") or "")
        gate = state.context_builder.hooks.on_tool_call
        kwargs = dict(session_key=sk, agent=agent, app=app, **hook_gate_kwargs(event))
        with unattended_turn(True), uncounted_gate():
            result = await asyncio.to_thread(gate, event.title, **kwargs)
        if answers is not None:
            answers.append(result)
        if result.action == TOOL_DENY:
            return "denied"
        if await asyncio.to_thread(_pre_tool_hook_applies, state, slot, sk):
            return "hook"
        if chat_runner._slot_is_trusted(slot) or (
            state.is_yolo_active() and state.yolo_reaches(slot)
        ):
            return ""
    except Exception:  # noqa: BLE001 - a decider that raised approved nothing
        logger.warning("batch dispatch: the tool gate could not judge a board", exc_info=True)
        return "gate error"
    return "needs a person"


async def _restart_gate_refusal(
    state: Any, slot: Any, sk: str, *, item_id: str = "", stops: frozenset[str] | None = None
) -> str:
    """:func:`_tool_gate_refusal`, recorded as the restart's own check.

    The gate is asked uncounted there, so it writes no governance row or counter as
    the conductor's; this one SEL row says what was checked, for whom, and why it
    refused (the gate's own reason, bounded; the writer redacts it). With *item_id*
    it is the check of that item's seed sent again (:func:`carry_on`), and only an
    answer in *stops* refuses it.
    """
    seen: list[Any] = []
    why = await _tool_gate_refusal(state, slot, sk, answers=seen)
    if stops is not None and why not in stops:
        why = ""
    reason = str(getattr(seen and seen[-1], "reason", "") or "")[:300] if why == "denied" else ""
    resources = f"agent={getattr(slot, 'agent', '')} tool={_DISPATCH_SERVER}/{_DISPATCH_TOOL}"
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=sk,
            operation="work_dispatch.reseed_check" if item_id else "work_dispatch.restart_check",
            outcome="denied" if why else "allowed",
            source="background",
            resources=f"{resources} item={item_id}" if item_id else resources,
            error=f"{why}: {reason}" if reason else why,
        )
    except Exception:  # noqa: BLE001 - the audit never changes the verdict
        logger.debug("batch dispatch: the restart check's audit row failed", exc_info=True)
    return why


async def _settled_slots(state: Any) -> AsyncIterator[Any]:
    """The open chats; one whose Bot's remote credential may have ended once that is known
    (``worker_recovery.credential_in_doubt``)."""
    from kiro_crew.dashboard.worker_recovery import DOUBT_SECS, credential_in_doubt

    left = list(getattr(state, "_slots", {}).values())
    while left:
        doubt = [slot for slot in left if credential_in_doubt(state, slot.key)]
        for slot in left:
            if slot not in doubt:
                yield slot
        if not (left := doubt) or _stopping():
            return
        await asyncio.sleep(DOUBT_SECS)


async def restart_unstarted(state: Any) -> int:
    """After a restart: start again the unstarted batch items of every live conductor.

    Acts for a conductor that asked for nothing, so only for a session open here, on
    its own board (the directory its key names), past the route's session gate and
    fence and the conductor's own tool gate (:func:`_tool_gate_refusal`), through the
    route's own writes. A board it refuses gets a decide on each item it leaves and
    one notice in the conductor's chat (:func:`_tell_unstarted`). Returns how many
    items it queued. Waits for the boards of :func:`_settled_slots`.
    """
    from kiro_crew import session_ledger
    from kiro_crew.dashboard import worker_recovery
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric

    started = 0
    seen: set[str] = set()
    async for slot in _settled_slots(state):
        try:
            sk = effective_session_key(slot)
            key = session_ledger.ledger_key(sk)
            if key in seen or not await asyncio.to_thread(fabric.batch_board_ready, key):
                continue
            seen.add(key)
            limit = worker_recovery.max_tries()  # the operator's auto_resume_tries
            # Nothing to start or say on this board: no gate asked, no audit, no log.
            todo, _ = await fabric.retry_unbound_as(
                state, key, None, "restart", max_starts=limit, dry_run=True
            )
            if not todo:
                continue
            fence, why = None, await _session_refusal(state, sk)
            if not why:
                fence, why = await asyncio.to_thread(scope_fence, sk, state)
            if not why:
                why = await _restart_gate_refusal(state, slot, sk)
            if why:
                left, _ = await fabric.retry_unbound_as(
                    state, key, fence, "restart", refused=why, max_starts=limit
                )
                logger.info("batch dispatch: %d item(s) of a board left unstarted: %s", left, why)
                if left:
                    await _tell_unstarted(state, slot, left, why)
                continue
            retried, _ = await fabric.retry_unbound_as(
                state, key, fence, "restart", max_starts=limit
            )
            started += retried
        except Exception:  # noqa: BLE001 - one board's fault must not end the others'
            logger.warning("batch dispatch: the start pass skipped a board", exc_info=True)
    logger.info("batch dispatch: %d unstarted item(s) queued to start after the restart", started)
    return started


#: :func:`carry_on`'s answer for an item no stored batch holds (a one-item dispatch).
NOT_BATCH = "not a batch item"

#: Why a recovery that waited its turn starts nothing: the setting went off meanwhile.
AUTO_RESUME_OFF = "automatic resume is off"

#: The tool gate's answers that stop a seed sent again: an explicit person or Bot rule
#: (a deny, a hold, or a close-only refusal). "needs a person" does not, because the
#: item's approval was spent at its start, and its worker's own calls meet the gate.
_RESEED_STOPS = _CLOSE_ONLY | {"held"}

#: Ahead of a batch seed sent again because a gateway stop cut its start.
RESEED_PREFACE = (
    "Kiro Crew restarted while it was starting this task, so this first message is sent "
    "again. Before you repeat any step with side effects (a file write, a commit or push, "
    "a message, a work_report), check whether it already happened: look at the files and "
    "call work_brief.\n\n"
)


def _conductor_slot(state: Any, key: str) -> Any:
    """The live slot whose session's board is *key*; ``None``. No IO."""
    from kiro_crew import session_ledger
    from kiro_crew.dashboard.chat_utils import effective_session_key

    want = session_ledger.ledger_key(key)
    for slot in list(getattr(state, "_slots", {}).values()):
        if session_ledger.ledger_key(effective_session_key(slot)) == want:
            return slot
    return None


async def carry_on(state: Any, worker: str, conductor_key: str, item_id: str) -> str:
    """Carry on a batch start that a gateway stop cut between its bind and its seed.

    For the orphan sweep after a start (``worker_orphans.report_orphans``): *item_id*
    on *conductor_key*'s board is bound to *worker*, whose session did not come back,
    or came back holding no turn. The worker's session is restored from its history
    (the create recorded it before the bind). One that holds a turn is resumed as a
    restored worker is (``worker_recovery``'s ``restart`` resume, its own bound); one
    with none is sent its stored seed again, behind :data:`RESEED_PREFACE` (left out when
    the two pass one message's limit: the seed goes whole), as the
    conductor, past the restart pass's session gate and fence and the conductor's tool
    gate's explicit rules (:data:`_RESEED_STOPS`), and recorded in ``starts.log``
    first, so at ``worker_recovery.max_tries()`` starts it is not sent again. It
    resumes a bound session, not a new start: the worker's own tool calls meet the
    live PreToolUse gate in the chat's current mode. ``""`` when it carried the item
    on, :data:`NOT_BATCH` for an item no stored batch holds, else why not. Never
    raises an ``Exception``. ``work_ledger.auto_resume`` is read again after each wait:
    turned off meanwhile, nothing is sent.
    """
    from kiro_crew import session_ledger
    from kiro_crew.dashboard import worker_orphans
    from kiro_crew.dashboard import worker_recovery as wr
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric
    from kiro_crew.dashboard.handlers import work_ledger as routes

    try:
        board = await asyncio.to_thread(fabric.work_ledger.conductor_dir, conductor_key)
        stored = (await asyncio.to_thread(stored_specs, board)).get(item_id)
        if stored is None:
            return NOT_BATCH
        worker = session_ledger.ledger_key(worker)  # the slot name the bind recorded
        slot = getattr(state, "_slots", {}).get(worker)
        if slot is None:
            from kiro_crew.dashboard.chat_persistence import rehydrate_slot_from_history_async

            slot = await rehydrate_slot_from_history_async(state, worker)
        if slot is None:
            return "its session could not be restored"
        from kiro_crew.dashboard.state import load_window_off_loop

        await load_window_off_loop(slot)
        # Its seed landed: resumed as a restored worker is.
        if not worker_orphans._never_seeded(slot):
            delay = wr.STARTUP_DELAY_SECS + random.uniform(0, 10)
            wr.recovery(state).schedule(slot.key, "restart", "", delay)
            return ""
        count = (await asyncio.to_thread(start_counts, board))[item_id]
        if count >= wr.max_tries():
            return f"it was started {count} times"
        conductor = _conductor_slot(state, conductor_key)
        if conductor is None:
            return "its conductor's session is not open"
        sk = effective_session_key(conductor)
        fence, why = None, await _session_refusal(state, sk)
        if not why:
            fence, why = await asyncio.to_thread(scope_fence, sk, state)
        if not why:
            why = await _restart_gate_refusal(
                state, conductor, sk, item_id=item_id, stops=_RESEED_STOPS
            )
            why = _REFUSAL_WORDS.get(why, why)
        if why:
            return why
        from kiro_crew.dashboard.session_control_parts.session_messaging import (
            MAX_SEND_MESSAGE_CHARS,
        )

        seed = str(stored[1].get("seed") or "")
        prefaced = RESEED_PREFACE + seed
        async with STARTS.lane():
            async with STARTS.record_lane():  # appended by one start at a time, as _start_one's
                if not wr.auto_resume_on():  # read again: turned off while this waited its turn
                    return AUTO_RESUME_OFF
                noted = await asyncio.to_thread(fabric.batch_note_start, conductor_key, item_id)
            if not noted:
                return "its start could not be recorded on the board"
            if not wr.auto_resume_on():
                return AUTO_RESUME_OFF
            try:
                message = prefaced if len(prefaced) <= MAX_SEND_MESSAGE_CHARS else seed
                outside = stored[0].get(OUTSIDE_FIELD)
                if not await fabric.send_seed(
                    state,
                    conductor_key,
                    item_id,
                    worker,
                    message,
                    fence,
                    again=True,
                    outside_text=outside,
                ):
                    return ""  # closed, or at work already: nothing is owed on it
            except Exception as exc:  # noqa: BLE001 - named on the item's report
                return f"its seed was not delivered ({_say(exc)})"
        routes._audit(conductor_key, "work_dispatch_batch", "ok", resources=f"reseed {item_id}")
        logger.info("batch dispatch: item %s's seed sent again after the restart", item_id)
        return ""
    except Exception as exc:  # noqa: BLE001 - the sweep files the report instead
        logger.warning("batch dispatch: item %s could not be carried on", item_id, exc_info=True)
        return f"it could not be started again ({_say(exc)})"
