"""The provider text of an ACP error frame whose ``data`` is a structured object.

Most backends put the provider's own error string in ``data``::

    {"code": -32603, "message": "Internal error", "data": "<provider text>"}

Kiro CLI 3.0.0 (and the KAS engine behind it) moves that string to ``message``
and sends a machine-readable object in ``data`` instead::

    {"code": -32000,
     "message": "The monthly usage limit has been reached ...",
     "data": {"errorType": "MonthlyLimitError", "retryErrorType": "..."}}

The readers in ``transport_errors`` match several provider patterns against the
``data`` field only, so a phrase echo in JSON-RPC boilerplate cannot flip a
verdict. For this shape the field held only the object's ``repr``, so the
provider sentence was lost from the usage-limit row and the "temporarily
unavailable" retry never matched. :func:`provider_data_text` returns the text
those readers should treat as the provider field.

opencode does the same for a provider failure it relays, with its own key::

    {"code": -32603,
     "message": "Internal error: <provider text>",
     "data": {"errorName": "APIError", "service": "session"}}

so the many-image pixel cap, among others, reached the user as the raw frame.

Only these shapes are read differently: a ``data`` mapping that names a string
``errorType`` or ``errorName``, next to a ``message`` that is not the fixed
``Internal error`` boilerplate. A string ``data``, an ``errorKind`` mapping (claude-agent-acp) and
a frame with no ``data`` read exactly as before.

The structured readers that tag an ``AcpError`` live here too: ``errorKind``
(claude-agent-acp's provider answers) and the ACP SDK's unknown-session answer.

Split out of ``transport_errors.py`` to keep that module under the file-line cap.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

#: KAS's ``data.errorType`` for a request that failed on the network path:
#: ``ClientNetworkError`` (KAS's name for ECONNREFUSED, ETIMEDOUT, ECONNABORTED or a
#: timeout), ``NetworkUnreachableError`` (ENOTFOUND, EAI_AGAIN, ENETUNREACH or
#: EHOSTUNREACH) and ``ServerConnectionResetError`` (ECONNRESET or EPIPE). The
#: ``message`` beside it names no such code, so the classifiers read the type name,
#: which :func:`provider_data_text` keeps in the ``repr``.
_RE_KAS_NETWORK_ERROR = re.compile(
    r"\b(?:ClientNetworkError|NetworkUnreachableError|ServerConnectionResetError)\b"
)

#: The ``data`` of the error reply the runtime hands a session in place of a chat
#: prompt reply it dropped as oversize. ``transport_errors`` shows that error's
#: ``message`` as one plain sentence (the byte counts stay in the reader's log),
#: still through its credential redaction, since a backend can send it too.
OVERSIZE_REPLY_DATA = "kirocrew:oversize-reply-dropped"


#: What the person reads for :func:`is_unexplained_internal_error`.
UNEXPLAINED_INTERNAL_ERROR_TEXT = (
    "The agent stopped this turn with an internal error and gave no reason. A firewall "
    "or a lost network connection can cause this. Send your message again to go on."
)


def is_unexplained_internal_error(error: object) -> bool:
    """True for ``{"message": "Internal error", "data": {}}``: a frame that says nothing.

    KAS answers so for a failure it has no name for, among them the EACCES that Windows
    gives a connection its firewall blocks. The cause is unknown, so it is not retried.
    """
    if not isinstance(error, dict):
        return False
    message = error.get("message")
    data = error.get("data")
    return (
        isinstance(data, Mapping)
        and not data
        and isinstance(message, str)
        and message.strip().lower() == "internal error"
    )


def structured_data_prose(error: object) -> str:
    """The provider sentence of a structured-``data`` frame, or "" for any other shape."""
    if not isinstance(error, dict):
        return ""
    data = error.get("data")
    if not isinstance(data, Mapping):
        return ""
    if not isinstance(data.get("errorType"), str) and not isinstance(data.get("errorName"), str):
        return ""
    message = error.get("message")
    if not isinstance(message, str):
        return ""
    prose = message.strip()
    # -32603's canonical message carries no provider text; keep the old reading.
    if prose.lower() == "internal error":
        return ""
    return prose


def provider_data_text(error: object) -> str:
    """The text the ``data``-scoped provider patterns are matched against.

    ``str(error["data"])`` as before, with the provider sentence put in front when
    the frame is the structured-``data`` shape :func:`structured_data_prose` reads.
    The ``repr`` is kept after it so the readers that key on ``errorType`` tokens
    (``MonthlyLimitError``) still see them.
    """
    data = str(error.get("data", "") or "") if isinstance(error, dict) else ""
    prose = structured_data_prose(error)
    return f"{prose} {data}" if prose else data


def _error_kind_from_frame(error: object) -> str:
    """Return the structured ``errorKind`` a raw ACP frame's ``data`` carries.

    claude-agent-acp names some provider answers with a machine-readable kind
    alongside the prose (``{"code": -32603, "message": "Internal error",
    "data": {"errorKind": "cloud_credential_error"}}`` -- the same field the
    ``{'errorKind': 'unknown'}`` wrapper note at
    ``transport_errors_classification._RE_5XX_HINT`` describes). Only a ``data`` that
    IS a mapping is read: the formatter pastes a non-mapping ``data`` verbatim into the
    user-visible message, so matching the kind out of that string would be the prose
    path structured readers exist to avoid. Returns "" when the frame names no kind.
    """
    if not isinstance(error, dict):
        return ""
    data_field = error.get("data")
    if isinstance(data_field, dict):
        kind = data_field.get("errorKind")
        return kind if isinstance(kind, str) else ""
    return ""


#: The message of a credential the model provider refused, with the provider's own text.
CREDENTIALS_REFUSED_TEXT = (
    "The model provider refused the agent's credentials. Refresh them, then send "
    "your message again. Details: {detail}"
)


def frame_names_authentication_failure(error: object) -> bool:
    """True when a raw ACP frame names a rejected credential by its structured kind.

    claude-agent-acp 0.117.1 fails a prompt whose provider refused the
    credentials (an expired AWS token, among others) with ``{"code": -32603,
    "data": {"errorKind": "authentication_failed"}}``; earlier releases sent the same
    answer as ``-32000 Authentication required``. Its prose names the remedy's
    "proxy token" beside the provider's 403, so only the kind tells it from a proxy's
    own refusal.
    """
    return _error_kind_from_frame(error) == "authentication_failed"


def frame_is_unknown_session(error: object) -> bool:
    """True when a raw ACP frame says the backend holds no session under the asked id.

    The ACP SDK's ``RequestError.sessionNotFound``, which newer claude-agent-acp
    releases (verified on 0.107.0) send for a session they do not hold::

        {"code": -32002, "message": "Resource not found", "data": {"sessionId": "<id>"}}

    The same code with ``data: {"uri": ...}`` is the SDK's generic
    ``resourceNotFound`` and is not read as a lost session.
    """
    if not isinstance(error, dict) or error.get("code") != -32002:
        return False
    data_field = error.get("data")
    return isinstance(data_field, dict) and isinstance(data_field.get("sessionId"), str)
