"""``kirocrew cron`` store writes from a script cron, sent through the gateway's cron tools.

The cron store is read-only to every sandboxed process (``sandbox_leaves``), and a
script cron's child runs in that sandbox, so the CLI cannot write the store there. The
child does carry its own identity: the launcher sets ``KIROCREW_SESSION_KEY`` to
``cron:<job id>`` and publishes the run's session token beside it, which is how its
``ctx.call_tool("kirocrew-cron", ...)`` reaches the gateway. A ``kirocrew cron`` write
from that child is translated here into the same cron tool call (``mcp_cron._call_tool_via_gateway``), so it runs as that job
under the tools' own rules: it can add jobs, and update, pause, resume or remove the
ones it owns, and nothing an owner's terminal can do beyond that.

An agent turn is not a script cron child and stays refused (``_cron_dispatch``).
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

from kiro_crew.sandbox_unavailable import CRON_SCRIPT_CHILD_ENV

#: The verbs a cron tool covers. ``adopt`` changes a job's owner, which no tool does.
GATEWAY_ACTIONS = ("add", "update", "remove", "pause", "resume")


def script_cron_caller() -> bool:
    """Whether this process is a script cron's child, carrying that job's identity.

    Both halves are set only by the script launcher. A process that sets them itself
    gains nothing: the gateway accepts ``cron:<id>`` only with the run's signed token.
    """
    return os.environ.get(CRON_SCRIPT_CHILD_ENV) == "1" and os.environ.get(
        "KIROCREW_SESSION_KEY", ""
    ).startswith("cron:")


def _set(out: dict[str, Any], key: str, value: Any) -> None:
    """Copy a flag the caller gave; ``None`` and ``""`` mean it was not given."""
    if value is not None and value != "":
        out[key] = value


def _unsupported(action: str, args: argparse.Namespace) -> list[str]:
    """CLI flags in *args* that no cron tool takes, so they cannot be sent."""
    flags = []
    # ``add`` defaults the flag to ``""``; ``update`` defaults it to ``None``, where
    # ``--project-path=`` (a clear) is a given flag too.
    project_path = getattr(args, "project_path", None)
    if project_path is not None and (project_path or action == "update"):
        flags.append("--project-path")
    if getattr(args, "managed_by", None) is not None:
        flags.append("--managed-by")
    if getattr(args, "header", None) is not None or getattr(args, "no_header", False):
        flags.append("--header/--no-header")
    return flags


def _absolute_script(spec: str) -> str:
    """*spec* with a relative file made absolute against this process's directory.

    The CLI resolves a relative ``--script`` against its own working directory, and
    the gateway would resolve it against the gateway's. A ``~`` spec is left as it is:
    the gateway reads ``~/.kiro/crew/crons/`` as its configured data home.
    """
    path, sep, func = spec.rpartition(":")
    if not sep or not path or path.startswith("~") or os.path.isabs(path):
        return spec
    # Joined, not ``abspath``: a ``..`` stays in the spec for the gateway's own refusal.
    return f"{os.path.join(os.getcwd(), path)}:{func}"


def _add_arguments(args: argparse.Namespace) -> dict[str, Any]:
    out: dict[str, Any] = {"name": args.name, "message": args.message or ""}
    _set(out, "every", args.every)
    _set(out, "cron_expr", args.cron_expr)
    at = str(args.at or "").strip()
    if at:
        try:
            out["at"] = float(at)
        except ValueError:
            out["at_time"] = at
    _set(out, "timezone", (args.timezone or "").strip())
    _set(out, "channel", args.channel)
    _set(out, "agent", (args.agent or "").strip())
    _set(out, "script", _absolute_script((args.script or "").strip()))
    _set(out, "command", (args.shell_command or "").strip())
    for key in ("timeout", "timeout_secs", "auto_pause_after_failures", "alert_after_failures"):
        _set(out, key, getattr(args, key))
    _set(out, "model", (args.model or "").strip())
    out["persistent_session"] = bool(args.persistent_session)
    out["minimal_context"] = bool(args.minimal_context)
    out["hide_in_chat"] = bool(args.hide_in_chat)
    _set(out, "on_tab_close", args.on_tab_close)
    if args.silent:
        out["silent"] = True
    _set(out, "folder", (args.folder or "").strip())
    _set(out, "approval_mode", args.approval_mode)
    return out


_STRIPPED = frozenset({"channel", "agent", "model", "timezone", "folder"})


def _update_arguments(args: argparse.Namespace) -> dict[str, Any]:
    out: dict[str, Any] = {"job_id": args.job_id}
    _set(out, "every", args.every_secs)
    # Every update flag defaults to ``None``, so a given ``""`` (``--model=``) is a
    # clear and is sent as one.
    for key in (
        "name",
        "message",
        "timeout_secs",
        "auto_pause_after_failures",
        "alert_after_failures",
        "cron_expr",
        "agent",
        "folder",
        "model",
        "timezone",
        "persistent_session",
        "minimal_context",
        "hide_in_chat",
        "on_tab_close",
        "silent",
        "channel",
    ):
        value = getattr(args, key, None)
        if value is not None:
            # Stripped as the CLI's own update strips them.
            out[key] = value.strip() if key in _STRIPPED else value
    if args.approval_mode is not None:
        # The CLI spells "back to hook-based approval" ``default``; the tool spells it "".
        out["approval_mode"] = "" if args.approval_mode == "default" else args.approval_mode
    return out


def run_through_gateway(action: str, args: argparse.Namespace) -> None:
    """Send one store-writing ``kirocrew cron`` verb to the gateway as a cron tool call.

    Prints the tool's answer; an ``Error`` answer goes to stderr and exits 1, as the
    CLI's own refusals do.
    """
    flags = _unsupported(action, args)
    if flags:
        print(
            f"Error: `kirocrew cron {action}` from a script cron goes through the cron "
            f"tools, which take no {', '.join(flags)}. Run it from your own terminal.",
            file=sys.stderr,
        )
        sys.exit(1)
    if action == "add":
        name, arguments = "cron_add", _add_arguments(args)
    elif action == "update":
        name, arguments = "cron_update", _update_arguments(args)
    else:
        if not getattr(args, "job_id", None):
            print(f"Error: `kirocrew cron {action}` needs a job id.", file=sys.stderr)
            sys.exit(1)
        name, arguments = f"cron_{action}", {"job_id": args.job_id}
    # Deferred: the cron tool server pulls in the gateway client stack.
    from kiro_crew.mcp_cron import _call_tool_via_gateway

    # Never the local route: the store is read-only here.
    text = _call_tool_via_gateway(name, arguments)
    if text is None:
        print(
            f"Error: `kirocrew cron {action}` could not reach the gateway, and the cron "
            "store is read-only inside the sandbox. Nothing was changed.",
            file=sys.stderr,
        )
        sys.exit(1)
    if text.lstrip().startswith("Error"):
        print(text, file=sys.stderr)
        sys.exit(1)
    print(text)
