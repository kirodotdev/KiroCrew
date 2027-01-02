"""Why a stdio MCP server the session sent failed to start, said as the user can act on it.

When Crew's launcher (:mod:`kiro_crew.kas_env_shim`) cannot start a server, it answers
the engine's ``initialize`` with an error whose message starts with the cause's id,
``[kirocrew-start:<id>]``: the engine keeps only the byte count of a server's stderr,
but it keeps that message as the status entry's ``errorMessage``. So the cause is read
from that text alone, the same for every frame that repeats it: a known id is that
case, a pipe closed before any answer (``Connection closed``) is "stopped before it
answered", anything else keeps the engine's text. Entries not through the launcher
keep the text too.

Each case has two texts. The ROW text, whose step is the row's "Ask the agent"
button, goes only to the MCP panel (:meth:`StartReasons.shape`). The HINT, the
technical step, is the failure's reason everywhere else (log, notices, ``/mcp``) and
the button prompt's ``detail``. Both name only the command as written, capped, and only
when the launcher named it: a command field that may hold a token is never named, so its
case keeps the engine's text.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Mapping, NamedTuple

from kiro_crew import kas_env_shim as shim
from kiro_crew.acp import kas_env_launch
from kiro_crew.acp.kas_client_secret import client_credentials_names
from kiro_crew.acp.mcp_session_report import ERROR_CAP, McpSessionReport, sanitize_sink_text

logger = logging.getLogger(__name__)

#: The engine's text for a stdio server whose pipe closed before ``initialize`` answered.
_CLOSED = re.compile(r"\bConnection closed\b", re.IGNORECASE)
#: The launcher's case id, and the command as written (JSON) after it.
_TAG = re.compile(rf"(?:MCP error -?\d+: )?\[{shim.START_TAG}:([a-z-]{{1,40}})\]")
_COMMAND = re.compile(r'command ("(?:[^"\\]|\\.){0,4096}")')
#: How much of a command a sentence holds: its start and its end.
_COMMAND_CAP = 160
#: How long a detail block may be: the four facts below with a capped command.
_DETAIL_CAP = 1200


class Case(NamedTuple):
    """One cause this module can name: its id, the row text and the technical hint."""

    id: str
    row: str
    hint: str


NOT_ON_PATH = Case(
    shim.NOT_ON_PATH,
    "Kiro Crew could not find the command {command}. Select Ask the agent to locate it.",
    "the command {command} was not found on the PATH the server starts with. Add the folder "
    "that holds it to the mcp.extra_path_dirs setting in Kiro Crew's config.json, then "
    "restart Kiro Crew.",
)
NO_SUCH_FILE = Case(
    shim.NO_SUCH_FILE,
    "the file {command} does not exist. Select Ask the agent to correct the path.",
    "the file {command} does not exist. Correct the command path in the agent file, then "
    "start a new chat.",
)
CANNOT_RUN = Case(
    shim.CANNOT_RUN,
    "the file {command} is not allowed to run. Select Ask the agent to fix it.",
    "the file {command} is not executable. Set its executable bit (chmod +x), then start a "
    "new chat.",
)
LAUNCH_UNREADABLE = Case(
    shim.LAUNCH_UNREADABLE,
    "Kiro Crew could not read its launch file. Start a new chat.",
    "Kiro Crew could not read its launch file. Start a new chat.",
)
CLOSED_EARLY = Case(
    "stopped-before-answer",
    "the server stopped before it answered. Select Ask the agent to find out why.",
    "the server stopped before it answered initialize, and its own error output was not "
    "kept. Run the server's configured command, with its arguments, in a terminal to read "
    "its error.",
)
_NAMED = {case.id: case for case in (NOT_ON_PATH, NO_SUCH_FILE, CANNOT_RUN, LAUNCH_UNREADABLE)}


def _short(command: str) -> str:
    """*command*, cut in the middle to :data:`_COMMAND_CAP` so a sentence keeps its step."""
    if len(command) <= _COMMAND_CAP:
        return command
    head = _COMMAND_CAP // 3
    return f"{command[:head]}...{command[head + 3 - _COMMAND_CAP:]}"


class StartFailure(NamedTuple):
    """A named cause for one failed start, with the command it is about."""

    case: Case
    command: str

    @property
    def row(self) -> str:
        return self.case.row.format(command=_short(self.command))

    @property
    def hint(self) -> str:
        return self.case.hint.format(command=_short(self.command))


def start_failure(host_error: str) -> StartFailure | None:
    """The cause the engine's *host_error* names for a launcher's start, or ``None`` to
    keep that text: an unknown id, or a command case without its command."""
    tag = _TAG.match(host_error)  # at the start: a server's own error may quote one
    if tag is None:
        return StartFailure(CLOSED_EARLY, "") if _CLOSED.search(host_error) else None
    case = _NAMED.get(tag.group(1))
    if case is None or case is LAUNCH_UNREADABLE:
        return None if case is None else StartFailure(case, "")
    found = _COMMAND.search(host_error, tag.end())
    try:
        command = json.loads(found.group(1)) if found else ""
    except ValueError:
        command = ""
    return StartFailure(case, command) if command and isinstance(command, str) else None


def _through_launcher(entry: Any) -> bool:
    """Whether *entry* starts through the launcher from a launch Crew wrote."""
    args = entry.get("args") if isinstance(entry, Mapping) else None
    if not isinstance(args, list) or entry.get("url") or shim.SHIM_MODULE not in args:
        return False
    at = args.index("--version") + 1 if "--version" in args else len(args)
    return at < len(args) and args[at] != kas_env_launch.UNWRITTEN_VERSION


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
    """The report's ``start_failure_reason``: a launcher entry's failure, named from the
    engine's text alone. It keeps each server's current texts for :meth:`shape`."""

    def __init__(self, launched: set[str]) -> None:
        self._launched = launched
        #: Servers that were ready in this attempt: a closed pipe later is not a start's.
        self._answered: set[str] = set()
        #: Each failed server's current named cause: (hint, row, detail).
        self._named: dict[str, tuple[str, str, str]] = {}

    def __call__(self, name: str, host_error: str, was_ready: bool = False) -> str:
        if was_ready and name in self._launched:
            self._answered.add(name)
        failure = start_failure(host_error) if name in self._launched else None
        if failure is None or (failure.case is CLOSED_EARLY and name in self._answered):
            self._named.pop(name, None)
            return host_error
        hint = sanitize_sink_text(failure.hint, ERROR_CAP)
        detail = sanitize_sink_text(
            f"Case: {failure.case.id}. Server: {name}. Command as written: "
            f"{_short(failure.command) or '(none)'}. What to do: {failure.hint}",
            _DETAIL_CAP,
        )
        if self._named.get(name, ("",))[0] != hint:  # once per cause, not per frame
            logger.warning("MCP server %r failed to start in this session: %s", name, hint)
        self._named[name] = (hint, sanitize_sink_text(failure.row, ERROR_CAP), detail)
        return hint

    def shape(self, out: dict[str, Any]) -> None:
        """Give the panel's payload *out* the row text and detail of each named cause.

        Only where the shown reason is still the hint this object named."""
        failures = out.get("failures")
        details: dict[str, str] = {}
        for name, (hint, row, detail) in self._named.items():
            if isinstance(failures, dict) and failures.get(name) == hint:
                failures[name] = row
                details[name] = detail
        if details:
            out["failure_details"] = details

    def panel(self, payload: dict[str, Any] | None) -> dict[str, Any] | None:
        """*payload* as the chat's MCP panel reads it: a copy with the row text and
        ``failure_details`` of each named start failure. Every other reader keeps the
        hint the report's ``payload()`` gives, so *payload* itself is never changed.
        *payload* itself when no failure is named."""
        if payload is None:
            return payload
        out = {**payload, "failures": dict(payload.get("failures") or {})}
        self.shape(out)
        return out if "failure_details" in out else payload


def record_sent_entries(
    report: McpSessionReport, custom_agents: Any, agent: str, wire_servers: Any
) -> None:
    """Record on *report* what the session sent: its client-credentials servers, and which
    entries start through the launcher."""
    report.record_client_credentials(client_credentials_names(custom_agents, agent))
    entries = sent_entries(custom_agents, agent, wire_servers)
    report.start_failure_reason = StartReasons(
        {name for name, entry in entries.items() if _through_launcher(entry)}
    )
