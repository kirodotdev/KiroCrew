"""The conductor work board's vocabularies, one spelling for every reader.

Pure data in a leaf with no imports of its own, outside ``kiro_crew.crew_log``: the
``work/recorded`` entry type, the store (``kiro_crew.work_ledger``) and the tool
schemas (``kiro_crew.validation``) all import it, and the last two sit on the
gateway's boot path, where the crew log's storage subsystem must stay unloaded.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from typing import Any, NotRequired, TypedDict

#: The projection that folds ``work/recorded`` into a board, as its readers name it.
#: Pinned against the kernel's registry by ``test_pipeline_board_wiring``: a rename
#: there would otherwise make every read answer "no board" instead of failing.
WORK_FOLD_NAME: str = "work"

#: ``person`` is the dashboard owner steering a worker from a Crew Mode chat's side
#: panel: it writes one ``steer`` event on the worker's item and sets no field.
WORK_ACTORS: tuple[str, ...] = ("conductor", "worker", "person")
WORK_ACTIONS: tuple[str, ...] = (
    "create",
    "goal",
    "bind",
    "decide",
    "verdict",
    "close",
    "accept",
    "ask",
    "report",
    "steer",
    "retire",
    "destroy",
    "release",
)
WORK_ITEM_STATES: tuple[str, ...] = ("open", "accepted", "rejected", "abandoned")
WORK_VERDICTS: tuple[str, ...] = ("pass", "fail", "pending", "refused", "error")
#: Every status a worker report may CARRY, so every reader of a stored report (the
#: crew-log entry types, the fold, the metrics series, the boards) knows each one.
#: Which of them a report may be WRITTEN with is :func:`worker_statuses`: ``reply``
#: is admitted only while :data:`WORK_REMOTE_DISPATCH_SETTING` is on.
WORK_WORKER_STATUSES: tuple[str, ...] = ("progress", "done", "blocked", "question", "reply")
#: Worker statuses whose arrival wakes the conductor: ``done`` is a claim to verify,
#: ``blocked`` a dependency to clear, ``question`` a decision only it can make, and
#: ``reply`` an answer to its follow-up that it must relay
#: (rfc-conductor-remote-dispatch §3b). ``progress`` is absent: it reaches the
#: conductor on the next real wake, and waking for it would rebuild polling.
#:
#: Shared here by ``ledger_wake`` (the watch's pure gate) and ``conductor_wake``
#: (on the boot path), which may not import each other; two spellings would let a
#: trigger push news the gate refuses. Both read it through :func:`wake_statuses`,
#: which drops ``reply`` while the preview is off.
WORK_WAKE_STATUSES: tuple[str, ...] = ("done", "blocked", "question", "reply")
#: The statuses only the remote-dispatch Feature Preview admits. With
#: :data:`WORK_REMOTE_DISPATCH_SETTING` off, a report carrying one is refused as an
#: unknown status and no wake reads it, exactly as before the status existed.
WORK_REMOTE_DISPATCH_STATUSES: tuple[str, ...] = ("reply",)
#: The config key of the remote-dispatch Feature Preview (default off), read per call
#: by ``work_preview.remote_dispatch``.
WORK_REMOTE_DISPATCH_SETTING: str = "work_ledger.remote_dispatch"
#: When a ``blocked`` or ``question`` report waits on a person, as data rather than
#: prose: ``approval`` (a tool approval timed out or waits) or ``needs_human`` (only a
#: person can unblock it). A work-ledger watch whose open items all carry one,
#: unchanged since its last turn, holds. A wait on anything else carries no reason.
WORK_BLOCKED_REASONS: tuple[str, ...] = ("approval", "needs_human")
#: The statuses a ``reason`` may ride on.
WORK_REASON_STATUSES: tuple[str, ...] = ("blocked", "question")


def waits_on_person(
    status: object, reason: object, *, answered: bool, running: bool = False
) -> bool:
    """Whether an OPEN item's last report waits on the PERSON: a ``blocked`` /
    ``question`` naming one of :data:`WORK_BLOCKED_REASONS`, not answered since (a
    conductor ``decide`` or a person's ``steer`` after the report), and its worker's
    turn not *running*. The one rule behind every "needs you" count: the Board and
    sidebar (``work_ledger_board.awaits_person``) and the crew-log workstreams fold."""
    return (
        not running
        and not answered
        and status in WORK_REASON_STATUSES
        and reason in WORK_BLOCKED_REASONS
    )


def verdict_after_report(status: object, verdict: str | None) -> str | None:
    """The verdict an item keeps once a worker's report of *status* lands.

    A ``done`` clears a ``fail``: the retry it reports is not the work that verdict
    ruled on, so the next move is the conductor's again (``is_stale`` reads a
    ``done`` under a ``fail`` as the worker's move). Every other report keeps the
    verdict. One rule for the local report, the ingested peer report and the
    crew-log fold, so a rebuilt board reads the same move as the store."""
    if status == "done" and verdict == "fail":
        return None
    return verdict


def ask_is_current(events: Sequence[Mapping[str, Any]]) -> bool:
    """Whether the item's ``ask`` record explains the question waiting now, by the
    ledger's own event order (*events*, oldest first): no ``report`` was appended
    after the newest ``ask`` event. Stamps have whole-second resolution and would
    tie, so the order decides. A tail cut short of the ``ask`` event counts as
    current only when it holds no report either."""
    for event in reversed(events):
        kind = event.get("kind")
        if kind == "ask":
            return True
        if kind == "report":
            return False
    return True


#: ``steer`` is a person's own text typed into a worker (actor ``person``). A person's
#: steer outranks the conductor's decision: the conductor reads new steer events
#: before it decides and never overrules them. ``retire`` is the hub moving a remote
#: binding into the item's history (rfc-conductor-remote-dispatch §5b); only the
#: gateway writes it, and only with :data:`WORK_REMOTE_DISPATCH_SETTING` on.
#: ``destroy`` marks a retired binding ``destroyed`` once its peer slot is closed,
#: under the same switch. ``release`` is the gateway unbinding a LOCAL open item
#: because its worker's transcript is being permanently deleted; only the history
#: delete writes it, before the unlink, and the item stays open and unbound.
WORK_EVENT_KINDS: tuple[str, ...] = (
    "create",
    "bind",
    "report",
    "decision",
    "verdict",
    "close",
    "steer",
    "retire",
    "destroy",
    "ask",
    "release",
)
#: The ``steer`` text written when a person answers a tool approval in the chat of a
#: worker whose last report waits on an approval. Fixed words, never the tool's title
#: or command, so nothing from the tool call reaches the ledger.
APPROVAL_ANSWERED_TEXT = "The person answered a tool approval in this crew member's chat."
#: Item records the ``work`` fold may hold for one board at once: a memory bound on
#: the fold, not on the board's life. The fold holds the open items (at most 32) plus
#: :data:`WORK_CLOSED_WINDOW` closed ones, so a board the store admits never reaches
#: this; it guards a log something else wrote. Here because the fold and the store
#: may not import each other. With the runtime fabric on, :func:`work_stored_item_limit`.
WORK_STORED_ITEM_LIMIT: int = 256


def work_stored_item_limit() -> int:
    """The fold's item bound now: :data:`WORK_STORED_ITEM_LIMIT`; with the runtime
    fabric on, the count the gateway treats as unlimited (``limits_off.UNLIMITED``),
    since the store's open cap is lifted there and the wake and the board read every
    open item from the fold. Memory is then bounded by the warm memo's byte budget
    (``crew_log.projection_budget``)."""
    from kiro_crew.edition_locks import runtime_fabric_on

    return 1_000_000 if runtime_fabric_on() else WORK_STORED_ITEM_LIMIT


#: Closed items the ``work`` fold keeps whole, newest-closed last, for the surfaces
#: that draw recent history. Older closed items leave the fold; their full history
#: stays in the crew log.
WORK_CLOSED_WINDOW: int = 32
#: Ids of items the ``work`` fold has forgotten, oldest first, so a late entry for one
#: is dropped instead of parked. Past the cap the oldest CREATED id goes first (a late
#: entry for it then parks and counts in ``omitted``); a baseline-born id goes last,
#: since a late baseline for it would materialise the item again.
WORK_TOMBSTONE_LIMIT: int = 4096

#: The conducting depth cap's default, bounds and config key (meaning documented on
#: ``work_ledger_records.MAX_DEPTH``). Here because the config package needs them
#: and may not import the store.
WORK_MAX_DEPTH_DEFAULT: int = 2
WORK_MAX_DEPTH_MIN: int = 2
WORK_MAX_DEPTH_MAX: int = 10
WORK_MAX_DEPTH_SETTING: str = "work_ledger.max_depth"

#: The characters a dispatch tag may hold, and the ones it may start with. Fixed
#: ASCII sets: ``str.isalnum`` and its kin accept non-ASCII letters and digits.
_TAG_LETTERS = frozenset("abcdefghijklmnopqrstuvwxyz")
_TAG_FIRST = _TAG_LETTERS | frozenset("0123456789")
_TAG_CHARS = _TAG_FIRST | frozenset("_-")

#: Longest dispatch tag, in characters.
MAX_DISPATCH_TAG_LEN: int = 32


def is_dispatch_tag(tag: str) -> bool:
    """True when *tag* is one crew tag (``work_ledger.remote_dispatch_tags``) or one
    remote-dispatch ``requires`` name.

    The rule: 1-32 characters, each ASCII ``a-z``, ``0-9``, ``_`` or ``-``; the
    first is not ``_`` or ``-``; at least one is ``a-z``. A short lower-case word
    with no dot, so a tag cannot carry a path, a URL, a dotted host name or a bare
    account number. The length is checked first, so a huge peer string is refused
    without a scan. Here because the config package needs it and may not import the
    remote-dispatch modules.
    """
    if not 1 <= len(tag) <= MAX_DISPATCH_TAG_LEN or tag[0] not in _TAG_FIRST:
        return False
    return all(c in _TAG_CHARS for c in tag) and any(c in _TAG_LETTERS for c in tag)


#: Most tags a crew advertises, and most names one ``requires`` list holds.
MAX_DISPATCH_TAGS: int = 16


def coerce_dispatch_tags(raw: object) -> tuple[str, ...]:
    """*raw* as a deduplicated tuple of valid tags, in order; anything else dropped."""
    if not isinstance(raw, list):
        return ()
    out: list[str] = []
    for tag in raw:
        if isinstance(tag, str) and is_dispatch_tag(tag) and tag not in out:
            out.append(tag)
            # A peer's headroom feeds this list too: stop at the cap so a long
            # one costs one pass, not a quadratic scan of the tail.
            if len(out) == MAX_DISPATCH_TAGS:
                break
    return tuple(out)


#: Longest wake ref an item keeps; the wake route accepts nothing longer.
WORK_MAX_WAKE_REF_CHARS: int = 64

#: Fields a conductor action may set on an item. What the write route logs from
#: the committed item is what the fold applies to the rebuilt one; the two read
#: this one table so they cannot drift apart. A worker's fields are fixed.
WORK_CONDUCTOR_FIELDS: dict[str, tuple[str, ...]] = {
    "create": ("title", "acceptance", "round"),
    "bind": ("worker_session_key", "worker_instance_id"),
    "decide": ("decision", "round"),
    "verdict": ("verdict", "fails"),
    "close": ("state", "decision"),
    "accept": ("acceptance",),
    "ask": ("ask",),
    "retire": ("worker_session_key", "worker_instance_id", "retired_bindings"),
    "destroy": ("retired_bindings",),
    "release": ("worker_session_key",),
}

#: The acceptance conditions the evaluator can judge, one example object per kind, as
#: the text a tool description shows a conductor. ``work_ledger_record`` quotes it on
#: its ``acceptance`` argument and ``work_dispatch`` points there, so the object can
#: be written from the description alone; a kind's field names are otherwise only in
#: the evaluator's source. ``cmd`` is absent because the evaluator refuses it.
ACCEPTANCE_SHAPES: str = (
    'One of: {"kind": "pr_checks", "pr": 123, "repo": "owner/name"}; {"kind": '
    '"pr_merged", "pr": 123, "repo": "owner/name"}; {"kind": "file", "path": '
    '"/absolute/path"} (add "exists": false for a path that must be gone); {"kind": '
    '"human_approval"}; {"kind": "edition_check", "check": "<name>", "ref": "<id>"}; '
    '{"kind": "git_commit", "repo": "/abs/repo", "branch": "<name>", "base": "<sha>"}.'
)


#: Most retired bindings an item keeps; past it the oldest destroyed one goes first.
MAX_RETIRED_BINDINGS = 8

#: The states a retired binding may hold.
RETIRED_BINDING_STATES: frozenset[str] = frozenset({"retired", "destroyed"})

#: The remote pair's caps, one definition for the bind that checks them and the
#: retired history that keeps them (here, since both the store and the fold read
#: them and neither may import the other): a peer slot key, the cap ``bind`` puts
#: on a worker key, and a crew id, the cap the instance registry puts on an id.
WORK_MAX_PEER_SLOT_CHARS: int = 512
WORK_MAX_INSTANCE_ID_CHARS: int = 128
#: An artifact value's cap, so a retired worker's pushed branch is kept whole.
WORK_MAX_ARTIFACT_VALUE_CHARS: int = 512
#: A retire reason and a stamp, as stored on a retired binding.
WORK_MAX_RETIRE_REASON_CHARS: int = 64
WORK_MAX_STAMP_CHARS: int = 64
#: The retire reasons a conductor may give on ``work_ledger_record action=retire``
#: (rfc-conductor-remote-dispatch §5b): the worker is stuck on a login, or the crew
#: lacks what the item needs. ``crew_unreachable`` is the hub's own, never a caller's.
WORK_CONDUCTOR_RETIRE_REASONS: tuple[str, ...] = ("login_blocked", "wrong_crew")

#: Each retired binding's text fields and their caps.
_RETIRED_BINDING_TEXT: dict[str, int] = {
    "worker_session_key": WORK_MAX_PEER_SLOT_CHARS,
    "worker_instance_id": WORK_MAX_INSTANCE_ID_CHARS,
    "branch": WORK_MAX_ARTIFACT_VALUE_CHARS,
    "reason": WORK_MAX_RETIRE_REASON_CHARS,
    "retired_at": WORK_MAX_STAMP_CHARS,
    "destroyed_at": WORK_MAX_STAMP_CHARS,
}


def coerce_retired_bindings(raw: Any) -> list[dict[str, Any]]:
    """Stored or folded *raw* as a clean retired-binding list. NEVER raises.

    An entry without both halves of the pair, or with an unknown state, is
    dropped; a text field that is not a string reads as ``None``.
    """
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in raw[-MAX_RETIRED_BINDINGS:]:
        state = entry.get("state") if isinstance(entry, dict) else None
        if not isinstance(state, str) or state not in RETIRED_BINDING_STATES:
            continue
        clean: dict[str, Any] = {"state": entry["state"]}
        for name, cap in _RETIRED_BINDING_TEXT.items():
            value = entry.get(name)
            clean[name] = value[:cap] if isinstance(value, str) and value else None
        if clean["worker_session_key"] and clean["worker_instance_id"]:
            out.append(clean)
    return out


#: The ``ask`` record's caps: what the item needs from the person, why, each option
#: with what it leads to, and the pick with its reason. The conductor writes it once
#: per item when it relays a question to the person; ``decide`` and ``close`` clear it.
WORK_ASK_WHAT_CHARS: int = 200
WORK_ASK_WHY_CHARS: int = 600
WORK_ASK_LABEL_CHARS: int = 120
WORK_ASK_OUTCOME_CHARS: int = 300
WORK_ASK_MAX_OPTIONS: int = 6


def coerce_ask(raw: Any) -> dict[str, Any] | None:
    """Stored or folded *raw* as a clean ``ask`` record, or ``None``. NEVER raises.

    A record needs ``what`` and the gateway's ``written_at``; an option needs a
    label; a ``pick`` that is not one of the labels is dropped with its reason.
    """
    if not isinstance(raw, dict):
        return None

    def text(name: str, cap: int, value: Any = None) -> str:
        value = raw.get(name) if value is None else value
        return value[:cap] if isinstance(value, str) else ""

    what = text("what", WORK_ASK_WHAT_CHARS)
    written_at = text("written_at", WORK_MAX_STAMP_CHARS)
    if not what or not written_at:
        return None
    options: list[dict[str, str]] = []
    raw_options = raw.get("options")
    for option in raw_options if isinstance(raw_options, list) else []:
        if not isinstance(option, dict):
            continue
        label = option.get("label")
        outcome = option.get("outcome")
        if isinstance(label, str) and label:
            options.append(
                {
                    "label": label[:WORK_ASK_LABEL_CHARS],
                    "outcome": outcome[:WORK_ASK_OUTCOME_CHARS] if isinstance(outcome, str) else "",
                }
            )
    options = options[:WORK_ASK_MAX_OPTIONS]
    pick = text("pick", WORK_ASK_LABEL_CHARS)
    if pick not in {option["label"] for option in options}:
        pick = ""
    return {
        "what": what,
        "why": text("why", WORK_ASK_WHY_CHARS),
        "options": options,
        "pick": pick,
        "pick_why": text("pick_why", WORK_ASK_OUTCOME_CHARS) if pick else "",
        "written_at": written_at,
    }


#: A ``work_report``'s optional ``discussion``: where a worker-hosted discussion
#: stands, for the Board's "discussing" row. Every report carries the whole object
#: and replaces the last one. Caps per text field, then per list
#: (``(max items, {key: max chars})``); a value over a cap is refused, never cut.
WORK_DISCUSSION_PHASES: tuple[str, ...] = ("talking", "checking", "asking", "done")
WORK_DISCUSSION_TEXT_CHARS: dict[str, int] = {"direction": 200, "thread": 512}
WORK_DISCUSSION_STRING_LISTS: dict[str, tuple[int, int]] = {
    "agreed": (8, 120),
    "checking": (3, 120),
}
WORK_DISCUSSION_OBJECT_LISTS: dict[str, tuple[int, dict[str, int]]] = {
    "disputed": (5, {"point": 120, "sides": 160}),
    "recent": (6, {"who": 20, "text": 200}),
}
WORK_DISCUSSION_COUNTS: dict[str, int] = {"round": 99, "minutes": 1440}
#: ``rounds``: the talk so far, one entry a round (``{round, lines}``), each line
#: one participant's ``{who, text}``, so the Board reads it in place. Caps:
#: ``(max rounds, max lines a round, {key: max chars})``; the grill stops by six.
WORK_DISCUSSION_ROUNDS: tuple[int, int, dict[str, int]] = (6, 4, {"who": 20, "text": 120})
#: What ``thread`` must look like: the Board's own LINKABLE rule, so the link it
#: draws is one the host opens.
WORK_DISCUSSION_THREAD_RE = re.compile(
    r"^(?:https?://|/(?:artifacts|chat|schedule|capabilities|settings)\b)"
)


def discussion_problem(raw: Any) -> tuple[str, str, str] | None:
    """Why *raw* is not a valid ``discussion``, as ``(kind, field, message)``, or ``None``.

    ``kind`` is ``"too_long"`` for a value over a cap and ``"invalid"`` otherwise;
    ``field`` names the exact part, e.g. ``discussion.agreed[3]``. Unknown keys are
    refused, so a typo is not silently dropped.
    """
    if not isinstance(raw, dict):
        return ("invalid", "discussion", "discussion must be an object")
    known = {"phase", *WORK_DISCUSSION_TEXT_CHARS, *WORK_DISCUSSION_STRING_LISTS}
    known |= {*WORK_DISCUSSION_OBJECT_LISTS, *WORK_DISCUSSION_COUNTS, "rounds"}
    for key in raw:
        if key not in known:
            return ("invalid", f"discussion.{key}", f"discussion has no field {key!r}")
    if raw.get("phase") not in WORK_DISCUSSION_PHASES:
        return (
            "invalid",
            "discussion.phase",
            f"discussion.phase must be one of {', '.join(WORK_DISCUSSION_PHASES)}",
        )

    def text(value: Any, cap: int, where: str) -> tuple[str, str, str] | None:
        if not isinstance(value, str):
            return ("invalid", where, f"{where} must be a string")
        if len(value) > cap:
            return ("too_long", where, f"{where} is {len(value)} chars; the cap is {cap}")
        return None

    for name, cap in WORK_DISCUSSION_TEXT_CHARS.items():
        if name in raw and (bad := text(raw[name], cap, f"discussion.{name}")):
            return bad
    thread = raw.get("thread")
    if thread and not WORK_DISCUSSION_THREAD_RE.match(thread):
        return (
            "invalid",
            "discussion.thread",
            "discussion.thread must be an http(s) URL or a /artifacts, /chat, /schedule, "
            "/capabilities or /settings path",
        )
    for name, cap in WORK_DISCUSSION_COUNTS.items():
        value = raw.get(name, 0)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= cap:
            return ("invalid", f"discussion.{name}", f"discussion.{name} must be 0..{cap}")
    lists: dict[str, tuple[int, Any]] = {
        **WORK_DISCUSSION_STRING_LISTS,
        **WORK_DISCUSSION_OBJECT_LISTS,
    }
    for name, (most, shape) in lists.items():
        value = raw.get(name, [])
        where = f"discussion.{name}"
        if not isinstance(value, list):
            return ("invalid", where, f"{where} must be a list")
        if len(value) > most:
            return ("too_long", where, f"{where} has {len(value)} entries; the cap is {most}")
        for i, entry in enumerate(value):
            at = f"{where}[{i}]"
            if isinstance(shape, int):
                if bad := text(entry, shape, at):
                    return bad
                continue
            if not isinstance(entry, dict):
                return ("invalid", at, f"{at} must be an object")
            for key in entry:
                if key not in shape:
                    return ("invalid", f"{at}.{key}", f"{at} has no field {key!r}")
            for key, cap in shape.items():
                if bad := text(entry.get(key), cap, f"{at}.{key}"):
                    return bad
    return _rounds_problem(raw.get("rounds", []), text)


def _rounds_problem(value: Any, text: Any) -> tuple[str, str, str] | None:
    """Why ``discussion.rounds`` is not valid, as :func:`discussion_problem` says it."""
    most, most_lines, shape = WORK_DISCUSSION_ROUNDS
    where = "discussion.rounds"
    if not isinstance(value, list):
        return ("invalid", where, f"{where} must be a list")
    if len(value) > most:
        return ("too_long", where, f"{where} has {len(value)} entries; the cap is {most}")
    for i, entry in enumerate(value):
        at = f"{where}[{i}]"
        if not isinstance(entry, dict):
            return ("invalid", at, f"{at} must be an object")
        for key in entry:
            if key not in ("round", "lines"):
                return ("invalid", f"{at}.{key}", f"{at} has no field {key!r}")
        number = entry.get("round")
        cap = WORK_DISCUSSION_COUNTS["round"]
        if isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= cap:
            return ("invalid", f"{at}.round", f"{at}.round must be 1..{cap}")
        lines = entry.get("lines")
        if not isinstance(lines, list):
            return ("invalid", f"{at}.lines", f"{at}.lines must be a list")
        if len(lines) > most_lines:
            return (
                "too_long",
                f"{at}.lines",
                f"{at}.lines has {len(lines)} entries; the cap is {most_lines}",
            )
        for j, line in enumerate(lines):
            line_at = f"{at}.lines[{j}]"
            if not isinstance(line, dict):
                return ("invalid", line_at, f"{line_at} must be an object")
            for key in line:
                if key not in shape:
                    return ("invalid", f"{line_at}.{key}", f"{line_at} has no field {key!r}")
            for key, chars in shape.items():
                if bad := text(line.get(key), chars, f"{line_at}.{key}"):
                    return bad
    return None


def coerce_discussion(raw: Any) -> dict[str, Any] | None:
    """*raw* as a complete ``discussion`` (absent parts filled), or ``None``. NEVER raises.

    The store refuses an invalid one on write, so ``None`` here means a value no
    writer of this version produced; a reader then shows no discussion at all.
    """
    if discussion_problem(raw) is not None:
        return None
    out: dict[str, Any] = {"phase": raw["phase"]}
    for name in WORK_DISCUSSION_COUNTS:
        out[name] = raw.get(name, 0)
    for name in WORK_DISCUSSION_TEXT_CHARS:
        out[name] = raw.get(name, "")
    for name in WORK_DISCUSSION_STRING_LISTS:
        out[name] = list(raw.get(name, []))
    for name in WORK_DISCUSSION_OBJECT_LISTS:
        out[name] = [dict(entry) for entry in raw.get(name, [])]
    # Only when sent: an older report has none, and its fold stays as it was.
    if "rounds" in raw:
        out["rounds"] = [
            {"round": entry["round"], "lines": [dict(line) for line in entry["lines"]]}
            for entry in raw["rounds"]
        ]
    return out


#: Paths or URLs one ``work_report`` may name in ``deliverables``, and the most rows
#: an item keeps, newest first. A report naming any wakes its conductor whatever its
#: status (the reported-deliverable entry under ``docs/decisions/``).
WORK_MAX_DELIVERABLES: int = 10
#: The longest one deliverable path or URL may be.
WORK_MAX_DELIVERABLE_CHARS: int = 1024


def coerce_deliverables(raw: Any) -> list[dict[str, Any]]:
    """An item's stored ``deliverables``: ``{seq, ref, at}`` rows, newest first. NEVER raises.

    ``seq`` counts up per item, so a reader tells new rows from ones it has seen by
    number; a row the hub took from a remote worker also names that worker's crew
    (``worker_instance_id``). A row of the wrong shape is dropped rather than failing
    the read.
    """
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        seq, ref, at = row.get("seq"), row.get("ref"), row.get("at")
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
            continue
        if not isinstance(ref, str) or not ref or len(ref) > WORK_MAX_DELIVERABLE_CHARS:
            continue
        if not isinstance(at, str) or len(at) > WORK_MAX_STAMP_CHARS:
            continue
        kept: dict[str, Any] = {"seq": seq, "ref": ref, "at": at}
        crew = row.get("worker_instance_id")
        if isinstance(crew, str) and 0 < len(crew) <= WORK_MAX_INSTANCE_ID_CHARS:
            kept["worker_instance_id"] = crew
        out.append(kept)
        if len(out) >= WORK_MAX_DELIVERABLES:
            break
    return out


def merge_deliverables(held: Any, refs: Sequence[str], at: str) -> list[dict[str, Any]]:
    """*held* with one report's *refs* added at the front, numbered on, capped.

    A ref already held moves to the front under a new ``seq``: a file saved again is
    a new version the conductor has not seen. A row a remote worker reported (one
    that names a crew) stays, since its file is on another machine. The oldest rows
    fall off past :data:`WORK_MAX_DELIVERABLES`.
    """
    rows = coerce_deliverables(held)
    if not refs:
        return rows
    seq = max((row["seq"] for row in rows), default=0)
    fresh: list[dict[str, Any]] = []
    for ref in refs:
        seq += 1
        fresh.insert(0, {"seq": seq, "ref": ref, "at": at})
    named = set(refs)
    kept = [row for row in rows if row["ref"] not in named or "worker_instance_id" in row]
    return (fresh + kept)[:WORK_MAX_DELIVERABLES]


def merge_peer_deliverables(held: Any, peer_rows: Any, crew: str) -> list[dict[str, Any]]:
    """*held* with each of *peer_rows* added at the front, oldest first, numbered on, capped.

    The caller passes only rows the item has not taken. Each keeps its own ``ref`` and
    ``at``, takes the hub's next ``seq`` and names *crew*, the crew that saved it. It
    replaces a held row only when that row has the same ``ref`` and the same crew.
    """
    rows = coerce_deliverables(held)
    for row in reversed(coerce_deliverables(peer_rows)):
        seq = max((r["seq"] for r in rows), default=0) + 1
        kept = [r for r in rows if r["ref"] != row["ref"] or r.get("worker_instance_id") != crew]
        fresh = {"seq": seq, "ref": row["ref"], "at": row["at"], "worker_instance_id": crew}
        rows = [fresh, *kept][:WORK_MAX_DELIVERABLES]
    return rows


def worker_statuses(remote_dispatch: bool) -> tuple[str, ...]:
    """The statuses a ``work_report`` may be written with, in declaration order."""
    if remote_dispatch:
        return WORK_WORKER_STATUSES
    return tuple(s for s in WORK_WORKER_STATUSES if s not in WORK_REMOTE_DISPATCH_STATUSES)


def wake_statuses(remote_dispatch: bool) -> tuple[str, ...]:
    """The worker statuses whose arrival wakes the conductor, in declaration order."""
    if remote_dispatch:
        return WORK_WAKE_STATUSES
    return tuple(s for s in WORK_WAKE_STATUSES if s not in WORK_REMOTE_DISPATCH_STATUSES)


# The rendered board's shape. ``_work_render`` returns :class:`WorkBoardView`, so
# mypy checks both ends of a reader that maps a board onto its own contract type,
# and a renamed field is an error rather than a key that silently reads as missing.


class WorkBoardEvent(TypedDict):
    """One line of an item's history, as rendered (the internal ``_t`` dropped)."""

    id: str
    ts: str
    item_id: str
    kind: str
    #: One of :data:`WORK_WORKER_STATUSES` on a ``report``, else unset.
    status: str | None
    text: str


class WorkBoardItem(TypedDict):
    """One work item: every key the fold starts it with, plus the render's ``schema``."""

    schema: int
    item_id: str
    title: str
    acceptance: dict[str, Any]
    #: One of :data:`WORK_ITEM_STATES`. Closed, so a board's grouping is determined
    #: rather than chosen -- a publisher cannot invent a column name.
    state: str
    #: One of :data:`WORK_VERDICTS`, or unset. An acceptance ruling, NOT a CI result.
    verdict: str | None
    decision: str
    worker_session_key: str | None
    round: int
    #: Acceptance attempts that came back fail. Not a check count either.
    fails: int
    #: One of :data:`WORK_WORKER_STATUSES`, or unset.
    status: str | None
    #: One of :data:`WORK_BLOCKED_REASONS` on a blocked/question report, or unset.
    reason: str | None
    #: When a ``progress`` report's worker will resume; present only while set.
    wake_at: NotRequired[str]
    summary: str
    artifacts: dict[str, str]
    pr: int | None
    last_report_at: str | None
    created_at: str
    closed_at: str | None
    #: When the conductor last wrote ``decide`` on the item, or unset.
    decided_at: str | None
    #: When the item's current run of ``pending`` verdicts began, or unset.
    pending_since: str | None
    #: When a ``pending`` verdict asked for its recheck; present only while set.
    pending_wake_at: NotRequired[str]
    #: The conductor's ``ask`` record (:func:`coerce_ask`); present only while set.
    ask: NotRequired[dict[str, Any]]
    #: The worker's last ``discussion`` (:func:`coerce_discussion`); present only while set.
    discussion: NotRequired[dict[str, Any]]
    #: The worker's reported files (:func:`coerce_deliverables`); present only while set.
    deliverables: NotRequired[list[dict[str, Any]]]
    events: list[WorkBoardEvent]


class WorkBoardConductor(TypedDict):
    """The rendered board's header."""

    schema: int
    slot_key: str
    goal: str
    round: int
    goal_version: int
    depth: int
    parent_item: str | None
    created_at: str
    entries: int
    first_entry_at: str
    #: When the board's NEWEST accepted entry landed. Board metadata like
    #: ``first_entry_at``, and cleared with it when a new generation resets the board.
    last_entry_at: str
    generation: str


class WorkBoardView(TypedDict):
    """What the ``work`` fold renders: the header, every item in creation order, and
    ``omitted``, the count of dropped entries, which every surface must be able to
    show because a reader cannot recover a missing item.
    """

    conductor: WorkBoardConductor
    items: list[WorkBoardItem]
    omitted: int
    #: Closed items the fold has let go, so ``items`` is not the board's whole life.
    #: Optional for a reader: a view without it holds every item.
    forgotten: NotRequired[WorkBoardForgotten]


class WorkBoardForgotten(TypedDict):
    """What the ``work`` fold still knows about the closed items it let go.

    ``created`` counts every item the board has held, forgotten ones included, and
    sets the store's create counter on a rebuild; ``items`` is how many were
    forgotten, split by the state they closed in, which the crew status and the
    pipeline board add to their totals. The store's cache keeps every item's record.
    """

    created: int
    items: int
    accepted: int
    rejected: int
    abandoned: int
    #: Forgotten items created in the board's current round, so "added this round"
    #: still counts them. Zeroed when the round moves.
    in_round: int
    #: Ids of forgotten items a later baseline could name (their tombstones are
    #: protected), so a rebuild counts such a record once. Not a count.
    baseline_ids: NotRequired[list[str]]


def work_event_id(ts: str, item_id: str, kind: str, text: str, *, status: str | None = None) -> str:
    """Content-addressed id for one work event line. The one copy of the formula.

    The store writes these ids and the crew-log fold reproduces them for entries
    without one; the rebuild matches events by id, so two spellings could drift
    undetected. The fold may not import the store (it has a fixed importer list),
    hence this leaf.

    Pipe-separated, so two different tuples cannot concatenate to one string.

    ``status`` is part of the identity: timestamps are seconds-precision, so a
    ``progress`` and a ``blocked`` report with the same summary in one second would
    otherwise share an id and dedupe would drop the transition. ``None`` renders as
    the empty string.
    """
    raw = f"{ts}|{item_id}|{kind}|{status or ''}|{text}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]
