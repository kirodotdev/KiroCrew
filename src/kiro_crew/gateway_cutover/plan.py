"""What a cutover tells the operator.

The dry-run plan of a cutover, the operator-facing text for a service that cannot
be driven and for a cutover that staged but could not restart, the manual restart
command, and whether a target is still the pointer's one-level undo target.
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
        backends.STATUS_NOT_LIVE_GATEWAY: (
            "this gateway is not shown to be the live service's main process (it is most "
            "likely a second gateway with its own data home, such as Dev Mode), and "
            "restarting that service could interrupt another gateway and leave this "
            "one on its old code. Use the live gateway's dashboard to make a worktree "
            "live. If the service does start this gateway, through a wrapper that "
            "stays its parent, make the service run the kirocrew program directly "
            "(or the wrapper `exec` it) and restart the service"
        ),
        "pod": (
            "this gateway is a pod, a throwaway test instance that is never made live, so "
            "it cannot be restarted for you. Run `kirocrew pod restart` with its name on "
            "the host, in a shell set up like the one that ran `kirocrew pod up`: the same "
            "KIROCREW_POD_* settings, and the same KIROCREW_HOME, or none if it had none. "
            "That is the host's data home, not this pod's"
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
