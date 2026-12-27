"""``kirocrew remote-crew [list|add|update]``: the Remote Crew list from a shell.

The terminal side of **Settings → Remote Crew**. Every write goes through
:class:`~kiro_crew.instances.registry.InstancesRegistry`, which validates the
coordinates for the transport (SSH, or SSM with an instance id or an ``asg:`` /
``param:`` target) and rewrites ``~/.kiro/crew/instances.json`` atomically, so a
row added here is the row the panel's Add form would write. Like the form, it
stores connection coordinates only: the hub mints the dashboard token when it
connects. A running gateway reads the file on every request, so the row shows up
on the next reload and connects when it is opened.

``update`` changes only what no tunnel is built from: the name and the token
TTL. The panel tears a live tunnel down before it changes a host, port, SSM user,
remote ``kirocrew`` path or transport (``_TRANSPORT_FIELDS`` in
``dashboard/handlers_instances_gate.py``), and this process cannot reach the
gateway's tunnel manager to do that, so those edits and removal stay in the panel.

Writes take the registry's cross-process file lock (``instances.json.lock``),
the one the gateway's own writes take, so an add here and a gateway write in the
same instant both land. A gateway still running code from before that lock does
not take it, so a write is refused while one runs (``registry_lock_peer``). Reads are strict: a registry file that cannot be read is
an error, never an empty list. Pasted values are trimmed, as the panel trims
them. Each add and update leaves a SEL ``remote_crew`` event. Human-readable output passes every stored
value through ``safe_terminal_line``; ``--json`` output is the JSON document alone
on stdout, and notices go to stderr.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, NoReturn

_ACTIONS = (
    ("list", "List the remote crews this Crew can open"),
    ("add", "Add a remote crew reached over SSH or AWS SSM"),
    ("update", "Rename a remote crew, or change its token TTL"),
)

#: Printed after a change when the Remote Crew feature is off in this Crew's config.
DISABLED_NOTICE = (
    "Remote Crew is off in this Crew's settings, so the dashboard does not show the "
    "list yet. To turn it on: kirocrew config set instances.enabled true"
)

#: ``update`` flag -> registry field. Only fields a live tunnel is not built from:
#: the gateway's ``_TRANSPORT_FIELDS`` tear a tunnel down, which needs its manager.
_UPDATABLE = {
    "name": "name",
    "ttl": "ttl",
}


def register_parser(sub: Any) -> None:
    from kiro_crew import cli_help

    parser = cli_help.add_command(sub, "remote-crew")
    actions = parser.add_subparsers(dest="remote_crew_action")
    for name, help_text in _ACTIONS:
        action = actions.add_parser(name, help=help_text, description=help_text)
        if name == "list":
            action.add_argument("--json", action="store_true", help="Print JSON")
            continue
        if name == "update":
            action.add_argument("id", help="The crew's id (see: kirocrew remote-crew list)")
        action.add_argument("--name", required=name == "add", help="Label in the switcher")
        if name == "add":
            action.add_argument("--ssh-host", help="Host, user@host or ~/.ssh/config alias")
            action.add_argument(
                "--ssm-target", help="SSM target: i-…, mi-…, asg:<group> or param:<parameter>"
            )
            action.add_argument("--aws-profile", help="AWS CLI profile name (SSM)")
            action.add_argument("--aws-region", help="AWS Region (SSM)")
            action.add_argument("--remote-port", type=int, help="Remote gateway port (5476)")
            action.add_argument(
                "--run-as", help="Remote POSIX user the gateway runs as (SSM; default ec2-user)"
            )
            action.add_argument("--remote-bin", help="kirocrew path on the remote")
        action.add_argument("--ttl", help="Dashboard token lifetime, e.g. 20h")
        if name == "add":
            action.add_argument("--json", action="store_true", help="Print the new row as JSON")


def _audit(outcome: str, resources: str, error: str = "") -> None:
    from kiro_crew.sel import sel

    try:
        sel().log_api_access(
            caller="cli",
            operation="remote_crew",
            outcome=outcome,
            source="cli",
            resources=resources,
            error=error,
        )
    except Exception:  # an audit failure must not turn a saved change into an error
        pass


def _feature_enabled() -> bool:
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        return bool(KiroCrewConfig.load().instances.enabled)
    except Exception:
        return True  # an unreadable config is reported by the commands that need it


def _notice_if_disabled() -> None:
    if not _feature_enabled():
        # stderr, so `add --json` leaves stdout holding the JSON document alone.
        print(f"   {DISABLED_NOTICE}", file=sys.stderr)


def _mints_a_token(inst: Any) -> bool:
    """Whether connecting mints a dashboard token, the one thing the TTL sets.

    A Fargate task and a headless lane serve only a turn API, so the transport
    never mints for them (``ssh_tunnel_manager_transport``).
    """
    from kiro_crew.instances.registry import is_headless_provisioner

    return inst.connection_method != "fargate" and not is_headless_provisioner(inst.provisioner_id)


def _refuse_if_a_gateway_lacks_the_lock(action: str, resources: str) -> None:
    """Stop a write a running gateway could overwrite.

    A gateway started before the registry file lock existed writes the registry
    without it, so a write here could be lost to its next hint write.
    """
    from kiro_crew.instances.registry_lock_peer import gateways_without_lock

    stale = gateways_without_lock()
    if not stale:
        return
    pids = ", ".join(str(pid) for pid in stale)
    message = (
        f"the running gateway (pid {pids}) does not take the registry's shared lock, "
        "so a change here could be lost; restart the gateway and run "
        f"this {action} again"
    )
    _audit("denied", resources, error=message)
    _fail(message)


def _row(inst: Any) -> dict[str, Any]:
    """The fields a person set, as ``list --json`` prints them."""
    row: dict[str, Any] = {
        "id": inst.id,
        "name": inst.name,
        "connection_method": inst.connection_method,
        "remote_port": inst.remote_port,
        "ttl": inst.ttl,
    }
    if inst.connection_method == "ssh":
        row["ssh_host"] = inst.ssh_host
    else:
        row.update(
            ssm_target=inst.ssm_target,
            aws_profile=inst.aws_profile,
            aws_region=inst.aws_region,
        )
        # Only the SSM transport runs the gateway as this user; a Fargate task
        # runs as its own image's user, so a stored value there is never used.
        if inst.connection_method == "ssm":
            row["run_as"] = inst.ssm_run_as
    if inst.remote_bin:
        row["remote_bin"] = inst.remote_bin
    if inst.via_instance_id:
        row["via"] = inst.via_instance_id
    if inst.disabled:
        row["disabled"] = True
    return row


def _where(row: dict[str, Any]) -> str:
    if row["connection_method"] == "ssh":
        return f"ssh {row['ssh_host']}"
    parts = [row["connection_method"], row["ssm_target"], row["aws_profile"], row["aws_region"]]
    where = " ".join(p for p in parts if p)
    return f"{where} as {row['run_as']}" if row.get("run_as") else where


def _say(text: str) -> None:
    """Print one human-readable line holding stored values, made safe for a terminal.

    A name or host from the registry may carry a newline or an escape sequence;
    printed raw, one crew could draw extra rows or rewrite what the terminal shows.
    """
    from kiro_crew.terminal_safe import safe_terminal_line

    print(safe_terminal_line(text))


def _registry() -> Any:
    from kiro_crew.instances.registry import InstancesRegistry

    return InstancesRegistry()


def _fail(message: str, code: int = 1) -> NoReturn:
    from kiro_crew.terminal_safe import safe_terminal_line

    print(f"Error: {safe_terminal_line(message)}", file=sys.stderr)
    sys.exit(code)


def _list(as_json: bool) -> int:
    from kiro_crew.instances.registry import InstancesError

    try:
        rows = [_row(inst) for inst in _registry().list_checked()]
    except (InstancesError, OSError) as exc:
        _fail(str(exc))
    if as_json:
        print(json.dumps(rows))
        return 0
    if not rows:
        print("No remote crews. Add one: kirocrew remote-crew add --name … --ssh-host …")
        return 0
    for row in rows:
        state = "  (off)" if row.get("disabled") else ""
        _say(f"{row['id']}  {row['name']}  {_where(row)}  port {row['remote_port']}{state}")
    return 0


def _add(args: argparse.Namespace) -> int:
    from kiro_crew.instances.registry import InstancesError

    ssh_host = (args.ssh_host or "").strip()
    ssm_target = (args.ssm_target or "").strip()
    if bool(ssh_host) == bool(ssm_target):
        _fail("give exactly one of --ssh-host or --ssm-target", code=2)
    if ssh_host and any(v is not None for v in (args.aws_profile, args.aws_region, args.run_as)):
        _fail("--aws-profile, --aws-region and --run-as apply to an SSM crew only", code=2)
    kwargs: dict[str, Any] = {"name": args.name.strip()}
    if ssh_host:
        kwargs.update(connection_method="ssh", ssh_host=ssh_host)
    else:
        kwargs.update(
            connection_method="ssm",
            ssm_target=ssm_target,
            aws_profile=(args.aws_profile or "").strip(),
            aws_region=(args.aws_region or "").strip(),
        )
        if args.run_as is not None:
            kwargs["ssm_run_as"] = args.run_as.strip()
    if args.remote_port is not None:
        kwargs["remote_port"] = args.remote_port
    for flag in ("ttl", "remote_bin"):
        value = getattr(args, flag)
        if value is not None:
            kwargs[flag] = value.strip()
    _refuse_if_a_gateway_lacks_the_lock("add", f"add name={args.name}")
    try:
        inst = _registry().add(**kwargs)
    except (InstancesError, OSError) as exc:
        _audit("denied", f"add name={args.name}", error=str(exc))
        _fail(str(exc))
    _audit("allowed", f"add id={inst.id} method={inst.connection_method}")
    if args.json:
        print(json.dumps(_row(inst)))
    else:
        _say(f"Added remote crew {inst.id}: {_where(_row(inst))}")
        print("   Reload the dashboard to see it; it connects when you open it.")
    _notice_if_disabled()
    return 0


def _update(args: argparse.Namespace) -> int:
    from kiro_crew.instances.registry import InstancesError

    changes = {
        field: getattr(args, flag).strip()
        for flag, field in _UPDATABLE.items()
        if getattr(args, flag, None) is not None
    }
    if not changes:
        _fail("nothing to change: pass --name or --ttl", code=2)
    registry = _registry()
    try:
        current = next((i for i in registry.list_checked() if i.id == args.id), None)
    except (InstancesError, OSError) as exc:
        _fail(str(exc))
    if current is None:
        _fail(f"no remote crew {args.id!r} (see: kirocrew remote-crew list)")
    if "ttl" in changes and not _mints_a_token(current):
        _fail(
            "--ttl applies to a crew with a dashboard; this crew serves only its "
            "turn API, so no token uses a lifetime",
            code=2,
        )
    _refuse_if_a_gateway_lacks_the_lock("update", f"update id={args.id}")
    try:
        inst = registry.update(args.id, **changes)
    except (InstancesError, OSError) as exc:
        _audit("denied", f"update id={args.id}", error=str(exc))
        _fail(str(exc))
    _audit("allowed", f"update id={inst.id} fields={','.join(sorted(changes))}")
    _say(f"Updated remote crew {inst.id}: {_where(_row(inst))}")
    _notice_if_disabled()
    return 0


def run(args: argparse.Namespace) -> None:
    action = getattr(args, "remote_crew_action", None) or "list"
    if action == "list":
        sys.exit(_list(bool(getattr(args, "json", False))))
    if action == "add":
        sys.exit(_add(args))
    sys.exit(_update(args))
