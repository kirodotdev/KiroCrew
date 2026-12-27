"""The ``service`` object the gateway's pointer read answers.

:func:`facts` is the ``service`` object of ``GET /api/gateway/live-target``,
``{manager, active, start_id, reason, manual_restart_command}``. Its verdict is
``gateway_backends.restart_check``, the check the cutover acts on
(``cutover._make_live_inner``), asked with the same ``gateway_cutover.service``
probes, so a page reports what the cutover will do instead of probing the host's
service manager itself.

The cutover asks the check once per request, right before it acts. A page polls the
pointer and each check spawns the service manager, so :func:`facts` reuses one answer
for the cutover probe's ``service._GATEWAY_SERVICE_TTL``, with one read in flight. The
start identity is the health route's cached read. The module only reads
``kiro_crew.gateway_cutover`` and the backends it drives, and nothing it imports
imports it.
"""

from __future__ import annotations

import asyncio
import logging
import time

from kiro_crew.gateway_cutover import plan, service
from kiro_crew.service import gateway_backends as backends

logger = logging.getLogger(__name__)

#: The most digits a start identity has: a systemd monotonic stamp in microseconds,
#: or a pid, each at most an unsigned 64-bit number.
_START_ID_MAX_DIGITS = 20
#: Why a restart is manual when the service manager could not be asked at all.
_UNKNOWN_REASON = (
    "the gateway's service manager could not be asked, so it cannot be restarted for you"
)
#: Why a restart is manual while the desktop app supervises the gateway: the CLI's
#: restart refuses that gateway until the app has quit, as the cutover's notice says.
_DESKTOP_APP_REASON = (
    "the Kiro Crew desktop app runs this gateway, so it cannot be restarted for you: "
    "quit the app first"
)


#: What :func:`facts` keeps of one check: (its manager, or ``None`` when manual; its
#: status; whether the desktop app supervises the gateway; whether the manual command
#: would restart another gateway).
_Verdict = tuple[str | None, str, bool, bool]

# The last finished verdict: (time.monotonic() when it finished, the verdict).
_VERDICT: tuple[float, _Verdict] | None = None
# The single verdict read in flight: concurrent pointer reads await this one task.
_VERDICT_INFLIGHT: asyncio.Task[_Verdict] | None = None


async def facts() -> dict[str, object]:
    """The ``service`` object of the pointer read; never raises.

    *manager* is ``"systemd"``, ``"launchd"`` or ``"foreground"`` while a restart from
    here is automatic, else ``None``; *active* is whether one is. *start_id* is a
    string of digits, or ``None``. *reason* is ``None`` while *active*, else the
    cutover's remedy for what the check found. A start identity that is not a plain
    number is dropped, so no other probe output reaches the answer, and the command is
    the generic one, naming no file, or ``None`` in a pod or if it restarts another gateway.
    """
    reason: str | None
    command: str | None = None
    try:
        # Before the check, which may raise. ``None`` is "cannot tell": no command either.
        if (await backends._off_loop(service._in_pod)) is False:
            command = plan._manual_restart_command()
        manager, status, desktop_app, restarts_other = await _cached_verdict()
        if restarts_other:
            command = None
        if manager is not None:
            reason = None
        elif desktop_app:
            reason = _DESKTOP_APP_REASON
        else:
            # The systemd wording names the unit, which a stat of the unit directory finds.
            reason = await backends._off_loop(plan._make_live_status_error, status)
    except Exception as exc:  # noqa: BLE001 -- the pointer read must still answer
        # The type only: a failed probe's text can carry a path or a unit file.
        logger.debug("gateway service facts failed: %s", type(exc).__name__)
        manager, reason = None, _UNKNOWN_REASON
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
        "active": manager is not None,
        "start_id": start_id,
        "reason": reason,
        "manual_restart_command": command,
    }


async def _cached_verdict() -> _Verdict:
    """The restart check's verdict, reused for ``service._GATEWAY_SERVICE_TTL`` seconds."""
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
    """One check, asked as the cutover asks it; one that raises is not kept."""
    global _VERDICT
    svc = service._gateway_backend()
    status = await service._live_user_unit_status()
    check = await backends.restart_check(
        svc,
        status,
        foreground_eligible=service._foreground_eligible,
        foreground_backend=service._foreground_backend,
    )
    restarts_other = await service._manual_restart_hits_another_gateway(status)
    verdict = (check.manager, status, check.desktop_app, restarts_other)
    _VERDICT = (time.monotonic(), verdict)
    return verdict
