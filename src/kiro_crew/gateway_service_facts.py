"""The gateway's restart check, and the ``service`` object the pointer read answers.

:func:`restart_check` is the check the cutover acts on (``cutover._make_live_inner``):
whether a restart from the gateway runs by itself, through which backend, and what the
live service's status was. :func:`facts` is the ``service`` object of ``GET
/api/gateway/live-target``, ``{manager, active, start_id, reason,
manual_restart_command}``, read from that same check so a page reports what the
cutover will do instead of probing the host's service manager itself.

The cutover asks the check once per request, right before it acts. A page polls the
pointer and each check spawns the service manager, so :func:`facts` reuses one answer
for the cutover probe's ``service._GATEWAY_SERVICE_TTL``, with one read in flight. The
start identity is the health route's cached read. The module only reads
``kiro_crew.gateway_cutover``, whose modules are the cutover's own.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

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


@dataclass(frozen=True)
class RestartCheck:
    """What the restart check found, asked once."""

    #: The service manager's backend while it restarts the gateway, else ``None``.
    backend: backends.GatewayServiceBackend | None
    #: The live service's status code (``service._live_user_unit_status``).
    status: str
    #: The foreground last resort while no manager can and it may, else ``None``.
    foreground: backends.ForegroundBackend | None
    #: The desktop app supervises the gateway, so the foreground restart is refused.
    desktop_app: bool

    @property
    def manager(self) -> str | None:
        """The ``kind`` of the backend a restart runs through, or ``None`` when it is manual."""
        if self.backend is not None:
            return self.backend.kind
        if self.foreground is not None:
            return self.foreground.kind
        return None


async def restart_check() -> RestartCheck:
    """Whether a restart from the gateway runs by itself: systemd > launchd > foreground.

    The live service restarts it when its status is ``ok``. Otherwise a detached
    ``kirocrew restart`` is the last resort (see ``backends.ForegroundBackend``), but
    only for the ``backends.FOREGROUND_ELIGIBLE`` codes, so a mis-set-up manager keeps
    its named remedy instead of being bounced behind its back, and only when the
    foreground backend's ``status()`` is ``ok``. Uncached: each call asks again.
    """
    svc = service._gateway_backend()
    status = await service._live_user_unit_status()
    if svc is not None and status == "ok":
        return RestartCheck(backend=svc, status=status, foreground=None, desktop_app=False)
    foreground: backends.ForegroundBackend | None = None
    desktop_app = False
    if service._foreground_eligible(status):
        fg = service._foreground_backend()
        fg_status = None if fg is None else await fg.status()
        if fg_status == backends.STATUS_OK:
            foreground = fg
        desktop_app = fg_status == backends.STATUS_DESKTOP_SUPERVISED
    return RestartCheck(backend=None, status=status, foreground=foreground, desktop_app=desktop_app)


#: What :func:`facts` keeps of one check: (its manager, or ``None`` when manual; its
#: status; whether the desktop app supervises the gateway).
_Verdict = tuple[str | None, str, bool]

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
    the generic one, which names no file.
    """
    reason: str | None
    try:
        manager, status, desktop_app = await _cached_verdict()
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
        "manual_restart_command": plan._manual_restart_command(),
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
    """One check for :func:`_cached_verdict`; one that raises is not kept."""
    global _VERDICT
    check = await restart_check()
    verdict = (check.manager, check.status, check.desktop_app)
    _VERDICT = (time.monotonic(), verdict)
    return verdict
