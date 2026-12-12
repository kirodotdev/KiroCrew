"""Who may change the machine owner's loopback tunnel-port list from the dashboard.

The list is ``security.ssh_forwarded_ports.PORTS_KEY`` in the keystone
``denied_commands.json``. The owner writes it with ``kirocrew security ssh-ports``;
there is no HTTP writer and no MCP tool for it. A listed port lets an ssh to a
loopback address through ``sandbox-escape-ssh-self``, so the Settings review of a
hand-edited ``denied_commands.json`` applies an edit that changes the list only for
the MACHINE OWNER's own dashboard session
(:func:`may_change_ports`): :func:`is_host_owner_dashboard_request` refuses an app
token, an ``X-Internal-Secret`` caller (an MCP server or a cron) and a Shared Crew
teammate, and a request the instance pane relayed is refused too.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.config.loader import ConfigWriteRefused
from kiro_crew.dashboard.handlers.security_audit import _audit

OWNER_ONLY_ERROR = "only the machine's owner can change this list"


class PortsOwnerOnly(ConfigWriteRefused):
    """A ``denied_commands.json`` write that changes the list, by someone else."""

    def __init__(self) -> None:
        super().__init__(OWNER_ONLY_ERROR)


def may_change_ports(request: web.Request) -> bool:
    """Whether *request*, already past the owner gate, may change the list.

    The machine owner's own dashboard session, not relayed by the instance pane. Any
    error reads as no.
    """
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    try:
        return is_host_owner_dashboard_request(request) and not relayed_by_pane(request)
    except Exception:
        return False


def changes_ports(endorsed: dict, edited: dict) -> bool:
    """Whether *edited* changes the list's key against *endorsed* (presence included)."""
    from kiro_crew.security.ssh_forwarded_ports import PORTS_KEY
    from kiro_crew.user_json import strict_json_equal

    if (PORTS_KEY in endorsed) != (PORTS_KEY in edited):
        return True
    return not strict_json_equal(endorsed.get(PORTS_KEY), edited.get(PORTS_KEY))


def owner_only_response(request: web.Request, op: str) -> web.Response:
    """The 403 a caller who is not the machine owner gets for a change to the list."""
    _audit(request, operation=op, outcome="denied", resources="not_host_owner")
    return web.json_response({"error": OWNER_ONLY_ERROR, "code": "owner_only"}, status=403)
