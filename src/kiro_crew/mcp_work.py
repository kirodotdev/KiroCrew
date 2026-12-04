"""The work-ledger MCP server — the narrow write path from a worker back to the
conductor that dispatched it, and the conductor's structured read of its own fleet.

A conductor session dispatches work to child sessions and otherwise learns what
happened by reading their transcripts. These five tools replace that inference
with a record: a worker writes a schema-bounded status against the ONE work item
it was bound to, and the conductor reads that record as data.

One more tool, ``accept_eval`` (:data:`CHECK_TOOLS`), runs the goal-conductor
skill's bundled acceptance check in-process so a verify cycle needs no shell; it
reads nothing from the ledger and writes nothing to it.

Why this is a store and not a message. ``session_send`` would let a worker push a
line into the conductor's session, and it is withheld from workers for a reason
that does not weaken with care: the text becomes the conductor's next prompt,
executed under the conductor's grants. So the requirement here is not "a channel
from worker to conductor" but a channel that CANNOT carry an instruction. Nothing
on this server reaches ``enqueue_or_run_prompt``; ``work_report`` writes JSON
fields into a file the conductor reads.

Its own server, and ``opt_in`` rather than always-on. ``kirocrew-core`` is in
every agent's spec, and almost no session is a conductor or a worker — for those
the only reachable answer is ``not_bound`` or ``no_ledger``, so mounting these
schemas everywhere would charge every session context for a refusal. kiro-cli
loads a server only when something references it, so a spec that wants the set
hand-builds the ``mcpServers`` entry and adds ``@kirocrew-work`` to ``tools``.
The refusal itself is kept: it is still what an unbound caller here gets.

**No ``autoApprove`` key, and none may be added.** An autoApproved MCP tool is
approved inside kiro-cli and emits no permission request, so ``hooks.on_tool_call``
— the PreToolUse gate carrying the deny floor, the sensitive-path check and the
governance ceiling — is never reached for it. A store that writes agent-authored
text into a record the user reads is not the place to break that.

All five tools are advertised to every caller and DISPATCH BY RESOLVED IDENTITY at
call time, because a session can be a worker to its parent and a conductor to its
own children:

* a binding file, no ledger directory → the worker pair answers, the conductor
  trio returns ``no_ledger``
* a ledger directory, no binding file → the conductor trio answers, the worker
  pair returns ``not_bound``
* both — a second-level conductor → all five answer
* neither → ``not_bound`` / ``no_ledger``

Splitting the worker half onto a server of its own would express the same rule in
the specs instead and buy nothing: a second-level conductor mounts both halves
anyway, so the split would have to be rejoined for exactly the case the depth cap
exists to permit.

Identity is resolved, never asserted. Every tool routes through
``mcp_core.require_strict_session_key`` — the gateway-injected caller block,
``KIROCREW_SESSION_KEY``, or the HMAC host-pid sidecar, and explicitly NOT the
lenient resolver's ``/proc`` ancestor walk, under which a subagent resolves to its
PARENT's identity and could report against its parent's item. The key that passed
the gate is the key sent on the wire; re-resolving at the request would check one
identity and act as another. No tool takes a session key, a conductor id, or an
item id from the worker side — the server derives all three from the caller's own
binding.
"""

from __future__ import annotations

import copy
import functools
import importlib.util
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlencode

# The authenticated loopback client to the gateway lives in ``mcp_core_parts``.
# Import it from there, not from the ``mcp_core`` facade: the facade loads the
# whole core server, about 460 more modules and 23 MB in every chat.
from kiro_crew import mcp_work_once, work_preview, work_verify
from kiro_crew.mcp_core_parts.gateway import _get, _post
from kiro_crew.mcp_core_parts.identity import _resolve_session_key, require_strict_session_key
from kiro_crew.mcp_shared import call_tool_with_logging, run_mcp_stdio_loop
from kiro_crew.platform import redact_via_context as redact
from kiro_crew.validation_parts.field_engine import clamp_report, validate_tool_args
from kiro_crew.validation_parts.opt_in_server_schemas import (
    MCP_WORK_SCHEMAS,
    WORK_REPORT_REMOTE_DISPATCH_SCHEMA,
)
from kiro_crew.validation_parts.text_sanitizer import sanitize_string
from kiro_crew.work_vocab import (
    ACCEPTANCE_SHAPES,
    WORK_ASK_LABEL_CHARS,
    WORK_ASK_MAX_OPTIONS,
    WORK_ASK_OUTCOME_CHARS,
    WORK_ASK_WHAT_CHARS,
    WORK_ASK_WHY_CHARS,
    WORK_CONDUCTOR_RETIRE_REASONS,
    worker_statuses,
)

logger = logging.getLogger(__name__)

SERVER_NAME = "kirocrew-work"
SERVER_VERSION = "1.0.0"

#: The worker half. Named as a tuple so the channel-agent block list and the
#: registration tests can enumerate the surface without parsing the definitions.
WORKER_TOOLS: tuple[str, ...] = ("work_brief", "work_report")

#: The conductor half. ``work_ask_record`` is its own tool so it stays out of every
#: agent's job tools: deferred, it costs no schema tokens until a conductor loads it.
CONDUCTOR_TOOLS: tuple[str, ...] = (
    "work_ledger_read",
    "work_ledger_rebuild",
    "work_ask_record",
    "work_ledger_record",
)

#: Read off the schema that ENFORCES it rather than spelled again here. The
#: ``work_report`` reply and the tool description both quote this number back to
#: the worker, and a local copy could drift from the cap actually applied.
SUMMARY_CAP: int = next(
    f.max_len for f in MCP_WORK_SCHEMAS["work_report"].fields if f.name == "summary"
)

#: The conductor's fixed check: goal-conductor's bundled ``accept_eval.py``,
#: IMPORTED and called in-process with typed arguments. It exists so a verify
#: cycle needs no ``execute_bash``, whose grant cannot be narrowed to one script.
#: It takes no command, path to run or shell string: only the ``accept_batch``
#: document (whose kinds build their own argv, and which refuses ``cmd``). It does
#: not touch the ledger.
CHECK_TOOLS: tuple[str, ...] = ("accept_eval",)

WORK_TOOLS: tuple[str, ...] = WORKER_TOOLS + CONDUCTOR_TOOLS + CHECK_TOOLS

_BRIEF_PATH = "/api/work-ledger/brief"
_REPORT_PATH = "/api/work-ledger/report"
_READ_PATH = "/api/work-ledger"
_RECORD_PATH = "/api/work-ledger/record"
_REBUILD_PATH = "/api/work-ledger/rebuild"
#: A code channel's conductor's ``accept_eval``, evaluated by the gateway.
_ACCEPT_EVAL_PATH = "/api/work-ledger/accept-eval"

#: The ``_READ_PATH`` GET's ceiling. ``_get``'s 10s default is sized for a
#: telemetry read, and this route does real work behind it: it waits on the board
#: lock the Crew board's build also takes, pulls remote items when remote dispatch
#: is on, and reads every shown item's event tail. The value is the write path's
#: (``_post``'s default), so a read is never given less than a ``work_ledger_record``
#: on the same board.
_LEDGER_READ_TIMEOUT_S = 30.0

#: The ledger read's refusals of the CALLER: this session owns no ledger, or is not
#: a session that can reach one. Only these mean a check tool was called from the
#: wrong session. Any other error is a read that did not complete (a timeout, an
#: unreachable gateway, ``ledger_unreadable``, ``cache_dirty``), and the caller may
#: well hold a ledger.
_LEDGER_GATE_CODES = frozenset(
    {
        "no_ledger",
        "unknown_session",
        "missing_session_key",
        "restricted_session",
        "channel_session",
        "internal_auth_required",
    }
)

#: Fields ``work_ledger_record`` forwards. The action selects which of them it
#: REQUIRES; a field an action has no use for is generally IGNORED rather than
#: refused, so a caller cannot infer from a 200 that every field it sent was read.
#: The store refuses only where a wrong field would change meaning — a ``round`` on
#: an action that does not carry one is ``invalid_value``, and a ``verdict`` or
#: ``state`` outside its vocabulary likewise — while a stray ``title`` on a
#: ``bind`` is simply dropped.
_RECORD_FIELDS: tuple[str, ...] = (
    "action",
    "item_id",
    "title",
    "acceptance",
    "worker_session_key",
    "decision",
    "verdict",
    "state",
    "goal",
    "round",
    "fails",
    "concurrency_cap",
    "new_goal",
    "reason",
    "pending_wake_at",
)

#: Fields ``work_ledger_read`` forwards as a query string. Same defence as
#: :data:`_RECORD_FIELDS`: a key that got past the schema never reaches the wire.
_READ_FIELDS: tuple[str, ...] = ("events", "item_id", "state", "since", "compact")

#: Fields ``work_ask_record`` forwards, as the record route's ``ask`` write.
_ASK_FIELDS: tuple[str, ...] = ("item_id", "what", "why", "options", "pick", "pick_why")

#: The most characters a ``work_ledger_read`` reply may be, measured on the text
#: the model receives (:func:`_render`). kiro-cli cuts a tool result at 100,000
#: chars and ``MAX_RESPONSE_LEN`` truncates at the same length; a cut tears the
#: JSON and loses whatever was serialized last, which on a board is the newest
#: item. The margin leaves room for the runtime's own framing.
_READ_BUDGET_CHARS = 90_000

#: An acceptance larger than this, serialized, is replaced by an elision marker
#: when a read is over budget. Real bars are a few hundred chars; one bloated bar
#: must not cost the read every OTHER row, so this runs before any row is dropped.
_ACCEPTANCE_CAP_CHARS = 4_000

_TRUNCATION_HINT = (
    "Over the read budget. Event tails were emptied, then oversized acceptances "
    "elided (accept_eval.py answers error for an elided bar; shrink it with an "
    "accept write), then rows dropped: closed items first, then open items "
    "oldest-created first. The newest open item is always kept. Re-read with "
    "item_id=<id> for one item, state=open, or compact=true."
)

_STAMP_FLOOR = datetime.min.replace(tzinfo=timezone.utc)


def _read_query(args: dict[str, Any]) -> dict[str, Any]:
    """The caller's read filters as query-string values (``compact`` as true/false)."""
    return {
        k: (str(v).lower() if isinstance(v, bool) else v)
        for k, v in args.items()
        if k in _READ_FIELDS and v is not None
    }


def _render(doc: Any) -> str:
    """*doc* as the model receives it.

    The same passes the reply goes through on its way out: redaction here, then
    ``build_tool_response``'s ``sanitize_string``. Applying the second here too is
    harmless (it is idempotent) and makes ``len(_render(doc))`` the delivered
    length, so the budget is measured on what egress actually emits.
    """
    return sanitize_string(redact(json.dumps(doc, indent=2, ensure_ascii=False)))


def _created(row: dict[str, Any]) -> datetime | None:
    """A row's ``created_at`` as an aware moment, or ``None``.

    The store writes local time with an offset, so text order is not time order
    across a DST change; this compares moments. Parsed here rather than through
    the store module, which this tool reaches only over the dashboard API.
    """
    try:
        moment = datetime.fromisoformat(str(row.get("created_at") or ""))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def _drop_rank(row: dict[str, Any]) -> tuple[bool, bool, datetime, str]:
    """Sort key, first-dropped first: closed rows, then open rows oldest-created.

    A ``created_at`` that will not parse ranks oldest rather than failing the read.
    """
    moment = _created(row)
    return (
        row.get("state") == "open",
        moment is not None,
        moment or _STAMP_FLOOR,
        str(row.get("item_id", "")),
    )


def fit_ledger(doc: dict[str, Any], budget: int = _READ_BUDGET_CHARS) -> str:
    """Render the ledger read under *budget* chars, always as valid JSON.

    Each stage runs only while the text is still over budget, and a trimmed reply
    says what went (``truncated``, ``dropped_events_for``,
    ``elided_acceptance_for``, ``omitted_items``):

    1. empty every event tail;
    2. elide each acceptance (row ``acceptance``, batch ``accept``) larger than
       :data:`_ACCEPTANCE_CAP_CHARS` -- before any row goes, so one oversized bar
       cannot evict its siblings;
    3. drop rows in :func:`_drop_rank` order -- closed first, then open
       oldest-created -- each with its batch entry, keeping the last one, so the
       newest open item survives;

    and when even that does not fit, one minimal envelope that names the ids.
    """
    text = _render(doc)
    if len(text) <= budget:
        return text
    rows: list[dict[str, Any]] = [r for r in doc.get("items") or [] if isinstance(r, dict)]
    batch_doc = doc.get("accept_batch")
    batch: list[dict[str, Any]] = (
        [e for e in batch_doc["items"] if isinstance(e, dict)]
        if isinstance(batch_doc, dict) and isinstance(batch_doc.get("items"), list)
        else []
    )
    all_ids = [str(r.get("item_id", "")) for r in rows]
    all_ids += [str(e.get("id", "")) for e in batch if str(e.get("id", "")) not in all_ids]
    doc["truncated"] = True
    doc["truncation_hint"] = _TRUNCATION_HINT

    # 1. Event tails.
    emptied = [str(r.get("item_id", "")) for r in rows if r.get("events")]
    for row in rows:
        if row.get("events"):
            row["events"] = []
    if emptied:
        doc["dropped_events_for"] = emptied
    text = _render(doc)
    if len(text) <= budget:
        return text

    # 2. Oversized acceptances, before any row is dropped.
    elided: list[str] = []
    for holder, field, id_key in [(r, "acceptance", "item_id") for r in rows] + [
        (e, "accept", "id") for e in batch
    ]:
        chars = len(json.dumps(holder.get(field), ensure_ascii=False))
        if chars > _ACCEPTANCE_CAP_CHARS:
            holder[field] = {
                "elided": True,
                "chars": chars,
                "reason": "acceptance exceeds the read budget; shrink it with an accept write",
            }
            if str(holder.get(id_key, "")) not in elided:
                elided.append(str(holder.get(id_key, "")))
    if elided:
        doc["elided_acceptance_for"] = elided
        text = _render(doc)
        if len(text) <= budget:
            return text

    # 3. Rows, with their batch entries. Batch entries for ids not among the rows
    #    (a filtered read keeps the whole board's batch) go first.
    row_ids = {str(r.get("item_id", "")) for r in rows}
    victims = [str(e.get("id", "")) for e in batch if str(e.get("id", "")) not in row_ids]
    victims += [str(r.get("item_id", "")) for r in sorted(rows, key=_drop_rank)][:-1]

    def _drop(count: int) -> str:
        # Render with the first ``count`` victims dropped. Fewer rows never
        # renders larger, so the smallest fitting count is found by bisection:
        # O(log n) renders instead of one per dropped row.
        gone = set(victims[:count])
        doc["items"] = [r for r in rows if str(r.get("item_id", "")) not in gone]
        if isinstance(batch_doc, dict) and batch:
            batch_doc["items"] = [e for e in batch if str(e.get("id", "")) not in gone]
        doc["omitted_items"] = victims[:count]
        return _render(doc)

    if victims and len(fitted := _drop(len(victims))) <= budget:
        low, high = 1, len(victims)
        while low < high:
            mid = (low + high) // 2
            if len(_drop(mid)) <= budget:
                high = mid
            else:
                low = mid + 1
        return fitted if low == len(victims) else _drop(low)

    # Nothing left to trim that fits: a minimal envelope, ids as many as fit.
    ids = all_ids
    while True:
        envelope = {
            "truncated": True,
            "unfittable": True,
            "item_count": len(all_ids),
            "omitted_items": ids,
            "truncation_hint": (
                "The ledger cannot be shown under the read budget even trimmed. "
                "Read one item with item_id=<id>, or compact=true."
            ),
        }
        text = _render(envelope)
        if len(text) <= budget or not ids:
            return text
        ids = ids[: len(ids) // 2]


#: The private spelling this function carried while the tool layer was its only
#: caller. Kept as an alias rather than as a second implementation: the work-ledger
#: wake builds the same document and has to fit it the same way, and a reader of
#: either name must land on one set of rules. The two are the same object, so a test
#: that patches a collaborator of this module still reaches the live one.
_fit_ledger = fit_ledger


#: What ``work_report``'s description says about ``reply`` while
#: ``work_ledger.remote_dispatch`` is on. With it off the description is unchanged.
_REPLY_WAKES = "'blocked', 'question', 'reply' and 'done' wake it"
_REPLY_SENTENCE = (
    " 'reply' answers a follow-up the conductor sent you: it wakes the conductor, "
    "needs no evidence and claims nothing finished."
)


def _tool_definitions(remote_dispatch: bool = False) -> list[dict[str, Any]]:
    """The tool surface this server advertises.

    *remote_dispatch* is ``work_ledger.remote_dispatch``: on, ``work_report`` also
    offers ``reply``; off (the default), every definition is the one from before it.
    """
    tools = _base_tool_definitions()
    if remote_dispatch:
        report = next(t for t in tools if t["name"] == "work_report")
        status = report["inputSchema"]["properties"]["status"]
        status["enum"] = list(worker_statuses(True))
        status["description"] = "Where the work stands, in one of five values."
        report["description"] = (
            report["description"]
            .replace("'blocked', 'question' and 'done' wake it", _REPLY_WAKES, 1)
            .replace(" Write facts and pointers", _REPLY_SENTENCE + " Write facts and pointers", 1)
        )
    return tools


def _base_tool_definitions() -> list[dict[str, Any]]:
    """The tool surface with the remote-dispatch preview off."""
    return _ledger_tool_definitions() + copy.deepcopy(_CHECK_TOOL_DEFINITIONS)


def _ledger_tool_definitions() -> list[dict[str, Any]]:
    """The worker and conductor ledger tools."""
    return [
        {
            "name": "work_brief",
            "description": (
                "Read the ONE work item this session was dispatched for: its title, its "
                "acceptance condition, the round it belongs to, the conductor's latest "
                "decision, your own last reported status, and your session_key. Call it "
                "before starting work and treat title + acceptance as the definition of "
                "done. Takes no arguments — which item you are bound to is resolved from "
                "your own session, not supplied. It does not return the conductor's goal "
                "or any sibling item: you have neither. Answers 'not_bound' when no item "
                "is bound to this session: the message you were given is then your whole "
                "task."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "work_report",
            "description": (
                "Report your status against your own work item, as data the conductor "
                "reads without interpreting it. Call it at each real milestone rather "
                "than on a timer. 'progress' is informational; 'blocked' means an "
                "external dependency stopped the work; 'question' means the conductor's "
                "own decision is needed (the two differ by who must act). THIS IS THE "
                "ONLY THING THAT WAKES YOUR CONDUCTOR: 'blocked', 'question' and 'done' "
                "wake it, 'progress' does not, and a turn that ends without a report "
                "wakes nobody — so before you stop, say why you stopped. A pause on "
                "something outside your conductor (CI, a time, another PR, a person) is "
                "a 'progress' report: it records where you stopped and spends your "
                "conductor no turn. When that pause lasts "
                "until a known time, set wake_at to it: the item is not flagged stale "
                "before then; a wait longer than a day is a 'blocked' report. A finished "
                "step whose next step is your conductor's own command is a 'done' report "
                "naming what the step produced in artifacts; report 'progress' again "
                "when the next step arrives. On 'blocked' "
                "or 'question', set reason when only a person can move it: 'approval' "
                "when a tool approval timed out or is waiting, 'needs_human' only for "
                "an ask case (a)-(e) in your CRITICAL RULES; leave "
                "it unset for a build or service. A choice you can recommend is "
                "'question' without needs_human, naming your recommendation and why. A "
                "ledger whose open items all wait on a person holds the conductor's "
                "patrol until something changes. 'done' claims "
                "the acceptance condition is met — put the evidence in artifacts and any "
                "pull-request number in pr. A 'done' with neither is refused "
                "done_without_evidence; a check that could not run is still recorded "
                "as an artifact that says so. A 'done' is a claim the conductor verifies, "
                "never an acceptance: nothing here can write a verdict. Write facts and "
                "pointers to what you produced, not requests. Send this call alone, in "
                "a step after the calls that prove what it reports have returned. "
                "Which item this lands on "
                "is resolved from your own session — there is no item parameter."
                " The whole report must fit one 64 KB crew-log line as JSON (a non-ASCII "
                "character can cost twelve bytes) or it is refused work_entry_too_large; "
                "keep it to what a reader needs. An item whose committed acceptance is "
                "itself wider than a line is refused work_item_too_large: no shorter "
                "report cures it, only the conductor's accept."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "enum": list(worker_statuses(False)),
                        "description": "Where the work stands, in one of four values.",
                    },
                    "summary": {
                        "type": "string",
                        "description": (
                            "Your own account of where the work is, <= 500 chars. Facts "
                            "and artifact pointers. A longer one is accepted and cut to "
                            "the cap, not refused: the stored value and the reply both "
                            "say how much was dropped, so write it to fit."
                        ),
                    },
                    "artifacts": {
                        "type": "object",
                        "description": (
                            "String->string pointers to what you produced (pr, commit, "
                            "branch, paths). <= 16 keys, key <= 64, value <= 512."
                        ),
                    },
                    "pr": {
                        "type": "integer",
                        "description": (
                            "A pull-request number you produced. A CLAIM only: the "
                            "conductor promotes it into the acceptance bar explicitly, "
                            "so naming a number does not move your own bar."
                        ),
                    },
                    "reason": {
                        "type": "string",
                        "enum": ["approval", "needs_human"],
                        "description": (
                            "On 'blocked' or 'question': the person this waits on. Refused "
                            "with 'progress' or 'done'. Each report replaces it."
                        ),
                    },
                    "wake_at": {
                        "type": "string",
                        "description": (
                            "On 'progress': when you will resume, an ISO-8601 time with a "
                            "zone, ahead of now by at most 24 hours. Refused with any other "
                            "status. Each report replaces it."
                        ),
                    },
                    "discussion": {
                        "type": "object",
                        "description": (
                            "Only when hosting a discussion: its whole state for the "
                            "Board; fields and caps in docs/work-ledger.md."
                        ),
                    },
                },
                "required": ["status", "summary"],
            },
        },
        {
            "name": "work_ledger_read",
            "description": (
                "Read the work ledger this conductor session owns: the conductor "
                "record, every item with all its fields, each item's derived 'orphaned', "
                "'stale', 'acceptance_concrete', 'unpatrolled', 'pending_overdue' and "
                "'report_undelivered' flags, the newest events per item, and "
                "a ready-to-pipe 'accept_batch' document for the goal-conductor skill's "
                "accept_eval.py. The ledger is your own. With no arguments that is the "
                "whole board, each item with its last 20 events; every argument NARROWS "
                "it. compact=true is the cheap patrol read: per item only item_id, title, "
                "state, created_at, status, reason, summary, decision, verdict, pr, worker_session_key, "
                "last_report_at and the six flags — no events, acceptance or "
                "accept_batch. item_id=<id> reads one item in full; state= and since= "
                "select rows (accept_batch is always the whole board); events=<n> "
                "shortens the tails. A reply over the tool-result budget is trimmed to "
                "valid JSON with truncated=true: event tails emptied, then oversized "
                "acceptances elided, then rows dropped (closed first, then open "
                "oldest-created; the newest open item is kept), each step named in "
                "dropped_events_for / elided_acceptance_for / omitted_items. accept_batch "
                "is built from each item's acceptance ALONE and deliberately ignores a "
                "worker's claimed pr, so a worker cannot point your bar at someone else's "
                "green pull request. It also leaves out every terminal item, and any "
                "item whose bar is not concrete yet — an unknown kind, or a placeholder ('TBD', blank) or wrong type in a "
                "field the evaluator reads for that kind, such as a pr_checks pr that is "
                "not a positive integer — because accept_eval.py can only answer 'error' "
                "to those; a placeholder in a field it never reads costs an item nothing. "
                "For an open item, its 'acceptance_concrete' flag is why it is missing, and an "
                "'accept' write puts it back. Each entry carries that item's status so you can "
                "apply your own 'done only' filter without a second lookup; the batch is "
                "not filtered for you. An item is stale only when it has gone quiet AND "
                "its session is not running AND its last report still left the move with "
                "the worker, so a worker in a long build is never flagged and neither is "
                "a 'done' item waiting on you — though a 'done' item you ruled "
                "verdict=fail on and left open counts again, since that hands the retry "
                "back to the worker. A worker session that has closed after at least one "
                "report counts as quiet at once, without waiting out the window. "
                "An item is pending_overdue once its acceptance has read 'pending' for "
                "24 hours on end (never for a human_approval bar): the first time, write "
                "its bar again with action=accept, which starts a fresh run, and say so; "
                "the second time, close it abandoned. report_undelivered is {tool, at} while the worker's "
                "last work_report or work_brief call failed before reaching the ledger "
                "(the harness could not deliver it) and no work tool call has got through since: the "
                "worker tried to report, so check its session_status and pull request "
                "and tell the person it couldn't send its report, rather than calling it "
                "stalled. Answers 'no_ledger' when this session owns "
                "none yet."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "events": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 20,
                        "description": "Newest events per item (default and max 20).",
                    },
                    "item_id": {
                        "type": "string",
                        "description": "Return only this item (it_<8 hex>).",
                    },
                    "state": {
                        "type": "string",
                        "enum": ["open", "accepted", "rejected", "abandoned"],
                        "description": "Return only items in this state.",
                    },
                    "since": {
                        "type": "string",
                        "description": (
                            "ISO-8601 stamp; only items created, reported on or closed "
                            "at or after it."
                        ),
                    },
                    "compact": {
                        "type": "boolean",
                        "description": (
                            "Status columns and the orphaned / stale / "
                            "acceptance_concrete / unpatrolled / pending_overdue / "
                            "report_undelivered flags "
                            "only — no events, acceptance or accept_batch."
                        ),
                    },
                },
            },
        },
        {
            "name": "work_ledger_rebuild",
            "description": (
                "Rebuild the work ledger this conductor session owns from the crew log: "
                "every accepted write was recorded there, so the ledger files are a cache "
                "of that record. Rewrites the conductor record, every item and its events "
                "from the crew log and removes any item file the record does not know. Use "
                "it when the ledger reads as damaged or missing. Takes no arguments -- the "
                "ledger is your own. Refuses when the crew log is off."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "work_ask_record",
            "description": (
                "Record, in the same turn you relay an item's question to the person, "
                "what the item needs from them (what), why only they can move it (why), "
                "each option with what choosing it leads to (options, the same labels "
                "as your [OPTIONS:] row), and the label you recommend with its reason "
                "(pick, pick_why). The person's welcome shows it as written; a later "
                "write replaces it, and decide or close clears it. Caps refuse rather "
                "than truncate, naming the field."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "item_id": {"type": "string", "description": "The item's it_<8 hex> id."},
                    "what": {"type": "string", "maxLength": WORK_ASK_WHAT_CHARS},
                    "why": {"type": "string", "maxLength": WORK_ASK_WHY_CHARS},
                    "options": {
                        "type": "array",
                        "maxItems": WORK_ASK_MAX_OPTIONS,
                        "items": {
                            "type": "object",
                            "properties": {
                                "label": {"type": "string", "maxLength": WORK_ASK_LABEL_CHARS},
                                "outcome": {
                                    "type": "string",
                                    "maxLength": WORK_ASK_OUTCOME_CHARS,
                                },
                            },
                            "required": ["label"],
                        },
                    },
                    "pick": {"type": "string", "maxLength": WORK_ASK_LABEL_CHARS},
                    "pick_why": {"type": "string", "maxLength": WORK_ASK_OUTCOME_CHARS},
                },
                "required": ["item_id", "what", "why", "options"],
            },
        },
        {
            "name": "work_ledger_record",
            "description": (
                "Write one conductor-owned field set on your own ledger. Send this call "
                "alone, in a step after the calls that prove what it records have "
                "returned. One action per "
                "call, because the field sets are disjoint: 'goal' sets the goal and "
                "round (and opens the ledger); 'create' mints an item from title + "
                "acceptance; 'bind' attaches a worker session key to an item — do this "
                "BEFORE seeding that session, so the worker never starts unbound. A "
                "session holds one OPEN item at a time: binding a session whose item is "
                "still open is refused worker_already_dispatched, while a session whose "
                "items are all closed can be bound to a new one, and its work_brief and "
                "work_report then resolve to that new item. When "
                "your session has no active loop (none, or one the system stopped), a "
                "bind also arms a default work-ledger patrol on it; a loop a person "
                "stopped is kept. The reply always ends 'patrol=<armed|existing|"
                "refused|unsupported> (<reason>)', plus what to do when none runs; your "
                "own monitor_start replaces that default; "
                "'decide' records what you decided and why (the one field a worker reads "
                "as an instruction); 'verdict' records accept_eval's verdict and the "
                "fail count; 'accept' promotes a worker's claimed pr into the item's "
                "acceptance once you have checked it; 'close' stamps a terminal state, "
                "and when the item's worker session is still open the reply warns that "
                "its report channel is now cut (bind a new item to it to restore it). "
                "A close that carries verdict records it first, then closes: settle "
                "a pass with action=close state=accepted verdict=pass. If the verdict "
                "write is refused the item stays open. 'retire' frees your crew-bound item "
                "for another crew; owner-sent turns only. "
                "Caps refuse rather than truncate, naming the field. A write that does "
                "not fit one 64 KB crew-log line as JSON (non-ASCII counts up to twelve "
                "bytes) is refused work_entry_too_large. An older item whose acceptance "
                "is wider than a line is refused work_item_too_large until an accept "
                "with a smaller acceptance records it whole."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "create",
                            "bind",
                            "decide",
                            "verdict",
                            "close",
                            "goal",
                            "accept",
                            "retire",
                        ],
                        "description": "Which write to perform.",
                    },
                    "item_id": {
                        "type": "string",
                        "description": (
                            "The server-minted it_<8 hex> id from a create, for every "
                            "action but create and goal."
                        ),
                    },
                    "title": {
                        "type": "string",
                        "description": "create: what the item is, <= 200 chars.",
                    },
                    "acceptance": {
                        "type": "object",
                        "description": (
                            "create / accept: the condition object accept_eval judges, "
                            "stored verbatim. " + ACCEPTANCE_SHAPES
                        ),
                    },
                    "worker_session_key": {
                        "type": "string",
                        "description": "bind: the worker session's key from session_create.",
                    },
                    "decision": {
                        "type": "string",
                        "description": (
                            "decide / close: what you decided and why, <= 2000 chars. The "
                            "worker reads this as an instruction."
                        ),
                    },
                    "verdict": {
                        "type": "string",
                        "enum": ["pass", "fail", "pending", "refused", "error"],
                        "description": ("verdict, or close: accept_eval's own five-value answer."),
                    },
                    "state": {
                        "type": "string",
                        "enum": ["accepted", "rejected", "abandoned"],
                        "description": (
                            "close: the terminal disposition; accepted needs a pass "
                            "verdict recorded first."
                        ),
                    },
                    "goal": {
                        "type": "string",
                        "description": "goal: the goal this ledger serves, <= 2000 chars.",
                    },
                    "round": {
                        "type": "integer",
                        "description": "goal / decide / create: the patrol round counter.",
                    },
                    "fails": {
                        "type": "integer",
                        "description": (
                            "verdict, or a close with verdict: acceptance attempts "
                            "that came back fail."
                        ),
                    },
                    "concurrency_cap": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 32,
                        "description": (
                            "goal: a bound the user set on how many items this goal "
                            "may hold open at once; default 32, the store's own bound. "
                            "A create past it is refused goal_concurrency_cap_reached: "
                            "wait for an item to land, never ask to raise it."
                        ),
                    },
                    "new_goal": {
                        "type": "boolean",
                        "description": (
                            "goal: true only when the user gave a NEW goal; starts its "
                            "item count again. Needs `goal`. Rewording keeps the count."
                        ),
                    },
                    "reason": {"type": "string", "enum": list(WORK_CONDUCTOR_RETIRE_REASONS)},
                    "pending_wake_at": {
                        "type": "string",
                        "description": (
                            "verdict=pending only: when to recheck, an ISO-8601 time with "
                            "a zone, in the future and at most 24 hours ahead. Your patrol "
                            "wakes you once at its first tick at or after it while the item "
                            "is still done and pending. Every verdict replaces it."
                        ),
                    },
                },
                "required": ["action"],
            },
        },
    ]


#: The fixed check's definition, appended after the ledger tools.
_CHECK_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "accept_eval",
        "description": (
            "Run the goal-conductor acceptance evaluator (scripts/accept_eval.py) and "
            "return its results JSON: one {id, verdict, evidence} per item, verdict "
            "pass|fail|pending|refused|error. Call it with NO arguments to check "
            "every item on your own ledger whose worker reported done, or with "
            "item_id for one of them: it reads each bar itself, so you need no "
            "work_ledger_read first and copy no document. An item that is not "
            "done is never evaluated. A done item it cannot judge is listed under "
            "'skipped' with the reason. Each answer read from the ledger also "
            "carries what that read would show: 'reported' (the worker's own "
            "summary and claimed pr, a claim, never the bar), 'fails' so far, "
            "'worker_session_key', 'pending_overdue' with your 'decision' when "
            "set, and the stored 'acceptance' of an overdue item or of a bar that is "
            "not concrete. To evaluate a document of your own instead, pass "
            "accept_batch entries as items, after keeping only the entries whose "
            "status is done. Same "
            "kinds and refusals as the script: pr_checks, pr_merged, file, "
            "human_approval, edition_check, git_commit; a 'cmd' kind is refused. No argument "
            "names a command or a path to run. Read-only: settle a pass with "
            "work_ledger_record action=close state=accepted verdict=pass, and record "
            "any other answer with action=verdict, in a later step."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "maxItems": 256,
                    "items": {"type": "object"},
                    "description": (
                        "Only to evaluate a document of your own: accept_batch "
                        'items, [{"id": "it_...", "accept": '
                        '{"kind": "pr_checks", "pr": 123, "repo": "owner/name"}, '
                        '"status": "done"}].'
                    ),
                },
                "item_id": {
                    "type": "string",
                    "description": ("Without items: check only this ledger item (it_<8 hex>)."),
                },
            },
        },
    },
]


@functools.lru_cache(maxsize=None)
def _skill_script(name: str) -> ModuleType:
    """Import one of goal-conductor's bundled scripts from the PACKAGED skill.

    Loaded by file location because the skill directory is not a package, and from
    the install's own ``builtin_skills`` tree (never a user skills root), so the
    code run is the code shipped. No ``__pycache__`` is left beside it.
    """
    from kiro_crew.skills import _BUILTIN_SKILLS_DIR

    path = Path(_BUILTIN_SKILLS_DIR) / "goal-conductor" / "scripts" / f"{name}.py"
    # Not under ``kiro_crew.``: the script is a stdlib-only skill file, not
    # package code, and coverage's ``--cov=kiro_crew`` matches by module name.
    spec = importlib.util.spec_from_file_location(f"_goal_conductor_{name}", path)
    if spec is None or spec.loader is None:  # pragma: no cover - a broken install
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


#: The acceptance kinds whose spec names a local path, and that path's field.
_SCREENED_PATH_FIELDS: dict[str, str] = {"file": "path", "git_commit": "repo"}


def _screen_file_item(item: Any) -> tuple[Any, dict[str, str] | None]:
    """An item with its local path screened, or the ``refused`` result in its place.

    The evaluator stats a ``file`` path, and runs ``git -C`` on a ``git_commit``
    repo, as given. Run as an auto-approved tool, nobody reads that path first,
    so it goes through the same screen the dashboard's file I/O uses before
    anything probes it: a sensitive path or an untrusted UNC share (whose probe
    would open an SMB connection on Windows) is refused, and the evaluator reads
    only the canonical path. A relative ``git_commit`` repo is left as given,
    for the evaluator's own refusal.
    """
    accept = item.get("accept") if isinstance(item, dict) else None
    if not isinstance(accept, dict):
        return item, None
    kind = accept.get("kind")
    # A non-string kind (a list, say) is unhashable; it is the evaluator's own
    # per-item error, and must not abort the batch here.
    field = _SCREENED_PATH_FIELDS.get(kind) if isinstance(kind, str) else None
    if field is None:
        return item, None
    path = accept.get(field)
    if not isinstance(path, str) or not path:
        return item, None  # the evaluator's own "needs a path" error
    # The evaluator's own test, so every repo it would run on is screened here.
    if field == "repo" and not os.path.isabs(path):
        return item, None
    from kiro_crew import hooks

    canonical = hooks.validate_file_path(path)
    if canonical is None:
        refused = {
            "id": str(item.get("id", "")),
            "verdict": "refused",
            "evidence": "this path is not one the evaluator may check (a sensitive "
            "path or an untrusted network share); name a path in the workspace",
        }
        return None, refused
    return {**item, "accept": {**accept, field: canonical}}, None


_ANSWERS_HINT = (
    "Over the reply budget. Stored acceptances were left out first, then every "
    "other field carried beside an answer, then the last results, whose ids are "
    "under 'omitted'. Every answer still here is complete. Read one item's row "
    "with work_ledger_read item_id=<id>; check an omitted item with accept_eval "
    "item_id=<id>."
)


def _fit_answers(document: dict[str, Any], budget: int = _READ_BUDGET_CHARS) -> str:
    """Render a ledger-fed evaluator reply under *budget* chars, as valid JSON.

    What rides beside an answer comes from the ledger, where a stored bar can be
    tens of thousands of characters and a board can hold hundreds of items, so the
    reply is fitted the way :func:`fit_ledger` fits a read: a cut by the transport
    would tear the JSON and lose the last items' answers. An answer that stays
    keeps its own ``id``, ``verdict``, ``evidence`` and ``why`` whole. While the
    text is over budget, and saying so in the reply (``truncated``,
    ``truncation_hint``):

    1. every stored ``acceptance`` goes (``elided_acceptance_for`` names the items);
    2. every other row fact goes (``row_facts_omitted``);
    3. results go from the end, their ids listed under ``omitted``, so the caller
       can ask for each by ``item_id``. Skip reasons stay: at the store's item cap
       they are a fraction of the budget.
    """
    text = _render(document)
    if len(text) <= budget:
        return text
    answers = [*document["results"], *document.get("skipped", [])]
    document["truncated"] = True
    document["truncation_hint"] = _ANSWERS_HINT
    elided = [str(answer.get("id")) for answer in answers if "acceptance" in answer]
    for answer in answers:
        answer.pop("acceptance", None)
    if elided:
        document["elided_acceptance_for"] = elided
        text = _render(document)
        if len(text) <= budget:
            return text
    for answer in answers:
        for key in work_verify.ROW_FACT_KEYS:
            answer.pop(key, None)
    document["row_facts_omitted"] = True
    text = _render(document)
    if len(text) <= budget:
        return text
    results = document["results"]

    def _keep(count: int) -> str:
        document["results"] = results[:count]
        document["omitted"] = [str(result.get("id")) for result in results[count:]]
        return _render(document)

    # Fewer results never render larger, so the most that fit is found by bisection.
    kept, upper = 0, len(results)
    while kept < upper:
        middle = (kept + upper + 1) // 2
        if len(_keep(middle)) <= budget:
            kept = middle
        else:
            upper = middle - 1
    return _keep(kept)


def _accept_eval(args: dict[str, Any], board: dict[str, Any] | None = None) -> str:
    """Evaluate ``args["items"]``, or with none the ``done`` items of *board*.

    *board* is the caller's own full ledger read. Which of its items are evaluated
    is :func:`kiro_crew.work_verify.select_done`'s rule, and the ones it leaves out
    ride back under ``skipped`` beside the evaluator's ``results``. Each answer about
    a board item also carries :func:`kiro_crew.work_verify.row_facts` for it, so a
    caller that made no read of its own still sees what the worker reported, and
    that reply is fitted to the read budget (:func:`_fit_answers`).
    """
    skipped: list[dict[str, Any]] = []
    if board is None:
        items = args["items"]
    else:
        items, skipped = work_verify.select_done(board, args.get("item_id"))
    screened = [_screen_file_item(item) for item in items]
    document, code = _skill_script("accept_eval").evaluate_document(
        {"items": [item for item, refused in screened if refused is None]}
    )
    if code == 0:
        evaluated = iter(document["results"])
        document = {
            "results": [
                refused if refused is not None else next(evaluated) for _, refused in screened
            ]
        }
        if skipped:
            document["skipped"] = skipped
        if board is not None:
            facts = work_verify.row_facts(board)
            for answer in (*document["results"], *skipped):
                answer.update(facts.get(str(answer.get("id")), {}))
            return _fit_answers(document)
    # Evidence quotes gh / edition output, so it is redacted like every reply here.
    return redact(json.dumps(document, indent=2, ensure_ascii=False))


def _list_tools() -> list[dict[str, Any]]:
    """The tool surface, unconditionally.

    Reaching this process at all means an agent spec referenced this server, so
    the assignment already happened. What a caller may DO with a tool is decided
    by what it resolves to at call time, not by hiding half the list: a
    second-level conductor legitimately reaches all five, and a list that varied
    by identity would make a worker's missing conductor tools look like a broken
    install rather than a refusal it can read.
    """
    return _tool_definitions(work_preview.remote_dispatch())


def _validate_args(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Validate tool arguments against schema. Returns cleaned args.

    ``work_report`` admits ``reply`` only while ``work_ledger.remote_dispatch`` is on;
    the gateway route and the store decide the same way on their own read.
    """
    schema = MCP_WORK_SCHEMAS.get(name)
    if name == "work_report" and work_preview.remote_dispatch():
        schema = WORK_REPORT_REMOTE_DISPATCH_SCHEMA
    if schema:
        return validate_tool_args(args, schema)
    return args


def _strict_caller() -> tuple[str, str]:
    """Resolve the calling session strictly, refusing PID-walked identities.

    Returns ``(key, "")`` or ``("", error)``. The lenient resolver walks ``/proc``
    ancestors and a spawned subagent lives under its parent slot's process tree,
    so the walk would hand a subagent its parent's identity — letting it read the
    parent's brief or report against the parent's item. Both halves of this server
    send THIS key rather than resolving their own, so the identity that passed the
    gate is the identity on the wire.
    """
    return require_strict_session_key(
        "Error: this session's identity could not be verified strictly, so the work "
        "ledger is not reachable from here. A subagent inherits no session identity "
        "of its own — call the work tools from the dispatched session itself.",
        server=SERVER_NAME,
    )


def _call_tool_inner(name: str, args: dict[str, Any]) -> str:
    """Dispatch one validated tool call."""
    if name not in WORK_TOOLS:
        return f"Error: unknown tool '{name}'"

    caller_key, strict_err = _strict_caller()
    if not caller_key:
        return strict_err

    if name in CHECK_TOOLS:
        # Auto-approved, so the channel block (matched on a permission prompt)
        # never runs for them. Admission is the gateway's ledger gate instead: the
        # channel, restricted-session and unknown-session refusals every ledger
        # route applies. A caller with no ledger has no batch to evaluate.
        #
        # With no document the same read is taken whole: it is also where the bars
        # come from, so the caller's own ledger gate admits the call and feeds it.
        from_ledger = name == "accept_eval" and args.get("items") is None
        if from_ledger:
            resp = _get(_READ_PATH, session_key=caller_key, timeout=_LEDGER_READ_TIMEOUT_S)
        else:
            resp = _get(
                f"{_READ_PATH}?compact=true",
                session_key=caller_key,
                timeout=_LEDGER_READ_TIMEOUT_S,
            )
        if resp.get("error"):
            if resp.get("code") not in _LEDGER_GATE_CODES:
                return _refusal("could not read your work ledger", resp)
            return _refusal(f"{name} runs only for a session that holds a work ledger", resp)

    if name == "accept_eval":
        if args.get("items") is not None and args.get("item_id") is not None:
            return (
                "Error: item_id picks one item of your own ledger; leave it out when "
                "you pass a document as items [invalid_value, field=item_id]"
            )
        if from_ledger and resp.get("published_fields_only"):
            # A code channel's conductor reads published fields only (a derived
            # state, no status and no bars), so its own read has nothing to
            # evaluate. The gateway evaluates the stored bars and answers verdicts.
            # It runs each done item's checks in turn (up to three subprocesses: a
            # pr_checks bar reads the PR head around its check, and a pending draft
            # adds a probe in place of the second read; each is bounded by the
            # evaluator's own timeout), so the read waits for them all.
            # shortcut: capped at an hour; a board that needs longer is evaluated by
            # item_id, one item per call.
            rows = resp.get("items") or []
            done = sum(1 for row in rows if isinstance(row, dict) and row.get("state") == "done")
            if args.get("item_id") is not None:
                done = 1
            per_item = 3 * _skill_script("accept_eval").TIMEOUT_SECS
            wait = min(3600, 30 + per_item * max(done, 1))
            if args.get("item_id") is not None:
                one = urlencode({"item_id": args["item_id"]})
                resp = _get(f"{_ACCEPT_EVAL_PATH}?{one}", session_key=caller_key, timeout=wait)
            else:
                resp = _get(_ACCEPT_EVAL_PATH, session_key=caller_key, timeout=wait)
            if resp.get("error"):
                return _refusal("could not evaluate your work ledger", resp)
            return _render(resp)
        return _accept_eval(args, resp if from_ledger else None)

    if name == "work_brief":
        resp = _get(_BRIEF_PATH, session_key=caller_key)
        if resp.get("error"):
            return _refusal("could not read your work brief", resp)
        brief = resp.get("brief") or {}
        # Redacted on the way OUT as well as in: the brief carries the conductor's
        # own `decision` prose and this worker's last summary, and a resume reads
        # both back into context.
        return redact(json.dumps(brief, indent=2, ensure_ascii=False))

    if name == "work_report":
        payload = {
            k: v
            for k, v in args.items()
            if k in ("status", "summary", "artifacts", "pr", "reason", "wake_at", "discussion")
        }
        sent = mcp_work_once.post_once(
            lambda body, wait: _post(_REPORT_PATH, body, session_key=caller_key, timeout=wait),
            payload,
            mcp_work_once.call_deadline(),
        )
        resp = sent.resp
        if resp.get("error"):
            return _write_refusal(
                "could not record your report",
                resp,
                "Your report",
                "read work_brief, and send it again only if its status and summary "
                "are not this report's",
                tries=sent.tries,
            )
        # A summary over the cap is clamped rather than refused, so the only place
        # the worker can learn its text was cut is this reply: the success frame
        # carries no summary to read it off. Reported here with both lengths so
        # the next report can be written to fit instead of discovering the cap
        # again. The stored value carries the same note for the conductor.
        clamped = clamp_report(str(payload.get("summary") or ""))
        note = ""
        if clamped:
            before, kept = clamped
            note = (
                f" Your summary was {before} chars, over the {SUMMARY_CAP} cap: "
                f"the first {kept} were stored and the rest dropped. "
                f"The stored summary says so too. Keep the next one shorter."
            )
        return (
            f"Recorded. status={resp.get('status') or '(unset)'} "
            f"item={resp.get('item_id') or '(unknown)'}{note}{_double_note(sent)}"
        )

    if name == "work_ledger_read":
        # Each call names the path on the module constant directly so the call-site
        # auth guard can resolve it; a bound variable would hide it.
        query = _read_query(args)
        if query:
            resp = _get(
                f"{_READ_PATH}?{urlencode(query)}",
                session_key=caller_key,
                timeout=_LEDGER_READ_TIMEOUT_S,
            )
        else:
            resp = _get(_READ_PATH, session_key=caller_key, timeout=_LEDGER_READ_TIMEOUT_S)
        if resp.get("error"):
            return _refusal("could not read your work ledger", resp)
        # The ledger holds worker-authored prose written from untrusted work, and a
        # patrol cycle re-reads it into context every round: redacted, and fitted
        # under the runtime's tool-result cut so a cut never tears the JSON.
        return fit_ledger(resp)

    if name == "work_ledger_rebuild":
        resp = _post(_REBUILD_PATH, {}, session_key=caller_key)
        if resp.get("error"):
            return _write_refusal(
                "could not rebuild the work ledger",
                resp,
                "The rebuild",
                "read work_ledger_read before you run it again",
            )
        return (
            f"Rebuilt the work ledger from the crew log. items={resp.get('items', 0)} "
            f"events={resp.get('events', 0)} removed={resp.get('removed', 0)}"
        )

    if name == "work_ask_record":
        # The record route's own ``ask`` write, sent as the caller: the store
        # stamps ``written_at`` and checks every cap and that ``pick`` is a label.
        payload = {"action": "ask", **{k: v for k, v in args.items() if k in _ASK_FIELDS}}
        sent = mcp_work_once.post_once(
            lambda body, wait: _post(_RECORD_PATH, body, session_key=caller_key, timeout=wait),
            payload,
            mcp_work_once.call_deadline(),
        )
        resp = sent.resp
        if resp.get("error"):
            return _write_refusal(
                "could not record the ask",
                resp,
                "The ask",
                f"read {_item_read(payload.get('item_id'))}, and record it again only "
                "if the item's ask is not this one",
                tries=sent.tries,
            )
        item = resp.get("item") or {}
        return (
            f"Recorded ask. item={item.get('item_id') or '(unknown)'} "
            f"state={item.get('state') or '(unset)'}{_double_note(sent)}"
        )

    if name == "work_ledger_record":
        payload = {k: v for k, v in args.items() if k in _RECORD_FIELDS}
        if payload.get("action") == "close" and payload.get("verdict") is not None:
            # A close that carries the evaluator's answer is the two writes the
            # conductor made one model round trip apart, in their one valid order:
            # the verdict, then the close it justifies. Each is this tool's own
            # write on its own route, sent as the caller. A refused verdict stops
            # here, so an item is never closed on an answer that did not land.
            verdict = {k: payload.pop(k) for k in ("verdict", "fails") if k in payload}
            # One deadline for both writes, each under its own request id, so the
            # pair stays inside one tool call's budget.
            deadline = mcp_work_once.call_deadline()
            first = mcp_work_once.post_once(
                lambda body, wait: _post(_RECORD_PATH, body, session_key=caller_key, timeout=wait),
                {"action": "verdict", "item_id": payload.get("item_id"), **verdict},
                deadline,
            )
            read = _item_read(payload.get("item_id"))
            if first.resp.get("error"):
                return _write_refusal(
                    "could not record the verdict, so the item was not closed",
                    first.resp,
                    "The verdict",
                    f"the item was not closed. Read {read}: if it shows this verdict, "
                    "send the close alone, otherwise send the verdict and the close again",
                    tries=first.tries,
                )
            sent = mcp_work_once.post_once(
                lambda body, wait: _post(_RECORD_PATH, body, session_key=caller_key, timeout=wait),
                payload,
                deadline,
            )
            resp = sent.resp
            if resp.get("error"):
                # Said apart from a plain refused write: the verdict is on the
                # item now, so the retry is the close alone. A verdict whose resend
                # ran as a new write still says so.
                return _write_refusal(
                    "the verdict was recorded but the item was not closed",
                    resp,
                    "The verdict was recorded. The close",
                    f"read {read}, and send the close alone only if the item is still open",
                    tries=sent.tries,
                ) + _double_note(first)
            doubled = _double_note(first, sent)
        else:
            sent = mcp_work_once.post_once(
                lambda body, wait: _post(_RECORD_PATH, body, session_key=caller_key, timeout=wait),
                payload,
                mcp_work_once.call_deadline(),
            )
            resp = sent.resp
            doubled = _double_note(sent)
        if resp.get("error"):
            return _write_refusal(
                "could not write the work ledger",
                resp,
                f"This {payload.get('action') or 'write'}",
                f"read {_item_read(payload.get('item_id'))}, and send it again only if "
                "it is not there",
                tries=sent.tries,
            )
        item = resp.get("item") or {}
        action = resp.get("action") or payload.get("action") or ""
        if item:
            line = (
                f"Recorded {action}. item={item.get('item_id') or '(unknown)'} "
                f"state={item.get('state') or '(unset)'} "
                # A code channel's projection names the verdict ``ci``.
                f"verdict={item.get('verdict') or item.get('ci') or '(none)'}"
            )
            if action == "bind":
                from kiro_crew.conductor_patrol import reply_line

                line += reply_line(resp)
            warning = str(resp.get("warning") or "")
            if warning:
                line += f"\nWarning: {warning}"
            remote = resp.get("remote_decide")
            if isinstance(remote, dict):
                # A remote item: the local decision is recorded either way, and
                # whether the worker's crew got it is said here.
                if remote.get("ok") is True:
                    line += "\nThe decision reached the worker's crew."
                else:
                    code = str(remote.get("code") or "unknown")[:64]
                    line += (
                        f"\nThe decision is recorded here but did NOT reach the worker's "
                        f"crew ({code}); the worker still has the old one. Record the "
                        "decide again to retry."
                    )
            return line + doubled
        conductor = resp.get("conductor") or {}
        return f"Recorded {action}. round={conductor.get('round', '(unset)')}{doubled}"

    return f"Error: unknown tool '{name}'"  # pragma: no cover - guarded above


def _refusal(what: str, resp: dict[str, Any]) -> str:
    """One error string, carrying the store's machine-readable code when there is one.

    The code is what a conductor or worker dispatches on — ``not_bound`` means
    "you are not a worker", ``no_ledger`` means "open one first", ``item_closed``
    means "stop reporting" — so it is quoted rather than folded into prose.
    """
    code = resp.get("code")
    field = resp.get("field")
    detail = f"Error: {what}: {resp['error']}"
    if code:
        detail += f" [{code}"
        detail += f", field={field}]" if field else "]"
    return redact(detail)


def _write_refusal(
    what: str, resp: dict[str, Any], subject: str, check: str, *, tries: int = 1
) -> str:
    """:func:`_refusal` for a write, unless its reply was lost on the way back.

    ``transport_error`` means the post reached the gateway and its reply did not
    come back, most often this client's read timeout while the route still waits
    for the board lock. The route goes on and records the write after this call
    stopped waiting, so "could not" would be false: the caller resends a write that
    is already on the item and the conductor is woken for it twice. *subject* names
    what may have landed and *check* says which read shows it, as ``learn_add`` and
    the cron tools answer the same failure. *tries* is how many posts went out under
    the write's one request id (``mcp_work_once``). A refused connection never sets
    the flag, because nothing was sent.
    """
    if not resp.get("transport_error"):
        return _refusal(what, resp)
    after = f" after {tries} tries" if tries > 1 else ""
    return redact(
        f"Error: no reply from the gateway{after} ({resp['error']}). {subject} may still "
        "be recorded: the gateway can finish it after this call stopped waiting. Do NOT "
        f"send it again yet: {check}."
    )


def _double_note(*sent: mcp_work_once.Sent) -> str:
    """The warning for a write a resend may have recorded a second time."""
    if not any(one.resent_unprotected for one in sent):
        return ""
    return (
        "\nWarning: the first reply was lost and the gateway ran the resend as a new "
        "write (a gateway restart, an older gateway or a full replay table), so it may "
        "be recorded twice."
    )


def _item_read(item_id: Any) -> str:
    """The ``work_ledger_read`` call that shows *item_id*, or the whole board."""
    return f"work_ledger_read item_id={item_id}" if item_id else "work_ledger_read"


def _call_tool(name: str, raw_args: dict[str, Any]) -> str:
    """Guarded entry point — schema validation and SEL audit live in the wrapper."""
    return call_tool_with_logging(
        name,
        raw_args,
        _validate_args,
        _call_tool_inner,
        session_key=_resolve_session_key() or SERVER_NAME,
        downstream_service=SERVER_NAME,
    )


ADVERTISE_CALLER_IDENTITY = True


def run_mcp_server() -> None:
    """Run the MCP stdio server — reads JSON-RPC from stdin, writes to stdout."""
    # An enforced harness hands this server a one-time pickup in place of the secret
    # it withholds (``agent_ipc_client``); redeem it before the first request, as
    # ``kirocrew-dashboard`` does, since listing the tools already reads the tool policy.
    from kiro_crew.agent_ipc_client import redeem_server_pickup

    redeem_server_pickup()
    run_mcp_stdio_loop(
        SERVER_NAME,
        SERVER_VERSION,
        _list_tools,
        _call_tool,
        advertise_caller_identity=ADVERTISE_CALLER_IDENTITY,
    )
