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

import functools
import importlib.util
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlencode

# The authenticated loopback client to the gateway lives in ``mcp_core_parts``.
# Import it from there, not from the ``mcp_core`` facade: the facade loads the
# whole core server, about 460 more modules and 23 MB in every chat.
from kiro_crew import mcp_work_once, work_preview, work_verify
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mcp_core_parts.gateway import _get, _post
from kiro_crew.mcp_core_parts.identity import _resolve_session_key, require_strict_session_key
from kiro_crew.mcp_shared import call_tool_with_logging, run_mcp_stdio_loop
from kiro_crew.mcp_shared_calls import DeferredTool
from kiro_crew.mcp_work_tool_list import (  # noqa: F401 - served as this module's own
    _CHECK_TOOL_DEFINITIONS,
    _REPLY_SENTENCE,
    _REPLY_WAKES,
    ACCEPTANCE_SHAPES,
    SERVER,
    SERVER_NAME,
    SERVER_VERSION,
    WORK_ASK_LABEL_CHARS,
    WORK_ASK_MAX_OPTIONS,
    WORK_ASK_OUTCOME_CHARS,
    WORK_ASK_WHAT_CHARS,
    WORK_ASK_WHY_CHARS,
    WORK_CONDUCTOR_RETIRE_REASONS,
    _base_tool_definitions,
    _ledger_tool_definitions,
    _list_tools,
    _redeem_pickup,
    _tool_definitions,
    worker_statuses,
)
from kiro_crew.platform import redact_via_context as redact
from kiro_crew.validation_parts.field_engine import clamp_report, validate_tool_args
from kiro_crew.validation_parts.opt_in_server_schemas import (
    MCP_WORK_SCHEMAS,
    WORK_REPORT_REMOTE_DISPATCH_SCHEMA,
)
from kiro_crew.validation_parts.text_sanitizer import sanitize_string

logger = logging.getLogger(__name__)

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
#: How long one call waits for its ledger route with the runtime fabric on. A route
#: waits its turn on the board's lock behind every other write to it; the call runs
#: on the step pool (``offload_calls``), so a long wait holds no one else up. Under the
#: loop's stuck-step bound (``DEFERRED_STEP_STUCK_SECS``, 60 s).
ROUTE_TIMEOUT_SECS = 55.0
_REBUILD_PATH = "/api/work-ledger/rebuild"
#: A code channel's conductor's ``accept_eval``, evaluated by the gateway.
_ACCEPT_EVAL_PATH = "/api/work-ledger/accept-eval"

#: The ceiling of the GETs that wait on the board lock: the ``_READ_PATH`` ledger
#: read and the ``_BRIEF_PATH`` brief. ``_get``'s 10s default is sized for a
#: telemetry read, and the ledger read does real work behind it: it waits on the board
#: lock the Crew board's build also takes, pulls remote items when remote dispatch
#: is on, and reads every shown item's event tail. The value is the write path's
#: (``_post``'s default), so a read is never given less than a ``work_ledger_record``
#: on the same board. With the runtime fabric on, :data:`ROUTE_TIMEOUT_SECS` instead.
_LEDGER_READ_TIMEOUT_S = 30.0


def _route_timeout() -> float:
    """What a ledger read, ``work_brief`` and the rebuild wait: off, as on main."""
    return ROUTE_TIMEOUT_SECS if runtime_fabric_on() else _LEDGER_READ_TIMEOUT_S


def _write_deadline() -> float:
    """When every post of one write must be done. Off, main's
    ``mcp_work_once.call_deadline``: the call runs on the one tool thread. On, the
    route bound: the call runs on the step pool, so it must end under the loop's
    stuck-step bound, where a longer one would be answered retry."""
    if not runtime_fabric_on():
        return mcp_work_once.call_deadline()
    return time.monotonic() + ROUTE_TIMEOUT_SECS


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
_READ_FIELDS: tuple[str, ...] = (
    "events",
    "item_id",
    "state",
    "since",
    "compact",
    "summary",
    "limit",
    "after",
)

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
    # With no tail emptied the doc only gained ``truncated`` and its hint, so it
    # cannot fit where it did not: render again only when a tail went.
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

    rendered: dict[int, str] = {}

    def _drop(count: int) -> str:
        # Render with the first ``count`` victims dropped, once per count: each
        # render redacts and sanitises the whole reply.
        if count not in rendered:
            gone = set(victims[:count])
            doc["items"] = [r for r in rows if str(r.get("item_id", "")) not in gone]
            if isinstance(batch_doc, dict) and batch:
                batch_doc["items"] = [e for e in batch if str(e.get("id", "")) not in gone]
            doc["omitted_items"] = victims[:count]
            rendered[count] = _render(doc)
        return rendered[count]

    if victims and len(fitted := _drop(len(victims))) <= budget:
        # Fewer rows never renders larger, so the smallest fitting count lies in
        # (low, high]. Rows are alike in size, so the next count is interpolated on
        # the rendered lengths; a step that does not halve the range is followed by
        # a plain bisection step, which keeps the worst case O(log n) renders.
        low, high = 0, len(victims)
        over, under = len(text), len(fitted)
        bisect = False
        while high - low > 1:
            span = high - low
            if bisect:
                mid = (low + high) // 2
            else:
                mid = low + (over - budget) * span // max(over - under, 1)
                mid = min(max(mid, low + 1), high - 1)
            size = len(_drop(mid))
            if size <= budget:
                high, under = mid, size
            else:
                low, over = mid, size
            bisect = not bisect and (high - low) * 2 > span
        return _drop(high)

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


def fit_summary(doc: dict[str, Any], budget: int = _READ_BUDGET_CHARS) -> str:
    """Render a ``summary=true`` read under *budget* chars.

    The counts are a fixed size; only the page can be too long (200 rows of 500-char
    summaries). Rows go from the end of the page, and ``next_after`` moves back to the
    last row kept, so the next page starts with the first row dropped: nothing listed
    is skipped, it is only deferred to a later page.
    """
    from kiro_crew import work_board_summary

    text = _render(doc)
    rows = doc.get("needs_you")
    if len(text) <= budget or not isinstance(rows, list) or not rows:
        return text
    original = list(rows)

    def _keep(count: int) -> str:
        doc["needs_you"] = original[:count]
        last = original[count - 1] if count else None
        if last is not None:
            doc["next_after"] = work_board_summary.cursor_of(last)
        doc["page_cut"] = len(original) - count
        return _render(doc)

    kept, upper = 1, len(original)
    while kept < upper:
        middle = (kept + upper + 1) // 2
        if len(_keep(middle)) <= budget:
            kept = middle
        else:
            upper = middle - 1
    return _keep(kept)


#: The private spelling this function carried while the tool layer was its only
#: caller. Kept as an alias rather than as a second implementation: the work-ledger
#: wake builds the same document and has to fit it the same way, and a reader of
#: either name must land on one set of rules. The two are the same object, so a test
#: that patches a collaborator of this module still reaches the live one.
_fit_ledger = fit_ledger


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
    # A relative file path would be judged against this process's folder, which on
    # a backend several chats share is ``<workspace>/_default`` and can hold another
    # session's file of that name. Refused before any probe, stored bars included.
    # Only with the runtime fabric on: off, no Crew server runs on such a backend.
    if field == "path" and not os.path.isabs(os.path.expanduser(path)) and runtime_fabric_on():
        refused = {
            "id": str(item.get("id", "")),
            "verdict": "refused",
            "evidence": "a relative path is not checked: it would resolve against the "
            "tool server's own folder, not yours; pass an absolute path",
        }
        return None, refused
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
       can ask for each by ``item_id``;
    4. skip reasons go from the end, counted under ``skipped_omitted``: at the store's
       item cap they are a fraction of the budget, past a lifted cap they are not.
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
    text = _keep(kept)
    if len(text) <= budget or not document.get("skipped"):
        return text
    from kiro_crew.mcp_work_eval import trim_list  # its importer pays for it, not this one

    # A lifted item cap lets skip reasons outgrow the budget too: the last go, counted.
    return trim_list(document, "skipped", _render, budget)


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


def _ledger_eval(args: dict[str, Any], board: dict[str, Any], caller_key: str) -> "DeferredTool":
    """``accept_eval`` over the caller's own *board*, as a call the stdio loop steps.

    The same selection, path screen, evaluator and reply as :func:`_accept_eval`, a few
    items per step on the step pool, so a slow check never holds this server's one
    worker (``mcp_work_eval``). ``settle`` also records each verdict and closes each
    ``pass`` ``accepted``, as the caller.
    """
    from kiro_crew import mcp_work_eval

    def _finish(document: dict[str, Any], whole: dict[str, Any]) -> str:
        facts = work_verify.row_facts(whole)
        for answer in (*document["results"], *document.get("skipped", [])):
            answer.update(facts.get(str(answer.get("id")), {}))
        return _fit_answers(document)

    def _reported_since_fail(item_id: str) -> bool:
        one = _get(
            # The item's own events only: no whole-board ``accept_batch``.
            f"{_READ_PATH}?{urlencode({'item_id': item_id, 'batch': 'false'})}",
            session_key=caller_key,
            timeout=ROUTE_TIMEOUT_SECS,
        )
        rows = one.get("items") or [] if not one.get("error") else []
        events = rows[0].get("events") or [] if rows and isinstance(rows[0], dict) else []
        # By position in the ordered tail: ``ts`` is a second-precision local-offset
        # string, so a same-second report (or a DST change) would compare wrong.
        reported = False
        for e in events:
            if not isinstance(e, dict):
                continue
            if e.get("kind") == "verdict":
                reported = False
            elif e.get("kind") == "report" and e.get("status") == "done":
                reported = True
        return reported

    return mcp_work_eval.LedgerEval(
        board,
        args.get("item_id"),
        screen=_screen_file_item,
        evaluate_one=mcp_work_eval.evaluate_with(_skill_script("accept_eval")),
        finish=_finish,
        settle=bool(args.get("settle")),
        close_workers=bool(args.get("close_workers")),
        record=lambda body: _post(
            _RECORD_PATH, body, session_key=caller_key, timeout=ROUTE_TIMEOUT_SECS
        ),
        render=lambda document: mcp_work_eval.fit_settle(document, _render, _READ_BUDGET_CHARS),
        reported_since_fail=_reported_since_fail,
    )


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


def _call_tool_inner(name: str, args: dict[str, Any]) -> "str | DeferredTool":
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
        if from_ledger and not runtime_fabric_on():  # off: main's whole read
            resp = _get(_READ_PATH, session_key=caller_key, timeout=_route_timeout())
        elif from_ledger:
            # No event tails: the evaluator reads bars and row fields only, and a tail
            # per item is what made this read grow with the board under the board lock
            # every worker's report waits on. ``item_id`` narrows the rows to one;
            # ``accept_batch`` stays the whole board's, as the route builds it.
            query: dict[str, Any] = {"events": 0}
            if args.get("item_id") is not None:
                query["item_id"] = args["item_id"]
            resp = _get(
                f"{_READ_PATH}?{urlencode(query)}",
                session_key=caller_key,
                timeout=_route_timeout(),
            )
        else:
            resp = _get(
                f"{_READ_PATH}?compact=true", session_key=caller_key, timeout=_route_timeout()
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
        if not runtime_fabric_on():  # off: main's one inline evaluation, no parked call
            return _accept_eval(args, resp if from_ledger else None)
        if not from_ledger:
            if args.get("settle"):
                return (
                    "Error: settle writes verdicts for items of your own ledger; leave "
                    "items out to settle [invalid_value, field=settle]"
                )
            return _accept_eval(args, None)
        return _ledger_eval(args, resp, caller_key)

    if name == "work_brief":
        # The brief route reads under the board lock the writes and the ledger read
        # take, so it waits as long as they do.
        resp = _get(_BRIEF_PATH, session_key=caller_key, timeout=_route_timeout())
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
            _write_deadline(),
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
                timeout=_route_timeout(),
            )
        else:
            resp = _get(_READ_PATH, session_key=caller_key, timeout=_route_timeout())
        if resp.get("error"):
            return _refusal("could not read your work ledger", resp)
        if resp.get("summary") is True:
            return fit_summary(resp)
        # The ledger holds worker-authored prose written from untrusted work, and a
        # patrol cycle re-reads it into context every round: redacted, and fitted
        # under the runtime's tool-result cut so a cut never tears the JSON.
        return fit_ledger(resp)

    if name == "work_ledger_rebuild":
        resp = _post(_REBUILD_PATH, {}, session_key=caller_key, timeout=_route_timeout())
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
            _write_deadline(),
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
            deadline = _write_deadline()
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
                _write_deadline(),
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


def _call_tool(name: str, raw_args: dict[str, Any]) -> "str | DeferredTool":
    """Guarded entry point — schema validation and SEL audit live in the wrapper."""
    return call_tool_with_logging(
        name,
        raw_args,
        _validate_args,
        _call_tool_inner,
        session_key=_resolve_session_key() or SERVER_NAME,
        downstream_service=SERVER_NAME,
    )


ADVERTISE_CALLER_IDENTITY = SERVER.advertise_caller_identity


def run_mcp_server() -> None:
    """Run the MCP stdio server — reads JSON-RPC from stdin, writes to stdout."""
    # An enforced harness hands this server a one-time pickup in place of the secret
    # it withholds (``agent_ipc_client``); redeem it before the first request, since
    # listing the tools already reads the tool policy. A no-op once the early answers
    # ran it (``mcp_entry.EARLY_ANSWERS``).
    _redeem_pickup()
    run_mcp_stdio_loop(
        SERVER.name, SERVER.version, _list_tools, _call_tool, **SERVER.loop_options()
    )
