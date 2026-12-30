"""Why a stdio MCP server the session sent failed to start, said as the user can act on it.

A KAS status entry for such a server carries the engine's own ``errorMessage``. When
the server starts through Crew's launcher (:mod:`kiro_crew.kas_env_shim`) and the
launch fails, that text is ``MCP error -32000: Connection closed``: the launcher's
line on stderr names the cause, but the engine keeps only the byte count of a
server's stderr. So this module asks the launcher's own lookup
(:func:`kas_env_shim.child_lookup`) again, on the snapshot of that launch
(``kas_env_launch.launched_from``) and the search path the engine was started with.

Only for that closed pipe, it names a command not on that path or a file that is
missing or cannot run; anything less certain is "stopped before it answered". Other
entries (not through the launcher, a bridge, a launch never written) keep the text.

Each case has two texts. The ROW text, whose step is the row's "Ask the agent"
button, goes only to the MCP panel (:meth:`StartReasons.shape`). The HINT, the
technical step, is the failure's reason everywhere else (log, notices, ``/mcp``) and
the button prompt's ``detail``. Both name only the command as written, capped.

The fold calls :class:`StartReasons` on the event loop: the engine's text shows at
once, and the answer from the lookup's own thread replaces it while that failure stands.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import stat
import threading
from typing import Any, Mapping, NamedTuple

from kiro_crew.acp import kas_env_launch
from kiro_crew.acp.kas_client_secret import client_credentials_names
from kiro_crew.acp.mcp_session_report import ERROR_CAP, McpSessionReport, sanitize_sink_text
from kiro_crew.kas_env_shim import BRIDGE_LEAF, SHIM_MODULE, child_lookup

logger = logging.getLogger(__name__)

#: The engine's text for a stdio server whose pipe closed before ``initialize`` answered.
_CLOSED = re.compile(r"\bConnection closed\b", re.IGNORECASE)
#: Lookups one session runs, at most, and servers it keeps facts for.
_CACHE_CAP = 256
#: How long one lookup may take before its answer is "stopped before it answered".
_LOOKUP_SECS = 5.0
#: Lookup threads alive at once, in every session together: a stuck one keeps its slot.
_THREADS = threading.BoundedSemaphore(8)
#: How much of a command a sentence holds: its start and its end.
_COMMAND_CAP = 160
#: How long a detail block may be: the four facts below with a capped command.
_DETAIL_CAP = 1200
#: How many launcher arguments a kept entry may have, and how long each may be.
_ARGS_CAP, _ARG_CAP = 16, 512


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
CLOSED_EARLY = Case(
    "stopped-before-answer",
    "the server stopped before it answered. Select Ask the agent to find out why.",
    "the server stopped before it answered initialize, and its own error output was not "
    "kept. Run the server's configured command, with its arguments, in a terminal to read "
    "its error.",
)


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


def _env_value(env: Any, name: str) -> str:
    """*name*'s value in an entry's env: a map in a block entry, name/value pairs in the array."""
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
        if key == name and isinstance(value, str):
            return value
    return ""


def _flag(args: list[Any], flag: str) -> str:
    """The value after *flag* in *args*, or ``""``."""
    try:
        value = args[args.index(flag) + 1]
    except (ValueError, IndexError):
        return ""
    return value if isinstance(value, str) else ""


def launcher_entry(entry: Any) -> dict[str, Any] | None:
    """The bounded parts of a launcher entry that ``launched_from`` checks, or ``None``
    to keep the host's text. A launch Crew never wrote was refused on purpose, and
    Crew's own warning already names why."""
    if not isinstance(entry, Mapping):
        return None
    args = entry.get("args")
    if (
        entry.get("url")
        or not isinstance(args, list)
        or SHIM_MODULE not in args
        or len(args) > _ARGS_CAP
        or not all(isinstance(a, str) and len(a) <= _ARG_CAP for a in args)
        or _flag(args, "--version") == kas_env_launch.UNWRITTEN_VERSION
    ):
        return None
    home = _env_value(entry.get("env"), "KIROCREW_HOME")
    command = entry.get("command")
    if not isinstance(command, str) or len(command) > _ARG_CAP or len(home) > _ARG_CAP:
        return None
    return {"command": command, "args": list(args), "env": {"KIROCREW_HOME": home}}


def _is_bridge(entry: Mapping[str, Any]) -> bool:
    """Whether *entry* starts a Connection bridge: its snapshot is in the bridge leaf."""
    names = kas_env_launch.batch_snapshot_names([{"mcpServers": {"_": entry}}])
    bridges = kas_env_launch.snapshot_dir(BRIDGE_LEAF)
    return any(os.path.lexists(bridges / name) for name in names)


def _changed_since(paths: list[str], written: float) -> bool:
    """Whether a path (and a link's target), or the nearest folder above one that is
    gone, changed at or after *written*."""
    for path in (p for raw in paths for p in {raw, os.path.realpath(raw)}):
        while True:
            try:
                info = os.stat(path)
            except OSError:
                if os.path.dirname(path) == path:
                    break
                path = os.path.dirname(path)
                continue
            # One second early: some file systems keep whole seconds.
            if max(info.st_mtime, info.st_ctime) >= written - 1.0:
                return True
            break
    return False


def start_failure(entry: Any, child_env: Mapping[str, str] | None) -> StartFailure | None:
    """The cause of *entry*'s failed start (a :func:`launcher_entry`), or ``None`` to keep
    the host's text. Blocking: it reads one snapshot and stats the folders it searches.

    *child_env* is the search path the engine was started with: the launcher gets it,
    under its snapshot's own env, as :func:`kas_env_shim.main` merges them."""
    if not isinstance(entry, Mapping) or _is_bridge(entry):
        # A Connection bridge's failures are the Connection's, not a command's.
        return None
    launch = kas_env_launch.launched_from(entry)
    command = launch.get("command") if launch else None
    if (
        launch is None
        or child_env is None
        or not isinstance(command, str)
        or not command
        # A whole command line written as the command may hold an argument.
        or any(c.isspace() for c in command)
    ):
        return StartFailure(CLOSED_EARLY, "")
    env = {**child_env, **{k: v for k, v in launch["env"].items() if isinstance(v, str)}}
    absolute = os.path.isabs(command)
    if (os.path.dirname(command) and not absolute) or child_lookup(command, env):
        # Found, or relative to a folder the engine chose: the start failed later.
        return StartFailure(CLOSED_EARLY, command)
    dirs = os.get_exec_path(env)
    if _changed_since([command] if absolute else dirs, float(launch.get("written") or 0.0)):
        # What the launcher saw may not be what is there now.
        return StartFailure(CLOSED_EARLY, command)
    if not absolute:
        # A relative folder is read from the engine's folder, and a file the lookup
        # skipped (not executable, say) fails on its own terms: no cause of ours.
        if any(not os.path.isabs(d) or os.path.lexists(os.path.join(d, command)) for d in dirs):
            return StartFailure(CLOSED_EARLY, command)
        return StartFailure(NOT_ON_PATH, command)
    try:
        info = os.stat(command)
    except FileNotFoundError:  # missing, or a link to nothing
        return StartFailure(NO_SUCH_FILE, command)
    except OSError:  # a folder on the way that cannot be read, say
        return StartFailure(CLOSED_EARLY, command)
    # The execute bit is POSIX; a file with one set (on a noexec mount, say) is not ours.
    if os.name != "nt" and stat.S_ISREG(info.st_mode) and not info.st_mode & 0o111:
        return StartFailure(CANNOT_RUN, command)
    return StartFailure(CLOSED_EARLY, command)


def _looked_up(entry: dict[str, Any], child_env: Mapping[str, str] | None) -> StartFailure | None:
    try:
        return start_failure(entry, child_env)
    except Exception:  # an explanation must never cost the report its frame
        logger.debug("MCP start reason could not be read", exc_info=True)
        return StartFailure(CLOSED_EARLY, "")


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
    """The report's ``start_failure_reason``: returns the engine's error at once, then
    looks the failure up. Every failure is looked up anew (at most :data:`_CACHE_CAP`),
    so a retry never shows an earlier start's answer."""

    def __init__(
        self,
        report: McpSessionReport,
        entries: Mapping[str, Any],
        child_env: Mapping[str, str] | None = None,
    ) -> None:
        self._report = report
        self._entries: dict[str, dict[str, Any]] = {}
        for name, entry in entries.items():
            kept = launcher_entry(entry)
            if kept is not None and len(self._entries) < _CACHE_CAP:
                self._entries[name] = kept
        path = child_env.get("PATH") if isinstance(child_env, Mapping) else None
        self._child_env = {"PATH": path} if isinstance(path, str) else None
        #: Each server's last named cause: (hint, row, detail), the texts it shows.
        self._named: dict[str, tuple[str, str, str]] = {}
        self._pending: set[tuple[str, str]] = set()
        self._logged: set[tuple[str, str]] = set()
        self._lookups = 0
        self._tasks: set[asyncio.Task[None]] = set()

    def __call__(self, name: str, host_error: str) -> str:
        entry = self._entries.get(name)
        key = (name, host_error)
        if (
            entry is None
            or not _CLOSED.search(host_error)
            or key in self._pending
            or self._lookups >= _CACHE_CAP
        ):
            return host_error
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # nowhere to wait with a time limit: keep the host's text
            return host_error
        self._lookups += 1
        self._pending.add(key)
        # The report's attempt now: an answer for an earlier one never lands on a later.
        attempt = self._report.generation
        task = loop.create_task(self._settle(loop, name, host_error, entry, attempt))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return host_error

    async def _settle(
        self,
        loop: asyncio.AbstractEventLoop,
        name: str,
        host_error: str,
        entry: dict[str, Any],
        attempt: int,
    ) -> None:
        answer: asyncio.Future[StartFailure | None] = loop.create_future()

        def _answer(failure: StartFailure | None) -> None:
            if not answer.done():
                answer.set_result(failure)

        def _run() -> None:
            try:
                failure = _looked_up(entry, self._child_env)
                loop.call_soon_threadsafe(_answer, failure)
            except RuntimeError:  # the loop closed first
                pass
            finally:
                _THREADS.release()

        # Its own daemon thread, never a shared pool's: a lookup stuck on a dead network
        # folder holds neither the exit nor a pool. :data:`_THREADS` bounds how many,
        # in every session together; with none free the answer is "stopped early".
        try:
            if not _THREADS.acquire(blocking=False):
                raise asyncio.TimeoutError
            threading.Thread(target=_run, name="mcp-start-reason", daemon=True).start()
            failure = await asyncio.wait_for(answer, _LOOKUP_SECS)
        except asyncio.TimeoutError:
            failure = StartFailure(CLOSED_EARLY, "")
        finally:
            self._pending.discard((name, host_error))
        # Only while the failure it was asked about, in this attempt, still stands.
        report = self._report
        if (
            report.generation == attempt
            and report.start_failure_reason is self
            and report._failures.get(name) == host_error
            and (hint := self._name(name, failure))
        ):
            self._report._failures[name] = hint
            self._report._announce()

    def _name(self, name: str, failure: StartFailure | None) -> str:
        """Keep *failure*'s texts for *name* and log its hint once; its hint, or ``""``."""
        if failure is None:
            return ""
        hint = sanitize_sink_text(failure.hint, ERROR_CAP)
        detail = sanitize_sink_text(
            f"Case: {failure.case.id}. Server: {name}. Command as written: "
            f"{_short(failure.command) or '(none)'}. What to do: {failure.hint}",
            _DETAIL_CAP,
        )
        self._named[name] = (hint, sanitize_sink_text(failure.row, ERROR_CAP), detail)
        if (name, hint) not in self._logged and len(self._logged) < _CACHE_CAP:
            self._logged.add((name, hint))
            logger.warning("MCP server %r failed to start in this session: %s", name, hint)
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


def record_sent_entries(
    report: McpSessionReport,
    custom_agents: Any,
    agent: str,
    wire_servers: Any,
    runtime: Any = None,
) -> None:
    """Record on *report* what the session sent: its client-credentials servers and every
    entry, with the search path *runtime*'s engine was started with."""
    report.record_client_credentials(client_credentials_names(custom_agents, agent))
    report.start_failure_reason = StartReasons(
        report,
        sent_entries(custom_agents, agent, wire_servers),
        getattr(runtime, "_child_search_env", None),
    )
