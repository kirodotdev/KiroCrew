"""The chat-history search tool's helpers: incognito transcripts, output redaction,
date parsing, the caller's workspace bucket, and the snippet a match is shown with.

:mod:`kiro_crew.mcp_core` stays the import path and the patch surface; see
:mod:`kiro_crew.mcp_core_parts`.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from datetime import datetime

from kiro_crew.context_assembly.replay import REPLAY_ROLES, is_steered_wake
from kiro_crew.history import is_incognito_transcript
from kiro_crew.history_search import (
    find_spelling,
    fold_clusters,
    snippet_needle_tiers,
    tiered_first_hit,
)
from kiro_crew.platform import redact_via_context as redact

# ── Chat-history search helpers (Phase 1: search_chat_history / get_chat_session) ──

_SNIPPET_RADIUS = 120  # chars of context kept on each side of a match


_SNIPPET_MAX_LEN = 320  # hard cap on a returned snippet


def _search_history_scan(query: str = "") -> int:
    """Upper bound on ranked candidates pulled from the backend for *query*.

    See :func:`kiro_crew.history_search.search_candidate_cap`.
    """
    from kiro_crew.history_search import search_candidate_cap

    return search_candidate_cap(query)


def _history_is_incognito(meta: dict) -> bool:
    """True if a session's memory_mode marks it private (never searchable).

    Dict-shaped convenience over :func:`kiro_crew.history.is_incognito_transcript`,
    the shared classifier — the predicate itself lives in history_derivation.py.
    """
    return is_incognito_transcript(meta.get("memory_mode"))


def _redact_history_output(text: str) -> str:
    """Apply the standard dual redaction to any chat-history tool output.

    Used on EVERY return path (including early-return error strings that echo an
    LLM-supplied session_key) so nothing reaches the dashboard unredacted.

    Routes through the context-aware :func:`redact` shim so the companion's extra
    credential patterns apply to verbatim chat-transcript egress; the Default
    ``CredentialPolicy`` delegates to ``security.redact`` (the same
    exfil-then-credential dual pass), so standalone is byte-for-byte unchanged.

    The chat output seam (``redaction_seams.CHAT``): in a process that has the owner's
    redaction setting published off, the output stays as written. The MCP server
    this tool runs in never publishes it, so there the output keeps redacting.
    """
    from kiro_crew import redaction_seams

    with redaction_seams.output_seam(redaction_seams.CHAT):
        return redact(text)


def _parse_iso_date_epoch(date_str: str) -> float | None:
    """Parse a YYYY-MM-DD string to the epoch that day starts at in the default zone.

    The zone is the one the agent's ``[CURRENT DATE]`` line names, so "today" is the
    same day on both sides. None on bad input.
    """
    from kiro_crew.cron_service.schedule import get_local_tz

    try:
        return datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=get_local_tz()[1]).timestamp()
    except (ValueError, TypeError):
        return None


def _ws_bucket(meta_ws: object) -> str:
    """Normalize a session's workspace value to a comparable bucket.

    ``update_metadata`` accepts arbitrary JSON for ``workspace``; a non-string
    (or empty) value must bucket to "default" rather than compare unequal to a
    real workspace name and silently hide the session from its owner.
    """
    return meta_ws if isinstance(meta_ws, str) and meta_ws else "default"


def _caller_workspace(cl: "object", session_key: str) -> str:
    """Resolve the calling session's workspace bucket for scope filtering.

    Read from the caller's own session metadata (normalized via _ws_bucket).
    Known limitation: on a brand-new session whose metadata file has not been
    written yet, this returns "default". A multi-workspace caller in that narrow
    window is scoped to the default bucket (fail-CLOSED — they see fewer results,
    never another workspace's). Fully fixing it needs the gateway to carry the
    workspace in CallerContext (the register payload does not today), so it is
    tracked as a separate gateway change rather than papered over here.
    """
    if not session_key:
        return "default"
    return _ws_bucket(cl.get_metadata(session_key).get("workspace"))  # type: ignore[attr-defined]


#: The rows an excerpt comes from: the ones ``get_chat_session`` returns, so a hit's
#: excerpt is text the caller can read in the thread (an ``inject`` row is a
#: ``/note`` breadcrumb or a prompt delivered into the chat; a steered wake is left
#: out, ``is_steered_wake``).
_HISTORY_SNIPPET_ROLES = REPLAY_ROLES


def _casefold_match_span(
    text: str, needle_cf: str, *, after_digit: bool = False
) -> tuple[int, int] | None:
    """Locate *needle_cf* (already folded) inside *text* using the search fold.

    Returns ``(start, end)`` source indices into *text* for the first match, or
    ``None``. Unlike ``re.search(..., re.IGNORECASE)`` — which does only simple
    per-character case mapping — this mirrors :func:`~kiro_crew.history_search.fold_text`
    (NFKC, then ``str.casefold``) so multi-char folds (``ß`` ↔ ``ss``, ``ﬃ`` ↔
    ``ffi``) and composed/decomposed spellings (``é`` ↔ ``e`` plus U+0301) match,
    keeping the wrap matcher consistent with the fold that picked the hit.
    """
    if not needle_cf:
        return None
    cf_text, source_starts, folded_starts = fold_clusters(text)
    # The anchor's own rule: a digit-bounded spelling skips a match inside a longer
    # number, one the window's cut splits included (*after_digit*).
    cf_start = find_spelling(cf_text, needle_cf, after_digit=after_digit)
    if cf_start < 0:
        return None
    cf_end = cf_start + len(needle_cf)
    # A match can start or end inside a run of source characters that fold
    # together (a decomposed letter, or ``ß``); widen it to that run's edges so
    # the wrap never splits a source character.
    first = bisect_right(folded_starts, cf_start) - 1
    last = bisect_left(folded_starts, cf_end)
    end = source_starts[last] if last < len(source_starts) else len(text)
    return source_starts[first], end


def _snippet_contents(messages: list[dict]) -> Iterator[str]:
    """The non-empty content strings of *messages*' recall rows, in order.

    Only that content is surfaced (mirroring get_chat_session), so the snippet is
    the human-facing context, not a tool/system trace blob.
    """
    for content, _row in _snippet_rows(messages):
        yield content


def _snippet_rows(messages: list[dict]) -> Iterator[tuple[str, dict]]:
    """Each recall row of *messages* with its non-empty content, in order."""
    for m in messages:
        if str(m.get("role", "")).lower() not in _HISTORY_SNIPPET_ROLES or is_steered_wake(m):
            continue
        content = m.get("content")
        if isinstance(content, str) and content:
            yield content, m


def _scrub_snippet(text: str) -> str:
    """*text* with every fence (dashed turn fences too), prompt-boundary and
    ``[from: ...]`` look-alike neutralized.

    A snippet can be another person's words (a co-member in a shared Crew), so it
    must not be able to frame itself as the host's text or as a message from
    someone else.
    """
    # Imported here: the MCP listing loads this module, and its import budget is capped.
    from kiro_crew.context_assembly.markers import (
        _neutralize_dashed_turn_fences,
        neutralize_sender_tag,
        neutralize_untrusted_text,
    )

    return neutralize_sender_tag(_neutralize_dashed_turn_fences(neutralize_untrusted_text(text)))


def _snippet_author(row: dict) -> str:
    """``Written by NAME (login): `` for a user row a person wrote, else ``""``.

    The prompt names such a writer (``attribution.sender_line``); a search snippet
    of the same row says who wrote it: any person other than the owner's local
    dashboard tokens, whose rows carry no label. The owner's own tailnet login is known only to
    the gateway, not to this process, so a row the owner wrote over the tailnet is
    labelled with the owner's own name. The label is scrubbed like the snippet: a
    display name is the writer's own text.
    """
    from kiro_crew.shared_crew.attribution import _label, is_person, message_author, person_label
    from kiro_crew.shared_crew.owner import local_owner_principal_ids

    if str(row.get("role", "")).lower() != "user":
        return ""
    author = message_author(row.get("meta"))
    if not is_person(author) or author.id in local_owner_principal_ids():
        return ""
    name = person_label(author) or "unknown"
    login = _label(author.display.login)
    shown = f"{name} ({login})" if login and login != name else name
    return f"Written by {_scrub_snippet(shown)}: "


def _extract_history_snippet(messages: list[dict], needle: str) -> str:
    """Return a bounded snippet around the best recall-row match of query *needle*.

    The anchor is picked by :func:`~kiro_crew.history_search.tiered_first_hit`
    and the matched substring is delimited with ``<<<...>>>``. Text cut from
    either side of the match, by the window or by the length cap, is marked with
    ``…``; a match the cap cuts ends the snippet with its closing ``>>>`` instead.
    Returns "" when no eligible message content contains the needle (e.g. it only
    matched the title).
    """
    # A blank needle matches at 0 in every message and would wrap junk in
    # <<<>>>. Upstream already rejects it; guard again since this is callable
    # on its own.
    if not needle.strip():
        return ""
    # Same parse as search_sessions, which can match a session on scattered
    # needles; a whole-phrase search here would then find nothing and drop the
    # snippet for multi-word queries. Tiers go best signal first (phrase and
    # verbatim runs, then terms, words and CJK bigrams, then single
    # characters) so the excerpt centers on the best hit.
    tiers = snippet_needle_tiers(needle)
    if not tiers:
        return ""
    pairs = list(_snippet_rows(messages))
    places: list[int] = []
    found = tiered_first_hit([content for content, _row in pairs], tiers, places)
    if found is None:
        return ""
    row = pairs[places[-1]][1] if places else {}
    # Imported here: a module-level name of this owner is served by the facade.
    from kiro_crew.search_shown_text import installed_text

    # The whole message first: a rule can need a label the window leaves out.
    content = installed_text(found[0])
    content, idx, needle_cf = tiered_first_hit([content], tiers) or (content, 0, "")
    start = max(0, idx - _SNIPPET_RADIUS)
    # The match's source text can run up to three characters per folded one
    # (conjoining Hangul jamo), so the window is cut past that, not at the fold's length.
    end = min(len(content), idx + 3 * len(needle_cf) + _SNIPPET_RADIUS)
    seg = content[start:end]
    # Redact BEFORE inserting <<<...>>> markers: marker insertion would
    # split a credential/URL token and defeat the contiguous-match
    # redactors, so a query that is a substring of a secret in stored
    # content could leak it.
    seg = _scrub_snippet(_redact_history_output(seg))
    # Find the span with the SAME full casefold that picked the hit. A
    # case-insensitive regex maps one char at a time and misses multi-char
    # folds (ß→ss), which would leave the snippet without <<<...>>>.
    span = _casefold_match_span(seg, needle_cf, after_digit=content[start - 1 : start].isdigit())
    lead = "…" if start > 0 else ""
    if span:
        s, e = span
        seg = seg[:s] + "<<<" + seg[s:e] + ">>>" + seg[e:]
    body = lead + seg
    result = body + ("…" if end < len(content) else "")
    author = _snippet_author(row)
    # The label counts against the cap, so every snippet fits the same length.
    cap = _SNIPPET_MAX_LEN - len(author)
    if len(result) <= cap:
        return author + result
    # The length cap cuts text, so one character stays free for the "…" that says
    # the message goes on. A long query can make the cut land between the markers;
    # re-close so no "<<<" dangles. Judge by where the markers went, not by
    # searching the text, which may hold its own "<<<" or ">>>".
    room = cap - 1
    if span and len(lead) + s + 3 <= room < len(lead) + e + 6:
        return author + body[: cap - 3] + ">>>"
    return author + body[:room] + "…"
