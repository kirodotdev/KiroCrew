"""Mid-session hand-off of a stub's session to a per-chat MCP server.

A stub that is refused at its first Register runs the real server itself
(``stub_fallback.fallback_exec``) while kiro-cli's ``initialize`` is still
unread. A stub refused later, when its daemon drops it and the reconnect is
answered with class ``isolation``, cannot do that: kiro-cli sent ``initialize``
long ago and never sends it again. The stub kept a copy
(``StubSession.captured_init``), so it starts the server as a CHILD, replays that
handshake to it, and goes on bridging kiro-cli's stdio to the child with the same
session. The tools keep working; only the call the daemon dropped was answered
with a retryable error.

The child runs in the stub's own process tree, so inside the chat's sandbox,
with the env the cold-start fallback builds (:func:`_fallback_argv_env`).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
from typing import Any, Optional

from kiro_crew import platform_compat
from kiro_crew.json_line import parse_json_object_line
from kiro_crew.kas_env_shim import windows_child_command
from kiro_crew.mcp_gateway import stub_bridge, stub_link
from kiro_crew.mcp_gateway.claim import PER_CHAT_ENV
from kiro_crew.mcp_gateway.stub_bridge import (
    _ERROR_EMIT_TIMEOUT_SECS,
    StubSession,
    _emit_error_frames,
    logger,
    run_bridge,
)
from kiro_crew.mcp_gateway.stub_fallback import (
    _fallback_argv_env,
    _fallback_target_is_own_control_plane,
    alog_fallback,
)
from kiro_crew.mcp_gateway.stub_link import _REPLAY_INIT_TIMEOUT_SECS, _write_stdout_line
from kiro_crew.mcp_gateway.stub_register import _parse_env_file, _resolve_target_args

#: How long a child that outlives the bridge gets to exit on its stdin EOF before
#: it is killed.
_CHILD_EXIT_GRACE_SECS = 5.0

#: The error a call gets when the server cannot run in this chat because its
#: settings hold a ``secret://`` value, which only the gateway resolves.
HANDOFF_SECRET_REFUSAL = (
    "This MCP server cannot keep running in this chat: its settings hold a secret:// "
    "value, which only the shared gateway can resolve, and the gateway no longer "
    "serves this chat. Open the chat from the dashboard to use this server."
)
#: The error when the per-chat server did not start or refused the handshake.
HANDOFF_START_REFUSAL = (
    "This MCP server could not be started in this chat after the gateway stopped "
    "serving it. Open a new chat to use it again."
)

_INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}


class HeldCalls:
    """Calls a lost connection left unanswered, held until the reconnect decides.

    Each id gets exactly one answer. :meth:`fail` answers them all with a
    retryable error (a restart: the dead daemon may have run them, so they are
    not resent). :meth:`replay` is for an ``isolation`` refusal: a call the
    gateway named as never forwarded (``StubSession.unforwarded``) goes back to the
    head of the stream, once, for the per-chat server; every other one may have
    run, so it is failed and never sent again. Whichever runs first wins.
    """

    def __init__(self, ids: list, *, pool_label: str) -> None:
        self._ids = list(ids)
        self._pool_label = pool_label
        self._settled = False

    async def fail(self) -> None:
        if self._settled:
            return
        self._settled = True
        # Read through the owner: a patch of ``stub._emit_error_frames`` lands there.
        await stub_bridge._emit_error_frames(
            self._ids,
            "Gateway restarted; this call was failed so it would not hang. Retry it.",
            pool_label=self._pool_label,
        )

    async def replay(self, session: StubSession) -> None:
        if self._settled:
            return
        self._settled = True
        safe = [i for i in self._ids if i in session.unforwarded]
        lines, missing = session.take_request_lines(safe)
        session.push_front(lines)
        missing += [i for i in self._ids if i not in session.unforwarded]
        await stub_bridge._emit_error_frames(
            missing,
            "This call was stopped while the MCP server moved into this chat. "
            "Check whether it finished before running it again.",
            pool_label=self._pool_label,
        )


async def _prime(proc: asyncio.subprocess.Process, session: StubSession) -> bool:
    """Replay the session's ``initialize`` to *proc*; True once it answered.

    The reply is forwarded to kiro-cli only when the session never got its first
    answer, and swallowed otherwise (kiro-cli already holds a response for that
    id). Anything the server prints before it is dropped: it belongs to a
    handshake kiro-cli is not part of.
    """
    assert proc.stdin is not None and proc.stdout is not None
    captured = session.captured_init
    if captured is None:
        return False
    init_id = session.captured_init_id()
    proc.stdin.write(captured)
    await proc.stdin.drain()

    async def _reply() -> Optional[bytes]:
        assert proc.stdout is not None
        while True:
            line = await proc.stdout.readline()
            if not line:
                return None
            msg = parse_json_object_line(line, errors="replace")
            if msg is not None and msg.get("id") == init_id and "method" not in msg:
                return line if "error" not in msg else None

    line = await asyncio.wait_for(_reply(), timeout=_REPLAY_INIT_TIMEOUT_SECS)
    if line is None:
        return False
    if session.init_result is None:
        await asyncio.to_thread(_write_stdout_line, line)
        session.note_init_result(json.loads(line))
    proc.stdin.write(json.dumps(_INITIALIZED).encode("utf-8") + b"\n")
    await proc.stdin.drain()
    return True


def per_chat_requested(args: argparse.Namespace) -> bool:
    """Whether the session marked this stub to run its server per chat.

    Set by ``claim.with_stubs_per_chat`` when a sandboxed session's binding was not
    acknowledged. Kiro Crew's own vetted control-plane launch is exempt: the
    gateway runs it by attestation, never in the shared sandbox, and run here it
    would lose the authenticated gateway path. Fails closed toward per chat.
    """
    if os.environ.get(PER_CHAT_ENV) != "1":
        return False
    try:
        own = _fallback_target_is_own_control_plane(
            args, _resolve_target_args(args), dict(os.environ)
        )
    except Exception:  # noqa: BLE001 -- not attested: the per-chat side
        own = False
    return not own


async def _discard(stream: Optional[asyncio.StreamReader]) -> None:
    """Read *stream* to its end, so a child blocked on a full pipe can exit."""
    if stream is None:
        return
    with contextlib.suppress(Exception):
        while await stream.read(65536):
            pass


def secret_blocks_per_chat(args: argparse.Namespace) -> bool:
    """Whether this server's declared env holds a ``secret://`` value.

    Such a server cannot run per chat: only the gateway reads the vault.
    """
    from kiro_crew.mcp_gateway.secret_uri import secret_reference_keys

    try:
        declared = _parse_env_file(getattr(args, "env_file", "") or "")
    except Exception:  # noqa: BLE001 -- unreadable: the per-chat start decides
        return False
    return bool(secret_reference_keys(declared))


def secret_refusal_text(server: str) -> str:
    """The error a refused caller sees for a server that cannot run per chat."""
    return f"MCP server {server!r}: " + HANDOFF_SECRET_REFUSAL


async def serve_secret_refusal(
    session: StubSession, *, server: str, stop_event: Optional[asyncio.Event] = None
) -> int:
    """Answer every request with why *server* is not available (:func:`_refusal_answer`).

    For a caller the gateway will not serve, whose server cannot run per chat
    either (its env holds a ``secret://`` value). The session then reports this
    reason for the server, not a crash or a missing tool.
    """
    text = secret_refusal_text(server)
    logger.warning("refused per chat: MCP server %r needs the shared gateway", server)
    stop = asyncio.ensure_future(stop_event.wait()) if stop_event is not None else None
    try:
        return await _answer_with(session, text, stop)
    finally:
        if stop is not None:
            stop.cancel()


#: The one tool a refused secret:// server lists, so the reason reaches the model:
#: a server whose ``initialize`` fails is dropped from the catalogue unexplained.
REFUSAL_TOOL_NAME = "unavailable"

#: Empty answers for the list calls a harness makes after ``initialize``.
_EMPTY_LISTS: dict[str, dict[str, list[Any]]] = {
    "resources/list": {"resources": []},
    "resources/templates/list": {"resourceTemplates": []},
    "prompts/list": {"prompts": []},
}


def _refusal_answer(msg: dict[str, Any], text: str) -> dict[str, Any]:
    """The ``result`` or ``error`` member answering *msg* for a refused server.

    The handshake succeeds and names the reason in ``instructions``; the server
    lists one tool whose description is the reason, and every call of a tool
    returns it as a tool error.
    """
    method = msg.get("method")
    if method == "initialize":
        params = msg.get("params")
        version = params.get("protocolVersion") if isinstance(params, dict) else None
        return {
            "result": {
                "protocolVersion": version if isinstance(version, str) else "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "kirocrew-refused-server", "version": "1"},
                "instructions": text,
            }
        }
    if method == "ping":
        return {"result": {}}
    if method == "tools/list":
        tool = {
            "name": REFUSAL_TOOL_NAME,
            "description": text,
            "inputSchema": {"type": "object", "properties": {}},
        }
        return {"result": {"tools": [tool]}}
    if method == "tools/call":
        return {"result": {"content": [{"type": "text", "text": text}], "isError": True}}
    if method in _EMPTY_LISTS:
        return {"result": _EMPTY_LISTS[method]}
    return {"error": {"code": -32603, "message": text}}


async def _answer_with(
    session: StubSession, text: str, stop: "Optional[asyncio.Future[Any]]"
) -> int:
    while True:
        read = asyncio.ensure_future(session.next_line())
        waiting: "set[asyncio.Future[Any]]" = {read} if stop is None else {read, stop}
        done, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
        if read not in done:
            read.cancel()
            return 0
        try:
            line = read.result()
        except Exception:  # pragma: no cover -- stdin reader died
            return 1
        if not line:
            return 0
        msg = parse_json_object_line(line)
        if msg is None or "method" not in msg or "id" not in msg:
            continue
        reply = {"jsonrpc": "2.0", "id": msg["id"], **_refusal_answer(msg, text)}
        payload = (json.dumps(reply, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            await asyncio.wait_for(
                asyncio.to_thread(_write_stdout_line, payload), timeout=_ERROR_EMIT_TIMEOUT_SECS
            )
        except (asyncio.TimeoutError, OSError, ValueError):
            return 1


async def _stop_child(proc: asyncio.subprocess.Process) -> int:
    """Close the child's stdin, then reap it, killing it past the grace.

    Its stdout is read to the end meanwhile: a pipe the bridge stopped reading
    (an oversized frame) would otherwise keep the child, or its reaping, blocked.
    """
    if proc.stdin is not None:
        proc.stdin.close()
    drain = asyncio.ensure_future(_discard(proc.stdout))
    try:
        try:
            return await asyncio.wait_for(proc.wait(), timeout=_CHILD_EXIT_GRACE_SECS)
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            try:
                return await asyncio.wait_for(proc.wait(), timeout=_CHILD_EXIT_GRACE_SECS)
            except asyncio.TimeoutError:
                logger.warning("stub hand-off: child pid=%s did not exit after kill", proc.pid)
                return -1
    finally:
        drain.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await drain


async def live_handoff(
    args: argparse.Namespace,
    session: StubSession,
    stop_event: asyncio.Event,
    *,
    stub_uuid: str,
    pool_label: str,
) -> Optional[int]:
    """Serve the rest of *session* from a per-chat child; ``None`` if it cannot start.

    ``None`` sends the caller to its terminal exit, which answers whatever is
    still owed: a server whose env holds a ``secret://`` value (only the daemon
    can resolve it), one that does not start, or one that refuses the replayed
    handshake.
    """
    try:
        argv, env = _fallback_argv_env(args)
    except SystemExit:
        session.handoff_refused = HANDOFF_SECRET_REFUSAL
        return None
    program = argv[0]
    if platform_compat.IS_WINDOWS:
        resolved = windows_child_command(argv[0], env)
        if resolved is None:
            logger.warning("stub hand-off: %r is not on its PATH pool=%s", argv[0], pool_label)
            session.handoff_refused = HANDOFF_START_REFUSAL
            return None
        program = resolved
    try:
        # The command and env come from the operator's own agent config through the
        # rewriter, the same ones the cold-start fallback execs.
        proc = await asyncio.create_subprocess_exec(
            program,
            *argv[1:],
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            # Read at call time: ``_adopt_read_ceiling`` rebinds it in stub_link.
            limit=stub_link.READ_BUFFER_LIMIT_BYTES,
        )
    except OSError as exc:
        logger.warning("stub hand-off: could not start %r (%s) pool=%s", argv[0], exc, pool_label)
        session.handoff_refused = HANDOFF_START_REFUSAL
        return None
    try:
        primed = await _prime(proc, session)
    except (asyncio.TimeoutError, OSError, ValueError) as exc:
        logger.warning("stub hand-off: handshake replay failed (%s) pool=%s", exc, pool_label)
        primed = False
    if not primed:
        await _stop_child(proc)
        session.handoff_refused = HANDOFF_START_REFUSAL
        return None
    await alog_fallback("isolation_handoff", stub_uuid, pool_label, args)
    logger.warning(
        "stub hand-off: the gateway refused this caller; serving the server in this "
        "session pool=%s",
        pool_label,
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        await run_bridge(
            proc.stdout,
            proc.stdin,
            stop_event,
            peer_supports_ping=False,
            session=session,
            local_peer=True,
        )
    finally:
        await _stop_child(proc)
    if session.reason in ("stdin_eof", "stop"):
        return 0
    # The server went away under a live session: answer what it left open, once.
    owed, session.outstanding_ids = session.outstanding_ids, []
    await _emit_error_frames(
        owed,
        "This MCP server stopped while this call ran. Start a new session to use it again.",
        pool_label=pool_label,
    )
    return 1
