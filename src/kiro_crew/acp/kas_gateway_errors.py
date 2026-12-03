"""KAS's model-gateway errors, raised in KAS's own words.

An organization can send Kiro's model calls through its own model gateway. When
the gateway, the path to it, or the user's gateway key fails, KAS answers the
model call with a JSON-RPC error whose ``data.errorType`` names one of the types
in :data:`KAS_GATEWAY_ERROR_TYPES`, and whose ``message`` KAS wrote for the user,
with the gateway's own text where it sent any.

The text rules in ``transport_errors._raise_acp_error`` misread these messages:
``_RE_AUTH_STATUS`` reads the ``HTTP 401`` or ``HTTP 403`` a gateway answered as an
expired Kiro sign-in, and the 5xx and throttle patterns retry a call KAS already
retried against the gateway. So a frame of one of these types skips them. It is
raised with KAS's cleaned message, written for a person (``user_worded``), not
transient, with no sign-in, throttle, model or structural tag, and with
``AcpError.kas_gateway_error`` set so the text fallbacks that read an error's
message leave it alone.

Spec: acp-client.md, "KAS model-gateway errors".
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from typing import TYPE_CHECKING

from kiro_crew.acp.error_frames import _scrub, raw_error_detail

if TYPE_CHECKING:
    from kiro_crew.acp.transport_errors import AcpError

#: The ``data.errorType`` of every KAS error a model gateway causes: the gateway
#: answered with an error or no answer, the user's gateway key is missing, rejected
#: or unreadable, the account changed during the turn, the admin's gateway setting
#: cannot be used, or the gateway's response failed attestation. A wire contract
#: (kiro-agent's ``acp-type-covenant`` ``capabilities/gateway``), compared exactly.
KAS_GATEWAY_ERROR_TYPES: frozenset[str] = frozenset(
    {
        "GatewayAttestationError",
        "GatewayConfigurationError",
        "GatewayError",
        "GatewayKeyFileUnreadableError",
        "GatewayKeyFileUnwritableError",
        "GatewayKeyMissingError",
        "GatewayKeyRejectedError",
        "GatewayKeySwitchedError",
        "GatewayNoReplyError",
    }
)

#: The types whose fix is a gateway key: none is stored for the gateway, or the
#: gateway rejected the stored one. Their error offers key entry.
KAS_GATEWAY_KEY_ERROR_TYPES: frozenset[str] = frozenset(
    {"GatewayKeyMissingError", "GatewayKeyRejectedError"}
)

#: Longest KAS message the core raises, in characters, after cleaning.
GATEWAY_MESSAGE_MAX_CHARS = 500


def gateway_error_type(error: object) -> str:
    """The frame's ``data.errorType`` when it is a KAS gateway type, else ``""``."""
    data = error.get("data") if isinstance(error, Mapping) else None
    error_type = data.get("errorType") if isinstance(data, Mapping) else None
    return (
        error_type if isinstance(error_type, str) and error_type in KAS_GATEWAY_ERROR_TYPES else ""
    )


def _without_control_characters(text: str) -> str:
    """*text* with each control, format (bidi, zero-width) or line-separator character
    turned into a space."""
    return "".join(
        " " if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") else ch for ch in text
    )


def gateway_message(error: object, fallback: str) -> str:
    """The frame's ``message`` as the core shows it: scrubbed, one line, bounded.

    Exfiltration URLs and credentials are redacted first, on the text as sent, so
    no cut can split a secret into a fragment no pattern matches. Then control
    characters become spaces and the text is cut to
    :data:`GATEWAY_MESSAGE_MAX_CHARS`. *fallback* stands in for an empty message.
    """
    raw = error.get("message") if isinstance(error, Mapping) else None
    text = _without_control_characters(_scrub(raw if isinstance(raw, str) else "")).strip()
    return (text or fallback)[:GATEWAY_MESSAGE_MAX_CHARS]


def kas_gateway_error(error: object) -> AcpError | None:
    """The ``AcpError`` for a KAS gateway frame, or None for any other frame.

    Not transient: KAS already retried the call against the gateway where a retry
    could help, so no retry ladder resends the turn and model fallback does not
    start. The three transient subtypes are False rather than unclassified
    (``None``), so no reader falls back to matching the message.
    """
    error_type = gateway_error_type(error)
    if not error_type:
        return None
    from kiro_crew.acp.transport_errors import AcpError

    err = AcpError(gateway_message(error, error_type), transient=False, user_worded=True)
    err.connection_failure = err.throttle = err.server_error = False
    err.kas_gateway_error = error_type
    err.gateway_key_needed = error_type in KAS_GATEWAY_KEY_ERROR_TYPES
    # The frame, redacted, for the log line: its ``requestId`` is how support finds it.
    err.raw_detail = raw_error_detail(error)
    return err


def is_kas_gateway_error(exc: BaseException) -> bool:
    """Whether *exc* is a KAS gateway error, whose text no other rule may read."""
    error_type = getattr(exc, "kas_gateway_error", "")
    return isinstance(error_type, str) and bool(error_type)
