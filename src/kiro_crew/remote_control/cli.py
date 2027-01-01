"""``kirocrew remote-control [status|on|off]``: the terminal side of the setting.

``off`` writes an explicit ``false``, so Remote Control stays off across a restart.
A running gateway notices the write within a few seconds and stops the relay
(:mod:`kiro_crew.remote_control.guard`); no restart is needed for that. ``on``
takes effect when Kiro Crew restarts, and is refused (exit 1, nothing written) on a
build that locks the tunnel. ``status`` prints what the setting asks for,
"can't start" with the reason when config keeps the relay from starting, or
"no hosting sign-in found" for a personal Crew on only by default when this
terminal finds no stored sign-in that can host. That line describes the stored
sign-in only, not what a running relay is connected to. On an edition that composes
its own tunnel, ``status`` reads as on a locked build: no restart connects the relay.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

_ACTIONS = (
    ("status", "Show whether Remote Control is on"),
    ("on", "Turn personal Remote Control on; it connects after Kiro Crew restarts"),
    ("off", "Turn personal Remote Control off; it stays off across restarts"),
)

#: An LTS build ignores ``tunnel.relay_enabled`` (``edition_locks``), so no restart connects.
LOCKED_NOTICE = "Remote Control is managed by this build and cannot be turned on here."
#: Status for a Crew that hosts only because its team key or workload identity is set.
BY_DEFAULT_NOTICE = (
    "On by default, for this Crew's personal sign-in, team key or workload identity. "
    "To turn it off: kirocrew remote-control off"
)
#: Status for a personal Crew on only by default when the terminal finds no hosting sign-in.
NO_HOSTING_SIGN_IN_NOTICE = (
    "This terminal found no company SSO sign-in that can host this Crew. Without one, "
    "Remote Control can't start a new connection. A running Kiro Crew may still be "
    "connected, and its Remote Control card in Settings shows that. "
    "To turn it off: kirocrew remote-control off"
)


def register_parser(sub: Any) -> None:
    from kiro_crew import cli_help

    parser = cli_help.add_command(sub, "remote-control")
    actions = parser.add_subparsers(dest="remote_control_action")
    for name, help_text in _ACTIONS:
        action = actions.add_parser(name, help=help_text)
        if name == "status":
            action.add_argument("--json", action="store_true", help="Print JSON")


def _audit(outcome: str, resources: str) -> None:
    from kiro_crew.sel import sel

    sel().log_api_access(
        caller="cli",
        operation="remote_control",
        outcome=outcome,
        source="cli",
        resources=resources,
    )


def _status(as_json: bool) -> int:
    from kiro_crew.remote_control import setting

    requested = setting.requested()
    locked = setting.locked()
    # An edition with its own tunnel never runs the relay, as on a locked build.
    edition = not locked and setting.edition_tunnel()
    managed = locked or edition
    by_default = requested and setting.by_default()
    problem = setting.start_problem() if requested and not managed else None
    # The terminal has no relay to ask, so it reads the stored sign-in itself and
    # reports only what it read there, not whether a running relay is connected.
    no_hosting_sign_in = False
    if requested and not managed and not problem and setting.personal_by_default():
        from kiro_crew.relay_client.lease_signin import stored_sign_in_can_host

        no_hosting_sign_in = not stored_sign_in_can_host()
    if as_json:
        state: dict[str, Any] = {"requested": requested, "locked": locked, "by_default": by_default}
        if problem:
            state["problem"] = problem
        if no_hosting_sign_in:
            state["hosting_sign_in_found"] = False
        if edition:
            state["edition_tunnel"] = True
        print(json.dumps(state))
        return 0
    if managed:
        print("Remote Control: off")
        print(LOCKED_NOTICE)
        return 0
    if no_hosting_sign_in:
        print("Remote Control: no hosting sign-in found")
        print(f"   {NO_HOSTING_SIGN_IN_NOTICE}")
        return 0
    if problem:
        print("Remote Control: can't start")
        print(f"   {problem}")
    else:
        print(f"Remote Control: {'on' if requested else 'off'}")
    if by_default:
        print(f"   {BY_DEFAULT_NOTICE}")
    return 0


def run(args: argparse.Namespace) -> None:
    from kiro_crew.remote_control import setting

    action = getattr(args, "remote_control_action", None) or "status"
    if action == "status":
        sys.exit(_status(bool(getattr(args, "json", False))))
    if action == "off":
        setting.turn_off()
        _audit("allowed", "enabled=false")
        print("Remote Control is off. It stays off until you turn it back on.")
        print("   A running gateway stops the relay within a few seconds.")
        return
    if setting.locked():
        # As the config PATCH's 409 locked_by_policy: saving it would do nothing.
        _audit("denied", "enabled=true reason=locked_by_policy")
        print(f"Error: {LOCKED_NOTICE}", file=sys.stderr)
        print("   Nothing was changed.", file=sys.stderr)
        sys.exit(1)
    setting.turn_on()
    _audit("allowed", "enabled=true")
    print("Remote Control is on.")
    print("   It connects after Kiro Crew restarts. To restart it now: kirocrew restart")
