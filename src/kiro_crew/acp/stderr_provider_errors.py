"""Provider errors an ACP adapter reports only on its stderr.

Antigravity (``agy``) retries a provider 503 ("No capacity available for model
...") inside its own process and sends nothing on the ACP stream, so a turn
stalled that way reads as plain silence, and the stale-turn cutoff would end it
as a normal, empty completion. The stderr drain notes each such line here with
the time it arrived; the cutoff asks whether one arrived in the silent window
and, if so, ends the turn as a transient provider error instead, so the retry
ladders and the error tombstone apply and the caller can pick another model.
"""

from __future__ import annotations

import re
from collections import deque

from kiro_crew.acp.transport_errors import AcpError

# Markers of a provider-side failure the adapter retries on its own. Each is a
# fixed adapter or provider wording, never a bare status digit, so a byte count
# or an exit code in an unrelated stderr line cannot match.
_PROVIDER_ERROR_RE = re.compile(
    r"System step error \(HTTP 5\d\d\)|No capacity available for model|\bRESOURCE_EXHAUSTED\b"
)
# The quoted line is the provider's own text; keep the error message readable.
_QUOTE_LIMIT = 300


def is_provider_error_output(text: str) -> bool:
    """True when one stderr line reports a provider-side failure."""
    return _PROVIDER_ERROR_RE.search(text) is not None


class ProviderErrorLog:
    """The recent provider-error stderr lines of one agent process, timestamped."""

    def __init__(self, maxlen: int = 64) -> None:
        self._events: deque[tuple[float, str]] = deque(maxlen=maxlen)
        # Time of the newest entry the full ring evicted, so a count read
        # from the ring can say it is only a lower bound.
        self._last_evicted: float | None = None

    def note(self, when: float, line: str) -> None:
        """Record one provider-error line seen at monotonic time ``when``.

        The line is cut to ``_QUOTE_LIMIT`` here, where it is retained.
        """
        if len(line) > _QUOTE_LIMIT:
            line = line[:_QUOTE_LIMIT] + "…"
        if len(self._events) == self._events.maxlen:
            self._last_evicted = self._events[0][0]
        self._events.append((when, line))

    def since(self, start: float) -> list[tuple[float, str]]:
        """The recorded lines that arrived at or after monotonic time ``start``.

        At, not only after: a line read in the same clock tick as the last
        frame still belongs to the silence that follows it.
        """
        return [event for event in self._events if event[0] >= start]

    def evicted_since(self, start: float) -> bool:
        """True when the ring dropped a line that arrived at or after ``start``."""
        return self._last_evicted is not None and self._last_evicted >= start


def stale_turn_provider_error(
    log: ProviderErrorLog, silent_since: float, idle_secs: float
) -> AcpError | None:
    """The error a stale turn ends with when the provider failed during its silence.

    ``silent_since`` is when the last ACP frame arrived. None when no provider
    error was noted after it, so the cutoff keeps its normal completion.
    """
    events = log.since(silent_since)
    if not events:
        return None
    last = events[-1][1]
    count = f"at least {len(events)}" if log.evicted_since(silent_since) else str(len(events))
    return AcpError(
        f"Model provider error: the agent reported {count} provider error(s) "
        f"(overloaded or out of capacity) and sent nothing for {idle_secs:.0f}s; last: {last}",
        transient=True,
    )
