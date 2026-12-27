"""``ctx.is_restricted_session``: the host's memory write gate, both halves, for an app.

The host's memory write gate (``dashboard.handlers.memory._memory_write_gate``) judges a
request's session in two halves, in this order. ``_recognize_session`` first: a missing
``X-Session-Key``, a key no live slot, session, channel conversation or saved transcript
owns, a saved private mode, and a session running a turn a webhook message opened are
refused there, each with its own denial row, because the second half alone answers
``False`` for a key it does not know. Then
``_is_restricted_session``: an incognito or guest session, one that inherited a memory
mode other than persistent, a restricted slot, or a channel conversation marked private.

Every decision is recorded in the Security Event Log the way the gate records it, under
operation ``<app>.session_check`` with the app half taken from the caller's context: the
recognizer writes its own allowed or denied row, and a session it recognizes that the
second half finds restricted gets the gate's own ``restricted_session_block`` denial
after it, so the last row for the check is the decision. The answers the gate never
reaches fail closed and are denied with a row too: a request with no dashboard state,
and a check that raises. Seam level 22.
"""

from __future__ import annotations

import logging
from typing import Any

#: The ``resources`` of the denial for a recognized session the second half restricts:
#: the memory write gate's own spelling for that case.
RESTRICTED_SESSION_BLOCK = "restricted_session_block"
#: The ``resources`` of the denial for a request that carries no dashboard state.
NO_DASHBOARD_STATE = "no_dashboard_state"
#: The ``resources`` of the denial for a session check that raised.
SESSION_CHECK_FAILED = "session_check_failed"


def _request_session_key(request: Any) -> str:
    """The request's normalized ``X-Session-Key``, or ``""`` when it carries none."""
    headers = getattr(request, "headers", None)
    try:
        value = headers.get("X-Session-Key", "") if headers is not None else ""
    except Exception:  # noqa: BLE001 - an unreadable header is no key
        return ""
    return value.strip() if isinstance(value, str) else ""


def _audit_denial(operation: str, session_key: str, resources: str, error: str = "") -> None:
    """One denial row, written as the memory write gate writes its own.

    Best effort, as the host's admission audit is: the refusal stands whether or not
    the row could be written.
    """
    from kiro_crew.dashboard.handlers.cron import _sel

    try:
        _sel().log_api_access(
            caller=session_key or "anonymous",
            operation=operation,
            outcome="denied",
            source="dashboard",
            resources=resources,
            **({"error": error} if error else {}),
        )
    except Exception:  # noqa: BLE001 - the refusal must survive audit unavailability
        logging.getLogger(__name__).debug("session check denial audit failed", exc_info=True)


async def session_is_restricted(app_name: str, request: Any, logger: logging.Logger) -> bool:
    """Whether *request*'s session must not leave a durable trace, for *app_name*.

    Reached only through ``AppContext.is_restricted_session``, which passes its own
    name, so the audit rows name the calling app.
    """
    operation = f"{app_name}.session_check"
    http_app = getattr(request, "app", None)
    state = http_app.get("state") if http_app is not None else None
    if state is None:
        _audit_denial(operation, _request_session_key(request), NO_DASHBOARD_STATE)
        return True
    from kiro_crew.dashboard.handlers._shared import (
        _is_restricted_session,
        _read_session_key,
    )
    from kiro_crew.dashboard.handlers.cron import _recognize_session
    from kiro_crew.history import is_incognito_transcript

    session_key = _request_session_key(request)
    try:
        session_key = _read_session_key(request)
        refusal = await _recognize_session(
            state,
            session_key,
            operation,
            blocks_persisted_mode=is_incognito_transcript,
            memory_write=True,
        )
        if refusal is not None:
            # The recognizer already wrote this refusal's denial row.
            return True
        if not _is_restricted_session(state, request):
            return False
    except Exception as exc:  # noqa: BLE001 - an unjudged session is a restricted one
        logger.warning("the session check failed; treating the session as restricted")
        _audit_denial(operation, session_key, SESSION_CHECK_FAILED, type(exc).__name__)
        return True
    _audit_denial(operation, session_key, RESTRICTED_SESSION_BLOCK)
    return True
