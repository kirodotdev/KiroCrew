"""``kirocrew security ssh-ports``: the owner's list of loopback tunnel ports.

Lists, adds and removes the ports in ``denied_commands.json``
(``security.ssh_forwarded_ports.PORTS_KEY``) that ``sandbox-escape-ssh-self`` lets an
ssh, scp, sftp or rsync to a loopback address use. It writes through the Settings
route's own endorsing writer (``dashboard.handlers.security._write_denied_state``), so
the gate reads the new list on its next check.

Owner only, and refused inside the agent sandbox or any other agent confinement: a
listed port lets an agent's ssh to this machine through, so the agent must never be
able to add one. That is also why this command has no MCP tool.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import NoReturn

from kiro_crew.sel import sel

_OP = "security.ssh_forwarded_ports"


def _audit(op: str, outcome: str, resources: str) -> None:
    try:
        sel().log_api_access(
            caller="cli", operation=op, outcome=outcome, source="cli", resources=resources
        )
    except Exception:  # pragma: no cover - the audit must not change the outcome
        pass


def _refuse(op: str, resources: str, message: str) -> NoReturn:
    _audit(op, "denied", resources)
    print(f"❌ {message}", file=sys.stderr)
    sys.exit(1)


def _confined() -> bool:
    from kiro_crew import sandbox_launch_mark
    from kiro_crew.sandbox_unavailable import agent_confinement_evidence

    return sandbox_launch_mark.launched_in_sandbox() or agent_confinement_evidence() is not None


def _listed() -> list[int]:
    from kiro_crew.security.ssh_forwarded_ports import configured_ports

    return sorted(configured_ports())


def _write(op: str, port: int, add: bool) -> list[int]:
    from kiro_crew.config.loader import PendingEditBlocksSave
    from kiro_crew.dashboard.handlers.security import _write_denied_state
    from kiro_crew.dashboard.handlers.security_audit import ConfigCorruptError
    from kiro_crew.security.ssh_forwarded_ports import PORTS_KEY, ports_from_state

    def _mutate(denied: dict) -> None:
        current = set(ports_from_state(denied))
        if add:
            current.add(port)
        else:
            current.discard(port)
        denied[PORTS_KEY] = sorted(current)

    try:
        state = asyncio.run(_write_denied_state(_mutate))
    except PendingEditBlocksSave as exc:
        _refuse(op, f"{port}=pending", str(exc))
    except (ConfigCorruptError, OSError) as exc:
        _refuse(op, f"{port}=unwritable", f"denied_commands.json could not be written: {exc}")
    return sorted(ports_from_state(state))


def ssh_ports_cmd(args: argparse.Namespace) -> None:
    """Run ``kirocrew security ssh-ports [list|add PORT|remove PORT]``."""
    from kiro_crew.security.ssh_forwarded_ports import parse_port

    action = getattr(args, "ssh_ports_action", None) or "list"
    if action == "list":
        ports = _listed()
        if not ports:
            print("No loopback ports are listed as tunnels to other machines.")
            return
        print("Loopback ports listed as tunnels to other machines:")
        for port in ports:
            print(f"  {port}")
        return
    op = f"{_OP}.{action}"
    if _confined():
        _refuse(
            op,
            "sandboxed",
            "Run this from your own terminal: an agent cannot change which loopback "
            "ports its ssh may reach.",
        )
    try:
        port = parse_port(str(getattr(args, "port", "")))
    except ValueError as exc:
        _refuse(op, "invalid_port", str(exc))
    ports = _write(op, port, add=action == "add")
    _audit(op, "ok", str(port))
    verb = "Listed" if action == "add" else "Removed"
    print(f"✅ {verb} port {port}. Listed ports: {', '.join(map(str, ports)) or 'none'}.")
