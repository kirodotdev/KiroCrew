"""Keep a Kiro Crew compaction notice, which can hold a summary, off a channel.

:class:`~kiro_crew.messaging.driver.TurnDriver` passes a turn's text through
:class:`_CompactionNoticeFilter`; a replay of saved text asks
:func:`is_internal_compaction_notice`. Callers import both from ``messaging.driver``.
"""

from __future__ import annotations

# These are Kiro Crew-generated status prefixes, not model-authored prose. A
# legacy dashboard transcript can contain the completed summary as an assistant
# message; after a cold resume that provenance is lost and kiro-cli can echo it
# back as an ordinary text chunk. The channel boundary is the last layer that
# still knows the destination is external, so reserve the prefixes and replace
# the internal summary with a terse user-safe status. The dashboard does not use
# TurnDriver and retains its authoritative transcript/audit record.
# Current writers lead with no glyph; the U+2705 forms are what saved
# transcripts and older gateways carry, so both stay reserved.
_COMPACTION_NOTICE_PREFIXES = (
    "\u2705 Conversation compacted:",  # emoji-ok: old saved lead
    "Conversation compacted:",
    "\u2705 Compacted:",  # emoji-ok: old saved lead
)
_COMPACTION_NOTICE_REPLACEMENT = "Context compacted."
_COMPACTION_PROBE_MAX = max(map(len, _COMPACTION_NOTICE_PREFIXES)) + 64


def is_internal_compaction_notice(text: str) -> bool:
    """Return whether *text* starts with a reserved summary-bearing notice."""
    probe = (text or "").lstrip()
    return any(probe.startswith(prefix) for prefix in _COMPACTION_NOTICE_PREFIXES)


class _CompactionNoticeFilter:
    """Classify a streamed turn before exposing its leading text.

    Only a whole-turn reserved prefix is suppressed. Ordinary mentions later in
    an answer and the user-facing ``[OPTIONS: ...]`` trailer pass unchanged.
    """

    __slots__ = ("_buffer", "_decided", "_suppress")

    def __init__(self) -> None:
        self._buffer = ""
        self._decided = False
        self._suppress = False

    def feed(self, chunk: str) -> str:
        if not chunk or self._suppress:
            return ""
        if self._decided:
            return chunk
        self._buffer += chunk
        probe = self._buffer.lstrip()
        if is_internal_compaction_notice(self._buffer):
            self._buffer = ""
            self._suppress = True
            return _COMPACTION_NOTICE_REPLACEMENT
        if (
            not probe or any(prefix.startswith(probe) for prefix in _COMPACTION_NOTICE_PREFIXES)
        ) and (len(self._buffer) <= _COMPACTION_PROBE_MAX):
            return ""
        self._decided = True
        out, self._buffer = self._buffer, ""
        return out

    def flush(self) -> str:
        if self._suppress:
            return ""
        out, self._buffer = self._buffer, ""
        self._decided = True
        return out
