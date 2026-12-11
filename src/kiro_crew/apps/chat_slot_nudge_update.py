"""Pause and revive an app's own AutoNudge loop: ``AppNudges.update`` (seam level 37).

A former built-in that drives its worker through an AutoNudge loop pauses that loop and
revives it with the service's ``update(loop_id, active=...)``: a pause while a verdict
waits for the running turn, a pause marked with the verdict before the app commits it,
and the revival of a loop paused by hand or stopped when the app was switched off. The
service object is a private name, so this is its public spelling, held to the narrower
half of what the app's own ``PATCH /api/autonudge/{id}`` allows:

* only a loop on a live slot the app owns (``AppNudges._own``), never inside
  ``nudge_maintenance``, and never a structured monitor, which the generic updater
  leaves unchanged and ``PATCH /api/autonudge/{id}`` refuses the same way;
* a pause applies only to a loop that is still running, so a pause of a stopped loop
  never writes over why it stopped. It may carry a marker of the app's own, stored as
  ``app:<name>:<marker>``, so it can never read as a stop the host recorded (a bound, a
  stand-down, the stop file, a held row), and the service keeps that marker through any
  later stop of the stopped loop (``model.is_app_stop_marker``);
* a revival applies only to a loop stopped as a plain pause (``manual``) or by the
  host's app-disable stop (``app_disabled``), while the app's own live slot holds its
  key, and never as a fresh run, so a spent bound stays spent. The route's revival is
  the person's own Resume (``fresh_run``); an app's is not.

Every write goes through ``authorize_and_update_nudge``, the chokepoint the route uses,
which audits it under ``app:<name>`` before it lands and refuses when the audit cannot be
written; the conditions above are taken again under the store's lock
(``precondition``), so a loop that changed in between is left alone. A refusal of the
app's own call writes one app-isolation denial row (``audit_app_slot_denial``). Nothing
here names an app.
"""

from __future__ import annotations

import importlib
import logging
import re
from typing import Any, Callable

logger = logging.getLogger(__name__)

#: The marker an app may record on its own pause, before the host prefixes it.
_MARKER_RE = re.compile(r"[a-z][a-z0-9_]{0,47}")

#: The denial reasons this seam records, through the host's own writer.
NOT_OWN_LOOP_DENIED = "app does not own this loop"
NOT_REVIVABLE_DENIED = "app may revive only a loop paused by hand or by its own disable"
NOT_LIVE_SLOT_DENIED = "app may revive a loop only on its own live slot"
STRUCTURED_MONITOR_DENIED = "structured monitors must use the monitor update API"
MAINTENANCE_DENIED = "update is not offered inside nudge_maintenance"

#: The chokepoint's audit operation, which the denial rows name too.
_OPERATION = "autonudge_update"


def _host(module: str, name: str) -> Any:
    """``module.name``, read when called so a moved or replaced name is seen."""
    return getattr(importlib.import_module(module), name)


def stored_marker(app: str, marker: str) -> str:
    """The ``stopped_reason`` a pause marked *marker* by *app* is stored under."""
    prefix = str(_host("kiro_crew.autonudge_service.model", "APP_STOP_MARKER_PREFIX"))
    return f"{prefix}{app}:{marker}"


def revivable_reasons() -> frozenset[str]:
    """The stop reasons an app's revival may lift: a plain pause and its app's disable."""
    return frozenset(
        {
            str(_host("kiro_crew.autonudge_service.model", "MANUAL_STOP_REASON")),
            str(_host("kiro_crew.apps.app_loops", "APP_DISABLED_REASON")),
        }
    )


def _checked_call(active: object, marker: object) -> None:
    """Raise ``ValueError`` for a call that names nothing to do or a malformed marker."""
    if not isinstance(active, bool):
        raise ValueError("active must be True (revive) or False (pause)")
    if marker is None:
        return
    if active:
        raise ValueError("a stop marker is recorded only on a pause (active=False)")
    if not isinstance(marker, str) or _MARKER_RE.fullmatch(marker) is None:
        raise ValueError("a stop marker is 1 to 48 of a-z 0-9 _, starting with a letter")


async def update_own_loop(
    *,
    sdk: Any,
    service: Any,
    state: Any,
    owns_loop: Callable[[Any], bool],
    maintenance: bool,
    loop_id: str,
    active: object,
    marker: object,
) -> Any | None:
    """Pause or revive the app's loop *loop_id*; the updated loop, or ``None`` when not applied.

    *sdk* is the app's ``ChatSlotSDK``, *service* the live AutoNudge service and
    *owns_loop* the ``AppNudges`` ownership test. Raises ``ChatSlotRefused`` for a loop
    that is not the app's and inside ``nudge_maintenance``, ``ValueError`` for a
    malformed call. A pause of a loop that has already stopped, marked or not, a
    structured monitor and a refused revival change nothing and answer ``None``; the
    monitor and the refused revival each write one denial row, and so does a refused
    loop.
    """
    from kiro_crew.apps.chat_slot_sdk import ChatSlotRefused, _live

    _checked_call(active, marker)
    by_id = getattr(service, "get_by_id", None)
    loop = by_id(loop_id) if callable(by_id) and isinstance(loop_id, str) else None
    key = str(getattr(loop, "slot_key", "") or "")
    if maintenance:
        sdk._audit_denial(_OPERATION, key, MAINTENANCE_DENIED)
        raise ChatSlotRefused(MAINTENANCE_DENIED)
    if loop is None or not owns_loop(loop):
        sdk._audit_denial(_OPERATION, key, NOT_OWN_LOOP_DENIED)
        raise ChatSlotRefused(f"AutoNudge loop {loop_id!r} is not one of this app's")

    is_monitor = _host("kiro_crew.autonudge_service.model", "is_structured_monitor_loop")
    if is_monitor(loop):
        sdk._audit_denial(_OPERATION, key, STRUCTURED_MONITOR_DENIED)
        return None

    reasons = revivable_reasons()
    reason_in = _host("kiro_crew.autonudge_service.model", "reason_in")

    def _revivable(row: Any) -> bool:
        return reason_in(getattr(row, "stopped_reason", ""), reasons)

    def _on_own_live_slot(row: Any) -> bool:
        return bool(sdk.owns(_live(state, getattr(row, "slot_key", None))))

    def _still_revivable(row: Any) -> bool:
        return (
            row.active is not True
            and not is_monitor(row)
            and _revivable(row)
            and _on_own_live_slot(row)
        )

    def _still_running(row: Any) -> bool:
        return row.active is True and not is_monitor(row)

    precondition: Callable[[Any], bool] | None = None
    stored: str | None = None
    if active:
        if getattr(loop, "active", False) is True:
            return loop
        if not _revivable(loop):
            sdk._audit_denial(_OPERATION, key, NOT_REVIVABLE_DENIED)
            return None
        if not _on_own_live_slot(loop):
            sdk._audit_denial(_OPERATION, key, NOT_LIVE_SLOT_DENIED)
            return None
        precondition = _still_revivable
    else:
        if getattr(loop, "active", False) is not True:
            return None
        if marker is not None:
            stored = stored_marker(sdk.app_name, str(marker))
        precondition = _still_running

    authorize = _host("kiro_crew.autonudge_authz", "authorize_and_update_nudge")
    updated, error, status = await authorize(
        svc=service,
        loop_id=loop_id,
        active=active,
        stopped_reason=stored,
        precondition=precondition,
        source=f"app:{sdk.app_name}",
    )
    if error is not None:
        logger.info(
            "%s: AutoNudge loop %s was not updated (%s): %s", sdk.app_name, loop_id, status, error
        )
        return None
    return updated


__all__ = [
    "MAINTENANCE_DENIED",
    "NOT_LIVE_SLOT_DENIED",
    "NOT_OWN_LOOP_DENIED",
    "NOT_REVIVABLE_DENIED",
    "STRUCTURED_MONITOR_DENIED",
    "revivable_reasons",
    "stored_marker",
    "update_own_loop",
]
