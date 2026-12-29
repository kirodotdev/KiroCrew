"""One crew member's recap, read from records only: no model call.

``GET /api/chat/slots/{slot}/crew-workers/{worker}/recap`` answers what a crewmate's
Sessions tab shows when the person expands one session in place
(``docs/request-for-change/rfc-mate-sessions-folder-or-lineage.md``, "Owner decision:
a click shows the recap in place"). Every line is a plain render of what the work
ledger and the session's own crew log already hold:

- the work item (``work/recorded`` entries, read through the board's seam): title,
  status and reason, state, last report summary, pr and artifacts, the conductor's
  decision, ``last_report_at``;
- the session's ``timeline`` fold for its newest ``turn/completed`` when no report
  stamps a time;
- when no report exists, ``task``: an excerpt of the newest message the Bot sent it;
- its ``approvals`` fold for the pending requests, and its ``tools`` fold for the
  ``ask_question`` calls still open (a count: the log holds no question text).

The model-written intent summary is never read. The route takes the Crew panel's
gate and its tree check (``crew_workers``): owner only, app tokens refused, and the
session must be in the named root's own tree, a Crew Mode root's or a mate's.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.handlers import crew_workers
from kiro_crew.dashboard.slot_projection import summary_rows
from kiro_crew.preview_text import collapse_fences, strip_markdown_preview

logger = logging.getLogger(__name__)

#: Pending approvals the recap names; past it the count stays exact.
RECAP_APPROVALS_MAX = 5
#: The longest text line the recap carries (title, summary, decision, reason).
RECAP_TEXT_MAX = 2000
#: Artifact pointers the recap carries, and the longest key and value of each.
RECAP_ARTIFACTS_MAX = 16
RECAP_ARTIFACT_KEY_MAX = 64
RECAP_ARTIFACT_VALUE_MAX = 512
#: The longest approval tool name the recap names.
RECAP_TOOL_MAX = 200
#: The task excerpt a session with no report shows: a few lines, each read before the
#: cut, and the whole excerpt's length.
RECAP_TASK_LINES = 4
RECAP_TASK_MAX = 400
#: The tool a question card is opened with, under any server prefix.
ASK_QUESTION_TOOL = "ask_question"


def _text(value: Any) -> str:
    """*value* when it is a string, whole: it is cut only after redaction."""
    return value if isinstance(value, str) else ""


def _cut(value: Any, cap: int) -> str:
    """A redacted string cut to *cap*; a cut never splits a secret, since redaction ran first."""
    return value[:cap] if isinstance(value, str) else ""


def _redacted(fields: Mapping[str, Any]) -> dict[str, Any]:
    """*fields* through the work-ledger board's own egress redactor.

    ``work_ledger_board._redact_deep`` runs ``redact_via_context`` (the credential
    and exfiltration-URL scanners, through the host's credential policy) on every
    string and every mapping key, so a token a worker pasted into its report is
    removed before the recap reaches the browser.
    """
    from kiro_crew.dashboard.handlers import work_ledger_board

    out = work_ledger_board._redact_deep(dict(fields))
    return out if isinstance(out, dict) else {}


def _crew_item(root: str, members: Iterable[str], worker: str) -> Any:
    """*worker*'s item: the root's own ledger first, then each crew member's. BLOCKING.

    Most members own no ledger, and an absent store holds no item, so a board whose
    store is absent, the root's included, is passed on one stat
    (``crew_workers._store_present``) instead of a conductor read and a work-item listing.
    """
    from kiro_crew import session_ledger

    key = session_ledger.ledger_key(worker)
    for board in dict.fromkeys([root, *members]):
        if (
            board
            and board != worker
            and crew_workers._store_present(session_ledger.ledger_key(board))
        ):
            item = crew_workers._ledger_work_items(board).get(key)
            if item is not None:
                return item
    return None


def _pr_link_of(value: str) -> str:
    """The canonical link of *value* when it is a GitHub pull-request URL, else ``""``.

    Parsed by the repository's own GitHub pull-request parser
    (``monitoring.github_pull_request.parse_github_pull_request_target``), the one
    the PR monitor uses, so a branch named ``pull/7`` is not a pull request.
    """
    from kiro_crew.monitoring.github_pull_request import parse_github_pull_request_target

    try:
        target = parse_github_pull_request_target(value)
    except ValueError:
        return ""
    return f"https://github.com/{target.owner}/{target.repo}/pull/{target.number}"


def _github_pr_url(item: Any) -> str:
    """The item's pull-request link.

    Built from the item's typed fields first: its ``pr`` number on the repo its
    acceptance names. Failing that, a reported artifact that is a GitHub
    pull-request URL. Both go through :func:`_pr_link_of`; ``""`` otherwise.
    """
    pr = getattr(item, "pr", None)
    acceptance = getattr(item, "acceptance", None) or {}
    repo = acceptance.get("repo") if isinstance(acceptance, Mapping) else None
    if isinstance(pr, int) and not isinstance(pr, bool) and pr > 0 and isinstance(repo, str):
        link = _pr_link_of(f"https://github.com/{repo}/pull/{pr}")
        if link:
            return link
    for value in (getattr(item, "artifacts", None) or {}).values():
        if isinstance(value, str):
            link = _pr_link_of(value)
            if link:
                return link
    return ""


def _artifacts(item: Any) -> dict[str, str]:
    raw = getattr(item, "artifacts", None) or {}
    out: dict[str, str] = {}
    for key, value in list(raw.items())[:RECAP_ARTIFACTS_MAX]:
        if isinstance(key, str) and isinstance(value, str):
            out[key] = value
    return out


def _cut_artifacts(redacted: Any) -> dict[str, str]:
    """Redacted artifact pointers, each key and value cut to its cap."""
    out: dict[str, str] = {}
    if isinstance(redacted, Mapping):
        for key, value in redacted.items():
            if isinstance(key, str) and isinstance(value, str):
                out[_cut(key, RECAP_ARTIFACT_KEY_MAX)] = _cut(value, RECAP_ARTIFACT_VALUE_MAX)
    return out


def _unit_of(state: Any, slot: Any, worker: str) -> str:
    """The crew-log unit to read for *worker*, ``""`` when none resolves. BLOCKING.

    A live session's serving unit first. A closed tab has no provider, so its
    newest retained unit is read from the store by the slot its headers name
    (``newest_unit_in_succession``): its folds still hold its last turn.
    """
    sessions = getattr(state, "sessions", None)
    if slot is not None and sessions is not None:
        try:
            from kiro_crew.crew_log.resolve import unit_for_session_key
            from kiro_crew.dashboard.chat_utils import effective_session_key

            key = effective_session_key(slot)
            unit = unit_for_session_key(sessions, key) if isinstance(key, str) and key else ""
            if unit:
                return unit
        except Exception:
            logger.debug("crew recap: no serving unit for this session", exc_info=True)
    try:
        from kiro_crew import session_ledger
        from kiro_crew.crew_log.projection_readers import newest_unit_in_succession

        # Only a unit the ledger seam still lists counts: ``crew_log_units`` drops a
        # permanently deleted session's units, which the raw store listing keeps.
        units = session_ledger.crew_log_units(worker)
        if not units:
            return ""
        unit = newest_unit_in_succession(worker)
        return unit if unit in units else units[-1]
    except Exception:
        logger.debug("crew recap: no saved unit for this session", exc_info=True)
        return ""


def _iso_ms(ms: Any) -> str:
    if isinstance(ms, (int, float)) and not isinstance(ms, bool) and ms > 0:
        return datetime.fromtimestamp(ms / 1000, tz=UTC).isoformat()
    return ""


def _session_folds(unit: str) -> dict[str, Any]:
    """The session's last turn end, pending approvals and open questions. BLOCKING."""
    out: dict[str, Any] = {"last_turn": "", "approvals": [], "approvals_count": 0, "questions": 0}
    if not unit:
        return out
    try:
        from kiro_crew.crew_log import emit as crew_log_emit
        from kiro_crew.crew_log.projection_session_memo import (
            EAGER_SESSION_FOLD_NAMES,
            fold_session_warm,
            read_projection,
        )

        if not crew_log_emit.enabled():
            return out
        names = ("timeline", "approvals", "tools")
        if set(names) <= set(EAGER_SESSION_FOLD_NAMES):
            # One warm pass answers all three, from the same moment of the log.
            warm = fold_session_warm(unit)
            timeline, approvals, tools = (warm.projection(name).value for name in names)
        else:
            timeline, approvals, tools = (read_projection(unit, name).value for name in names)
    except Exception:
        logger.debug("crew recap: the session's folds could not be read", exc_info=True)
        return out
    for moment in reversed(timeline.get("moments") or []):
        if isinstance(moment, Mapping) and moment.get("type") == "turn/completed":
            out["last_turn"] = _iso_ms(moment.get("time"))
            break
    pending = [p for p in approvals.get("pending_requests") or [] if isinstance(p, Mapping)]
    out["approvals_count"] = int(approvals.get("pending") or 0)
    out["approvals"] = [
        {"tool": _text(p.get("tool")), "requested_at": _iso_ms(p.get("time"))}
        for p in pending[:RECAP_APPROVALS_MAX]
    ]
    out["questions"] = sum(
        1
        for call in tools.get("open_calls") or []
        if isinstance(call, Mapping) and _is_ask_question(call.get("name"))
    )
    return out


def _is_ask_question(name: Any) -> bool:
    """``ask_question`` under any prefix the harness spells it with."""
    if not isinstance(name, str):
        return False
    tail = name.replace("@", "").replace("/", "_").rsplit("::", 1)[-1]
    return tail == ASK_QUESTION_TOOL or tail.endswith("_" + ASK_QUESTION_TOOL)


def _saved_parent(worker: str) -> str:
    """*worker*'s direct dispatcher in the session tree's fold, ``""`` when unknown.

    The fold ``crew_workers._closed_workers`` walks to admit a closed session, read
    only once it is seeded for the store in use, as there.
    """
    try:
        from kiro_crew.crew_log.session_tree_projection import projection

        tree = projection()
        if not tree.seeded_for_current_store:
            return ""
        node = tree.nodes().get(worker)
    except Exception:
        logger.debug("crew recap: no session tree for this session", exc_info=True)
        return ""
    parent = getattr(node, "parent_slot", None) if node is not None else None
    return parent if isinstance(parent, str) else ""


def _copy_end(rows: list[Any], marker: str | None) -> int | None:
    """Where the copied prefix ends in this window, if the marker identifies one row."""
    from kiro_crew.dashboard.state import row_mid

    if marker is None:
        return None
    indices = [i for i, row in enumerate(rows) if row_mid(row) == marker]
    return indices[0] + 1 if len(indices) == 1 else None


def _parent_row_ids(log: Any, parent: str, identity: Any, worker: str) -> set[str]:
    """Read only ids from the named parent's bounded, privacy-checked transcript."""
    from itertools import islice

    from kiro_crew.dashboard.slot_buffers import MAX_FORK_PARENT_KEY_CHARS
    from kiro_crew.dashboard.state import row_mid
    from kiro_crew.history import transcript_stems
    from kiro_crew.history_archive_tail import segment_rows_newest_first
    from kiro_crew.history_archive_text import rotated_segment_paths
    from kiro_crew.jsonl_util import strict_raw_records_with_offsets

    child_stems = set(transcript_stems(f"dashboard:{worker}"))
    if len(parent) > MAX_FORK_PARENT_KEY_CHARS or child_stems.intersection(
        transcript_stems(parent)
    ):
        return set()

    def read(keys: tuple[str, ...]) -> set[str]:
        if any(child_stems.intersection(transcript_stems(k)) for k in keys):
            return set()
        if identity and log.get_metadata(parent).get("created_at") != identity:
            return set()  # The same key can name a replacement parent.
        # shortcut: without a current in-memory index, leave the task unchanged
        # until the log provides a tail reader with a hard decode budget.
        remaining = crew_workers.CLOSED_LANE_ROWS
        ids: set[str] = set()
        projection = log._read_projection
        for key in reversed(keys):
            path = log._path(key)
            index = log._page_index_cache.get(key)
            if (
                index is None
                or index.generation != log._cache_gen(key)
                or index.stamp != projection._file_stamp(path)
            ):
                break
            if not index.row_count:
                continue
            # Start at a known row boundary *inside* the budget. The ordinary
            # page reader can decode an extra stride or rebuild a cold index.
            first = max(0, index.row_count - remaining)
            offset = next((pos for row, pos in index.checkpoints if row >= first), None)
            if offset is None:
                break
            with path.open("rb") as handle:
                handle.seek(offset)
                for _, _, raw in islice(strict_raw_records_with_offsets(handle, path), remaining):
                    remaining -= 1
                    if mid := row_mid(projection._message_record(raw)):
                        ids.add(mid)
            if (index.stamp, index.generation) != (
                projection._file_stamp(path),
                log._cache_gen(key),
            ):
                return set()
            if not remaining or first:
                break
            # This file was read whole, so its rotated rows come next.
            try:
                for segment in reversed(rotated_segment_paths(log._dir, path.stem)):
                    for row in islice(segment_rows_newest_first(segment), remaining):
                        remaining -= 1
                        if mid := row_mid(row):
                            ids.add(mid)
            except OSError:
                break
        return ids

    try:
        return log.derive_within_chain(parent, read)
    except Exception:
        logger.debug("crew recap: no proof from the parent transcript", exc_info=True)
        return set()


def task_envelope(content: str, meta: Mapping[str, Any]) -> tuple[re.Match[str] | None, bool, bool]:
    """Return the sender envelope and the recap's exclude and delayed display verdicts."""
    from kiro_crew.crew_timeline import _SEED_RE
    from kiro_crew.dashboard.chat_title import RESTORED_TURN_META_KEY
    from kiro_crew.dashboard.session_control_parts.delivery_containment import SEND_ORIGIN_META_KEY
    from kiro_crew.history_schema import DELAYED_DELIVERY_META_KEY, HUMAN_TURN_META_KEY

    sent = _SEED_RE.match(content)
    restored = bool(meta.get(RESTORED_TURN_META_KEY))
    relay = meta.get("relay")
    exclude = meta.get("exclude_from_recap") is True
    if sent is not None:
        sender = relay.get("senderKey") if isinstance(relay, Mapping) else None
        exclude = (
            exclude
            or bool(meta.get(HUMAN_TURN_META_KEY))
            or (restored and sender != sent.group("sender"))
        )
    delayed = (
        meta.get(DELAYED_DELIVERY_META_KEY) is True or restored or SEND_ORIGIN_META_KEY in meta
    )
    return sent, exclude, delayed


def _last_task(rows: Iterable[Any], senders: set[str]) -> tuple[str, str]:
    """(excerpt, time) of the newest message a session in *senders* sent, else ``("", "")``.

    The excerpt is the message after its envelope: its first few non-empty lines,
    markdown stripped, then redacted, then cut, so a cut never splits a secret.
    """
    for row in reversed(list(rows)):
        if not isinstance(row, Mapping) or row.get("role") != "user":
            continue
        content = row.get("content")
        if not isinstance(content, str):
            continue
        meta = row.get("meta")
        sent, exclude, delayed = task_envelope(content, meta if isinstance(meta, Mapping) else {})
        if exclude or sent is None or sent.group("sender") not in senders:
            continue
        # A fenced block becomes one placeholder line first, so an example the Bot
        # pasted does not crowd the instruction out of the excerpt.
        body = collapse_fences(content[sent.end() :])
        lines = [strip_markdown_preview(x) for x in body.splitlines()]
        lines = [x.strip() for x in lines if x.strip("*_`#> \t")]
        if not lines:
            continue
        task = _cut(_redacted({"t": "\n".join(lines[:RECAP_TASK_LINES])}).get("t"), RECAP_TASK_MAX)
        return task, "" if delayed else _text(row.get("ts"))
    return "", ""


def _session_task(state: Any, slot: Any, worker: str, senders: set[str]) -> tuple[str, str]:
    """Read the worker's loaded window first, then its bounded saved transcript."""
    from kiro_crew.dashboard.slot_persistence.metadata_values import fork_point_text
    from kiro_crew.dashboard.state import row_mid

    log = getattr(state, "conversation_log", None)
    if slot is None:
        meta = {}
        if log is not None:
            try:
                line, readable = log.get_metadata_status(f"dashboard:{worker}")
                if readable:
                    meta = line
            except (OSError, ValueError, RecursionError):
                logger.debug("crew recap: no readable slot metadata", exc_info=True)
        fork, marker = meta.get("forked_from"), meta.get("fork_copy_end_mid")
        identity, direction = meta.get("forked_from_created_at"), meta.get("fork_direction")
    else:
        fork = getattr(slot, "forked_from", None)
        marker = getattr(slot, "fork_copy_end_mid", None)
        identity = getattr(slot, "forked_from_created_at", None)
        direction = getattr(slot, "fork_direction", None)
    # The short restore preview lacks the human-turn marker. Skip it entirely.
    live = (
        list(summary_rows(slot) or [])
        if slot is not None and getattr(slot, "window_pending", False) is not True
        else []
    )
    # A kept chat can carry a boundary but has no fork direction of its own.
    directed = direction in ("head", "tail")
    if marker is None and not directed:
        task = _last_task(live, senders)
        if task[0]:
            return task
        return _last_task(crew_workers._closed_rows(state, worker) or [], senders)
    end = fork_point_text(marker)
    pending_edit = bool(getattr(slot, "_pending_rewrite", False))
    live_end = _copy_end(live, end)
    if live_end is not None:
        task = _last_task(live[live_end:], senders)
        if task[0] or pending_edit:
            return task
    saved = [] if pending_edit else crew_workers._closed_rows(state, worker) or []
    saved_end = _copy_end(saved, end)
    windows = ((live, live_end), (saved, saved_end))
    copied: set[str] = set()
    if (
        directed
        and log is not None
        and isinstance(fork, str)
        and fork
        and live_end is None
        and saved_end is None
    ):
        copied = _parent_row_ids(log, fork, identity, worker)
    for rows, cut in windows:
        if cut is not None:
            copied.update(mid for r in rows[:cut] if (mid := row_mid(r)))
    for rows, cut in windows:
        candidates = (
            rows[cut:] if cut is not None else (r for r in rows if row_mid(r) not in copied)
        )
        task = _last_task(candidates, senders)
        if task[0]:
            return task
    return "", ""


def build_recap(
    state: Any, root: str, worker: str, row: Mapping[str, Any] | None, members: list[str]
) -> dict[str, Any]:
    """The recap of *worker* under *root*. BLOCKING: ledger and crew-log reads."""
    item = _crew_item(root, members, worker)
    slot_title = str((row or {}).get("title") or "")
    if row is None:
        slot_title = crew_workers._closed_titles(state, [worker]).get(worker, ("", ""))[0]
    get_slot = getattr(state, "get_slot", None)
    slot = get_slot(worker) if row is not None and callable(get_slot) else None
    folds = _session_folds(_unit_of(state, slot, worker))
    text = _redacted(
        {
            "title": _text(getattr(item, "title", "")) if item is not None else "",
            "summary": _text(getattr(item, "summary", "")) if item is not None else "",
            "decision": _text(getattr(item, "decision", "")) if item is not None else "",
            "artifacts": _artifacts(item) if item is not None else {},
            "pr_url": _github_pr_url(item) if item is not None else "",
            "approvals": folds["approvals"],
        }
    )
    pr = getattr(item, "pr", None) if item is not None else None
    task, task_at = "", ""
    if not (getattr(item, "summary", "") or getattr(item, "status", "")):
        # No report to show: the task the Bot last gave this session stands in for it.
        # The Bot is the root, or for a grandchild the sub-conductor that dispatched it;
        # a sibling's message is not the task. A closed session has no row, so its
        # dispatcher comes from the saved session tree the route's own check reads.
        dispatcher = crew_workers._dispatcher_of(row) if row is not None else _saved_parent(worker)
        task, task_at = _session_task(state, slot, worker, {root, dispatcher} - {"", worker})
    return {
        "key": worker,
        "root": root,
        "title": _cut(text.get("title"), RECAP_TEXT_MAX)
        or slot_title
        or crew_workers._short_key(worker),
        "ledger_item": str(getattr(item, "item_id", "") or "") if item is not None else "",
        "status": str(getattr(item, "status", "") or "") if item is not None else "",
        "reason": str(getattr(item, "reason", "") or "") if item is not None else "",
        "state": str(getattr(item, "state", "") or "") if item is not None else "",
        "summary": _cut(text.get("summary"), RECAP_TEXT_MAX),
        "decision": _cut(text.get("decision"), RECAP_TEXT_MAX),
        "pr": pr if isinstance(pr, int) and not isinstance(pr, bool) else None,
        "pr_url": text.get("pr_url") or "",
        "artifacts": _cut_artifacts(text.get("artifacts")),
        "last_update": (str(getattr(item, "last_report_at", "") or "") if item is not None else "")
        or folds["last_turn"],
        "open_approvals": folds["approvals_count"],
        "approvals": [
            {
                "tool": _cut(a.get("tool"), RECAP_TOOL_MAX),
                "requested_at": _cut(a.get("requested_at"), RECAP_TOOL_MAX),
            }
            for a in text.get("approvals") or []
            if isinstance(a, Mapping)
        ],
        "open_questions": folds["questions"],
        "task": task,
        "task_at": task_at,
        "live": row is not None,
    }


async def api_crew_worker_recap(request: web.Request) -> web.Response:
    """GET /api/chat/slots/{slot}/crew-workers/{worker}/recap -- one session's recap."""
    refused = await crew_workers._gate(request, "crew_mode.recap")
    if refused is not None:
        return refused
    state = request.app["state"]
    root = request.match_info.get("slot", "")
    worker = request.match_info.get("worker", "")
    rows = await crew_workers._stamped_rows(state)
    if not (crew_workers._live_root(rows, root)[0] or crew_workers._closed_root_kind(state, root)):
        return crew_workers._not_root()
    live = crew_workers._tree_workers(rows, root)
    live_keys = {str(r.get("key")) for r in rows}
    closed = crew_workers._closed_workers(root, live_keys)
    row = next((r for r in live if r.get("key") == worker), None)
    if row is None and worker not in closed:
        return crew_workers._bad(
            "not_a_worker", "that session is not one of this conductor's crew members", status=404
        )
    members = [*(str(r.get("key")) for r in live), *closed]
    recap = await asyncio.to_thread(build_recap, state, root, worker, row, members)
    return web.json_response(recap)
