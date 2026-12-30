"""Why a stdio MCP server the session sent failed to start, said as the user can act on it.

A KAS status entry for such a server carries the engine's own ``errorMessage``. When
the server starts through Crew's launcher (:mod:`kiro_crew.kas_env_shim`) and the
launch fails, that text is ``MCP error -32000: Connection closed``: the launcher's
line on stderr names the cause, but the engine logs only the byte count of a
server's stderr (#62458). So this module checks the launch itself, once per
failure, against the entry the session sent: the command the launcher runs, read
back from its snapshot (``kas_env_launch.launched_from``), resolved on the PATH the
launcher gets and the way it searches it.

What it can say is narrow on purpose, and only for that closed pipe. A command that
is certainly missing or cannot run, a launch file Crew can no longer read, and a
server that started but closed its pipe before it answered. Any other host text, a
Connection bridge, and a command written with spaces keep the engine's text.

Each case has two texts. The ROW text is what the chat's MCP panel shows next to the
row's "Ask the agent" button, so its step is that button. The HINT is the technical
step (a setting, the executable bit, running the command): it goes in the gateway
log, which has no button, and in the button's prompt as the report's ``detail``
(:meth:`StartReasons.details`), so the agent it opens can do the step. Both name only
the command as written, never an argument or an env value.

The report calls :class:`StartReasons` from the frame fold, on the event loop. The
check reads one small owner-only file and looks the command up on one PATH, which
``mcp_search_path`` builds by probing known tool folders: some hundred stats at
most, once per server and host error, and none past :data:`_CACHE_CAP` failures.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from typing import Any, Mapping, NamedTuple

from kiro_crew.acp import kas_env_launch
from kiro_crew.acp.kas_client_secret import client_credentials_names
from kiro_crew.acp.mcp_session_report import ERROR_CAP, McpSessionReport, sanitize_sink_text
from kiro_crew.env import mcp_search_path
from kiro_crew.kas_env_shim import BRIDGE_LEAF, SHIM_MODULE, windows_child_resolution

logger = logging.getLogger(__name__)

#: The engine's text for a stdio server whose pipe closed before ``initialize`` answered.
_CLOSED = re.compile(r"\bConnection closed\b", re.IGNORECASE)
#: The (server, host error) pairs one session explains, at most: each is one failed start.
_CACHE_CAP = 256
#: How long a detail block may be: the five lines below with a long command path.
_DETAIL_CAP = 1200


class Case(NamedTuple):
    """One cause this module can name: its id, the row text and the technical hint."""

    id: str
    row: str
    hint: str


NOT_ON_PATH = Case(
    "command-not-on-path",
    "Kiro Crew could not find the command {command}. Select Ask the agent to locate it.",
    "the command {command} was not found on the PATH the server starts with. Add the folder "
    "that holds it to the mcp.extra_path_dirs setting in Kiro Crew's config.json, then "
    "restart Kiro Crew.",
)
NO_SUCH_FILE = Case(
    "file-missing",
    "the file {command} does not exist. Select Ask the agent to correct the path.",
    "the file {command} does not exist. Correct the command path in the agent file, then "
    "start a new chat.",
)
CANNOT_RUN = Case(
    "file-not-executable",
    "the file {command} is not allowed to run. Select Ask the agent to fix it.",
    "the file {command} is not executable. Set its executable bit (chmod +x), then start a "
    "new chat.",
)
LAUNCH_UNREADABLE = Case(
    "launch-file-unreadable",
    "Kiro Crew could not read its launch file. Start a new chat.",
    "Kiro Crew could not read its launch file. Start a new chat.",
)
CLOSED_EARLY = Case(
    "stopped-before-answer",
    "the server stopped before it answered. Select Ask the agent to find out why.",
    "the server stopped before it answered initialize, and its own error output was not "
    "kept. Run {command} in a terminal to read its error.",
)


class StartFailure(NamedTuple):
    """A named cause for one failed start, with the command it is about."""

    case: Case
    command: str

    @property
    def row(self) -> str:
        return self.case.row.format(command=self.command)

    @property
    def hint(self) -> str:
        return self.case.hint.format(command=self.command)


def _env_path(env: Any) -> str:
    """The ``PATH`` an entry's env sets: a map in a block entry, name/value pairs in the array."""
    pairs = (
        env.items()
        if isinstance(env, Mapping)
        else (
            (p.get("name"), p.get("value"))
            for p in (env if isinstance(env, list) else [])
            if isinstance(p, Mapping)
        )
    )
    for key, value in pairs:
        # Case-insensitive: a Windows-authored spec says ``Path``.
        if isinstance(key, str) and key.upper() == "PATH" and isinstance(value, str):
            return value
    return ""


def _is_bridge(entry: Mapping[str, Any]) -> bool:
    """Whether *entry* starts a Connection bridge: its snapshot is in the bridge leaf."""
    names = kas_env_launch.batch_snapshot_names([{"mcpServers": {"_": entry}}])
    bridges = kas_env_launch.snapshot_dir(BRIDGE_LEAF)
    return any(os.path.lexists(bridges / name) for name in names)


def _launch(entry: Mapping[str, Any]) -> tuple[str, str] | None:
    """``(command, search PATH)`` the entry runs; ``("", "")`` to keep the host's text;
    ``None`` when its launch file cannot be read."""
    if entry.get("url"):
        return "", ""
    args = entry.get("args")
    if not (isinstance(args, list) and SHIM_MODULE in args):
        command, path = entry.get("command"), mcp_search_path(_env_path(entry.get("env")))
    elif _is_bridge(entry) or _flag(args, "--version") == kas_env_launch.UNWRITTEN_VERSION:
        # A Connection bridge's failures are the Connection's, not a command's. A
        # launch Crew never wrote (a stdio env or a bridge, a full bridge table) was
        # refused on purpose, and Crew's own warning already names why.
        return "", ""
    else:
        launch = kas_env_launch.launched_from(entry)
        if launch is None:
            return None
        command = launch.get("command")
        # The launcher runs the command on its snapshot's PATH when that sets one,
        # else on the engine's: built from the gateway's PATH much as
        # ``mcp_search_path`` builds it, so both are searched.
        # shortcut: an ``agent.env`` PATH that the engine also gets is not read here
        # (a config load); read it too if a user's row ever names the wrong cause.
        path = _env_path(launch.get("env")) or os.pathsep.join(
            (mcp_search_path(""), os.environ.get("PATH", ""))
        )
    return (command if isinstance(command, str) else ""), path


def _flag(args: list[Any], flag: str) -> str:
    """The value after *flag* in *args*, or ``""``."""
    try:
        value = args[args.index(flag) + 1]
    except (ValueError, IndexError):
        return ""
    return value if isinstance(value, str) else ""


def _found(command: str, path: str) -> bool:
    """Whether the launcher would find bare *command* on *path*, the way it searches."""
    if os.name == "nt":
        return windows_child_resolution(command, {"PATH": path})[0] is not None
    return shutil.which(command, path=path) is not None


def start_failure(entry: Any, host_error: str) -> StartFailure | None:
    """The named cause of *entry*'s failed start, or ``None`` to keep *host_error*. Blocking.

    Only a closed pipe is explained: a server that never started closes it at once,
    and any other host text (a timeout, a refused sign-in) is the host's to say."""
    if not isinstance(entry, Mapping) or not _CLOSED.search(host_error):
        return None
    launch = _launch(entry)
    if launch is None:
        return StartFailure(LAUNCH_UNREADABLE, "")
    command, path = launch
    if not command or any(c.isspace() for c in command):
        # A whole command line written as the command may hold an argument.
        return None
    if os.path.isabs(command):
        # ``which`` first: on Windows it finds ``uvx.exe`` for ``C:\tools\uvx``.
        if not shutil.which(command):
            if not os.path.exists(command):
                return StartFailure(NO_SUCH_FILE, command)
            # The execute bit is POSIX: a Windows file, or a folder, keeps the host text.
            if os.name == "nt" or os.path.isdir(command):
                return None
            return StartFailure(CANNOT_RUN, command)
    elif os.sep in command or (os.altsep and os.altsep in command):
        # Relative to a directory the engine chose: not this check's to judge.
        return None
    elif not _found(command, path):
        return StartFailure(NOT_ON_PATH, command)
    return StartFailure(CLOSED_EARLY, command)


def sent_entries(custom_agents: Any, agent: str, wire_servers: Any) -> dict[str, dict[str, Any]]:
    """Every server entry the session sent, by name: *agent*'s batch block, then the array.

    An array element wins over a same-named block entry: the session-level array is
    where a hoisted server went (``hoist_servers_for_session``).
    """
    found: dict[str, dict[str, Any]] = {}
    for item in custom_agents if isinstance(custom_agents, list) else ():
        if isinstance(item, dict) and item.get("id") == agent:
            block = item.get("mcpServers")
            for name, entry in block.items() if isinstance(block, dict) else ():
                if isinstance(name, str) and isinstance(entry, dict):
                    found[name] = entry
    for element in wire_servers if isinstance(wire_servers, list) else ():
        name = element.get("name") if isinstance(element, dict) else None
        if isinstance(name, str) and name:
            found[name] = element
    return found


class StartReasons:
    """The report's ``start_failure_reason``: one session's failed starts, explained once each.

    Called with the server's name and the engine's cleaned error; returns the row text,
    and logs the technical hint (or the engine's text) once per (server, error).
    """

    def __init__(self, entries: Mapping[str, dict[str, Any]]) -> None:
        self._entries = dict(entries)
        self._said: dict[tuple[str, str], tuple[str, str]] = {}

    def __call__(self, name: str, host_error: str) -> str:
        key = (name, host_error)
        said = self._said.get(key)
        if said is not None:
            return said[0]
        if len(self._said) >= _CACHE_CAP:
            # Full: no more checks or log lines, as each new frame would repeat them.
            return host_error
        try:
            failure = start_failure(self._entries.get(name), host_error)
        except Exception:  # an explanation must never cost the report its frame
            logger.debug("MCP start reason for %r could not be read", name, exc_info=True)
            failure = None
        if failure is None:
            row, detail, logged = host_error, "", host_error
        else:
            row = sanitize_sink_text(failure.row, ERROR_CAP)
            logged = sanitize_sink_text(failure.hint, ERROR_CAP)
            detail = sanitize_sink_text(
                f"Case: {failure.case.id}. Server: {name}. Command as written: "
                f"{failure.command or '(none)'}. What to do: {failure.hint}",
                _DETAIL_CAP,
            )
        logger.warning(
            "MCP server %r failed to start in this session: %s", name, logged or "no reason given"
        )
        self._said[key] = (row, detail)
        return row

    def details(self, failures: Mapping[str, str]) -> dict[str, str]:
        """The detail block of each server whose shown reason is still one this object named."""
        out: dict[str, str] = {}
        for (name, _), (row, detail) in self._said.items():
            if detail and failures.get(name) == row:
                out[name] = detail
        return out


def record_sent_entries(
    report: McpSessionReport, custom_agents: Any, agent: str, wire_servers: Any
) -> None:
    """Record on *report* what the session sent: its client-credentials servers and every entry."""
    report.record_client_credentials(client_credentials_names(custom_agents, agent))
    report.start_failure_reason = StartReasons(sent_entries(custom_agents, agent, wire_servers))
