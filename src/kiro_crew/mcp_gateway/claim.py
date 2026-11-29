"""Claim-push: the gateway tells gatewayd which session owns a runtime.

The claim event ("session S now owns kiro-cli PID P") is born in the main
gateway process at warm-pool ``rekey()`` time — with both the session key and
the runtime PID in hand. Before this module, that information reached gatewayd
only indirectly: the dashboard wrote ``session_pid_<pid>.txt`` and each stub
polled for it (``stub._recaller_loop``) with a bounded budget. Pool processes
claimed after the budget expired stayed identity-less for life (empty
``_meta.caller`` on every forwarded call → ``spawn_run`` records an empty
``parent_session`` → subagent completions fall back to notification-only).

Claim-push inverts the flow: the knower pushes. On ``rekey()`` the gateway
sends a one-shot ``claim`` frame over the gatewayd unix socket::

    {"type": "claim", "pid": <kiro_pid>, "caller": {"session_key": ..., ...}}

gatewayd applies it to every live stub connection whose ``parent_pid`` matches
(see ``gatewayd`` claim handling). Unlike the stub-initiated ``recaller``
frame — which is deny-by-default and must never overwrite an existing
identity — the claim frame originates from the gateway itself (same uid-gated
0700 socket trust level as Register), so it is allowed to REPLACE a stale
identity. That is what keeps the caller correct across warm-pool re-claims.

The stub-side recaller poll is kept as a fallback for gatewayd-restart races,
but claim-push is the primary, event-driven path.

Import-light on purpose: imported from ``acp/client.py`` and
``acp/session_provider.py`` (hot paths) and must not pull in config loading.
The only non-stdlib imports are ``platform_compat`` (process start tokens for
the PID-recycle guard), ``executors`` (offloads the /proc token read from the
event loop), and ``mcp_gateway.transport`` — all already in the
``transport -> platform_compat -> executors`` chain, which reaches no config
loader; transport is needed because the endpoint is a unix socket on POSIX
and a named pipe on Windows, and this module must not know which.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
from collections import OrderedDict
from typing import Any, Optional

from kiro_crew import platform_compat
from kiro_crew.executors import subprocess_executor
from kiro_crew.mcp_gateway import transport

logger = logging.getLogger(__name__)

#: Aggregate bound on the ENTIRE claim round-trip (connect + write + read-ack)
#: so a wedged gatewayd can never stall a claim task past this budget (the
#: task is fire-and-forget, but leaked tasks pile up).
_CLAIM_TIMEOUT_SECS = 5.0


class AgentBindingUnacknowledged(RuntimeError):
    """A confined runtime's agent binding reached a daemon that did not acknowledge it.

    Raised by :func:`send_agent_binding` with ``require_ack=True``. The session
    still starts: its callers mark its stubs per chat (:func:`with_stubs_per_chat`),
    because served by a daemon holding no record of the confinement they would
    run outside the runtime's sandbox.
    """


#: Set to ``"1"`` in a stub's environment: run the server per chat, inside the
#: session's sandbox, without contacting the gateway (``stub_handoff``).
PER_CHAT_ENV = "KIROCREW_MCP_PER_CHAT"


class _DaemonNotListening(OSError):
    """The daemon's endpoint refused the connection: nothing is listening there."""


#: Env variable carrying a stub's per-session token. Read by
#: ``mcp_gateway.stub`` and forwarded on the Register frame; see
#: :func:`mint_stub_session_token` for what it is for.
STUB_SESSION_TOKEN_ENV = "KIROCREW_STUB_SESSION_TOKEN"

#: Token entropy in bytes. 32 bytes = 256 bits, well above the 128-bit floor
#: an unguessable per-session name needs: a stub that could guess another
#: session's token would inherit its identity from gatewayd.
_TOKEN_BYTES = 32


def mint_stub_session_token() -> str:
    """Return a fresh per-session stub token.

    Every identity channel the stub path had before this token is keyed on the
    PROCESS TREE — the stub's own ``KIROCREW_SESSION_KEY``/pid-file walk,
    gatewayd's SO_PEERCRED ``/proc`` walk, and claim-push, which re-targets
    every connection under a runtime PID. One kiro-cli process hosts many ACP
    sessions (``agent.session_sharing``: a ``spawn_run`` subagent runs on its
    parent's process), so all three answer with the PARENT's session for a
    subagent's stub, and a parent re-claim overwrites whatever the subagent had.

    The token is the per-SESSION name that tree cannot supply: minted here,
    handed to exactly one ACP session's injected stub entries, and matched by
    gatewayd against the token a claim carries. It is a bearer name for a
    session's identity, so it must be unguessable — hence ``secrets`` — and it
    must never be logged, exported in ``stats()``, or written to the stub
    fallback journal.
    """
    return secrets.token_hex(_TOKEN_BYTES)


def classify_session_type(session_key: str) -> str:
    """Session-type label for a caller block. Mirrors ``stub._build_caller_block``."""
    if session_key.startswith("cron:"):
        return "cron"
    if session_key.startswith("hook:"):
        return "hook"
    if session_key.startswith("dashboard:"):
        return "dashboard"
    if session_key:
        return "slack-thread"
    return "unknown"


def build_claim_frame(
    pid: int,
    session_key: str,
    channel_id: Optional[str],
    stub_session_token: str = "",
    work_dir: str = "",
    acp_backend: str = "",
    sandbox_mode: str = "",
) -> dict:
    """Assemble the one-shot claim frame sent to gatewayd.

    ``pid_start_id`` is the claimed runtime's process start token
    (``platform_compat.get_process_start_id``) — gatewayd compares it against
    the token it recorded at register time so a claim can never land on a
    connection whose PID was recycled to a different process. ``None`` means
    "identity unknown" (Windows, unreadable /proc) and is treated by gatewayd
    as a match, preserving legacy behavior.

    ``stub_session_token`` names ONE of the ACP sessions the runtime hosts
    (:func:`mint_stub_session_token`), so gatewayd re-targets only that
    session's stub connections instead of every connection under the PID. Empty
    omits the field and keeps the PID-wide behavior, which is what a runtime
    whose sessions carry no token still needs.

    ``work_dir`` is the session's own folder. Crew authors it here (a stub's
    register frame is peer-supplied and never names it); gatewayd keeps it per
    session key so a shared backend can scope a call to its caller's folder.

    *acp_backend* and *sandbox_mode* describe the claimed runtime. When it is
    fenced tighter than a gateway backend
    (``runtime_confinement.runtime_confined``) the frame carries
    ``"confined": true``, and gatewayd, taking it only from its owner, refuses
    every Register from under that runtime or carrying that token. Read here,
    in the executor this frame is built in, because the tier read can touch the
    governance profile.
    """
    frame = {
        "type": "claim",
        "pid": pid,
        "pid_start_id": platform_compat.get_process_start_id(pid),
        "caller": {
            "session_key": session_key,
            "session_type": classify_session_type(session_key),
            "principal_id": os.environ.get("USER") or os.environ.get("USERNAME") or "",
            "channel_id": channel_id or "",
        },
    }
    if stub_session_token:
        frame["stub_session_token"] = stub_session_token
    if work_dir:
        frame["work_dir"] = work_dir
    if isinstance(sandbox_mode, str) and sandbox_mode:
        from kiro_crew.mcp_gateway.runtime_confinement import runtime_confined

        backend = acp_backend if isinstance(acp_backend, str) else ""
        if runtime_confined(backend, sandbox_mode):
            frame["confined"] = True
    return frame


async def _send_claim_inner(
    socket_path: str,
    pid: int,
    session_key: str,
    channel_id: Optional[str],
    stub_session_token: str = "",
    work_dir: str = "",
    acp_backend: str = "",
    sandbox_mode: str = "",
) -> bool:
    """Unbounded socket round-trip; ``send_claim`` enforces the time budget."""
    # build_claim_frame resolves the runtime's start token from /proc; a
    # /proc read can wedge on a D-state target, so keep it off the event
    # loop (a leaked worker thread on a wedge is survivable; a frozen loop
    # is not). send_claim's aggregate wait_for still bounds this await.
    frame = await asyncio.get_running_loop().run_in_executor(
        subprocess_executor(),
        build_claim_frame,
        pid,
        session_key,
        channel_id,
        stub_session_token,
        work_dir,
        acp_backend,
        sandbox_mode,
    )
    reader, writer = await transport.connect(socket_path)
    try:
        writer.write(json.dumps(frame).encode("utf-8") + b"\n")
        await writer.drain()
        raw = await reader.readline()
        resp = json.loads(raw.decode("utf-8")) if raw else {}
        kind = resp.get("type") if isinstance(resp, dict) else None
        if kind == "claimed":
            logger.info(
                "claim-push acknowledged: pid=%d session_key=%s updated=%s",
                pid,
                session_key,
                resp.get("updated"),
            )
            return True
        if kind == "claim-noop":
            # gatewayd accepted the claim and recorded the session token
            # binding, but no stub connection is indexed under the pid yet.
            # That is the normal ordering (the claim is pushed before the
            # session's stubs launch, and the register that follows resolves
            # through the kept binding), so it is not a fault worth a WARNING.
            # A wedged pid index answers the same way; the two differ in
            # aggregate (every claim on the host answering noop, none ever
            # "claimed"), which is why the line is kept at INFO. Nothing was
            # retargeted, so the return value stays False.
            logger.info(
                "claim-push pending: pid=%d session_key=%s matched no stub "
                "connection yet; gatewayd keeps the session token binding for "
                "the stubs that register next",
                pid,
                session_key,
            )
            return False
        logger.warning(
            "claim-push not acknowledged: pid=%d session_key=%s resp=%r",
            pid,
            session_key,
            resp,
        )
        return False
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


async def send_claim(
    socket_path: str,
    pid: int,
    session_key: str,
    channel_id: Optional[str] = None,
    stub_session_token: str = "",
    work_dir: str = "",
    acp_backend: str = "",
    sandbox_mode: str = "",
) -> bool:
    """Send one claim frame to gatewayd. Returns True when acknowledged.

    *acp_backend* and *sandbox_mode* name the claimed runtime's harness and the
    tier it was spawned under; see :func:`build_claim_frame` for what they add.

    gatewayd answers one of three ways. ``claimed`` means live stub connections
    were retargeted. ``claim-noop`` means the claim was accepted and the session
    token binding recorded, but no stub connection is indexed under the pid yet
    (the claim is pushed before the session's stubs register, so this is the
    usual first answer); it returns False because nothing was retargeted, but
    logs at INFO because it is the expected ordering, not a fault.
    ``claim-rejected`` (a malformed frame), an empty reply or an unrecognised
    one return False and log at WARNING.

    The whole round-trip (connect + write + read-ack) runs under a single
    aggregate ``asyncio.wait_for`` bound of ``_CLAIM_TIMEOUT_SECS`` — a wedged
    gatewayd that accepts connections but stalls on responding can never hold
    a claim task past the budget.

    Best-effort by design: a missing socket, dead gatewayd, or timeout logs
    at warning and returns False — the stub-side recaller poll remains as the
    fallback repair path, and a claim retry happens naturally on the next
    rekey.
    """
    try:
        return await asyncio.wait_for(
            _send_claim_inner(
                socket_path,
                pid,
                session_key,
                channel_id,
                stub_session_token,
                work_dir,
                acp_backend,
                sandbox_mode,
            ),
            timeout=_CLAIM_TIMEOUT_SECS,
        )
    except (OSError, asyncio.TimeoutError, ValueError) as exc:
        logger.warning(
            "claim-push failed (recaller fallback still applies): pid=%d " "session_key=%s: %s",
            pid,
            session_key,
            exc,
        )
        return False


def schedule_claim(
    socket_path: Optional[str],
    pid: Optional[int],
    session_key: str,
    channel_id: Optional[str] = None,
    stub_session_token: str = "",
    work_dir: str = "",
    acp_backend: str = "",
    sandbox_mode: str = "",
) -> None:
    """Fire-and-forget claim push. Safe to call from sync code (``rekey()``).

    No-ops quietly when preconditions are missing (no gateway socket
    configured, unknown pid, empty session key, or no running event loop) —
    every one of those cases is a legitimate non-gateway or test context
    where claim-push simply does not apply.
    """
    if (
        not socket_path
        or not isinstance(socket_path, str)
        or not isinstance(pid, int)
        or isinstance(pid, bool)
        or pid <= 1
        or not session_key
    ):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(
        _claim_and_rebind(
            socket_path,
            pid,
            session_key,
            channel_id,
            stub_session_token,
            work_dir,
            acp_backend,
            sandbox_mode,
        )
    )
    # Retain a reference so the task is never GC'd mid-flight; discard on done.
    _PENDING.add(task)
    task.add_done_callback(_PENDING.discard)


_PENDING: set["asyncio.Task[bool]"] = set()


async def _claim_and_rebind(
    socket_path: str,
    pid: int,
    session_key: str,
    channel_id: Optional[str],
    stub_session_token: str,
    work_dir: str = "",
    acp_backend: str = "",
    sandbox_mode: str = "",
) -> bool:
    """Send the claim, then the token's agent binding again when one was sent before.

    gatewayd keeps both in memory only, so the claim a turn re-pushes
    (``reclaim``) is also what restores the agents after a daemon respawn.
    """
    claimed = await send_claim(
        socket_path,
        pid,
        session_key,
        channel_id,
        stub_session_token,
        work_dir,
        acp_backend,
        sandbox_mode,
    )
    entry = _BOUND_AGENTS.get(stub_session_token) if stub_session_token else None
    if entry:
        _bound_pid, start_id, agents = entry
        await send_agent_binding(
            socket_path, pid, stub_session_token, agents, pid_start_id=start_id
        )
    return claimed


#: Cap on remembered token -> binding entries, ONE named bound shared with the
#: daemon's own table (``daemon.identity._MAX_TOKEN_BINDINGS`` imports it). It is
#: a BACKSTOP, not an LRU: a live session's binding is never evicted by age (that
#: would lose its declared env after a daemon restart, with no path back but
#: recreating the session). An entry is dropped when its session ends
#: (:func:`forget_agent_binding`), and over the cap only entries whose runtime
#: process is gone are pruned (:func:`_evict_dead_bindings_over_cap`); a live one
#: is kept even past the cap.
MAX_SESSION_BINDINGS = 512

#: Sentinel for ``send_agent_binding``'s ``pid_start_id`` so ``None`` (a genuine
#: "unknown token", which never denies a resolution) is told from "not supplied,
#: read it fresh".
_UNSET_START_ID = "\x00unset"

#: ``stub_session_token`` -> (runtime pid, that pid's start token, the agents
#: last bound to it), most recent last, so :func:`_claim_and_rebind` and
#: :func:`replay_agent_bindings` can send the binding again after a gatewayd
#: restart with the ORIGINAL process generation, never a recycled pid's.
_BOUND_AGENTS: "OrderedDict[str, tuple[int, Optional[str], frozenset[str]]]" = OrderedDict()

#: Session tokens whose runtime :func:`send_agent_binding` found confined
#: (``runtime_confinement.runtime_confined``). A replay or a re-bind sends the
#: binding again without the runtime's tier, so the answer is kept with the
#: binding and leaves with it.
_CONFINED_BINDINGS: set[str] = set()


def forget_agent_binding(stub_session_token: str) -> None:
    """Drop a session's remembered agent binding when its session ends.

    Called from the session teardown that retires the token, so the cache holds
    only live sessions and a long-lived one is never pushed out by newer ones.
    """
    if stub_session_token:
        _BOUND_AGENTS.pop(stub_session_token, None)
        _CONFINED_BINDINGS.discard(stub_session_token)


def _evict_dead_bindings_over_cap() -> None:
    """Keep :data:`_BOUND_AGENTS` bounded without ever evicting a live session.

    Past the backstop cap, drop only entries whose runtime process is gone -- a
    session that ended without its :func:`forget_agent_binding` hook (a crash, a
    missed teardown). A live session's binding stays, even past the cap, because
    losing it would strand its private backends with no declared env after a
    daemon restart. If every entry over the cap is still live, they are kept and
    the overflow is logged once rather than evicting one of them.
    """
    if len(_BOUND_AGENTS) <= MAX_SESSION_BINDINGS:
        return
    for token, (pid, _start, _agents) in list(_BOUND_AGENTS.items()):
        if len(_BOUND_AGENTS) <= MAX_SESSION_BINDINGS:
            return
        if not platform_compat.pid_exists(pid):
            _BOUND_AGENTS.pop(token, None)
            _CONFINED_BINDINGS.discard(token)
    if len(_BOUND_AGENTS) > MAX_SESSION_BINDINGS:
        logger.warning(
            "agent-binding cache holds %d live sessions, over the %d backstop; "
            "not evicting a live session",
            len(_BOUND_AGENTS),
            MAX_SESSION_BINDINGS,
        )


#: How deep :func:`stub_entry_agents` looks: the ``session/new`` params, a
#: ``mcpServers`` array or map, an entry, and the ``_meta.kiro.customAgents``
#: descriptors one KAS session carries its own servers in.
_STUB_SCAN_DEPTH = 8


def stub_entry_agents(params: Any) -> frozenset[str]:
    """The ``--agent`` of every gateway stub entry anywhere in *params*.

    A gateway stub is identified the way the rewriter marks one: a kiro-agent-JSON
    entry carries the wrapper marker, and an ACP array entry (whose marker the
    shaping drops) runs the stub module. Only such an entry's ``--agent`` is read,
    from the ``--server`` / ``--agent`` flags the rewriter packs into the
    ``--stub-flags-b64`` envelope. An unrelated agent-spec server that happens to
    pass ``--server`` / ``--agent`` CLI flags of its own is not a stub and binds no
    agent. Read from the ``session/new`` / ``session/load`` params the gateway
    itself built, so the answer is the agents whose stubs this session is about to
    start.
    """
    # Local: every Kiro Crew MCP server imports this module, and only the gateway
    # process calls this function.
    from kiro_crew.mcp_gateway import STUB_MODULE
    from kiro_crew.mcp_gateway.hashing import expand_stub_flags
    from kiro_crew.mcp_gateway.rewriter_launch import _WRAPPER_MARKER, _WRAPPER_MARKER_LEGACY

    found: set[str] = set()

    def _walk(node: Any, depth: int) -> None:
        if depth > _STUB_SCAN_DEPTH:
            return
        if isinstance(node, dict):
            raw_args = node.get("args")
            # The rewriter's own test for a stub: the wrapper marker (kiro-agent
            # JSON), or args that run the stub module (an ACP array element, whose
            # marker the shaping dropped). Without this, any server passing
            # ``--server``/``--agent`` of its own would be read as a stub binding.
            marked = node.get(_WRAPPER_MARKER) is True or node.get(_WRAPPER_MARKER_LEGACY) is True
            runs_stub = isinstance(raw_args, list) and any(
                isinstance(a, str) and STUB_MODULE in a for a in raw_args
            )
            if marked or runs_stub:
                args = raw_args if isinstance(raw_args, list) else []
                try:
                    # A rewritten stub carries its flags in one envelope token.
                    args = expand_stub_flags(args)
                except ValueError:
                    args = []
                if "--server" in args:
                    for flag, value in zip(args, args[1:]):
                        if flag == "--agent" and isinstance(value, str) and value:
                            found.add(value)
            for value in node.values():
                _walk(value, depth + 1)
        elif isinstance(node, list):
            for value in node:
                _walk(value, depth + 1)

    _walk(params, 0)
    return frozenset(found)


def with_stubs_per_chat(params: Any) -> Any:
    """*params* with every gateway stub entry marked :data:`PER_CHAT_ENV`.

    Found the way :func:`stub_entry_agents` finds them. Returns copies along the
    path to each stub, never editing the caller's objects (an entry list can be
    shared with another session). An ACP entry's ``env`` is a ``name``/``value``
    array; a kiro-agent-JSON entry's is a mapping.
    """
    from kiro_crew.mcp_gateway import STUB_MODULE
    from kiro_crew.mcp_gateway.rewriter_launch import _WRAPPER_MARKER, _WRAPPER_MARKER_LEGACY

    def _mark(node: Any, depth: int) -> Any:
        if depth > _STUB_SCAN_DEPTH:
            return node
        if isinstance(node, list):
            return [_mark(value, depth + 1) for value in node]
        if not isinstance(node, dict):
            return node
        out = {key: _mark(value, depth + 1) for key, value in node.items()}
        raw_args = node.get("args")
        marked = node.get(_WRAPPER_MARKER) is True or node.get(_WRAPPER_MARKER_LEGACY) is True
        runs_stub = isinstance(raw_args, list) and any(
            isinstance(a, str) and STUB_MODULE in a for a in raw_args
        )
        if marked or runs_stub:
            env = node.get("env")
            if isinstance(env, dict):
                out["env"] = {**env, PER_CHAT_ENV: "1"}
            else:
                kept = [e for e in env if isinstance(e, dict)] if isinstance(env, list) else []
                kept = [e for e in kept if e.get("name") != PER_CHAT_ENV]
                out["env"] = [*kept, {"name": PER_CHAT_ENV, "value": "1"}]
        return out

    return _mark(params, 0)


def build_agent_binding_frame(
    pid: int,
    stub_session_token: str,
    agents: frozenset[str],
    pid_start_id: Optional[str],
    confined: bool = False,
) -> dict:
    """The ``agent-binding`` frame: these *agents*' stubs run under this token in *pid*.

    *pid_start_id* is the runtime's process-start token, captured when the
    binding was first sent and carried unchanged through a replay, so a daemon
    that restarted re-authorizes the ORIGINAL process and not a different one
    that recycled its pid.

    *confined* adds ``"confined": true``: the runtime is fenced tighter than a
    gateway backend, and gatewayd, which takes this frame only from its owner,
    then refuses every Register from under it, as for a claim
    (:func:`build_claim_frame`). It rides here too because this frame is awaited
    before the request that starts the session's stubs, which a claim is not on
    every path.
    """
    frame: dict[str, Any] = {
        "type": "agent-binding",
        "pid": pid,
        "pid_start_id": pid_start_id,
        "stub_session_token": stub_session_token,
        "agents": sorted(agents),
    }
    if confined:
        frame["confined"] = True
    return frame


async def _send_agent_binding_inner(
    socket_path: str,
    pid: int,
    stub_session_token: str,
    agents: frozenset[str],
    pid_start_id: Optional[str],
    confined: bool = False,
) -> bool:
    frame = build_agent_binding_frame(pid, stub_session_token, agents, pid_start_id, confined)
    try:
        reader, writer = await transport.connect(socket_path)
    except OSError as exc:
        raise _DaemonNotListening(str(exc)) from exc
    try:
        writer.write(json.dumps(frame).encode("utf-8") + b"\n")
        await writer.drain()
        raw = await reader.readline()
        resp = json.loads(raw.decode("utf-8")) if raw else {}
        if isinstance(resp, dict) and resp.get("type") == "agent-bound":
            return True
        if isinstance(resp, dict) and resp.get("type") == "agent-binding-rejected":
            # The owner check refused this sender, so the daemon records nothing
            # from it, confinement included. A confined runtime's session must not
            # be served shared, so its caller treats this like a missing ack.
            logger.warning("agent binding rejected: pid=%d reason=%r", pid, resp.get("reason", ""))
            raise ValueError("agent binding rejected by the owner check")
        raise ValueError(f"agent binding not acknowledged: pid={pid} resp={resp!r}")
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


async def send_agent_binding(
    socket_path: Optional[str],
    pid: Optional[int],
    stub_session_token: str,
    agents: frozenset[str],
    pid_start_id: Optional[str] = _UNSET_START_ID,
    acp_backend: str = "",
    sandbox_mode: str = "",
    require_ack: bool = False,
) -> bool:
    """Tell gatewayd which agents' stubs run under *stub_session_token*.

    Sent before the ``session/new`` that starts those stubs, and awaited, so a
    stub registering under the token is served its agent's declared env.
    gatewayd takes it only from its owner gateway. Best-effort under the same
    time budget as a claim: a missing or wedged daemon returns False, and the
    stubs are then served with no declaring agent until the next claim of the
    session sends it again.

    *pid_start_id* is the runtime's process-start token. Left at the sentinel,
    it is read fresh here and cached with the binding; a replay passes the
    cached value back so a recycled pid is never re-authorized as the original
    runtime.

    *acp_backend* and *sandbox_mode* name the runtime's harness and spawn tier.
    When the runtime is confined the token joins :data:`_CONFINED_BINDINGS`, and
    every binding for it, a replay included, carries ``"confined": true``.

    *require_ack* is set by the callers that write ``session/new``, ``load`` or
    ``resume`` next. For a confined runtime, a daemon that did not answer in
    time, broke the exchange, or answered anything but ``agent-bound`` raises
    :class:`AgentBindingUnacknowledged` instead of returning False. That includes
    ``agent-binding-rejected``, which the owner check sends a non-owner (a
    ``kirocrew run`` while the dashboard owns the daemon), and which an unowned
    daemon or one that cannot read the sender's pid sends too: the daemon then
    records no confinement for it, so its stubs must run per chat. Only a connection the
    endpoint refuses still returns False: no stub can reach a daemon that is not
    listening either. A runtime that is not confined always gets False.
    """
    if (
        not socket_path
        or not isinstance(pid, int)
        or isinstance(pid, bool)
        or pid <= 1
        or not stub_session_token
    ):
        return False
    if pid_start_id is _UNSET_START_ID:
        # Read the runtime's start token once, off the loop (a /proc read can
        # wedge on a D-state target), and cache it so a replay reuses it.
        try:
            pid_start_id = await asyncio.get_running_loop().run_in_executor(
                subprocess_executor(), platform_compat.get_process_start_id, pid
            )
        except Exception:  # graceful: an unknown token never denies a resolution
            pid_start_id = None
    if isinstance(sandbox_mode, str) and sandbox_mode:
        from kiro_crew.mcp_gateway.runtime_confinement import runtime_confined

        backend = acp_backend if isinstance(acp_backend, str) else ""
        # Off the loop: the tier read can touch the governance profile.
        if await asyncio.get_running_loop().run_in_executor(
            subprocess_executor(), runtime_confined, backend, sandbox_mode
        ):
            _CONFINED_BINDINGS.add(stub_session_token)
        else:
            # Confinement belongs to a process: a token kept across a respawn into
            # a process that is not confined is judged on that new process.
            # A different pid, or the same pid NUMBER with a definitely
            # different start token (a recycled pid), is a new process.
            previous = _BOUND_AGENTS.get(stub_session_token)
            if previous is None or previous[0] != pid or _new_generation(previous[1], pid_start_id):
                _CONFINED_BINDINGS.discard(stub_session_token)
    confined = stub_session_token in _CONFINED_BINDINGS
    if not agents and not confined:
        # Nothing to bind. A confined runtime is still named with no agents,
        # because its stubs may come from a launch file this caller cannot read.
        return False
    _BOUND_AGENTS.pop(stub_session_token, None)
    _BOUND_AGENTS[stub_session_token] = (pid, pid_start_id, agents)
    _evict_dead_bindings_over_cap()
    must_ack = require_ack and confined
    try:
        acked = await asyncio.wait_for(
            _send_agent_binding_inner(
                socket_path, pid, stub_session_token, agents, pid_start_id, confined
            ),
            timeout=_CLAIM_TIMEOUT_SECS,
        )
    except _DaemonNotListening as exc:
        logger.warning("agent binding failed: pid=%d: %s", pid, exc)
        return False
    except (OSError, asyncio.TimeoutError, ValueError) as exc:
        logger.warning("agent binding failed: pid=%d: %s", pid, exc)
        if must_ack:
            raise AgentBindingUnacknowledged(
                "the MCP gateway did not acknowledge this sandboxed session, so it was not started"
            ) from exc
        return False
    return acked


def _new_generation(recorded: Optional[str], current: Optional[str]) -> bool:
    """Whether two start tokens of one pid definitely name different processes."""
    return recorded is not None and current is not None and recorded != current


async def replay_agent_bindings(socket_path: Optional[str]) -> int:
    """Re-send every remembered agent binding to the daemon on *socket_path*.

    The gateway calls this the moment it (re)connects to a daemon it owns, right
    after it announces the owner port: a restarted daemon holds no bindings
    (they live only in its memory), and a stub that reconnects before the
    session's next turn would otherwise have its private backend started with no
    declared env. Re-sending every live binding at once closes that window
    without waiting for the next turn's ``reclaim``. The runtime pids are the
    stubs' own, unchanged by a gatewayd restart. Returns how many were sent.
    """
    if not socket_path:
        return 0
    sent = 0
    for token, (pid, start_id, agents) in list(_BOUND_AGENTS.items()):
        if await send_agent_binding(socket_path, pid, token, agents, pid_start_id=start_id):
            sent += 1
    return sent
