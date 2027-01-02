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
the PID-recycle guard), ``mcp_gateway.claim_pool`` (offloads the /proc token
read from the event loop, on a pool of its own so busy teardown work cannot hold
a claim), ``loop_lock`` (stdlib only) and ``mcp_gateway.transport`` — all already in the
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
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.mcp_gateway import transport
from kiro_crew.mcp_gateway.claim_pool import warm_claim_pool

logger = logging.getLogger(__name__)

#: Aggregate bound on the ENTIRE claim round-trip (connect + write + read-ack)
#: so a wedged gatewayd can never stall a claim task past this budget (leaked
#: claim tasks nobody awaits would otherwise pile up).
_CLAIM_TIMEOUT_SECS = 5.0
# A claim replay pass that collects its failures ends after this many timed-out claims.
_REPLAY_TIMEOUTS_PER_PASS = 3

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
    the token could not be read (the process record was unreadable, or the
    platform has no reader); gatewayd then checks the PID alone.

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
    # Last, over every field: a sender that is not the daemon's owner (a local
    # ``kirocrew chat``) is accepted only with this proof (``control_proof``).
    # Imported here, not at module top, to keep it off the MCP tool-listing path.
    from kiro_crew.mcp_gateway import control_proof

    return control_proof.sign(frame)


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
    # is not). send_claim's aggregate wait_for still bounds this await, and
    # the wait for the pool itself when this claim is the one that builds it.
    pool = await warm_claim_pool()
    frame = await asyncio.get_running_loop().run_in_executor(
        pool,
        build_claim_frame,
        pid,
        session_key,
        channel_id,
        stub_session_token,
        work_dir,
        acp_backend,
        sandbox_mode,
    )
    # Remembered before the wait for the lock, with no await between the two: a
    # claim that times out behind a replay is still the one the next replay
    # sends, and claims take the lock in the order they were remembered.
    if stub_session_token:
        _remember_claim(stub_session_token, frame)
    async with _CLAIM_ORDER:
        return await _send_claim_frame(socket_path, frame)


async def _send_claim_frame(socket_path: str, frame: dict) -> bool:
    """Write one built claim *frame* and read the daemon's answer. Unbounded."""
    pid = frame["pid"]
    session_key = frame["caller"]["session_key"]
    reader, writer = await transport.connect(socket_path)
    try:
        writer.write(json.dumps(frame).encode("utf-8") + b"\n")
        await writer.drain()
        raw = await reader.readline()
        if not raw:
            raise ConnectionResetError("the daemon closed the connection before it answered")
        resp = json.loads(raw.decode("utf-8"))
        kind = resp.get("type") if isinstance(resp, dict) else None
        if kind == "claimed":
            # The per-turn reclaim() re-sends a binding gatewayd already holds,
            # so most acks retarget nothing (updated=0). Those go to DEBUG, so
            # a steady session writes no INFO line per turn; gatewayd logs its
            # own retargets and skips.
            logger.log(
                logging.INFO if resp.get("updated") else logging.DEBUG,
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

    Best-effort by design: a missing socket, dead gatewayd, timeout, or a
    claim pool that cannot run the build (the host refused it a thread,
    ``RuntimeError`` or ``MemoryError``, or it refuses new work after shutdown
    at exit) logs at warning and returns False rather than raising into the
    session start that awaits the claim — the stub-side recaller poll remains
    as the fallback repair path, and a claim retry happens naturally on the
    next rekey. (With the runtime fabric on, a token-carrying stub waits for a
    later claim, and the warning says so.)
    """
    from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415 -- not at import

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
    except (OSError, asyncio.TimeoutError, ValueError, RuntimeError, MemoryError) as exc:
        if not runtime_fabric_on():
            logger.warning(
                "claim-push failed (recaller fallback still applies): pid=%d " "session_key=%s: %s",
                pid,
                session_key,
                exc,
            )
            return False
        logger.warning(
            "claim-push failed (%s): pid=%d session_key=%s: %s",
            # gatewayd never lets a recaller name a token-carrying stub (``daemon.identity``).
            (
                "its stubs stay unnamed until a later claim lands"
                if stub_session_token
                else "recaller fallback still applies"
            ),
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
) -> Optional["asyncio.Task[bool]"]:
    """Start a claim push and return its task. Safe to call from sync code (``rekey()``).

    The caller need not await the task: it is kept alive here until it ends. A
    rekey's async caller awaits it through :func:`await_rekey_handoff` before the
    claiming session's first request.

    Returns None, sending nothing, when preconditions are missing (no gateway
    socket configured, unknown pid, empty session key, or no running event
    loop) — every one of those cases is a legitimate non-gateway or test context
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
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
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
    return task


_PENDING: set["asyncio.Task[bool]"] = set()

#: What ``rekey()`` returns: its claim task and its signed-mapping publication,
#: each None when that step did not start.
RekeyHandoff = tuple[Optional["asyncio.Task[bool]"], Optional["asyncio.Future[None]"]]


async def await_rekey_handoff(pending: object) -> None:
    """Wait until a rekey's identity hand-off has landed, or its budget is spent.

    *pending* is what ``rekey()`` returns: the claim task and the signed-mapping
    publication it started, either of which may be None. Until the claim lands,
    gatewayd stamps the session the runtime served before on every frame of the
    token's stubs, and that stamp outranks every other identity source, so a
    write the claiming session made in between would be recorded against the
    previous session. ``session/new`` awaits its own claim for the same reason.

    Bounded: the claim and the binding re-send that follows it each run under
    :data:`_CLAIM_TIMEOUT_SECS`, and this wait stops at their sum, so a claim that
    never lands delays the session start by that budget and does not hang it.
    Never raises a step's failure: each step logs its own, and its exception is
    read here so it is not reported again as never retrieved.
    """
    if not isinstance(pending, tuple):
        return
    steps = [step for step in pending if isinstance(step, asyncio.Future)]
    if not steps:
        return
    done, _still_running = await asyncio.wait(steps, timeout=2 * _CLAIM_TIMEOUT_SECS)
    for step in done:
        if not step.cancelled():
            step.exception()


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


#: Orders every claim this process writes: a claim is sent under it, and a
#: replay reads the frame it sends under it. Without it a replay could deliver an
#: older frame after a rekey's newer one was answered, and the daemon would name
#: the session that gave the runtime up until the next claim.
_CLAIM_ORDER = LoopBoundLock()

#: ``stub_session_token`` -> the last claim frame built for it, most recent last,
#: so :func:`replay_claims` can name every live session to a daemon that
#: restarted. The frame is kept whole: it carries the runtime's start token as
#: read when the claim was made, so a replay never re-authorizes a recycled pid.
_SENT_CLAIMS: "OrderedDict[str, dict]" = OrderedDict()


def _remember_claim(stub_session_token: str, frame: dict) -> None:
    """Keep *frame* as the claim to replay for this token; bounded like the bindings.

    Past :data:`MAX_SESSION_BINDINGS` only a claim whose runtime process is gone
    is dropped, for the reason :func:`_evict_dead_bindings_over_cap` gives.
    """
    from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415 -- not at import

    _SENT_CLAIMS.pop(stub_session_token, None)
    _SENT_CLAIMS[stub_session_token] = frame
    if runtime_fabric_on():
        from kiro_crew.mcp_gateway.claim_fabric import _drop_dead_over_cap  # noqa: PLC0415

        _drop_dead_over_cap(_SENT_CLAIMS, "claim", lambda kept: kept["pid"])
        return
    for token, kept in list(_SENT_CLAIMS.items()):
        if len(_SENT_CLAIMS) <= MAX_SESSION_BINDINGS:
            return
        if not platform_compat.pid_exists(kept["pid"]):
            _SENT_CLAIMS.pop(token, None)


def forget_agent_binding(stub_session_token: str) -> None:
    """Drop a session's remembered agent binding and claim when its session ends.

    Called from the session teardown that retires the token, so the caches hold
    only live sessions and a long-lived one is never pushed out by newer ones.
    """
    if stub_session_token:
        _BOUND_AGENTS.pop(stub_session_token, None)
        _CONFINED_BINDINGS.discard(stub_session_token)
        _SENT_CLAIMS.pop(stub_session_token, None)


def _evict_dead_bindings_over_cap() -> None:
    """Keep :data:`_BOUND_AGENTS` bounded without ever evicting a live session.

    Past the backstop cap, drop only entries whose runtime process is gone -- a
    session that ended without its :func:`forget_agent_binding` hook (a crash, a
    missed teardown). A live session's binding stays, even past the cap, because
    losing it would strand its private backends with no declared env after a
    daemon restart. If every entry over the cap is still live, they are kept and
    the overflow is logged once rather than evicting one of them.
    """
    from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415 -- not at import

    if runtime_fabric_on():
        from kiro_crew.mcp_gateway.claim_fabric import _drop_dead_over_cap  # noqa: PLC0415

        _CONFINED_BINDINGS.difference_update(
            _drop_dead_over_cap(_BOUND_AGENTS, "agent-binding", lambda kept: kept[0])
        )
        return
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
    agent. Neither does a ``--refuse`` stub (``rewriter_spec._refusing_stub_entry``):
    it opens no connection to gatewayd, so no stub of it is ever served an agent's
    env, and gatewayd waits on no stub of it. Read from the ``session/new`` /
    ``session/load`` params the gateway itself built, so the answer is the agents
    whose stubs this session is about to start.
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
                if "--server" in args and "--refuse" not in args:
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
    reader, writer = await transport.connect(socket_path)
    try:
        writer.write(json.dumps(frame).encode("utf-8") + b"\n")
        await writer.drain()
        raw = await reader.readline()
        if not raw:
            raise ConnectionResetError("the daemon closed the connection before it answered")
        resp = json.loads(raw.decode("utf-8"))
        if isinstance(resp, dict) and resp.get("type") == "agent-bound":
            return True
        logger.warning("agent binding not acknowledged: pid=%d resp=%r", pid, resp)
        return False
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
    every binding for it, a replay included, carries ``"confined": true``. An
    unacknowledged binding returns False here too and the session still starts:
    a confined session's stubs already run per chat (``session_confinement``).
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
                await warm_claim_pool(), platform_compat.get_process_start_id, pid
            )
        except Exception:  # graceful: an unknown token never denies a resolution
            pid_start_id = None
    if isinstance(sandbox_mode, str) and sandbox_mode:
        from kiro_crew.mcp_gateway.runtime_confinement import runtime_confined

        backend = acp_backend if isinstance(acp_backend, str) else ""
        # Off the loop: the tier read can touch the governance profile.
        try:
            confined_now = await asyncio.get_running_loop().run_in_executor(
                await warm_claim_pool(), runtime_confined, backend, sandbox_mode
            )
        except (RuntimeError, MemoryError) as exc:
            # The claim pool could not run the read (the host refused it a thread, or
            # it refuses new work after shutdown at exit). Read it on the loop's default
            # executor instead; a tier neither can read counts as confined, as
            # runtime_confined answers for an unreadable one.
            logger.warning("agent binding: claim pool cannot read the tier: pid=%d: %s", pid, exc)
            try:
                confined_now = await asyncio.to_thread(runtime_confined, backend, sandbox_mode)
            except (RuntimeError, MemoryError):
                confined_now = True
        if confined_now:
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
    try:
        return await asyncio.wait_for(
            _send_agent_binding_inner(
                socket_path, pid, stub_session_token, agents, pid_start_id, confined
            ),
            timeout=_CLAIM_TIMEOUT_SECS,
        )
    except (OSError, asyncio.TimeoutError, ValueError) as exc:
        logger.warning("agent binding failed: pid=%d: %s", pid, exc)
        return False


def _new_generation(recorded: Optional[str], current: Optional[str]) -> bool:
    """Whether two start tokens of one pid definitely name different processes."""
    return recorded is not None and current is not None and recorded != current


def remembered_claims() -> dict[str, dict]:
    """Each remembered claim frame by session token; a rekey stores a new frame object."""
    return dict(_SENT_CLAIMS)


def remembered_bindings() -> dict[str, tuple]:
    """Each remembered binding by session token; a rebind stores a new tuple."""
    return dict(_BOUND_AGENTS)


async def replay_agent_bindings(
    socket_path: Optional[str],
    tokens: Optional[set[str]] = None,
    failed: Optional[set[str]] = None,
) -> int:
    """Re-send every remembered agent binding to the daemon on *socket_path*.

    The gateway calls this the moment it (re)connects to a daemon it owns, right
    after it announces the owner port: a restarted daemon holds no bindings
    (they live only in its memory), and a stub that reconnects before the
    session's next turn would otherwise have its private backend started with no
    declared env. Re-sending every live binding at once closes that window
    without waiting for the next turn's ``reclaim``. The runtime pids are the
    stubs' own, unchanged by a gatewayd restart. Returns how many were sent.

    *tokens* limits the pass to those session tokens, so a retry names only what
    an earlier pass could not deliver. Each binding is read from the cache when it
    is sent: a token forgotten since (its session ended) is not sent again, and a
    rebind in between sends its newer entry. With *failed* given, every token
    whose frame never reached the daemon (a refused, reset or timed-out connection)
    is added to it, and the per-token failure goes to DEBUG: the caller retries
    and logs the outcome once. A daemon that answers without acknowledging (a
    foreign daemon that refuses a non-owner) is an answer, not a failure.

    A binding cached with no process start token names no agents here: gatewayd
    takes a missing token as a match, so it would hand the agents' declared env to
    whatever process holds the pid number now. Only its confinement is sent again,
    which can fence a recycled pid but never serve it. It stays cached, so the
    session's next turn, which runs in that runtime, binds its agents again.
    """
    if not socket_path:
        return 0
    sent = 0
    for token in list(_BOUND_AGENTS):
        if tokens is not None and token not in tokens:
            continue
        entry = _BOUND_AGENTS.get(token)
        if entry is None:
            continue
        pid, start_id, agents = entry
        confined = token in _CONFINED_BINDINGS
        if start_id is None:
            if not confined:
                continue
            agents = frozenset()
        elif not agents and not confined:
            continue
        try:
            if await asyncio.wait_for(
                _send_agent_binding_inner(socket_path, pid, token, agents, start_id, confined),
                timeout=_CLAIM_TIMEOUT_SECS,
            ):
                sent += 1
        except (OSError, asyncio.TimeoutError, ValueError) as exc:
            if failed is None:
                logger.warning("agent binding replay failed: pid=%d: %s", pid, exc)
            else:
                logger.debug("agent binding replay failed: pid=%d: %s", pid, exc)
                failed.add(token)
    return sent


async def replay_claims(
    socket_path: Optional[str],
    tokens: Optional[set[str]] = None,
    failed: Optional[set[str]] = None,
) -> int:
    """Re-send the last claim of every live session to the daemon on *socket_path*.

    A restarted daemon holds no token -> session claims (they live only in its
    memory), and it refuses a stub whose token nothing names rather than
    resolving it from the process tree. Until the session's next turn pushes its
    claim again, every identity-bound tool call of the turn in flight is refused.
    The gateway calls this with :func:`replay_agent_bindings`, the moment a daemon
    it spawned is serving. Returns how many claims were sent.

    Each frame is read and written under :data:`_CLAIM_ORDER`, so a rekey of the
    same token cannot be answered between the two and then be overwritten by the
    older frame. A session whose runtime process is gone is dropped, not named:
    its pid may belong to another process by now. So is a frame built with no
    process start token: gatewayd cannot tell a recycled pid from that runtime
    without one, and would name the session to whatever holds the pid. A daemon that does not answer
    within the claim budget ends a standalone replay, so the agent bindings are not
    kept waiting behind one timeout per session. With *failed* given a timeout fails
    its own token and the pass goes on; it ends, the rest marked failed, after
    :data:`_REPLAY_TIMEOUTS_PER_PASS` timeouts.

    *tokens* limits the pass to those session tokens, so a retry names only what
    an earlier pass could not deliver; the frame is read when it is sent, so a
    session that ended since, or claimed again, is not sent stale. With *failed*
    given, every token whose frame never reached the daemon is added to it (the
    tokens a cut-short pass left unsent included), and the per-token failure goes to
    DEBUG: the caller retries and logs the outcome once.
    """
    if not socket_path:
        return 0
    sent = timeouts = 0
    pending = [t for t in list(_SENT_CLAIMS) if tokens is None or t in tokens]
    for index, token in enumerate(pending):
        async with _CLAIM_ORDER:
            frame = _SENT_CLAIMS.get(token)
            if frame is None:
                continue
            if not platform_compat.pid_exists(frame["pid"]):
                _SENT_CLAIMS.pop(token, None)
                continue
            if frame.get("pid_start_id") is None:
                # Built when the runtime's start token could not be read, so nothing
                # ties the pid to the runtime that was claimed, and gatewayd takes a
                # missing token as a match. Its session claims again on its next turn.
                _SENT_CLAIMS.pop(token, None)
                continue
            try:
                await asyncio.wait_for(
                    _send_claim_frame(socket_path, frame), timeout=_CLAIM_TIMEOUT_SECS
                )
            except asyncio.TimeoutError:
                if failed is None:
                    logger.warning("claim replay stopped: the daemon did not answer in time")
                    return sent
                # One slow token must not hold back the ones after it, so it fails alone
                # and the pass goes on; _REPLAY_TIMEOUTS_PER_PASS of them bound the pass.
                # shortcut: a token that times out on every pass keeps its place in the
                # order; upgrade to rotating it last if more than that many ever do.
                logger.debug("claim replay timed out: pid=%d", frame["pid"])
                failed.add(token)
                timeouts += 1
                if timeouts >= _REPLAY_TIMEOUTS_PER_PASS:
                    failed.update(pending[index + 1 :])
                    return sent
                continue
            except (OSError, ValueError) as exc:
                if failed is None:
                    logger.warning("claim replay failed: pid=%d: %s", frame["pid"], exc)
                else:
                    logger.debug("claim replay failed: pid=%d: %s", frame["pid"], exc)
                    failed.add(token)
                continue
            sent += 1
    return sent
