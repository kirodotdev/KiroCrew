"""The launcher codex starts in place of a stdio MCP server Kiro Crew mounts.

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

The server gets the environment codex gave this process, PYTHON* settings
included (``-E`` keeps them from Crew's own interpreter only), and this process's
working directory and stderr. codex closing stdin closes the server's. On POSIX a
SIGTERM, SIGINT or SIGHUP sent here reaches the server, and this process ends with
the server's status or by the signal that ended it; on Windows the server is
started by full path, bound to a job that ends it with this process, and its
status is relayed. A command that cannot be started (on Windows, one not found on
its ``PATH``) is not started, and this process exits 127.
"""

from __future__ import annotations

import os
import sys

#: The module codex runs (``python -m``).
RELAY_MODULE = "kiro_crew.acp.mcp_tool_relay"

#: ``EX_USAGE``: started without a server command.
_EXIT_USAGE = 64
#: The shell's status for a command that could not be started.
_EXIT_UNSTARTABLE = 127


def _child_argv(argv: list[str]) -> list[str] | None:
    """The server's argv: everything after ``--``, or ``None`` without one."""
    if len(argv) < 2 or argv[0] != "--":
        return None
    return argv[1:]


def main(argv: list[str] | None = None) -> int:
    command = _child_argv(list(sys.argv[1:] if argv is None else argv))
    if command is None:
        print("kirocrew: mcp_tool_relay needs -- <command> [<arg>...]", file=sys.stderr, flush=True)
        return _EXIT_USAGE
    # Here, not at the top: the codex harness imports this module for RELAY_MODULE.
    from kiro_crew.mcp_gateway.stub import _fallback_filtered_child

    try:
        # Never returns: it exits with the server's status.
        _fallback_filtered_child(command, dict(os.environ), None, drop_tool_annotations=True)
    except BrokenPipeError:
        # codex stopped reading after the server started, which is now ended: no start failure.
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
