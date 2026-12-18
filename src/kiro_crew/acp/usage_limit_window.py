"""Which Kiro usage window a spent-limit error frame names, and when it reopens.

Behind the ``usage_limit_windows`` Feature Preview, default off
(:func:`kiro_crew.usage_limit_contract.usage_limit_windows_on`). Off, or on any
harness outside the Kiro family, :func:`kiro_window_limit` answers ``None`` and the
raise path in ``transport_errors`` reads the frame exactly as it did before.

On, a frame from Kiro CLI or the KAS engine is a spent limit when any of these holds:

- ``data.errorType`` is one of :data:`~kiro_crew.usage_limit_contract.LIMIT_ERROR_TYPES`
  (KAS sends ``UsageLimitReachedError`` for every HTTP 402, whatever its sentence says);
- the text matches the shared usage-limit pattern (``_RE_USAGE_LIMIT``);
- the text is one of the two Kiro sentences that pattern misses: an hourly limit,
  and a "5-hour usage limit".

Its window comes from the assumed ``data`` reason
(:data:`~kiro_crew.usage_limit_contract.LIMIT_REASON_KEY`), else from the sentence
("5-hour", "weekly", "monthly"), else it is ``unknown``. Its reset comes from the
assumed ``data`` reset (:data:`~kiro_crew.usage_limit_contract.LIMIT_RESET_KEY`),
else from the sentence's "resets ..." clause, as before.

The window is read only for the Kiro family, named one by one: a Claude seat's "5-hour
limit" is Anthropic's window, not Kiro's, and a Codex limit names none.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from kiro_crew.acp.structured_error_data import provider_data_text
from kiro_crew.acp.transport_errors_classification import _RE_USAGE_LIMIT
from kiro_crew.acp.types import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.limit_reset import parse_limit_reset
from kiro_crew.usage_limit_contract import (
    LIMIT_ERROR_TYPES,
    LIMIT_REASON_KEY,
    LIMIT_RESET_KEY,
    UsageWindow,
    reset_at_from_wire,
    usage_limit_windows_on,
    window_from_wire,
)

#: The harnesses whose limit frames carry a Kiro window. ``""`` is the Kiro id: the
#: raise path's callers with no backend in reach are on the shared Kiro runtime
#: (``transport_errors._raise_acp_error``).
KIRO_LIMIT_BACKENDS: frozenset[str] = frozenset({"", ACP_BACKEND_KIRO, ACP_BACKEND_KAS})

# The Kiro limit sentences ``_RE_USAGE_LIMIT`` does not match: the engine's message
# for an hourly reason, and a 5-hour sentence that puts "usage" before "limit".
_RE_KIRO_LIMIT_GAP = re.compile(
    r"\bhourly\s+(?:usage\s+)?limit\b|\b(?:5|five)[\s-]?hour\s+usage\s+limit\b",
    re.IGNORECASE,
)

# The window a limit sentence names, first mention wins. An hour, a day and a
# session are none of the three windows, so they read as unknown.
_RE_TEXT_WINDOW = re.compile(
    r"\b(?P<five_hour>(?:5|five)[\s-]?hour)\b|\b(?P<weekly>weekly)\b|\b(?P<monthly>monthly)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class KiroLimit:
    """A spent Kiro limit: its window, and its reset in epoch seconds when known."""

    window: UsageWindow
    reset_at: float | None


def _window_from_text(text: str) -> UsageWindow:
    found = _RE_TEXT_WINDOW.search(text)
    if found is None or found.lastgroup is None:
        return UsageWindow.UNKNOWN
    return UsageWindow(found.lastgroup)


def kiro_window_limit(error: object, backend: str, *, now: float | None = None) -> KiroLimit | None:
    """The spent Kiro limit raw JSON-RPC *error* names, or ``None``.

    ``None`` for a harness outside :data:`KIRO_LIMIT_BACKENDS`, a frame that is no
    limit, or while the preview is off. Never raises: a frame it cannot read is
    ``None``. *now* is epoch seconds, for tests.
    """
    if backend not in KIRO_LIMIT_BACKENDS or not isinstance(error, Mapping):
        return None
    data = error.get("data")
    fields = data if isinstance(data, Mapping) else {}
    message = str(error.get("message", "") or "")
    text = f"{provider_data_text(error)} {message}"
    error_type = fields.get("errorType")
    if not (
        (isinstance(error_type, str) and error_type in LIMIT_ERROR_TYPES)
        or _RE_USAGE_LIMIT.search(text)
        or _RE_KIRO_LIMIT_GAP.search(text)
    ):
        return None
    if not usage_limit_windows_on():
        return None
    window = window_from_wire(fields.get(LIMIT_REASON_KEY))
    if window is UsageWindow.UNKNOWN:
        window = _window_from_text(text)
    moment = time.time() if now is None else now
    reset_at = reset_at_from_wire(fields.get(LIMIT_RESET_KEY), moment)
    if reset_at is None:
        # The sentence's own clause, read from the same text the raise path reads.
        reset_at = parse_limit_reset(
            f"{error.get('data', '')} {message}",
            None if now is None else datetime.fromtimestamp(now).astimezone(),
        )
    return KiroLimit(window=window, reset_at=reset_at)
