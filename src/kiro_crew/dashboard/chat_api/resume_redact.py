"""Read-side redaction of the rows a resume or an import brings back from History."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        _STRUCTURED_CONTENT_MAX_CHARS,
        _STRUCTURED_CONTENT_PLACEHOLDER,
        redact_credentials,
        redact_exfiltration_urls,
    )


def _normalise_structured_content(value: object) -> str:
    """Return a redacted STRING for a non-string ``content`` value.

    Serialises the value to JSON (so nested dict keys AND values are captured as
    text), then runs the same exfil-URL + credential redaction applied to a
    plain string ``content``. Never raises and never returns a non-string: a
    value that cannot be serialised (or is unexpectedly huge) collapses to a
    fixed placeholder, which is fail-closed (no unredacted bytes escape) and
    keeps the row serialisable by every downstream path.
    """
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        # Must never raise: ``default=str`` invokes ``str()``/``__repr__`` on
        # unknown objects, which a hostile/corrupt row can make raise anything
        # (not just TypeError/ValueError). Any failure collapses to the
        # placeholder -- fail-closed, no unredacted bytes escape.
        return _STRUCTURED_CONTENT_PLACEHOLDER
    # A pathologically large serialisation is dropped rather than run through the
    # GIL-held redactors: the row is malformed either way, and a placeholder is
    # the safe, cheap result.
    if len(text) > _STRUCTURED_CONTENT_MAX_CHARS:
        return _STRUCTURED_CONTENT_PLACEHOLDER
    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)
    return text


def _redact_history_rows(rows: list[dict], *, window_limit: int | None = None) -> list[dict]:
    """Content-redact non-user rows BEFORE construction, returning new rows.

    Redaction is regex-heavy and holds the GIL, so it must run where a yield
    corrupts nothing -- BEFORE any slot exists -- and it must be bounded by the
    rows that actually enter the live window, not the whole transcript.

    ``window_limit`` mirrors the materialiser's own windowing: only the newest
    ``window_limit`` rows become the live window that is re-serialized on the next
    save, so only those need redacting here. The older prefix is the FROZEN
    prefix -- already redacted at the write boundary, left verbatim on disk, and
    used only for ``_disk_older_count`` accounting (its content is never
    re-serialized) -- so redacting it would be transcript-sized GIL work on the
    loop for bytes that are never rewritten. Resume passes 500, so its cost is
    bounded by the window regardless of transcript length; import passes ``None``
    (every row enters the window and is persisted by its own save), and runs this
    off the loop (``asyncio.to_thread``) so its larger pass yields freely.

    Read-side redaction is DEFENSE-IN-DEPTH, not the primary protection: non-user
    content is redacted at the write boundary (``chat_runner``), so this covers
    rows written before a redaction rule existed, a hand-edited or legacy JSONL,
    or any write path that bypassed the boundary. It must not be dropped.

    User rows are left untouched (matching the write boundary, which redacts
    non-user text). A non-string ``content`` (legacy/corrupt JSONL, or nested
    multi-part content) is NORMALISED to a single redacted string by
    ``_normalise_structured_content`` rather than being passed through
    unredacted or kept as structure: resume is reachable for such rows precisely
    because this pass is defense-in-depth for transcripts a write-time rule never
    covered, so leaving a non-string row unscrubbed would let a credential in
    nested content (a value OR a dict key) reach a broadcaster, and keeping the
    structure would crash the downstream save/display paths that redact
    ``content`` as a string. Row dicts in the redacted window are shallow-copied so the
    caller's input is not mutated; a normalised structured row replaces only the
    top-level ``content`` on the copy, so no shared nested object is touched
    either. Prefix rows are returned as-is.
    """
    if window_limit is None or len(rows) <= window_limit:
        prefix: list[dict] = []
        window = rows
    else:
        prefix = rows[:-window_limit]
        window = rows[-window_limit:]
    out: list[dict] = list(prefix)
    for m in window:
        if m.get("role", "assistant") != "user":
            content = m.get("content", "")
            if isinstance(content, str):
                content, _ = redact_exfiltration_urls(content)
                content, _ = redact_credentials(content)
                m = {**m, "content": content}
            else:
                # Legacy/corrupt or nested multi-part content: normalise it to a
                # single redacted STRING (scrubbing dict keys and values alike)
                # rather than passing the structure through. Keeping the structure
                # would (a) leave dict keys unredacted and (b) crash the downstream
                # save/display paths, which call the string-only redactors on
                # ``content``. See ``_normalise_structured_content``.
                m = {**m, "content": _normalise_structured_content(content)}
        out.append(m)
    return out
