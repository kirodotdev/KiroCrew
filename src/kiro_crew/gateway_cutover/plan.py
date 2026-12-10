"""What a cutover tells the operator.

The dry-run plan of a cutover, the operator-facing text for a service that cannot
be driven and for a cutover that staged but could not restart, the manual restart
command, the service facts the pointer route serves (:func:`service_answer`), and
whether a target is still the pointer's one-level undo target.
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew.gateway_cutover import service
from kiro_crew.service import gateway_backends as backends
from kiro_crew.service import live_target


def _staged_notice(name: str, unit_status: str, *, desktop_app: bool = False) -> str:
    """Operator-facing message for a cutover that staged but could not restart.

    Leads with the remedy: the actionable command is what the operator needs
    first, and the reason is diagnostic context after it. The reason string
    already says the gateway cannot be restarted for the operator, so this must
    not restate it.

    With *desktop_app* the desktop app runs the gateway. The CLI's restart
    refuses that gateway while the app runs, and a restart from the app comes
    back on the app's own bundle, so the remedy is to quit the app first.
    """
    if desktop_app:
        return (
            f"{name} is staged as the live target. The Kiro Crew desktop app runs "
            f"this gateway, so quit the app, then run `{_manual_restart_command()}` "
            f"to finish the cutover — the gateway will come up on it. To back out "
            f"instead, cancel the staged cutover."
        )
    return (
        f"{name} is staged as the live target. Run "
        f"`{_manual_restart_command()}` to finish the cutover — the gateway "
        f"will come up on it. To back out instead, cancel the staged cutover. "
        f"It was not automatic because {_make_live_status_error(unit_status)}."
    )


def _make_live_status_error(code: str) -> str:
    """Operator-facing message for a non-``ok`` service status.

    Every message names the concrete remedy: an unmanageable service is the one
    make-live failure a user cannot diagnose from the UI alone. The systemd
    messages name the unit ``service._live_gateway_unit`` resolves, the one the
    probe asked about.
    """
    unit = service._live_gateway_unit()
    label = service._LIVE_GATEWAY_LABEL
    return {
        "no_systemd": (
            "the gateway does not run as a systemd --user service, so it "
            "cannot be restarted for you"
        ),
        "no_user_unit": (
            f"the live gateway is not running as the user service "
            f"{unit} — it cannot be restarted for you (a "
            "`kirocrew service install` unit is its own manager's to restart)"
        ),
        "user_unit_inactive": (
            f"the user service {unit} exists but is not running, so "
            "this gateway is not it — restarting that unit would leave the "
            "gateway you are talking to untouched"
        ),
        "no_launchd": (
            "the gateway does not run as a launchd user agent, so it cannot be restarted for you"
        ),
        "no_agent": (
            f"the live gateway is not running as the launchd agent "
            f"{label} — it was most likely started by the "
            "packaged app or from a terminal, so it cannot be restarted "
            "for you"
        ),
        "agent_not_indirected": (
            f"the launchd agent {label} does not run through the "
            "live-gateway launcher, so it is not treated as one that "
            "can safely be bounced. Re-run `kirocrew service install` to refresh "
            "the agent definition"
        ),
        "agent_restart_contract_outdated": (
            f"the launchd agent {label} lacks the bounded graceful "
            "restart contract a restart from here needs. Re-run "
            "`kirocrew service install` to refresh the agent definition"
        ),
        "live_program_missing": (
            f"the launchd agent {label} is loaded but its "
            "live-gateway launcher is missing (deleted application-support "
            "directory?), so it has nothing to execute. Make live onto a "
            "worktree to rewrite it, or start a gateway from your source "
            "checkout — either restores the launcher without touching the "
            "agent definition, whereas kirocrew service install would rewrite "
            "the whole plist and discard any environment you added to it"
        ),
    }.get(code, f"the live gateway cannot be repointed ({code})")


def _manual_restart_command() -> str:
    """The command an operator runs to finish a staged cutover themselves.

    Always the service-aware ``kirocrew restart``: it resolves whatever manager
    owns the gateway (or a foreground process) at run time. Naming a specific
    ``systemctl`` invocation here would guess, and guessing wrong hands the
    operator a command that fails while the staged pointer stays unapplied — a
    Linux host with ``systemctl`` present may still be running the gateway from a
    terminal with no unit to bounce.
    """
    return "kirocrew restart"


#: The most digits a start identity has: a systemd monotonic stamp in microseconds,
#: or a pid, each at most an unsigned 64-bit number.
_START_ID_MAX_DIGITS = 20
#: Why a restart is manual when the service probe itself failed.
_SERVICE_UNKNOWN_REASON = (
    "the gateway's service manager could not be asked, so it cannot be restarted for you"
)


async def service_answer() -> dict[str, object]:
    """The ``service`` object of ``GET /api/gateway/live-target``: the gateway as a service.

    ``{manager, active, start_id, reason, manual_restart_command}``. *manager* is
    ``"systemd"``, ``"launchd"`` or ``"foreground"`` when a restart from here is
    automatic, else ``None``; *active* is whether one is. *start_id* is the identity
    that changes when a replacement gateway starts, or ``None``. *reason* words why a
    restart is manual, ``None`` while one is automatic. *manual_restart_command* is the
    command an operator runs instead.

    Read from the cached probes (:func:`service._gateway_service_verdict`,
    :func:`service._cached_gateway_start_id`), so a read spawns nothing their caches
    would not. Facts only: a start identity that is not a plain digit string is
    dropped, so no probe output other than a number can reach the answer, and the
    command is the generic one, which names no file.
    """
    active, manager, status = await service._gateway_service_verdict()
    start_id = await service._cached_gateway_start_id()
    if not (
        isinstance(start_id, str)
        and start_id.isascii()
        and start_id.isdigit()
        and len(start_id) <= _START_ID_MAX_DIGITS
    ):
        start_id = None
    reason: str | None = None
    if not active:
        reason = (
            _SERVICE_UNKNOWN_REASON
            if status is None
            # The systemd wording names the unit, which a stat of the unit directory finds.
            else await backends._off_loop(_make_live_status_error, status)
        )
    return {
        "manager": manager,
        "active": active,
        "start_id": start_id,
        "reason": reason,
        "manual_restart_command": _manual_restart_command(),
    }


def _make_live_plan(
    worktree: Path,
    kcbin: Path,
    *,
    svc: "backends.GatewayServiceBackend | None",
    foreground: "backends.ForegroundBackend | None" = None,
) -> dict:
    """Describe — without mutating anything — what making *worktree* live does.

    Validates the target the same way the real cutover does, so a dry run
    reports an unusable worktree instead of promising a cutover that would then
    be refused. When the service is drivable the backend's own plan is folded in,
    because the cutover restages that definition too. *foreground* is the
    last-resort restart that will be ATTEMPTED when no manager is drivable
    (see ``cutover._make_live_inner``): a dry run must report that restart as automatic, or
    the preview would promise a manual step the real call then performs itself.
    """
    live_target.validate(str(worktree))
    plan: dict = {
        "mechanism": "live-target pointer",
        "pointer_path": str(live_target.pointer_path()),
        "exec": str(kcbin),
        "restart": "automatic" if (svc is not None or foreground is not None) else "manual",
    }
    if svc is not None:
        plan.update(svc.plan(worktree, kcbin))
    elif foreground is not None:
        plan.update(foreground.plan(worktree, kcbin))
    else:
        plan["manual_restart"] = _manual_restart_command()
    return plan


def _undo_binding_holds(real: Path) -> bool:
    """``real`` is still the pointer's validated one-level undo target.

    Synchronous (pointer read + path comparison): callers hop it to the executor.
    Checked before validation and again under the single-flight lock, so a banner
    rendered for an older cutover can never repoint a newer live target.
    """
    previous = live_target.read_previous_target()
    return previous is not None and service._same_path(str(real), str(previous))
