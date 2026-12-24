"""Whether a raw JSON-RPC error frame is a spent Kiro usage limit.

A frame from Kiro CLI or the KAS engine is a spent limit when any of these holds:

- ``data.errorType`` is one of :data:`~kiro_crew.usage_limit_contract.LIMIT_ERROR_TYPES`
  (KAS sends ``UsageLimitReachedError`` for a quota refusal whose reason it knows,
  whatever its sentence says; the contract module says what it sends for the rest);
- the text matches the shared usage-limit pattern (``_RE_USAGE_LIMIT``);
- the text is one of the two Kiro sentences that pattern misses: an hourly limit,
  and a "5-hour usage limit".

The frame names no window and no reset. Which window is spent, and when it opens
again, comes from the next GetUsageLimits reading
(:func:`kiro_crew.usage_limit_pause.request_usage_refresh`).

The check runs only for the Kiro family, named one by one: a Claude seat's "5-hour
limit" is Anthropic's window, not Kiro's.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from kiro_crew.acp.structured_error_data import provider_data_text
from kiro_crew.acp.transport_errors_classification import _RE_USAGE_LIMIT
from kiro_crew.acp.types import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.usage_limit_contract import LIMIT_ERROR_TYPES

#: The harnesses whose limit frames are Kiro's. ``""`` is the Kiro id: the raise
#: path's callers with no backend in reach are on the shared Kiro runtime
#: (``transport_errors._raise_acp_error``).
KIRO_LIMIT_BACKENDS: frozenset[str] = frozenset({"", ACP_BACKEND_KIRO, ACP_BACKEND_KAS})

# The Kiro limit sentences ``_RE_USAGE_LIMIT`` does not match: the engine's message
# for an hourly reason, and a 5-hour sentence that puts "usage" before "limit".
_RE_KIRO_LIMIT_GAP = re.compile(
    r"\bhourly\s+(?:usage\s+)?limit\b|\b(?:5|five)[\s-]?hour\s+usage\s+limit\b",
    re.IGNORECASE,
)


def is_kiro_limit(error: object, backend: str) -> bool:
    """Whether raw JSON-RPC *error* is a spent Kiro usage limit on *backend*.

    False for a harness outside :data:`KIRO_LIMIT_BACKENDS` and for a frame that is
    no limit. Never raises.
    """
    if backend not in KIRO_LIMIT_BACKENDS or not isinstance(error, Mapping):
        return False
    data = error.get("data")
    error_type = data.get("errorType") if isinstance(data, Mapping) else None
    if isinstance(error_type, str) and error_type in LIMIT_ERROR_TYPES:
        return True
    text = f"{provider_data_text(error)} {error.get('message', '') or ''}"
    return bool(_RE_USAGE_LIMIT.search(text) or _RE_KIRO_LIMIT_GAP.search(text))
