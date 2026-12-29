"""Crew's own MCP servers on a KAS session of a registry-governed account.

With an MCP registry URL on the Kiro profile the KAS engine runs in registry
access mode: it drops every server the client declares (``accessModeFilteredServers``)
and runs only catalog entries. A session-level element that carries
``_meta.kiro.type: "registry"`` is the one declaration the engine resolves
against the catalog by name (kirodotdev/Kiro#12231). Read from the pinned
engine (``@kiro/agent`` 0.66.117, ``resolveRegistryEntries`` and
``clientPointerOutsideRegistryMode``):

* registry mode: the element is replaced by the catalog entry of the same name.
  The element's own ``env`` and ``headers`` are stripped for a client-origin
  pointer, so no session token can travel with it.
* no registry: the engine falls back to the element's own launch
  (``ownServer``), env included. The marked element therefore starts exactly
  what the unmarked one starts today.

The catalog entry for each of Crew's servers is a ``streamable-http`` remote on
this machine's loopback, ``http://127.0.0.1:<LOOPBACK_PORT>/mcp/<server>``
(:mod:`kiro_crew.dashboard.registry_loopback_site`). It carries no header and no
secret. That site knows which session is calling from the TCP peer alone: the
peer's socket must belong to a KAS engine process this gateway spawned and that
hosts exactly one session (:mod:`kiro_crew.loopback_peer`). It then runs the
very stdio launch, session token included, that the element named, inside the
sandbox of Crew's that the engine runs in, if it runs in one. This module holds that
table.

The same site serves a second case, with no registry: an engine that refuses to
start any stdio server because the organization requires Kiro's sandbox and that
sandbox is not running (``@kiro/agent`` 0.66.135 and later). The start is then
run once more with Crew's own servers as web entries on this site
(``acp.mcp_reattempt.retried_over_loopback``), which the engine only connects
to. A web entry carries its session token as :data:`TOKEN_HEADER`, so the site
knows the session from the request and still requires the caller to be that
session's engine.

Recording a session is bookkeeping with no I/O, so it adds nothing to a session
start. The recorded runtimes are checked against the process table in one
place, :func:`candidate_pids`, which the site calls off the event loop. It
answers each engine with the start id recorded for it, and the site compares
the start id of the peer its lookup names with that one: a pid alone is a
number the host hands to a later process.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.loopback_peer import engine_pid
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV
from kiro_crew.sandbox_rewrap import SandboxCommand

logger = logging.getLogger(__name__)

#: First engine release whose session-level array keeps ``_meta.kiro.type``
#: (``0.66.62``, the engine kiro-cli 2.34 relays, drops it). An unknown version
#: is treated as older: the element then goes out unmarked, as before.
POINTER_MIN_ENGINE_VERSION: tuple[int, int, int] = (0, 66, 117)

#: The fixed loopback port the registry entries name. The catalog's ``url`` is
#: validated as a URL before any ``${VAR}`` is expanded, so the port cannot be a
#: variable. shortcut: one gateway per OS user per machine can hold it; a second
#: one logs that it could not bind, and its KAS sessions on a governed account
#: then start without Crew's servers, as today.
LOOPBACK_PORT = 5470
LOOPBACK_HOST = "127.0.0.1"
PATH_PREFIX = "/mcp/"

#: What tells a registry-governed Kiro profile apart: the KAS start check's own
#: failure with the mode off (``acp.session_handle_mcp._registry_filtered_message``).
#: Every line that says how to turn the mode off locally carries it (the KAS chat
#: notice, the projection's registry-mode warning, ``kirocrew doctor``), so no
#: surface sends a governed user back to the start that check refuses. It sits
#: outside the ACP layer so the doctor reads it without crossing the agent-SDK
#: boundary.
REGISTRY_GOVERNED_ANSWER = (
    "Where KAS chats start, a chat started with registry mode off that fails at once, "
    "naming Crew's servers as filtered by this account's MCP registry, is the host's "
    "own answer that the profile is registry-governed, whatever the local sign-in "
    "check says: registry mode belongs on there, and Crew's servers then run only "
    "once the registry's catalog lists them (the enterprise MCP governance guide has "
    "the entries)."
)

#: The request header a web entry carries its session token in. Not a secret on
#: its own (the token also rides a stdio element's ``env``), so the site checks
#: the caller's process as well.
TOKEN_HEADER = "X-Kirocrew-Session-Token"


def engine_resolves_session_pointers(version: str | None) -> bool:
    """Whether an engine at *version* is known to read a session-level pointer."""
    from kiro_crew.mcp_hot_reload import parse_kiro_cli_version  # noqa: PLC0415

    parsed = parse_kiro_cli_version(version.split("-node", 1)[0]) if version else None
    return parsed is not None and parsed >= POINTER_MIN_ENGINE_VERSION


def _is_control_plane(element: Any) -> bool:
    return (
        isinstance(element, dict)
        and element.get("name") in KIROCREW_BIN_MCP_SERVERS
        and bool(element.get("command"))
    )


def harness_marks_pointers(harness: object) -> bool:
    """:func:`marks_pointers` for the engine *harness* last spawned; False on another host's."""
    version = getattr(harness, "bundle_engine_version", "")
    return isinstance(version, str) and marks_pointers(version)


def mark_control_plane_pointers(elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*elements* with each of Crew's own stdio elements marked as a registry pointer.

    Non-mutating. Every other element, and every key of a marked one, is kept.
    """
    out: list[dict[str, Any]] = []
    for element in elements:
        if not _is_control_plane(element):
            out.append(element)
            continue
        meta = dict(element.get("_meta") or {})
        kiro = dict(meta.get("kiro") or {})
        kiro["type"] = "registry"
        meta["kiro"] = kiro
        out.append({**element, "_meta": meta})
    return out


def _token_of(element: Mapping[str, Any]) -> str:
    for pair in element.get("env") or ():
        if isinstance(pair, Mapping) and pair.get("name") == STUB_SESSION_TOKEN_ENV:
            value = pair.get("value")
            return value if isinstance(value, str) else ""
    return ""


@dataclass(frozen=True)
class Launch:
    """The stdio launch one session's element named, as the loopback site runs it."""

    command: str
    args: tuple[str, ...]
    env: tuple[tuple[str, str], ...]
    cwd: str
    token: str
    #: What puts the engine's own sandbox around this command
    #: (``sandbox_rewrap``): one with no wrap when Crew's sandbox is not around the
    #: engine, ``None`` when that is not known, and the site then starts nothing.
    sandbox: SandboxCommand | None = None


@dataclass
class _Session:
    launches: dict[str, Launch]
    #: The ACP session id; ``""`` until ``session/new`` has answered.
    session_id: str
    #: The channel its chat runs in, from the session's start (or its re-key).
    channel_id: str = ""


@dataclass
class _Runtime:
    """One process the gateway started: its sessions, and the engine found below it."""

    #: The started process's start id at spawn. A pid is a number the host reuses.
    started: str | None
    #: session token -> _Session
    sessions: dict[str, _Session] = field(default_factory=dict)
    #: The engine's pid and start id once one is found below the started process;
    #: ``0`` while the started process is taken to be the engine itself.
    engine: int = 0
    engine_started: str | None = None

    def engine_identity(self, started_pid: int) -> tuple[int, str | None]:
        """The engine's pid and recorded start id: the started process where none is below."""
        return (self.engine, self.engine_started) if self.engine else (started_pid, self.started)


# started pid -> _Runtime
_TABLE: dict[int, _Runtime] = {}
_LOCK = threading.Lock()
#: Set while this gateway holds the loopback listener (the site sets and clears
#: it). The site binds only where ``agent.mcp_registry_mode`` or the security
#: policy's ``mcp_registry_mode`` declares registry mode.
_LISTENING = threading.Event()


def marks_pointers(version: str | None) -> bool:
    """Whether a session on an engine at *version* sends Crew's servers as pointers.

    Only where the catalog entry they then resolve to is answered by this
    gateway: registry mode is declared and the loopback listener is held by this
    process (a port another process holds would be handed the calls). Anywhere
    else the elements go out unmarked, as they did before the mark existed. The
    site finds the engine below kiro-cli on every platform
    (:func:`kiro_crew.loopback_peer.engine_pid`).
    """
    return engine_resolves_session_pointers(version) and _LISTENING.is_set()


def register(
    pid: int | None,
    elements: Iterable[Any],
    cwd: str,
    session_id: str = "",
    started: str | None = None,
    channel_id: str = "",
    sandbox: SandboxCommand | None = None,
) -> int:
    """Record the marked control-plane elements one session sends to the runtime at *pid*.

    *channel_id* is the channel the session's chat runs in, known when the
    session starts. The site names it in its claim for a relayed child from the
    first call on: gatewayd keeps the caller a session key was first claimed
    with, so a channel learned later would never reach it.

    *sandbox* is what puts the engine's own sandbox around the launches
    (:attr:`Launch.sandbox`): the site starts them in place of the engine, so they
    read and write what the engine's own child would.

    *pid* is the process the gateway started and *started* its start id at
    spawn; a record for another process that had the same number is dropped.

    Called before the ``session/new`` or ``session/load`` request goes out, since
    the engine resolves the catalog entry while it serves that request. Only a
    marked element that carries a session token is recorded. Returns the count.

    *session_id* is the ACP session a ``session/load`` restores. A record this
    runtime already holds for that session is replaced: a reload mints a new
    token for the same chat. So is one that never got a session id, which is a
    start that did not finish. Any other record stays, and the engine then
    hosts two sessions and is refused (:func:`resolve`).
    """
    global _NO_START_ID
    if not pid:
        return 0
    launches: dict[str, Launch] = {}
    token = ""
    for element in elements:
        if not _is_control_plane(element):
            continue
        if ((element.get("_meta") or {}).get("kiro") or {}).get("type") != "registry":
            continue
        element_token = _token_of(element)
        if not element_token or (token and element_token != token):
            continue
        token = element_token
        env = tuple(
            (str(p["name"]), str(p.get("value", "")))
            for p in element.get("env") or ()
            if isinstance(p, Mapping) and p.get("name")
        )
        launches[str(element["name"])] = Launch(
            command=str(element["command"]),
            args=tuple(str(a) for a in element.get("args") or ()),
            env=env,
            cwd=str(element.get("cwd") or cwd or ""),
            token=token,
            sandbox=sandbox,
        )
    if not launches:
        return 0
    if started is None:
        # In-process and non-blocking on every platform, so safe on the loop.
        started = platform_compat.get_process_start_id(pid)
    if started is None:
        # Without a start id a later process given the same pid (Windows reuses
        # them quickly) would inherit this record, so nothing is recorded.
        logger.warning(
            "registry loopback: no start id for runtime pid %s; its Crew servers are not served",
            pid,
        )
        _NO_START_ID = True
        return 0
    _NO_START_ID = False
    with _LOCK:
        runtime = _TABLE.get(pid)
        if runtime is None or runtime.started != started:
            runtime = _TABLE[pid] = _Runtime(started)
        sessions = runtime.sessions
        for old in [t for t, s in sessions.items() if s.session_id in ("", session_id)]:
            del sessions[old]
        sessions[token] = _Session(launches, session_id, channel_id or "")
    return len(launches)


def name_session(token: str, session_id: str) -> None:
    """Give the session recorded as *token* the id ``session/new`` answered with."""
    with _LOCK:
        for runtime in _TABLE.values():
            if token in runtime.sessions:
                runtime.sessions[token].session_id = session_id


def name_channel(token: str, channel_id: str | None) -> None:
    """Record the channel of the chat that takes over the session recorded as *token*.

    Only a re-key moves a session to another chat, and it changes the session
    key with the channel, so gatewayd takes the site's next claim whole.
    """
    with _LOCK:
        for runtime in _TABLE.values():
            if token in runtime.sessions:
                runtime.sessions[token].channel_id = channel_id or ""


def channel_of(token: str) -> str:
    """The channel recorded for *token*'s session, ``""`` when none is."""
    with _LOCK:
        for runtime in _TABLE.values():
            if token in runtime.sessions:
                return runtime.sessions[token].channel_id
    return ""


def forget(token: str = "", *, pid: int | None = None, session_id: str = "") -> None:
    """Drop the session named by *token*, or runtime *pid*'s record of ACP *session_id*.

    By token when its handle is torn down. By session id when the runtime lets
    the session go: a load the host refused has no handle, and the fresh session
    that replaces it on that runtime must not find the load's record. Only that
    runtime's record, since the same session may be loading on another one.
    """
    with _LOCK:
        for key in list(_TABLE):
            sessions = _TABLE[key].sessions
            for gone in [
                t
                for t, s in sessions.items()
                if (token and t == token)
                or (session_id and key == pid and s.session_id == session_id)
            ]:
                del sessions[gone]
            if not sessions:
                del _TABLE[key]


def _is_process(pid: int, started: str | None) -> bool:
    """Whether *pid* is alive and is still the process that had start id *started*.

    An unknown start id on either side answers False: a reused pid must never
    pass for the process that was recorded.
    """
    if started is None or not platform_compat.pid_exists(pid):
        return False
    now = platform_compat.get_process_start_id(pid)
    return now is not None and started == now


def candidate_pids() -> dict[int, str | None]:
    """The engine pids that currently have a recorded session, each with its start id.

    Reads the process table, so the site calls it off the event loop. A started
    pid whose process has ended, or that now names another process, is pruned.
    For each one left, the engine is the process found below it
    (:func:`kiro_crew.loopback_peer.engine_pid`), kept for as long as that
    process lives; the started pid itself stands where none is found.

    The start id is the one recorded for that engine (None where it could not be
    read, or the walk named another process once it was). A caller that goes on to
    match a pid from a later read of the process
    table must compare that process's start id with it: the pid may by then
    name another process.
    """
    with _LOCK:
        runtimes = dict(_TABLE)
    engines: dict[int, str | None] = {}
    for pid, runtime in runtimes.items():
        alive = _is_process(pid, runtime.started)
        if alive and not (runtime.engine and _is_process(runtime.engine, runtime.engine_started)):
            engine = engine_pid(pid)
            below = engine if engine != pid else 0
            below_started = platform_compat.get_process_start_id(engine) if below else None
            if below and engine_pid(pid) != below:
                # The walk names a pid and the start id is read after it. Only a
                # second walk that names the same pid shows the id is the found
                # engine's, not that of a process given its pid in between.
                below_started = None
            # Both walks read below a pid: what they found is this runtime's only
            # if that pid was the started process until they were done.
            alive = not below or _is_process(pid, runtime.started)
            if alive:
                with _LOCK:
                    # Together: a reader must never pair one engine's pid with
                    # another's start id.
                    runtime.engine, runtime.engine_started = below, below_started
        if not alive:
            with _LOCK:
                if _TABLE.get(pid) is runtime:
                    del _TABLE[pid]
            continue
        with _LOCK:
            engine, started = runtime.engine_identity(pid)
        engines[engine] = started
    return engines


def recorded_engines() -> dict[int, str | None]:
    """The engine pids the table holds now, each with its recorded start id.

    Read in memory with no process lookup.
    """
    with _LOCK:
        return dict(runtime.engine_identity(pid) for pid, runtime in _TABLE.items())


def _sessions_of(pid: int, started: str | None = None) -> dict[str, _Session]:
    """The sessions of the runtime whose engine is *pid*; the lock is held.

    Given *started*, only while that is the start id recorded for the engine:
    the pid may by now be recorded for a later process.
    """
    for started_pid, runtime in _TABLE.items():
        engine, recorded = runtime.engine_identity(started_pid)
        if engine == pid and (started is None or started == recorded):
            return runtime.sessions
    return {}


def resolve(pid: int, server: str, started: str | None = None) -> Launch | None:
    """The launch *server* runs for the one session engine *pid* hosts, else None.

    None when the pid hosts no recorded session or more than one: a shared
    engine process cannot be told apart per session from its TCP peer, so it is
    refused rather than handed one of its sessions' identities. Given *started*,
    the start id the caller attested for that engine, None as well when the
    engine recorded under *pid* has another.
    """
    with _LOCK:
        sessions = _sessions_of(pid, started)
        if len(sessions) != 1:
            if len(sessions) > 1:
                logger.warning(
                    "registry loopback: engine pid %s hosts %d sessions; refusing %s "
                    "(a governed host needs one session per KAS process)",
                    pid,
                    len(sessions),
                    server,
                )
            return None
        (session,) = sessions.values()
        return session.launches.get(server)


def token_live(pid: int, token: str) -> bool:
    """Whether *token* is still the recorded session of engine *pid*."""
    with _LOCK:
        return token in _sessions_of(pid)


def resolve_token(pid: int, token: str, server: str, started: str | None = None) -> Launch | None:
    """The launch *server* runs for the session of engine *pid* that *token* names.

    For a web entry, whose request names its session: an engine process that
    hosts several sessions is served, each by its own token. None when *pid*
    does not host that session, or, given *started*, when the engine recorded
    under *pid* has another start id.
    """
    with _LOCK:
        session = _sessions_of(pid, started).get(token)
        return session.launches.get(server) if session else None


#: Why the declared listener is not held, ``""`` while it is held or not declared.
_REFUSAL = ""


#: Whether the latest record was skipped because its runtime gave no start id.
#: shortcut: one flag for the gateway, as with ``_REFUSAL``; key it by pid if a host
#: is seen where only some engines lack a start id.
_NO_START_ID = False


def no_start_id() -> bool:
    """Whether the latest session's Crew servers went unrecorded for want of a start id."""
    return _NO_START_ID


def listener_refusal() -> str:
    """Why registry mode is declared but this gateway does not hold the listener."""
    return _REFUSAL


def set_listening(held: bool, refusal: str = "") -> None:
    """Record whether this gateway holds the loopback listener, and why not when it failed."""
    global _REFUSAL
    _REFUSAL = "" if held else refusal
    if held and not _LISTENING.is_set():
        logger.info(
            "registry mode is declared and the loopback site is up; KAS sessions now "
            "start one per engine process so the site can attest them"
        )
    if held:
        _LISTENING.set()
    else:
        _LISTENING.clear()


def host_is_registry_governed() -> bool:
    """Whether this gateway serves Crew's servers to KAS under an MCP registry.

    True while it holds the loopback listener, which it binds at start only
    where ``agent.mcp_registry_mode`` or the security policy's ``mcp_registry_mode``
    declares registry mode. An in-memory flag: the sharing
    decisions that ask run on the event loop.
    """
    return _LISTENING.is_set()


# ── the organization's sandbox rule ──

#: The value of each engine frame that, together, say the organization's sandbox
#: rule is in force for a session and the engine's sandbox is not running. Rules
#: the engine could not read report another ``policyState``.
_RULE_FRAMES: Mapping[str, tuple[str, str]] = {
    "_kiro/governance/state": ("policyState", "in-force"),
    "_kiro/sandbox/status": ("status", "unavailable"),
}
#: Sessions whose frames are kept; the oldest goes first. A start reads its own
#: within seconds of the frames, so only starts in flight need to fit.
_RULE_SESSIONS_CAP = 64
# session id -> frame method -> whether its latest frame carried the value above
_RULE_SEEN: dict[str, dict[str, bool]] = {}


def note_sandbox_frame(method: Any, params: Any) -> None:
    """Keep what an engine frame says of its session's policy state or sandbox."""
    want = _RULE_FRAMES.get(method) if isinstance(method, str) else None
    if want is None or not isinstance(params, Mapping):
        return
    session_id = params.get("sessionId")
    if not isinstance(session_id, str) or not session_id:
        return
    with _LOCK:
        _RULE_SEEN.setdefault(session_id, {})[method] = params.get(want[0]) == want[1]
        while len(_RULE_SEEN) > _RULE_SESSIONS_CAP:
            del _RULE_SEEN[next(iter(_RULE_SEEN))]


def sandbox_rule_refused(session_id: str, elements: Any, report_of: Callable[[], Any]) -> bool:
    """Whether the engine refused *session_id*'s stdio servers of Crew's under the rule.

    Read from the engine's data, never from an error's wording: its frames for
    this session say the organization's rules are in force and its sandbox is
    not running, and of the stdio servers of Crew's in *elements* at least one
    has failed and none has started. The engine refuses them over several
    status frames and the start fails at the first, so the rest may still read
    as starting. *report_of* gives the session's ``McpSessionReport`` and is
    asked only when the frames say so. False when the engine could not read the
    rules, so that start stays stopped.

    Only the elements :func:`web_entries` would replace count, so a start that
    was already sent web entries is never refused a second time.
    """
    with _LOCK:
        seen = _RULE_SEEN.pop(session_id, {})
    if not all(seen.get(method) for method in _RULE_FRAMES):
        return False
    crew = {e["name"] for e in elements or () if _is_control_plane(e) and _token_of(e)}
    if not crew:
        return False
    report = report_of()
    failed = set(report.not_ready().get("failed", ()))
    return bool(crew & failed) and crew <= failed | set(report.still_starting(sorted(crew)))


class WebEntry(dict[str, Any]):
    """A web entry of :func:`web_entries`, with the server element it stands for.

    ``mcp_server_policy`` judges *launch*, so Crew's own server is known by what it runs
    and not by an address on this computer.
    """

    def __init__(self, entry: dict[str, Any], launch: dict[str, Any]) -> None:
        super().__init__(entry)
        self.launch = launch


def web_entries(
    pid: int | None,
    elements: list[dict[str, Any]],
    cwd: str,
    port: int,
    session_id: str = "",
    started: str | None = None,
    channel_id: str = "",
    sandbox: SandboxCommand | None = None,
) -> list[dict[str, Any]]:
    """*elements* with each stdio server of Crew's as a web entry on this gateway.

    The entry names the loopback site at *port* and carries the element's
    session token (:data:`TOKEN_HEADER`). The launch the site then runs for it
    is recorded as :func:`register` records a pointer's, *channel_id* and *sandbox*
    included. An element without a token, and every server that is not Crew's, is kept
    as it is: the engine still starts or refuses those itself.

    *session_id* is the session a ``session/load`` restores. A new session is
    recorded under its own token until the engine names it: a web entry's
    request says which session it is, so one engine process may hold several
    starts at once, and :func:`register` would replace an unnamed record.
    shortcut: the record of a start that then fails stays until its runtime
    exits; drop it from the start's failure arm if such records ever add up.
    """
    crew = [e for e in elements if _is_control_plane(e) and _token_of(e)]
    if crew:
        register(
            pid,
            mark_control_plane_pointers(crew),
            cwd,
            session_id or _token_of(crew[0]),
            started,
            channel_id,
            sandbox,
        )
    sent = {id(e) for e in crew}
    return [
        (
            WebEntry(
                {
                    "type": "http",
                    "name": e["name"],
                    "url": f"http://{LOOPBACK_HOST}:{port}{PATH_PREFIX}{e['name']}",
                    "headers": [{"name": TOKEN_HEADER, "value": _token_of(e)}],
                },
                e,
            )
            if id(e) in sent
            else e
        )
        for e in elements
    ]


def record_start(
    runtime: Any,
    servers: list[dict[str, Any]],
    cwd: str,
    web_port: int,
    session_id: str = "",
    channel_id: str = "",
) -> list[dict[str, Any]]:
    """Record what one session start sends to *runtime*, and return what it sends.

    The marked elements as :func:`register` records them. With a *web_port* the start
    is one the engine's sandbox rule refused, sent again: the engine starts no process
    for a web entry, it connects to the same site (:func:`web_entries`).
    """
    started = getattr(runtime, "_start_time", None)
    sandbox = getattr(runtime, "_sandbox_command", None)
    register(runtime.pid, servers, cwd, session_id, started, channel_id, sandbox)
    if not web_port:
        return servers
    return web_entries(
        runtime.pid, servers, cwd, web_port, session_id, started, channel_id, sandbox
    )


def _reset_for_tests() -> None:
    global _REFUSAL, _NO_START_ID
    with _LOCK:
        _TABLE.clear()
        _RULE_SEEN.clear()
    _LISTENING.clear()
    _REFUSAL = ""
    _NO_START_ID = False
