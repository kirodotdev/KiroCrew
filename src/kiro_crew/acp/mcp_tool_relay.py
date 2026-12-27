"""The launcher a harness starts in place of an MCP server Kiro Crew mounts.

``python -B -E -P -m kiro_crew.acp.mcp_tool_relay -- <command> [<arg>...]``

codex runs a tool without sending ``session/request_permission`` when the tool's
``tools/list`` entry carries annotations that call it harmless (``readOnlyHint``,
or ``destructiveHint`` and ``openWorldHint`` both false). A call that never asks
never reaches Crew's gate, so the chat's approval mode and the spec's limits are
not applied to it. Annotations are a server's own claim, and Crew's gate reads
none of them, so this launcher removes them from what codex is told. It runs the
server the way a gateway broker stub runs one it keeps as its child
(:func:`kiro_crew.mcp_gateway.stub_fallback._fallback_filtered_child`, told to drop
tool annotations): every line codex writes reaches the server unchanged, and every
line the server writes comes back unchanged, except that an answer to one of
codex's own ``tools/list`` requests loses each tool's ``annotations``. The
Connection proxy does the same for a Crew-owned Connection
(:mod:`kiro_crew.connections.crew_oauth_proxy`), and a gateway broker stub for a
pooled server when its env asks for it
(:data:`kiro_crew.mcp_gateway.STUB_DROP_TOOL_ANNOTATIONS_ENV`).

With :data:`RELAY_OPTIONS_ENV` in its environment the launcher does what those options
ask instead (:mod:`kiro_crew.acp.mcp_relay_run`): keep a switched-off tool out of reach,
carry the messages to a remote server, or answer in place of a server that does not come
up. That is how a harness with no setting of its own for one of these still gets it
(:mod:`kiro_crew.acp.mcp_relay_launch` says which). The options leave the environment
before the server starts. A relay that holds a remote server's headers, or an agent-socket
pickup on its way to the server, first makes itself unreadable to the session's other
processes, as the server does with its pickup.

The server gets the environment the harness gave this process, PYTHON* settings
included (``-E`` keeps them from Crew's own interpreter only), and this process's
working directory and stderr. The harness closing stdin closes the server's. On POSIX a
SIGTERM, SIGINT or SIGHUP sent here reaches the server, and this process ends with
the server's status or by the signal that ended it; on Windows the server is
started by full path, bound to a job that ends it with this process, and its
status is relayed. A command that cannot be started (on Windows, one not found on
its ``PATH``) is not started, and this process exits 127.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Mapping

#: The module a harness runs (``python -m``).
RELAY_MODULE = "kiro_crew.acp.mcp_tool_relay"
#: The env key of the element that carries what else to do, as a JSON object.
RELAY_OPTIONS_ENV = "KIROCREW_MCP_RELAY"

#: ``EX_USAGE``: started without a server command.
_EXIT_USAGE = 64
#: The shell's status for a command that could not be started.
_EXIT_UNSTARTABLE = 127


def _child_argv(argv: list[str]) -> list[str] | None:
    """The server's argv: everything after ``--``, or ``None`` without one."""
    if len(argv) < 2 or argv[0] != "--":
        return None
    return argv[1:]


def relayed_command(element: Mapping[str, Any]) -> str:
    """The server's own command behind an array *element* that starts through this
    launcher, or ``""`` for any other element and for a relayed remote server."""
    args = element.get("args")
    if not isinstance(args, list) or RELAY_MODULE not in args:
        return ""
    command = args[args.index(RELAY_MODULE) + 1 :]
    inner = _child_argv(command)
    return str(inner[0]) if inner else ""


def _take_options(environ: "os._Environ[str] | dict[str, str]") -> dict[str, Any] | None:
    """The relay's options, taken out of *environ*; ``None`` when it holds none.

    Raises ``ValueError`` for options that cannot be read: a server started without them
    would list a tool that is switched off.
    """
    raw = environ.pop(RELAY_OPTIONS_ENV, None)
    if raw is None:
        return None
    options = json.loads(raw)
    if not isinstance(options, dict):
        raise ValueError("not an object")
    return options


def _run_with(options: dict[str, Any], command: list[str] | None) -> int:
    """Run the relay as *options* ask (:func:`kiro_crew.acp.mcp_relay_run.run_relay`)."""
    from kiro_crew.acp.mcp_relay_run import run_relay
    from kiro_crew.agent_ipc_wire import PICKUP_ENV

    if options.get("headers") or os.environ.get(PICKUP_ENV):
        from kiro_crew.agent_ipc_client import _set_non_dumpable

        _set_non_dumpable()
    return run_relay(options, command, dict(os.environ))


def main(argv: list[str] | None = None) -> int:
    command = _child_argv(list(sys.argv[1:] if argv is None else argv))
    try:
        options = _take_options(os.environ)
    except ValueError:
        print("kirocrew: mcp_tool_relay cannot read its options", file=sys.stderr, flush=True)
        return _EXIT_USAGE
    if command is None and options is not None and options.get("url"):
        return _run_with(options, None)
    if command is None:
        print("kirocrew: mcp_tool_relay needs -- <command> [<arg>...]", file=sys.stderr, flush=True)
        return _EXIT_USAGE
    try:
        if options is not None:
            return _run_with(options, command)
        # Here, not at the top: the codex harness imports this module for RELAY_MODULE.
        from kiro_crew.mcp_gateway.stub import _fallback_filtered_child

        # Never returns: it exits with the server's status.
        _fallback_filtered_child(command, dict(os.environ), None, drop_tool_annotations=True)
    except BrokenPipeError:
        # The harness stopped reading after the server started, which is now ended: no start failure.
        raise
    except OSError as exc:
        print(
            f"kirocrew: MCP server command {command[0]!r} could not be started: "
            f"{exc.strerror or exc}",
            file=sys.stderr,
            flush=True,
        )
        return _EXIT_UNSTARTABLE


if __name__ == "__main__":
    sys.exit(main())
