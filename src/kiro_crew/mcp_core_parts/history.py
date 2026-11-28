"""The chat-history search tool's helpers: incognito transcripts, output redaction,
date parsing, the caller's workspace bucket, and the snippet a match is shown with.

:mod:`kiro_crew.mcp_core` stays the import path and the patch surface; see
:mod:`kiro_crew.mcp_core_parts`.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timezone

from kiro_crew.history import is_incognito_transcript
from kiro_crew.history_search import fold_search_text, snippet_needle_tiers, tiered_first_hit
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
    """Parse a YYYY-MM-DD string to a UTC midnight epoch. None on bad input."""
    try:
        return datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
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


_HISTORY_SNIPPET_ROLES = frozenset({"user", "assistant"})


def _casefold_match_span(text: str, needle_cf: str) -> tuple[int, int] | None:
    """Locate *needle_cf* (already casefolded) inside *text* using full casefolding.

    Returns ``(start, end)`` source indices into *text* for the first match, or
    ``None``. Unlike ``re.search(..., re.IGNORECASE)`` — which does only simple
    per-character case mapping — this mirrors ``str.casefold`` so multi-char
    folds (e.g. ``ß`` ↔ ``ss``, ``ﬃ`` ↔ ``ffi``) match, keeping the wrap matcher
    consistent with the ``str.casefold().find`` selection above. ``str.casefold``
    is a per-character homomorphism, so casefolded offsets map back to source
    character boundaries. The fold also NFC-composes (``fold_search_text``), so a
    decomposed pair such as ``e`` plus U+0301 is one folded character, and the
    span ends after every source character that composes into its last one.
    """
    if not needle_cf:
        return None
    cf_text = fold_search_text(text)
    cf_start = cf_text.find(needle_cf)
    if cf_start < 0:
        return None
    cf_end = cf_start + len(needle_cf)

    def folded_len(k: int) -> int:
        """Length of the fold of ``text[:k]``; it never shrinks as ``k`` grows."""
        return len(fold_search_text(text[:k]))

    def first_boundary_at_least(target: int) -> int:
        low, high = 0, len(text)
        while low < high:
            mid = (low + high) // 2
            if folded_len(mid) >= target:
                high = mid
            else:
                low = mid + 1
        return low

    def last_boundary_at_most(target: int) -> int:
        low, high = 0, len(text)
        while low < high:
            mid = (low + high + 1) // 2
            if folded_len(mid) <= target:
                low = mid
            else:
                high = mid - 1
        return low

    # Map casefolded offsets to source char boundaries by bisecting on the prefix
    # fold: a prefix scan per boundary would be quadratic in the message length. The
    # start is the last boundary whose prefix folds to no more than the match start:
    # an offset mid-expansion falls back to the enclosing character, and a combining
    # mark that composes into the character before the match stays with it, so the
    # wrap never splits a source character.
    start = last_boundary_at_most(cf_start)
    end = first_boundary_at_least(cf_end)
    while end < len(text) and folded_len(end + 1) == folded_len(end):
        end += 1
    return start, end


def _snippet_contents(messages: list[dict]) -> Iterator[str]:
    """The non-empty user/assistant content strings of *messages*, in order.

    Only that content is surfaced (mirroring get_chat_session), so the snippet is
    the human-facing context, not a tool/system trace blob.
    """
    for m in messages:
        if str(m.get("role", "")).lower() not in _HISTORY_SNIPPET_ROLES:
            continue
        content = m.get("content")
        if isinstance(content, str) and content:
            yield content


def _extract_history_snippet(messages: list[dict], needle: str) -> str:
    """Return a bounded snippet around the best user/assistant match of query *needle*.

    The anchor is picked by :func:`~kiro_crew.history_search.tiered_first_hit`
    and the matched substring is delimited with ``<<<...>>>``. Returns "" when no
    eligible message content contains the needle (e.g. it only matched the title).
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
    found = tiered_first_hit(_snippet_contents(messages), tiers)
    if found is None:
        return ""
    content, idx, needle_cf = found
    start = max(0, idx - _SNIPPET_RADIUS)
    end = min(len(content), idx + len(needle_cf) + _SNIPPET_RADIUS)
    seg = content[start:end]
    # Redact BEFORE inserting <<<...>>> markers: marker insertion would
    # split a credential/URL token and defeat the contiguous-match
    # redactors, so a query that is a substring of a secret in stored
    # content could leak it.
    seg = _redact_history_output(seg)
    # Find the span with the SAME full casefold that picked the hit. A
    # case-insensitive regex maps one char at a time and misses multi-char
    # folds (ß→ss), which would leave the snippet without <<<...>>>.
    span = _casefold_match_span(seg, needle_cf)
    lead = "…" if start > 0 else ""
    if span:
        s, e = span
        seg = seg[:s] + "<<<" + seg[s:e] + ">>>" + seg[e:]
    seg = lead + seg + ("…" if end < len(content) else "")
    result = seg[:_SNIPPET_MAX_LEN]
    # A long query can make the length cap cut between the markers; re-close
    # so no "<<<" dangles. Judge by where the markers went, not by searching
    # the text, which may hold its own "<<<" or ">>>".
    if span and len(lead) + s + 3 <= _SNIPPET_MAX_LEN < len(lead) + e + 6:
        result = result[: _SNIPPET_MAX_LEN - 3] + ">>>"
    return result
