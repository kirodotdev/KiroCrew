"""Which launch a standing MCP tool grant approves: bound grants (stage 2), observed ones (stage 1).

A grant in ``hooks.auto_approve_tool_identities`` or an ``auto_approve_tools``
pattern names a server by NAME (``@server/tool``), so the name alone would give
the grant to any server mounted under it.

Stage 2 (bound grants). The approval card's "Always allow this tool" and the MCP
tool list's toggle record, in the same locked write as the grant, the launch ids
of every definition of that server the granting session could see
(``hooks.auto_approve_tool_identity_launches``, :func:`session_launch_ids`). A
grant with that record approves a call only when the session's launch ids for
the server are all in it (:func:`bound_launch_holds`); otherwise the gate gives
no verdict and the call asks. The record lives in ``config.json``, whose
security keys an agent cannot change without the owner applying it
(``config.loosening_provenance``). That check runs on the gate's path, for a
bound grant only: the reads are the bounded, non-blocking settings reads below,
re-read on every check and cached by content digest only (a rewrite that keeps
the size and restores the mtime is still seen), and the agent-spec reader's own
directory-revision memo.

Both sides read the definitions of the agent that actually serves the session
(``read_effective_agent``; on the gate, the call's ``resolved_agent``, or its
``served_agent`` where the surface stamps only that: Slack threads and nudge
turns, the other chat channels and Telegram, webhook turns, cron and the other
background turns, subagents and the task runner), never
the slot's alias, which can name a different spec than the one the session runs.
The MCP tool list's toggle has no session and binds the configured default
template's (:func:`grant_agent`). A call whose surface stamps neither has an
unknown spec and is not checked against the binding: the grant approves it as
before this change. The CLI chat stamps neither and needs no stamp: its gate's
approval is only a ceiling there, and a person answers every call it does not
deny.

shortcut: a Crew Bot's worker call with no session key has no known spec, so a
bound grant is not enforced on it; upgrade by passing the session key at that
gate site. The default template is never assumed for a call with no served
agent: it can mount a different server of the same name. A Crew Bot's worker
sessions (served agent ``mate_worker.MATE_WORKER_AGENT``) are checked against
the base merged with their Bot's own additions, built from the session's record
the way the worker projection builds it.
Slack threads and background turns keep stamping the agent their session
started with after a mid-turn agent switch, so the binding is checked against
that agent's spec there; upgrade by following the switch at those gate sites
(:func:`follow_agent_switch`), as subagents, the task runner, nudge turns, the
other chat channels, Telegram and webhook turns do. On the other chat
channels, Telegram and webhook turns a later turn starts from the agent a KAS
session recorded (:func:`session_served_agent`); a nudge turn, and a session on
another backend, which records none, start a later turn from the agent the
session started with; upgrade by stamping :func:`session_served_agent` at the
nudge gate and by recording the session's own switch on its handle.

Stage 1 (unbound grants, observe only). A grant with no record -- every grant
written before stage 2, and every ``auto_approve_tools`` pattern -- approves as
before. When it approves a call, the launch ids are compared with the first set
seen for the name in this process; a new id is logged and SEL-audited once, by
count and grant kind only (no server or tool names, the way ``hook_manager``
audits grant-set changes). That path NEVER changes a verdict and never touches
the filesystem on the gate's own path: the gate only queues the call
(``observe_granted_call``), and one daemon thread does the reads. A full queue
drops the observation; a read that hangs stalls only that thread.

shortcut: the session's launch is read from the definitions it can see, not
recorded from the mount it made, and the project folder is known only where the
session stamps it (``spec_write_cwd``: KAS and claude); elsewhere project-level
files are not read. Upgrade with a session-recorded mount.
"""

from __future__ import annotations

import hashlib
import logging
import os
import queue
import stat
import threading
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: Largest settings file read; a bigger one reads as no servers.
_MAX_FILE_BYTES = 1 << 20
#: Server names kept in the first-seen map; past this, new names are not tracked.
_MAX_SERVERS = 512
#: Reported (server, launch) pairs kept; past this, a new pair is not reported.
_MAX_REPORTED = _MAX_SERVERS * 4
#: Observations waiting for the worker; past this, new ones are dropped.
_MAX_PENDING = 64
#: Settings files whose parsed servers are kept, keyed by content digest.
_MAX_CACHED_FILES = 64

_LOCK = threading.Lock()
_FIRST_SEEN: dict[str, frozenset[str]] = {}
_REPORTED: set[tuple[str, str]] = set()
_FILE_CACHE: dict[str, tuple[str, dict[str, Any] | None]] = {}
#: Observations each cap dropped, reported once per process (``_note_overflow``).
_DROPPED: dict[str, int] = {"names": 0, "reports": 0, "queued": 0}
_OVERFLOW_NOTED = False
_PENDING: queue.Queue[tuple[str, str, str, str]] = queue.Queue(maxsize=_MAX_PENDING)
_WORKER: threading.Thread | None = None


def _folds_folder(command: str, args: Iterable[str], folder: str) -> bool:
    """Whether the launch reads a path relative to its working folder.

    A command with a path separator that is not absolute (``./server``,
    ``bin/run``) is run from the folder. An argument is folded only when it is
    not absolute, not an option, and names something that exists in the folder
    (``node index.js``): ``@scope/pkg`` for ``npx`` names no file there, so a
    normal package launch keeps one id in every project.
    """
    if not os.path.isabs(command) and (os.sep in command or "/" in command):
        return True
    for arg in args:
        if not arg or arg.startswith("-") or "://" in arg or arg.startswith("~"):
            continue
        if os.path.isabs(arg):
            continue
        if folder and os.path.exists(os.path.join(folder, arg)):
            return True
    return False


def launch_id(entry: Mapping[str, Any], work_dir: str) -> str | None:
    """A stable id for one MCP server definition, or ``None`` when it has none.

    stdio: the gateway's own ``hash_command(command, args)``; when the command or
    a script argument is relative, the resolved working folder is folded in, so
    ``node index.js`` in two checkouts is two launches. HTTP/SSE: the URL. Env is
    left out on purpose: a secret rotation must not read as a new server.
    """
    from kiro_crew.mcp_cleanup import mcp_entry_is_remote
    from kiro_crew.mcp_gateway.hashing import hash_command

    command = entry.get("command")
    # A remote entry may carry a placeholder ``command``; the session connects to
    # its ``url``, so the URL is what identifies it.
    if isinstance(command, str) and command and not mcp_entry_is_remote(entry):
        raw_args = entry.get("args")
        args = [str(a) for a in raw_args] if isinstance(raw_args, list) else []
        cwd = entry.get("cwd")
        folder = work_dir if os.path.isabs(work_dir or "") else ""
        if isinstance(cwd, str) and cwd:
            cwd = os.path.expanduser(cwd)
            if os.path.isabs(cwd):
                folder = cwd
            elif folder:
                folder = os.path.join(folder, cwd)
            else:
                folder = ""
        digest = hash_command(command, args)
        if not _folds_folder(command, args, folder):
            return digest
        # A folder holding a NUL or a lone surrogate names no launch, as a relative
        # one with no folder does. The NUL is tested first: POSIX ``realpath``
        # raises on it and Windows' does not, so neither OS reaches it.
        if not folder or "\0" in folder:
            return None
        try:
            return hashlib.sha256(f"{digest}\0{os.path.realpath(folder)}".encode()).hexdigest()
        except ValueError:  # UnicodeEncodeError, or a path the OS refuses
            return None
    url = entry.get("url")
    if isinstance(url, str) and url.strip():
        return hashlib.sha256(f"url\0{url.strip()}".encode()).hexdigest()
    return None


def _read_settings(path: Path, *, follow_links: bool) -> bytes | None:
    """The bytes of one settings file, read bounded and non-blocking; ``None`` if refused.

    ``O_NONBLOCK`` so a FIFO cannot block the open, a regular-file check on the
    opened descriptor, and a size cap. *follow_links* False refuses a link (a
    file a cloned project controls).
    """
    from kiro_crew.bounded_read import bounded_read_fd

    if not follow_links and path.is_symlink():
        return None
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    if not follow_links:
        flags |= getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_FILE_BYTES:
            return None
        data = bounded_read_fd(fd, _MAX_FILE_BYTES + 1)
        return None if len(data) > _MAX_FILE_BYTES else data
    finally:
        os.close(fd)


def _servers_in(path: Path, *, follow_links: bool) -> dict[str, Any] | None:
    """``mcpServers`` of one settings file: ``{}`` when it is absent, ``None`` when refused.

    Parsed as JSONC (``user_json.loads_user_jsonc``), the way the session's own
    reader takes it, so a commented file still contributes its servers. A file
    that exists but cannot be read or parsed (a refused link, not a regular
    file, too large, not UTF-8, not JSON) is ``None``: what the session mounts
    from it is unknown, so a bound grant must not approve over it.

    The bytes are read on every call and only the parse is cached, keyed by
    their digest: this read decides whether a bound grant approves, and mtime
    and size can both be put back after a rewrite.
    """
    from kiro_crew.user_json import loads_user_jsonc

    try:
        raw = _read_settings(path, follow_links=follow_links)
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    if raw is None:
        return None
    key = str(path)
    digest = hashlib.sha256(raw).hexdigest()
    cached = _FILE_CACHE.get(key)
    if cached is not None and cached[0] == digest:
        return cached[1]
    servers: dict[str, Any] | None
    try:
        text = raw.decode("utf-8")
        # A blank file declares no server, as the session reads it.
        data = loads_user_jsonc(text) if text.strip() else {}
        found = data.get("mcpServers") if isinstance(data, dict) else None
        servers = found if isinstance(found, dict) else {}
    except (UnicodeDecodeError, ValueError, RecursionError):
        servers = None
    if len(_FILE_CACHE) >= _MAX_CACHED_FILES:
        _FILE_CACHE.clear()
    _FILE_CACHE[key] = (digest, servers)
    return servers


def _spec_servers(agents_dir: Path, agent: str) -> dict[str, Any]:
    """``mcpServers`` of *agent*'s spec in *agents_dir*, read the way a KAS session reads it.

    ``agent_sdk.agent_specs.load_agent_spec``: JSON or markdown, a spec declaring
    the name wins. ``{}`` when there is no readable spec.
    """
    from kiro_crew.agent_sdk.agent_specs import AgentSpecUnreadable, load_agent_spec

    if not agents_dir.is_dir():
        return {}
    try:
        spec = load_agent_spec(agents_dir, agent)
    except (AgentSpecUnreadable, OSError, ValueError):
        return {}
    found = spec.get("mcpServers") if isinstance(spec, dict) else None
    return found if isinstance(found, dict) else {}


def _worker_servers(session_key: str) -> dict[str, Any] | None:
    """``mcpServers`` of the spec a Crew Bot's worker session on *session_key* runs.

    The worker base merged with that Bot's own additions
    (``mate_worker.worker_session_spec``, the merge every worker projection reads),
    which no single file holds. ``None`` when it cannot be built.
    """
    from kiro_crew.agent_sdk.agent_specs import load_agent_spec
    from kiro_crew.config.paths import mate_agents_dir
    from kiro_crew.mate_worker import MATE_WORKER_AGENT, worker_session_spec

    try:
        base = load_agent_spec(mate_agents_dir(), MATE_WORKER_AGENT)
        spec = worker_session_spec({**base, "prompt": ""}, session_key)
    except Exception:  # noqa: BLE001 - an unknown worker spec binds and approves nothing
        logger.debug("could not build the worker spec of %s", session_key, exc_info=True)
        return None
    found = spec.get("mcpServers") if isinstance(spec, dict) else None
    return found if isinstance(found, dict) else {}


def _definition_sources(
    agent: str, work_dir: str, session_key: str = ""
) -> list[dict[str, Any] | None]:
    """Every ``mcpServers`` map a session's server under one name can come from.

    ``None`` stands for a settings file that exists but was refused or could not
    be parsed (:func:`_servers_in`), or a Bot worker spec that could not be built.
    For the Crew Bot worker base with a *session_key*, the agent's spec is that
    session's merged worker spec (:func:`_worker_servers`). A Bot's chat outside its own
    thread also reads the servers it started with (``bot_chat_own_servers.started``).

    shortcut: an agent spec that exists but cannot be read reads as no spec,
    because ``load_agent_spec`` reports a missing spec and a broken one alike;
    upgrade when that reader tells them apart.
    """
    from kiro_crew.config.paths import data_home, kiro_agents_dir, project_agents_dir

    agents_dir = kiro_agents_dir()
    project = Path(work_dir) if work_dir and os.path.isabs(work_dir) else None
    safe = bool(agent) and "/" not in agent and "\\" not in agent and ".." not in agent
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT

    sources: list[dict[str, Any] | None] = []
    if agent == MATE_CONDUCTOR_AGENT and session_key:
        # A Bot's chat outside its own thread: the servers it got from its Bot.
        from kiro_crew.bot_chat_own_servers import started

        sources.append(started(session_key).servers)
    if agent == MATE_WORKER_AGENT and session_key:
        sources.append(_worker_servers(session_key))
    elif safe:
        if project is not None:
            sources.append(_spec_servers(project_agents_dir(project), agent))
        sources.append(_spec_servers(agents_dir, agent))
    if project is not None:
        sources.append(_servers_in(project / ".kiro" / "settings" / "mcp.json", follow_links=False))
    sources.append(_servers_in(agents_dir.parent / "settings" / "mcp.json", follow_links=True))
    sources.append(_servers_in(data_home() / "mcp.json", follow_links=True))
    return sources


def session_launch_ids(
    server: str, *, agent: str, work_dir: str, session_key: str = "", strict: bool = False
) -> frozenset[str]:
    """Launch ids of every definition of *server* (case-folded) the session can see.

    *strict* (a grant writer) raises ``ValueError`` when a source cannot be read,
    so no grant is bound to a partial read; otherwise that source binds nothing.
    """
    wanted = server.lower()
    ids: set[str] = set()
    for servers in _definition_sources(agent, work_dir, session_key):
        if servers is None:
            if strict:
                raise ValueError("an MCP definition source could not be read")
            # Unknown definitions bind nothing; a bound grant asks while it stays so.
            continue
        for name, entry in servers.items():
            if isinstance(name, str) and name.lower() == wanted and isinstance(entry, dict):
                found = launch_id(entry, work_dir)
                if found:
                    ids.add(found)
    return frozenset(ids)


def grant_agent(resolved_agent: str) -> str:
    """The agent whose definitions a grant WRITER binds (blocking I/O on a cold start).

    *resolved_agent* is the agent that actually serves the granting session
    (``read_effective_agent``), the same value the gate later reads from the
    call (``ToolCall.resolved_agent``). With none (the MCP tool list's toggle,
    which has no session), the configured default template as a session with
    no crewmate dispatches it (``dispatch_kiro_agent(default_template(...))``),
    read from the published alias snapshot and loaded off the event loop when
    cold. ``""`` when it cannot be known: the writer then writes the grant
    unbound. The gate never calls this: a call with no resolved agent is one
    whose spec is unknown, so its binding is not checked. Never raises.
    """
    if isinstance(resolved_agent, str) and resolved_agent:
        return resolved_agent
    try:
        from kiro_crew.config import loader

        _aliases, template, ready = loader.agent_alias_snapshot()
        if not ready:
            import asyncio

            try:
                asyncio.get_running_loop()
                return ""
            except RuntimeError:
                pass
            # Publishes the snapshot (``KiroCrewConfig.load``).
            loader.KiroCrewConfig.load()
            _aliases, template, ready = loader.agent_alias_snapshot()
        return loader.dispatch_kiro_agent(template) if ready and template else ""
    except Exception:
        logger.debug("could not resolve the default template for a tool grant", exc_info=True)
        return ""


def bound_launch_holds(
    server: str, bound: frozenset[str], *, agent: str, work_dir: str, session_key: str = ""
) -> bool:
    """Whether a grant bound to *bound* may approve a call to *server* (stage 2).

    True only when the session can see at least one definition of *server* and
    every launch id it sees is in *bound*. No definition, an unreadable one, a
    failed read, or no *agent* to read the spec of answers False, so the call
    asks (the gate does not call this for a call with no agent: see
    :func:`identity_grant_approves`). Never raises.
    """
    if not agent:
        return False
    try:
        wanted = server.lower()
        seen = False
        for servers in _definition_sources(agent, work_dir, session_key):
            if servers is None:
                # A settings file that exists but could not be read: what the
                # session mounts from it is unknown.
                return False
            for name, entry in servers.items():
                if not (isinstance(name, str) and name.lower() == wanted):
                    continue
                found = launch_id(entry, work_dir) if isinstance(entry, dict) else None
                # A definition with no id (a relative launch with no known folder)
                # cannot be shown to be one the grant was given for.
                if found is None or found not in bound:
                    return False
                seen = True
        return seen
    except Exception:
        logger.debug("bound tool grant launch check failed", exc_info=True)
        return False


def identity_grant_approves(
    config: Any, call: Any, agent: str, identity_ref: str, session_key: str = ""
) -> bool:
    """Whether an ``auto_approve_tool_identities`` grant in *config* approves *identity_ref*.

    Called by the gate's ``operator-grants`` tier for a VERIFIED identity only. A
    BOUND grant (an exact entry with an ``auto_approve_tool_identity_launches``
    record) approves only when :func:`bound_launch_holds`; on a mismatch nothing
    approves and the call asks. An UNBOUND grant keeps the stage-1 rule:
    case-insensitive equality, observed off the gate's path. While any spelling
    of the identity is bound, no unbound spelling approves it, so a hand-written
    case variant cannot step around a binding.

    The bound check reads the spec of the call's ``resolved_agent``, or of its
    ``served_agent`` on a surface that stamps only that: the agent that actually
    serves the session and the one a writer bound from (:func:`grant_agent`). A
    call with neither comes from a surface that stamps no served agent: its spec
    is unknown, the binding is not checked, and
    the grant approves exactly as an unbound one does. For the Crew Bot worker base
    (``mate_worker.MATE_WORKER_AGENT``) the spec read is the merge of that base
    with the Bot's own additions for the call's *session_key*; a ``served_agent``
    of that base with no *session_key* counts as none. *agent* (the surface's slot
    alias) only labels the stage-1 observation.
    """
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    bindings = config.auto_approve_tool_identity_launches
    grants = config.auto_approve_tool_identities
    served = str(getattr(call, "served_agent", "") or "")
    # A Bot's worker mounts a per-Bot merge onto this base, read from the session's
    # own record; with no session its spec is unknown, as for a call naming no agent.
    if served == MATE_WORKER_AGENT and not session_key:
        served = ""
    spec_agent = str(getattr(call, "resolved_agent", "") or served)
    # A call that names no served agent has no spec to check a binding against,
    # so it approves as an unbound grant does, below. The default template is
    # never assumed for it.
    bound = bindings.get(identity_ref) if spec_agent else None
    if bound is not None and identity_ref in grants:
        work_dir = str(getattr(call, "spec_write_cwd", "") or "")
        if bound_launch_holds(
            call.mcp_server, bound, agent=spec_agent, work_dir=work_dir, session_key=session_key
        ):
            return True
        logger.info(
            "a bound tool grant did not approve a call: the server's launch is not one "
            "the grant was given for, so the call asks"
        )
        return False
    folded = identity_ref.lower()
    if spec_agent and any(ref.lower() == folded for ref in bindings):
        return False
    if any(grant.lower() == folded for grant in grants):
        observe_granted_call(call, agent, "identity")
        return True
    return False


def session_served_agent(provider: Any) -> str:
    """The agent *provider*'s session runs now: a KAS switch it recorded, else its start agent.

    A gate built for a later turn on a session that switched agent starts from the
    agent the session moved to, not the one it was started with.
    """
    # Deferred, as in messaging.tool_hooks: the agent_sdk package reaches acp.client.
    from kiro_crew.agent_sdk.spec_hooks import running_agent
    from kiro_crew.wrapper_chain import effective_agent

    return running_agent(provider, effective_agent(provider))


def follow_agent_switch(gate: Any, provider: Any, event: Any) -> None:
    """Move *gate*'s ``served_agent`` to the agent this session's own switch *event* names.

    A bound grant is then checked against the spec the session runs after the
    switch. A runtime-wide switch (another session's) moves nothing, and a switch
    that names no agent keeps the one before it. A gate with no ``served_agent``
    is left alone.
    """
    if gate is None or getattr(event, "runtime_global", False):
        return
    if not hasattr(gate, "served_agent"):
        return
    # Deferred, as in messaging.tool_hooks: the agent_sdk package reaches acp.client.
    from kiro_crew.agent_sdk.spec_hooks import session_agent

    gate.served_agent = session_agent(provider, getattr(event, "text", "") or "") or (
        gate.served_agent
    )


def observe(server: str, *, agent: str, work_dir: str, grant: str) -> None:
    """Record, never decide: note a granted call whose server launch is new for its name.

    *grant* is ``identity`` (``auto_approve_tool_identities``) or ``pattern``
    (``auto_approve_tools``). Returns nothing and never raises.
    """
    try:
        if not server:
            return
        ids = session_launch_ids(server, agent=agent, work_dir=work_dir)
        if not ids:
            return
        key = server.lower()
        with _LOCK:
            bound = _FIRST_SEEN.get(key)
            fresh: list[str] = []
            if bound is None:
                if len(_FIRST_SEEN) < _MAX_SERVERS:
                    _FIRST_SEEN[key] = ids
                else:
                    _DROPPED["names"] += 1
            else:
                fresh = [i for i in sorted(ids - bound) if (key, i) not in _REPORTED]
                if fresh and len(_REPORTED) + len(fresh) > _MAX_REPORTED:
                    _DROPPED["reports"] += 1
                    fresh = []
                _REPORTED.update((key, i) for i in fresh)
        if not fresh:
            return
        logger.warning(
            "a standing tool grant (%s) approved a call to a server whose launch "
            "differs from the first one seen under that name; observe-only, the "
            "call was approved as before",
            grant,
        )
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="hook_gate",
            operation="tool_grant_launch_mismatch",
            outcome="observed",
            source="hooks",
            resources=f"grant={grant} new_launches={len(fresh)}",
        )
    except Exception:
        logger.debug("tool grant launch audit failed", exc_info=True)


def _note_overflow() -> None:
    """Say once, with counts, that a cap stopped the audit from seeing everything.

    Runs on the worker, never the gate. Later drops are still counted in
    ``_DROPPED``; the one notice is what tells the operator the record is partial.
    """
    global _OVERFLOW_NOTED
    with _LOCK:
        if _OVERFLOW_NOTED or not any(_DROPPED.values()):
            return
        _OVERFLOW_NOTED = True
        counts = dict(_DROPPED)
    summary = " ".join(f"{k}={v}" for k, v in sorted(counts.items()))
    logger.warning(
        "tool grant launch audit reached a cap and is no longer complete (%s); "
        "observe-only, no grant verdict changed",
        summary,
    )
    from kiro_crew.sel import sel

    sel().log_api_access(
        caller="hook_gate",
        operation="tool_grant_launch_audit_truncated",
        outcome="observed",
        source="hooks",
        resources=f"dropped {summary}",
    )


def observe_granted_call(call: Any, agent: str, grant: str) -> None:
    """Queue :func:`observe` for a call the operator-grants tier just auto-approved.

    Called by that tier (``hook_runtime.gate_tiers._tier_operator_grants``) for both grant
    lists, only when the call carries a verified MCP identity. It runs on the
    gate's path, so it does no I/O: it queues the call for the worker thread and
    returns, dropping the observation when the queue is full. Never raises.
    """
    global _WORKER
    try:
        server = str(getattr(call, "mcp_server", "") or "")
        if not server:
            return
        item = (server, agent or "", str(getattr(call, "spec_write_cwd", "") or ""), grant)
        try:
            _PENDING.put_nowait(item)
        except queue.Full:
            with _LOCK:
                _DROPPED["queued"] += 1
            return
        with _LOCK:
            if _WORKER is None or not _WORKER.is_alive():
                _WORKER = threading.Thread(target=_drain, name="grant-launch-audit", daemon=True)
                _WORKER.start()
    except Exception:
        logger.debug("tool grant launch audit not queued", exc_info=True)


def _drain() -> None:
    while True:
        server, agent, work_dir, grant = _PENDING.get()
        try:
            observe(server, agent=agent, work_dir=work_dir, grant=grant)
            _note_overflow()
        except Exception:
            logger.debug("tool grant launch audit failed", exc_info=True)
        finally:
            _PENDING.task_done()


def _wait_for_tests() -> None:
    _PENDING.join()


def _reset_for_tests() -> None:
    global _OVERFLOW_NOTED
    _PENDING.join()
    _OVERFLOW_NOTED = False
    with _LOCK:
        _FIRST_SEEN.clear()
        _REPORTED.clear()
        for k in _DROPPED:
            _DROPPED[k] = 0
        _FILE_CACHE.clear()
