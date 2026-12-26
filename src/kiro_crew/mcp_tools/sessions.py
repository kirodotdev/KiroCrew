"""The reading this workspace's own chat history tools: what they advertise and what they do.

``schemas()`` returns the ADVERTISEMENT half of each tool -- its name, the
model-facing description, and the JSON Schema a call is validated against.
``HANDLERS`` maps each of those names to the function that runs it. Both halves
of a tool live here so its contract and its behavior are read together, and
``test_mcp_tool_registry`` fails if one arrives without the other.

Handlers reach this server's shared plumbing as attributes of ``mcp_core`` --
``mcp_core._post``, the identity resolvers, the governance vets. That is
deliberate rather than untidy: an attribute lookup resolves at CALL time, so a
test that rebinds one on the module still intercepts the handler. Importing
those names directly here would bind them at import time and silently escape
every existing patch site.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from kiro_crew import mcp_core
from kiro_crew.context_assembly.replay import REPLAY_ROLES
from kiro_crew.history import ConversationLog, TranscriptBusy, TranscriptWithheld
from kiro_crew.history_archive_tail import (
    ArchivedRowsUnreadable,
    forget_parsed_rows,
    has_archive,
)
from kiro_crew.history_files import _sessions_dir
from kiro_crew.history_search import (
    _searchable,
    search_coverage_note,
    search_window_hint,
    semantic_coverage_note,
    split_title_scope,
)
from kiro_crew.mcp_page_fit import fit_page_reply
from kiro_crew.mcp_session_read_fit import MAX_READ_REPLY_CHARS
from kiro_crew.mcp_tools.catalog.sessions import (  # noqa: F401
    TOOL_CALL_OUTPUT_MAX_CHARS,
    schemas,
)
from kiro_crew.search_shown_text import installed_text
from kiro_crew.validation import (
    GET_CHAT_SESSION_SCHEMA,
    LIST_SESSIONS_SCHEMA,
    MAX_RESPONSE_LEN,
    SEARCH_CHAT_HISTORY_SCHEMA,
    sanitize_string,
    validate_tool_args,
)

logger = logging.getLogger(__name__)

#: Seconds a search waits for the gateway to split its Chinese runs. The first
#: Chinese query on a host also loads the dictionary there (about 0.15 s).
_SEGMENT_TIMEOUT_SECS = 2.0


def gateway_cjk_words(runs: list[str]) -> list[Any] | None:
    """The gateway's dictionary split of *runs*, or ``None`` on any failure.

    :func:`kiro_crew.mcp_core.run_mcp_core_server` registers this as the process's
    segmenter, so a core process never loads the dictionary itself (about 45 MB
    each). Every answer is validated by the search parse before it becomes a
    needle, and ``None`` keeps today's character path for the query.
    """
    answer = mcp_core._post("/api/search/segment", {"runs": runs}, timeout=_SEGMENT_TIMEOUT_SECS)
    if not isinstance(answer, dict) or answer.get("ok") is not True:
        return None
    words = answer.get("words")
    return words if isinstance(words, list) else None


# ── crew scope: delegate to the local gateway's MCP-only crew-read endpoints ──
#
# When a read tool is called with crew=<id|name>, it reads that REMOTE crew's
# sessions instead of the local ConversationLog. The MCP process cannot touch
# the tunnel, so it GETs the local gateway's internal-secret crew-sessions
# endpoints (handlers_instances.api_crew_sessions_*), which proxy over the
# tunnel and return already-redacted rows. The local (no-crew) branches below
# are unchanged.


def _crew_scope_refusal(store: str) -> str:
    """Refuse a crew-scoped read from a session fenced to a private member store.

    ``store`` is the private V2 store this session is bound to, and ``""`` for an
    ordinary session — so a NON-EMPTY value is the fenced case.

    This fence is LOCAL to the crew path and depends on nothing but the caller's own
    binding, which is deliberate: there is no local per-key store index for it to
    consult, and even with one a remote crew's transcripts carry no local
    private-store provenance — no record here could vouch for a peer key's store.
    Reading a
    peer crew's whole corpus is the boundary crossing the fence exists to
    prevent, so it fails closed here rather than reaching the tunnel.
    """
    if store:
        return "Access denied: a private-memory session cannot read another crew's sessions."
    return ""


def _caller_private_store(session_key: str) -> "tuple[str, str]":
    """The private member store ``session_key`` is fenced to, or a refusal.

    Returns ``("", "")`` for an ordinary session: no store, nothing to refuse.

    ``session_key`` MUST be the strictly resolved key each tool obtains from
    ``mcp_core.require_strict_session_key`` at its entry, and the same key is
    what the crew helpers put on the wire. That single-resolution property is
    the point, and it is why this takes the key rather than resolving its own:

    * Under the lenient resolution (``mcp_core._resolve_session_key``, which
      includes the ``/proc`` ancestor walk) a subagent resolves to its PARENT
      slot, so the request would carry an authority the caller does not hold.
    * When resolution degrades to empty, ``_get`` omits ``X-Session-Key``
      ENTIRELY -- and the peer-read gate treats an absent key as the gateway/CLI
      trust root, because that is what a loopback ``curl`` holding the internal
      secret looks like. A degraded agent identity is then indistinguishable
      from the gateway itself and is admitted.

    Checking one identity and acting as another is exactly the check-then-use
    split those two cases produce, so the three crew helpers take the key as a
    REQUIRED positional parameter: a future call site that forgets it is a
    ``TypeError`` rather than a silent return to the lenient walk.

    A store that cannot be read fails CLOSED. An unreadable binding is
    indistinguishable from a fenced member whose store we simply could not
    confirm, and the safe reading of "unknown" on a cross-crew read is "refuse".
    """
    from kiro_crew.member_memory_auth import private_memory_store_for_session

    try:
        return private_memory_store_for_session(session_key), ""
    except (OSError, ValueError):
        return "", "Error: this session's private memory is unavailable."


def _refuse_crew_read(session_key: str, tool_name: str) -> str:
    """Return and audit any private-memory refusal for a crew-scoped read."""
    store, refusal = _caller_private_store(session_key)
    outcome = "error"
    if not refusal:
        refusal = _crew_scope_refusal(store)
        outcome = "denied_private_memory"
    if refusal:
        mcp_core.sel().log_tool_invocation(
            session_key=session_key,
            source="mcp",
            tool_name=tool_name,
            outcome=outcome,
            error=refusal,
        )
    return refusal


def _crew_qs(params: "dict[str, str]") -> str:
    """The URL-encoded query for a crew read, WITHOUT a leading ``?``.

    Empty params are dropped so an absent optional never becomes ``key=``. The
    gateway owns tunnel auth, peer-reply byte caps, and redaction.

    The ``?`` stays at each call site rather than being added here, and each call
    site spells its own literal path instead of receiving one as an argument.
    That is what lets ``test_every_transport_call_resolves_to_a_path`` vouch for
    these three sites: its resolver truncates a path at the first ``?``, so the
    literal prefix must be visible in the f-string. Routing all three through one
    ``_get`` with a ``path`` parameter made the resolved path start with an
    unknown, and the guard cannot vouch for a call whose endpoint it cannot name.
    """
    return urlencode({k: v for k, v in params.items() if v not in ("", None)})


def _crew_error(crew: str, verb: str, resp: object) -> str:
    msg = resp.get("error") if isinstance(resp, dict) else "unreachable"
    return mcp_core._redact_history_output(f"Crew '{crew}' {verb} failed: {msg}")


def _crew_search_history(crew: str, query: str, limit: int, session_key: str) -> str:
    qs = _crew_qs({"crew": crew, "q": query, "limit": str(limit)})
    resp = mcp_core._get(f"/api/crew-sessions/search?{qs}", session_key)
    if not isinstance(resp, dict) or resp.get("error"):
        return _crew_error(crew, "search", resp)
    rows = resp.get("sessions") or []
    if not rows:
        return mcp_core._redact_history_output(f"No matching conversations found on crew '{crew}'.")
    lines = [
        f"\U0001f50e Chat history matches on crew '{crew}' (snippets only — use "
        f"get_chat_session with crew='{crew}' to read a full thread):"
    ]
    for r in rows:
        lines.append("\n---")
        lines.append(f"**{r.get('title') or r.get('key')}**  ·  `{r.get('key')}`")
        if r.get("date"):
            lines.append(f"_{r['date']}_")
        if r.get("snippet"):
            lines.append(f"\n{r['snippet']}")
    return mcp_core._redact_history_output("\n".join(lines))


def _transcript_size(size_bytes: object) -> str | None:
    """A listing row's transcript size, as ``transcript 15.6 MB``, or None.

    Printed as a size, not a message count: a row's size depends on the tool calls
    and output it holds, so no divisor turns bytes into messages.
    """
    if not isinstance(size_bytes, int) or isinstance(size_bytes, bool) or size_bytes < 0:
        return None
    if size_bytes < 1000:
        return f"transcript {size_bytes} B"
    if size_bytes < 1000 * 1000:
        return f"transcript {size_bytes / 1000:.1f} KB"
    try:
        return f"transcript {size_bytes / (1000 * 1000):.1f} MB"
    except OverflowError:
        return None


def _crew_list_sessions(crew: str, limit: int, session_key: str, budget: int | None = None) -> str:
    qs = _crew_qs({"crew": crew, "limit": str(limit)})
    resp = mcp_core._get(f"/api/crew-sessions/list?{qs}", session_key)
    if not isinstance(resp, dict) or resp.get("error"):
        return _crew_error(crew, "session list", resp)
    rows = resp.get("sessions") or []
    if not rows:
        return mcp_core._redact_history_output(f"No sessions found on crew '{crew}'.")
    listed: list[tuple[str, str]] = []
    for r in rows:
        key = r.get("key")
        title = r.get("title") or key
        meta_bits = []
        if r.get("agent"):
            meta_bits.append(f"agent={r['agent']}")
        size = _transcript_size(r.get("size_bytes"))
        if size:
            meta_bits.append(size)
        if r.get("created"):
            meta_bits.append(f"created {str(r['created'])[:16]}")
        rest = f"  ·  `{key}`"
        if meta_bits:
            rest += f"\n_{'  ·  '.join(meta_bits)}_"
        if r.get("preview"):
            rest += f"\n\n{r['preview']}"
        listed.append((title, rest))
    return _listing_reply(f"\U0001f5c2\ufe0f Sessions on crew '{crew}'", listed, budget)


def _crew_get_session(
    crew: str, key: str, max_messages: int, session_key: str, budget: int | None = None
) -> str:
    qs = _crew_qs({"crew": crew, "key": key, "max_messages": str(max_messages)})
    resp = mcp_core._get(f"/api/crew-sessions/read?{qs}", session_key)
    if not isinstance(resp, dict) or resp.get("error"):
        return _crew_error(crew, "session read", resp)
    msgs = resp.get("messages") or []
    if not msgs:
        return mcp_core._redact_history_output(
            f"No readable messages for `{key}` on crew '{crew}'."
        )
    return _transcript_reply(f"\U0001f4dc Conversation `{key}` on crew '{crew}':", msgs, budget)


#: How each hit says it matched, when the meaning leg answered (RFC session
#: semantic search 8.2). A meaning snippet need not contain the query's words.
_MATCH_KINDS = {"text": "text match", "meaning": "meaning match (may not contain your words)"}


#: What a conversation tool answers when the gateway did not confirm the read.
_HISTORY_UNCONFIRMED = (
    "Error: the gateway did not confirm that this session may read chat history, "
    "so nothing was read; try again."
)


def _owner_history_refusal(session_key: str) -> tuple[str, int | None]:
    """Why the transcript read for *session_key* must not go on, or ``""``; and its budget.

    These tools read the transcripts in this process, so the gateway cannot refuse
    the read itself; it refuses this question instead, for a session a Slack shared
    user drives (``dashboard/shared_turn.py``). The read goes on only when the
    gateway answered ``{"ok": true}``, or when no gateway answered at all (the
    connection was refused) and the session key is the attended CLI's own (its use
    case is ``cli``). Any other answer stops it: the refusal, a timeout, an error
    status, an unexpected body, or a refused connection for any other session (a
    gateway-minted key whose gateway is down).

    The budget is the answer's ``read_budget``, which the gateway names for a caller
    whose engine cuts a tool result shorter than the tool-reply cut, else ``None``.
    """
    from kiro_crew.slack.turn_requester import SHARED_TURN_REFUSAL, SHARED_TURN_REFUSED_CODE
    from kiro_crew.validation_parts.input_bounds import infer_use_case

    answer = mcp_core._post("/api/sessions/history-access", {}, session_key=session_key)
    if not isinstance(answer, dict):
        return _HISTORY_UNCONFIRMED, None
    if answer.get("refused") is True:
        return ("" if infer_use_case(session_key) == "cli" else _HISTORY_UNCONFIRMED), None
    if answer.get("ok") is True and "error" not in answer:
        budget = answer.get("read_budget")
        return "", budget if isinstance(budget, int) else None
    if answer.get("code") == SHARED_TURN_REFUSED_CODE:
        return str(answer.get("error") or SHARED_TURN_REFUSAL), None
    return _HISTORY_UNCONFIRMED, None


class _ScanListedLog(ConversationLog):
    """The log one ``search_chat_history`` call searches through.

    The search takes its window from :meth:`list_sessions_indexed`, which on a log
    built per call builds the listing index from scratch and opens every
    transcript. Here it is the scan of the process's kept log (:func:`_listing_log`):
    the same rows in the same order, and its per-file caches open only the
    transcripts whose stat moved. Folds and snippets stay on this log, which the
    call drops, so a search leaves no transcript text on the kept listing log. Only
    this method answers from the scan: ``list_sessions_status``, ``listing_identities`` and
    ``indexed_has_messages`` still read this log's own, unbuilt listing index, and
    nothing on the search path calls them.
    """

    def list_sessions_indexed(self) -> list[dict]:
        return _listing_log().list_sessions()


def _release_search_log(cl: ConversationLog) -> None:
    """Free what one ``search_chat_history`` call left on the log it drops.

    A log is a reference cycle (log, projections, cache coordinator), so dropping
    it does not free it: only a generation-2 collection does, and in the shared
    core server that can be many searches away. Until then the ranking's fold and
    snippet memos and the excerpts' parsed rows hold the searched transcripts'
    text, and each store the ranking opened holds a SQLite connection. The search
    runs on the calling thread, so closing here releases that thread's
    connection. Only stores already opened are closed: reading the projection's
    properties would open one just to close it.
    """
    cl._folded_cache.clear()
    cl._snippet_cache.clear()
    forget_parsed_rows(cl)
    projection = cl._catalog_projection
    for store in (projection._index, projection._vectors):
        if store is not None:
            store.close()


def search_chat_history(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, SEARCH_CHAT_HISTORY_SCHEMA)
    session_key, refusal = mcp_core.require_strict_session_key(
        "Error: chat history requires an established session."
    )
    if refusal:
        return refusal
    refusal, _ = _owner_history_refusal(session_key)
    if refusal:
        return refusal
    query = args["query"]
    limit = args.get("limit", 10)
    all_workspaces = args.get("all_workspaces", False)
    crew = args.get("crew")
    window = args.get("window", 0)
    if crew and window:
        return "window searches this gateway's history only; call it without crew."
    if crew:
        # Remote crew scope: read that crew's sessions over the tunnel. Local
        # filters (before/after/all_workspaces) do not apply in this v1.
        refusal = _refuse_crew_read(session_key, "search_chat_history")
        if refusal:
            return refusal
        return _crew_search_history(crew, query, limit, session_key)
    # A supplied-but-unparseable date (one that passes the regex but names no
    # real calendar day, like Feb 30) must ERROR, not be silently dropped — a silent
    # drop would return the UNFILTERED set and mislead the caller.
    after_epoch = before_epoch = None
    if args.get("after"):
        after_epoch = mcp_core._parse_iso_date_epoch(args["after"])
        if after_epoch is None:
            return "Invalid 'after' date — use a real calendar date (YYYY-MM-DD)."
    if args.get("before"):
        before_epoch = mcp_core._parse_iso_date_epoch(args["before"])
        if before_epoch is None:
            return "Invalid 'before' date — use a real calendar date (YYYY-MM-DD)."

    cl = _ScanListedLog()
    # Default scoping: confine to the caller's workspace (fail-closed — unset
    # buckets to "default"). all_workspaces opts out.
    current_ws: str | None = None if all_workspaces else mcp_core._caller_workspace(cl, session_key)

    # Fetch the FULL ranked match set (bounded by the backend's scan window),
    # not a fixed limit*3 over-fetch: heavy incognito/workspace/date drops on
    # the first page could otherwise starve a caller whose real matches rank
    # lower, returning "no results" while hits exist.
    def in_scope(meta: dict, full_meta: dict | None = None) -> bool:
        """The caller's workspace and dates, and the full line's privacy, for one row."""
        if full_meta is None:
            full_meta = cl.get_metadata(meta.get("key", ""))
        if mcp_core._history_is_incognito(full_meta) or mcp_core._history_is_incognito(meta):
            return False  # EB-5: incognito/temporary never surface
        if current_ws is not None and mcp_core._ws_bucket(full_meta.get("workspace")) != current_ws:
            return False  # EB-cc3: workspace scoping (fail-closed; normalizes non-str)
        modified = meta.get("modified", 0) or 0
        if after_epoch is not None and modified < after_epoch:
            return False
        return before_epoch is None or modified < before_epoch

    # The excerpt is built below for the rows kept, so the ranking reads none. The
    # meaning leg caps its rows, so it fills that cap from in-scope sessions only.
    try:
        ranked: list[dict] = cl.search_sessions(
            query,
            limit=mcp_core._search_history_scan(query),
            snippets=False,
            meaning_accept=in_scope,
            window=window,
            # Incognito and temporary rows never surface here, so they take no
            # window slot either: every window is a slice of the visible sessions.
            visible_only=True,
        )
        # Said in the reply, empty or not: a session older than the scan window was
        # never searched, and "no matches" must not read as "not in history". The
        # hint names the window that searches the next older sessions.
        coverage_note = " ".join(
            note for note in (search_coverage_note(ranked), search_window_hint(ranked)) if note
        )
        # While the meaning index is still being built, a missing hit may still arrive.
        semantic_note = semantic_coverage_note(ranked)
        # A leading ``title:`` term only picks which titles qualify; the transcript
        # was searched for the text after it, so the excerpt looks for that text too.
        scope = split_title_scope(query)
        snippet_query = query if scope is None else scope.rest

        results: list[dict] = []
        for meta in ranked:
            key = meta.get("key", "")
            if not key:
                continue
            # TOCTOU: the file may be unlinked (clear-sessions, rotation, concurrent
            # process) between the ranked snapshot and this read. has_log is the
            # existence gate so we never emit a ghost row for a session the read
            # tool cannot retrieve. Do NOT additionally require non-empty
            # metadata: a legacy session whose file predates the metadata line
            # returns {} here yet get_chat_session serves it fine, so rejecting {}
            # would hide those sessions from search while they remain readable.
            if not cl.has_log(key):
                continue
            if not in_scope(meta, cl.get_metadata(key)):
                continue

            # Through the derivation seam: the line checked above is a snapshot, and
            # a writer can tighten it before the rows are read; the seam validates
            # the line with the rows under one lock and refuses them together.
            try:
                rows_for_snippet = cl.derive_messages(key)
            except TranscriptWithheld:
                continue
            if meta.get("match") == "meaning":
                # The matched chunk, read by the ranking under the same seam: the
                # keyword excerpt would centre on a word the chunk need not hold.
                snippet = meta.get("snippet") or ""
            else:
                snippet = mcp_core._extract_history_snippet(rows_for_snippet, snippet_query)
                if (
                    snippet_query.casefold() not in snippet.casefold()
                    and meta.get("match") != "title"
                    and has_archive(cl, key)
                ):
                    # A row a size rotation archived may hold a better match, or the only one.
                    try:
                        rows_for_snippet = cl.derive_messages_full(key)
                        snippet = mcp_core._extract_history_snippet(rows_for_snippet, snippet_query)
                    except (TranscriptBusy, OSError):
                        logger.warning("archived rows of %s unread", key, exc_info=True)
                    except TranscriptWithheld:
                        continue
            results.append(
                {
                    "session_key": key,
                    "title": installed_text(str(meta.get("title") or key)),
                    "date": meta.get("created") or "",
                    "snippet": snippet,
                    "match": meta.get("match"),
                }
            )
            if len(results) >= limit:
                break
    finally:
        _release_search_log(cl)

    if not results:
        mcp_core.sel().log_tool_invocation(
            session_key=session_key,
            source="mcp",
            tool_name="search_chat_history",
            outcome="no_results",
            metadata={"query_len": len(query)},
        )
        notes = " ".join(note for note in (coverage_note, semantic_note) if note)
        if notes:
            return f"No matching conversations found. {notes}"
        return "No matching conversations found. Try different keywords."

    lines = [
        "\U0001f50e Chat history matches "
        "(snippets only — use get_chat_session to read a full thread):"
    ]
    if coverage_note:
        lines.append(f"_{coverage_note}_")
    if semantic_note:
        lines.append(f"_{semantic_note}_")
    for r in results:
        lines.append("\n---")
        kind = f"  ·  {_MATCH_KINDS[r['match']]}" if r["match"] in _MATCH_KINDS else ""
        lines.append(f"**{r['title']}**  ·  `{r['session_key']}`{kind}")
        if r["date"]:
            lines.append(f"_{r['date']}_")
        if r["snippet"]:
            lines.append(f"\n{r['snippet']}")

    output = "\n".join(lines)
    # EB-6: redact secrets/exfil URLs from snippets before returning.
    output = mcp_core._redact_history_output(output)
    mcp_core.sel().log_tool_invocation(
        session_key=session_key,
        source="mcp",
        tool_name="search_chat_history",
        outcome="success",
        metadata={"query_len": len(query), "result_count": len(results)},
    )
    return output


def get_chat_session(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, GET_CHAT_SESSION_SCHEMA)
    session_key, refusal = mcp_core.require_strict_session_key(
        "Error: chat history requires an established session."
    )
    if refusal:
        return refusal
    refusal, budget = _owner_history_refusal(session_key)
    if refusal:
        return refusal
    key = args["session_key"]
    max_messages = args.get("max_messages", 50)
    all_workspaces = args.get("all_workspaces", False)
    # Defense-in-depth on a path-bearing identifier: ConversationLog._safe_key
    # already neutralizes separators. Reject path separators outright, and ".."
    # only as a STANDALONE component — not as a substring — so legitimate keys
    # like "dashboard_chat-2..3" round-trip between search and read. (A strict
    # allowlist regex is avoided: real keys legitimately contain ':' and '.')
    if "/" in key or "\\" in key or key in ("..", "."):
        mcp_core.sel().log_tool_invocation(
            session_key=session_key,
            source="mcp",
            tool_name="get_chat_session",
            outcome="rejected_bad_key",
        )
        return "Invalid session_key."

    crew = args.get("crew")
    tool_call_id = args.get("tool_call_id")
    if crew and tool_call_id:
        return "tool_call_id reads this gateway's transcripts only; call it without crew."
    if crew:
        # Remote crew scope: read the transcript from that crew over the tunnel.
        # The local key guard above still applies as defense-in-depth; the
        # gateway re-vets the key before it reaches the peer path.
        refusal = _refuse_crew_read(session_key, "get_chat_session")
        if refusal:
            return refusal
        return _crew_get_session(crew, key, max_messages, session_key, budget)

    cl = ConversationLog()
    if not cl.has_log(key):
        mcp_core.sel().log_tool_invocation(
            session_key=session_key,
            source="mcp",
            tool_name="get_chat_session",
            outcome="not_found",
        )
        # Do NOT echo the raw caller-supplied key: the dashboard renders it as
        # live markdown, so a crafted key (e.g. "[x](https://evil/)") would be a
        # reflected phishing/prompt-injection payload. Return a stable
        # fingerprint instead — enough to correlate, safe to render. (Not a
        # security signature — just a display-safe correlation id — but use
        # sha256 anyway so no weak-hash scanner flags this egress path.)
        fp = hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:12]
        return f"No conversation found for that session_key (fp:{fp})."

    meta = cl.get_metadata(key)
    if mcp_core._history_is_incognito(meta):
        # EB-7b: no bypass of incognito exclusion via direct fetch.
        mcp_core.sel().log_tool_invocation(
            session_key=session_key,
            source="mcp",
            tool_name="get_chat_session",
            outcome="refused_incognito",
        )
        return "That conversation is private (incognito/temporary) and cannot be read."

    # Deny-by-default workspace isolation: mirror search_chat_history's
    # fail-closed scoping so a caller can't bypass it by fetching a session
    # from another workspace directly. Unset/non-string workspaces bucket as
    # "default" via _ws_bucket.
    if not all_workspaces:
        caller_ws = mcp_core._caller_workspace(cl, session_key)
        if mcp_core._ws_bucket(meta.get("workspace")) != caller_ws:
            mcp_core.sel().log_tool_invocation(
                session_key=session_key,
                source="mcp",
                tool_name="get_chat_session",
                outcome="denied_cross_workspace",
            )
            return "Access denied: that conversation belongs to a different workspace."

    if tool_call_id:
        return _get_tool_call_output(_chain_log(), key, tool_call_id, session_key)

    # REPLAY_ROLES rather than a literal, because this is the one surface whose
    # whole purpose is reading a past session: a breadcrumb appended with
    # role="inject" (a /note, a cron result) is precisely a message meant to
    # survive the session boundary being crossed here, and a sub-agent report or
    # wake that opened a turn is what the reply after it answers. The constant
    # names the rows the session replay keeps (RECALL_ROLES, or a wake that opened a
    # turn: _opens_wake_turn in context_assembly/replay.py); a report or wake steered
    # into a running turn opened none, and the role filter leaves it out as the
    # replay does. Note it is narrowING as well as widening: "system" is absent
    # from REPLAY_ROLES, so passing no roles at all would not be equivalent --
    # recent() treats a falsy roles as "no filter" and would admit internal rows
    # here.
    # Through the derivation seam: the line checked above is a snapshot, and a
    # writer can tighten it before the rows are read; the seam validates the
    # line with the rows under one lock. Same refusal as above.
    whole = True
    try:
        messages = cl.derive_recent(key, max_messages=max_messages, roles=REPLAY_ROLES)
    except ArchivedRowsUnreadable as exc:
        messages, whole = exc.rows, False
    except TranscriptBusy:
        # The seam could not take the transcript lock in time (its own save, a
        # cron append, a second gateway). Not private -- say retry, not refused.
        mcp_core.sel().log_tool_invocation(
            session_key=session_key,
            source="mcp",
            tool_name="get_chat_session",
            outcome="busy",
        )
        return "That conversation is being written right now; try again in a moment."
    except TranscriptWithheld:
        mcp_core.sel().log_tool_invocation(
            session_key=session_key,
            source="mcp",
            tool_name="get_chat_session",
            outcome="refused_incognito",
        )
        return "That conversation is private (incognito/temporary) and cannot be read."
    finally:
        forget_parsed_rows(cl)
    if not messages and whole:
        mcp_core.sel().log_tool_invocation(
            session_key=session_key,
            source="mcp",
            tool_name="get_chat_session",
            outcome="empty",
        )
        return mcp_core._redact_history_output(f"Conversation `{key}` has no readable messages.")

    title = meta.get("title") or key
    header = f"\U0001f4dc Conversation: **{title}**  ·  `{key}`"
    if not whole:
        header += "\n(Older messages of this conversation could not be read, so some are missing.)"
    output = _transcript_reply(header, messages, budget)
    mcp_core.sel().log_tool_invocation(
        session_key=session_key,
        source="mcp",
        tool_name="get_chat_session",
        outcome="success",
        metadata={"message_count": len(messages)},
    )
    return output


#: What ends a session title cut short to fit a listing.
_TITLE_CUT = " …[truncated]"


def _listing_reply(heading: str, rows: list[tuple[Any, str]], budget: int | None) -> str:
    """The session *rows* under *heading* and their count, redacted, fitted to *budget*.

    A row is a session's title and the rest of its block. *budget* is the gateway's
    ``read_budget`` for a caller whose engine cuts a tool result shorter than the
    tool-reply cut. A listing that fits is the plain rendering. Otherwise a title
    longer than a quarter of the limit is cut short (a stored title has no bound of
    its own), the reply keeps the newest sessions that then fit, counts those in its
    first line, and a line under it says how many older ones were left out. The newest
    session is always kept: a block that passes the limit alone goes out whole, for
    the tool layer to cut.

    shortcut: the tool has no offset argument, so a session left out is reached by a
    search, not by a second page.
    """

    def render(page: dict[str, Any]) -> str:
        shown = page["entries"]
        lines = [f"{heading} ({len(shown)}, newest first):"]
        if len(shown) < len(rows):
            lines.append(
                f"Only the newest {len(shown)} of {len(rows)} sessions are listed, to fit "
                f"one tool reply; the {len(rows) - len(shown)} older ones are left out. "
                "search_chat_history finds an older session by its words."
            )
        return mcp_core._redact_history_output("\n".join([*lines, *shown]))

    def block(name: str, rest: str) -> str:
        return f"\n---\n**{name}**{rest}"

    ceiling = MAX_RESPONSE_LEN if budget is None else min(budget, MAX_RESPONSE_LEN)
    text = render({"entries": [block(name, rest) for name, rest in rows]})
    # Unicode normalization turns one character into at most three, so a third of the
    # ceiling fits without sanitizing.
    if len(text) * 3 <= ceiling or len(sanitize_string(text)) <= ceiling:
        return text
    limit = MAX_READ_REPLY_CHARS if budget is None else min(budget, MAX_READ_REPLY_CHARS)
    # A stored title has no bound of its own, so one session's could pass the limit alone.
    cap = limit // 4
    kept = max(cap - len(_TITLE_CUT), 0)

    def clipped(name: str) -> str:
        if len(name) <= cap:
            return name
        # Redacted whole first: a cut through a credential leaves a fragment that
        # redaction does not recognize.
        name = mcp_core._redact_history_output(name)
        return name if len(name) <= cap else name[:kept] + _TITLE_CUT

    blocks = [block(clipped(str(name)), rest) for name, rest in rows]
    # Raw length only picks where to start: sanitizing can shorten a row as well as
    # lengthen it, so the sent rendering decides whether one more row still fits.
    room = limit - len(render({"entries": []}))
    shown = 0
    while shown < len(blocks) and room > len(blocks[shown]):
        room -= len(blocks[shown]) + 1
        shown += 1
    shown = max(shown, 1)
    text = render({"entries": blocks[:shown]})
    if len(sanitize_string(text)) > limit:
        return fit_page_reply({"entries": blocks[:shown]}, 0, render, budget)
    while shown < len(blocks):
        more = render({"entries": blocks[: shown + 1]})
        if len(sanitize_string(more)) > limit:
            break
        text, shown = more, shown + 1
    return text


def _transcript_reply(header: str, messages: list[dict], budget: int | None = None) -> str:
    """*messages* under *header*, redacted, fitted to the tool-reply cut.

    The cut keeps the first ``MAX_RESPONSE_LEN`` characters of the sanitized reply,
    so a long read would stop inside a message, with its only sign at the end. A
    reply that fits, or holds one message, is the plain rendering. Otherwise the
    reply keeps the oldest messages, sized by raw length to ``MAX_READ_REPLY_CHARS``
    (at least one) and checked against the cut by ``fit_page_reply``, and a line under
    the title names the newer ones left out and the ``max_messages`` that reads them.
    The oldest are kept because ``max_messages`` counts back from the newest: that
    call reaches every message left out while the conversation does not grow.

    *budget* is the gateway's ``read_budget`` for a caller whose engine cuts a tool
    result shorter: when it is smaller it stands in for both the cut and
    ``MAX_READ_REPLY_CHARS``.

    shortcut: a message added between the two reads moves the window, so the second
    read skips that many; the note says so, and a race-free resume needs an offset
    argument the tool does not have.
    """
    rows = [f"**{str(m.get('role', '?')).title()}:** {m.get('content') or ''}" for m in messages]

    def note(shown: int) -> str:
        newer = len(rows) - shown
        return (
            f"Only the first {shown} of these {len(rows)} messages are shown, to fit one "
            f"tool reply. Call get_chat_session again with the same arguments and "
            f"max_messages={newer} to read the last {newer}; a message added since this "
            "read moves that window."
        )

    def render(page: dict[str, Any]) -> str:
        lines = [header, ""]
        if page["next_offset"] < len(rows):
            lines += [note(page["next_offset"]), ""]
        for row in page["entries"]:
            lines += [row, ""]
        return mcp_core._redact_history_output("\n".join(lines))

    ceiling = MAX_RESPONSE_LEN if budget is None else min(budget, MAX_RESPONSE_LEN)
    text = render({"entries": rows, "next_offset": len(rows)})
    # One message has no boundary to cut at, so it goes out whole for the tool layer to cut.
    if len(rows) == 1 or len(text) * 3 <= ceiling:
        return text
    if len(sanitize_string(text)) <= ceiling:
        return text
    # Sized by raw length, so the render below is usually the only one: fit_page_reply
    # returns it when it fits, and leaves more out when sanitizing lengthens it.
    # shortcut: text sanitizing shrinks (hidden characters) keeps fewer messages than
    # would fit; size by the sanitized rows if such chats turn up.
    limit = MAX_READ_REPLY_CHARS if budget is None else min(budget, MAX_READ_REPLY_CHARS)
    room = limit - len(render({"entries": [], "next_offset": 0}))
    shown = 0
    while shown < len(rows) and room >= len(rows[shown]) + 2:
        room -= len(rows[shown]) + 2
        shown += 1
    if not shown:
        # The oldest message passes the budget alone: it goes first, under the note,
        # and the tool layer cuts it.
        return render({"entries": rows[:1], "next_offset": 1})
    page = {"entries": rows[:shown], "has_more": True, "next_offset": shown}
    return fit_page_reply(page, 0, render, budget)


def _get_tool_call_output(cl: ConversationLog, key: str, call_id: str, session_key: str) -> str:
    """One tool row's stored output, by ``meta.tool_call_id``, from *key*'s transcript.

    The row was redacted when it was stored; the reply is cut to
    ``TOOL_CALL_OUTPUT_MAX_CHARS`` and redacted again here, so one read cannot undo a
    trim. Read through the guarded derivation seam, rotated archives included, so a
    transcript tightened to private after the checks above is still refused.
    """

    def _log(outcome: str) -> None:
        mcp_core.sel().log_tool_invocation(
            session_key=session_key,
            source="mcp",
            tool_name="get_chat_session",
            outcome=outcome,
            metadata={"tool_call_id": True},
        )

    try:
        rows, _keys = cl.derive_messages_chained_full_with_keys(key)
    except TranscriptBusy:
        _log("busy")
        return "That conversation is being written right now; try again in a moment."
    except TranscriptWithheld:
        _log("refused_incognito")
        return "That conversation is private (incognito/temporary) and cannot be read."
    for row in reversed(rows):
        meta = row.get("meta")
        if row.get("role") == "tool" and isinstance(meta, dict):
            if meta.get("tool_call_id") == call_id:
                output = meta.get("output")
                label = str(row.get("content") or "").strip()
                text = output if isinstance(output, str) and output else "(no output stored)"
                if len(text) > TOOL_CALL_OUTPUT_MAX_CHARS:
                    cut = len(text) - TOOL_CALL_OUTPUT_MAX_CHARS
                    text = text[:TOOL_CALL_OUTPUT_MAX_CHARS] + f"\n…[{cut:,} more chars not shown]"
                _log("success")
                return mcp_core._redact_history_output(
                    f"Tool call `{call_id}` ({label}) output:\n\n{text}"
                )
    _log("not_found")
    return "No tool call with that tool_call_id in that conversation."


def _utc_minute(stamp: object) -> str:
    """*stamp* as a UTC minute; a naive ISO value is read as local time, an unparsable one is cut to 16 chars."""
    try:
        parsed_utc = datetime.fromisoformat(str(stamp)).astimezone(UTC)
    except (ValueError, OverflowError, OSError):
        return str(stamp)[:16]
    return f"{parsed_utc:%Y-%m-%dT%H:%M} UTC"


#: Per session directory, the log :func:`list_sessions`, the listing of
#: :func:`search_chat_history` and a ``tool_call_id`` read of :func:`get_chat_session`
#: read through, kept for the process. It caches what the disk holds, never anything
#: about a caller: each call still resolves and filters by its own session. Its per-file
#: caches are checked against each transcript's stat, so a repeat listing reads only what
#: changed. A ``tool_call_id`` read leaves that session's parsed rows in the log's
#: bounded, idle-swept transcript cache.
#: shortcut: those caches hold ``history_cache._METADATA_CACHE_MAX`` transcripts, so a
#: larger directory still opens every transcript per listing; answer from a stat-reconciled
#: listing index when such homes are common.
_LISTING_LOGS: dict[Path, ConversationLog] = {}


def _listing_log() -> ConversationLog:
    directory = _sessions_dir()
    log = _LISTING_LOGS.get(directory)
    if log is None:
        log = ConversationLog(directory)
        _LISTING_LOGS[directory] = log
    return log


def _chain_log() -> ConversationLog:
    """:func:`_listing_log`, with its tab chain index marked stale for one chained read.

    This process writes no transcript, so nothing here marks the index stale when
    another writer adds a chain member. The rebuild after the mark stats every
    transcript and re-reads the metadata line only of those whose stamp moved, so
    the read finds the chain a new log would find without opening every transcript.
    """
    log = _listing_log()
    log.invalidate_tab_id_cache()
    return log


def list_sessions(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, LIST_SESSIONS_SCHEMA)
    session_key, refusal = mcp_core.require_strict_session_key(
        "Error: session listing requires an established session."
    )
    if refusal:
        return refusal
    refusal, budget = _owner_history_refusal(session_key)
    if refusal:
        return refusal
    limit = args.get("limit", 20)
    all_workspaces = args.get("all_workspaces", False)
    summarize = args.get("summarize", False)
    crew = args.get("crew")
    if crew:
        # Remote crew scope: list that crew's sessions over the tunnel.
        # 'summarize' (LLM pass on local sessions) does not apply in crew mode.
        refusal = _refuse_crew_read(session_key, "list_sessions")
        if refusal:
            return refusal
        return _crew_list_sessions(crew, limit, session_key, budget)

    cl = _listing_log()
    list_ws: str | None = None if all_workspaces else mcp_core._caller_workspace(cl, session_key)

    rows: list[dict] = []
    # The scan, not the listing index: this process writes no transcript, so the
    # index would see each gateway append only after its background reconcile.
    # Conversations only: one fire of a stateless cron job is not one, and
    # ``_searchable`` is the rule session search already applies.
    for meta in _searchable(cl.list_sessions()):
        key = meta.get("key", "")
        if not key:
            continue
        if mcp_core._history_is_incognito(meta):
            continue  # incognito/temporary never surface
        if list_ws is not None:
            # list_sessions() rows omit `workspace`, so scope off the full
            # metadata line (mirrors search_chat_history). Runs in the MCP
            # process, not the gateway loop, so the extra read is fine.
            if mcp_core._ws_bucket(cl.get_metadata(key).get("workspace")) != list_ws:
                continue  # fail-closed workspace scoping
        rows.append(meta)
        if len(rows) >= limit:
            break

    if not rows:
        mcp_core.sel().log_tool_invocation(
            session_key=session_key,
            source="mcp",
            tool_name="list_sessions",
            outcome="no_results",
        )
        return "No sessions found in this workspace yet."

    # Opt-in: ask the gateway (which owns the LLM background session) to
    # generate fresh one-line summaries for the returned keys. Best-effort —
    # any failure falls back to titles, so the list is always returned.
    summaries: dict[str, str] = {}
    if summarize:
        resp = mcp_core._post(
            "/api/sessions/summarize",
            {"keys": [r["key"] for r in rows]},
            timeout=120,
            session_key=session_key,
        )
        if isinstance(resp, dict) and isinstance(resp.get("summaries"), dict):
            summaries = {str(k): str(v) for k, v in resp["summaries"].items() if v}

    scope_label = "across all workspaces" if all_workspaces else "in this workspace"
    listed: list[tuple[str, str]] = []
    for r in rows:
        key = r["key"]
        title = r.get("title") or key
        agent = r.get("agent")
        size = _transcript_size(r.get("size_bytes"))
        created = r.get("created", "")
        last_active = r.get("modified")
        meta_bits = []
        if agent:
            meta_bits.append(f"agent={agent}")
        if size:
            meta_bits.append(size)
        if isinstance(last_active, int | float) and last_active > 0:
            last_active_utc = datetime.fromtimestamp(last_active, UTC)
            meta_bits.append(f"last active {last_active_utc:%Y-%m-%dT%H:%M} UTC")
        if created:
            meta_bits.append(f"created {_utc_minute(created)}")
        rest = f"  ·  `{key}`\n_{'  ·  '.join(meta_bits)}_"
        summary = summaries.get(key)
        if summary:
            rest += f"\n\n{summary}"
        listed.append((title, rest))

    output = _listing_reply(f"\U0001f5c2\ufe0f Sessions {scope_label}", listed, budget)
    mcp_core.sel().log_tool_invocation(
        session_key=session_key,
        source="mcp",
        tool_name="list_sessions",
        outcome="success",
        metadata={"result_count": len(rows), "summarized": len(summaries)},
    )
    return output


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    "search_chat_history": search_chat_history,
    "get_chat_session": get_chat_session,
    "list_sessions": list_sessions,
}
