"""The ``service`` object ``GET /api/gateway/live-target`` answers.

``{manager, active, start_id, reason, manual_restart_command}``: whether a restart
from the gateway runs by itself and through which manager, the identity that changes
when a replacement gateway starts, why a restart is manual when it is, and the command
an operator runs instead. A page reads these instead of probing the host's service
manager itself.

The restart verdict is the cutover's own check (``cutover._make_live_inner``): the
live service's status is ``ok``, or else the status allows the foreground last
resort and that restart may run. Each check spawns the service manager and a page
polls the pointer, so one verdict is reused for the cutover probe's
``service._GATEWAY_SERVICE_TTL`` with one read in flight. The start identity is the
health route's cached read. The module only reads ``kiro_crew.gateway_cutover``; that
package holds the cutover's own modules.
"""

from __future__ import annotations

import asyncio
import logging
import time

from kiro_crew.gateway_cutover import plan, service
from kiro_crew.service import gateway_backends as backends

logger = logging.getLogger(__name__)

#: (restart is automatic, the ``kind`` of the backend it runs through while it is,
#: the live service's status code).
_Verdict = tuple[bool, str | None, str]

#: The most digits a start identity has: a systemd monotonic stamp in microseconds,
#: or a pid, each at most an unsigned 64-bit number.
_START_ID_MAX_DIGITS = 20
#: Why a restart is manual when the service manager could not be asked at all.
_UNKNOWN_REASON = (
    "the gateway's service manager could not be asked, so it cannot be restarted for you"
)

# The last finished verdict: (time.monotonic() when it finished, the verdict).
_VERDICT: tuple[float, _Verdict] | None = None
# The single verdict read in flight: concurrent pointer reads await this one task.
_VERDICT_INFLIGHT: asyncio.Task[_Verdict] | None = None


async def facts() -> dict[str, object]:
    """The ``service`` object of the pointer read; never raises.

    *manager* is ``"systemd"``, ``"launchd"`` or ``"foreground"`` while a restart from
    here is automatic, else ``None``; *active* is whether one is. *start_id* is a
    string of digits, or ``None``. *reason* is ``None`` while *active*, else the
    cutover's remedy text for the status it found. A start identity that is not a
    plain number is dropped, so no other probe output reaches the answer, and the
    command is the generic one, which names no file.
    """
    try:
        active, manager, status = await _cached_verdict()
        # The systemd wording names the unit, which a stat of the unit directory finds.
        reason = None if active else await backends._off_loop(plan._make_live_status_error, status)
    except Exception as exc:  # noqa: BLE001 -- the pointer read must still answer
        # The type only: a failed probe's text can carry a path or a unit file.
        logger.debug("gateway service facts failed: %s", type(exc).__name__)
        active, manager, reason = False, None, _UNKNOWN_REASON
    start_id = await service._cached_gateway_start_id()
    if not (
        isinstance(start_id, str)
        and start_id.isascii()
        and start_id.isdigit()
        and len(start_id) <= _START_ID_MAX_DIGITS
    ):
        start_id = None
    return {
        "manager": manager,
        "active": active,
        "start_id": start_id,
        "reason": reason,
        "manual_restart_command": plan._manual_restart_command(),
    }


async def _cached_verdict() -> _Verdict:
    """The restart verdict, reused for ``service._GATEWAY_SERVICE_TTL`` seconds."""
    global _VERDICT_INFLIGHT
    cached = _VERDICT
    if cached is not None and time.monotonic() - cached[0] < service._GATEWAY_SERVICE_TTL:
        return cached[1]
    task = _VERDICT_INFLIGHT
    if task is None or not service._joinable(task):
        task = asyncio.ensure_future(_verdict_read())
        _VERDICT_INFLIGHT = task
    # shield: a pointer read that is cancelled must not cancel the read others await.
    return await asyncio.shield(task)


async def _verdict_read() -> _Verdict:
    """One uncached verdict; a read that raises is not kept, so the next one asks again."""
    global _VERDICT
    verdict = await _restart_verdict()
    _VERDICT = (time.monotonic(), verdict)
    return verdict


async def _restart_verdict() -> _Verdict:
    """Whether the cutover would restart the gateway itself, read as it reads it."""
    svc = service._gateway_backend()
    status = await service._live_user_unit_status()
    if svc is not None and status == "ok":
        return True, svc.kind, status
    if service._foreground_eligible(status):
        fg = service._foreground_backend()
        if fg is not None and await fg.status() == backends.STATUS_OK:
            return True, fg.kind, status
    return False, None, status
