"""Start a server behind a stub that is already past ``initialize``.

A stub on a shared backend loses it when the backend stops and gatewayd refuses to
launch it again because sharing alone is refused (the shared sandbox, ``late_fallback``
on the rejected frame). A new chat runs the server per chat at that moment, but this
stub cannot exec: kiro-cli's ``initialize`` was read long ago and is never sent again.
So the stub starts the server as its child, with the argv and env of the cold-start
fall-back (:func:`~kiro_crew.mcp_gateway.stub_fallback.fallback_launch`), replays the
``initialize`` it holds and keeps the answer, then pipes frames both ways.

The child must list the tools this session holds, or the stub refuses and ends as
before. The call that was in flight when the backend stopped was already answered with
one error and is not sent again. The child's stdin is the stub's pipe, so it ends with
the stub; a signal sent to the stub reaches it (``_start_filtered_child``).
"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import contextlib
import functools
import itertools
import json
import subprocess
import threading
from typing import IO, Any, Optional, cast

from kiro_crew.json_line import parse_json_object_line
from kiro_crew.mcp_gateway.stub_bridge import StubSession, logger
from kiro_crew.mcp_gateway.stub_fallback import _start_filtered_child, fallback_launch
from kiro_crew.mcp_gateway.stub_link import (
    _QUEUED_GRACE_SECS,
    _REPLAY_INIT_TIMEOUT_SECS,
    _drain_while_disconnected,
    _no_room_to_hold,
    _write_stdout_line,
)

#: The id of the stub's own ``tools/list`` to the child; its answer is never forwarded.
_LATE_TOOLS_ID = "kirocrew-late-fallback-tools"
#: How long the child has to exit once its stdin is closed, before it is ended.
_LATE_EXIT_GRACE_SECS = 5.0


def _reply(child_out: IO[bytes], req_id: Any, held: list) -> Optional[dict]:
    """The child's answer to *req_id*; other frames before it are *held* for kiro-cli,
    within the bound a disconnected stub holds kiro-cli's own frames to."""
    # Read at call time: the stub sets its read limit after this module is imported.
    from kiro_crew.mcp_gateway import stub_link

    for line in iter(lambda: child_out.readline(stub_link._HELD_FRAME_BYTES + 1), b""):
        msg = parse_json_object_line(line)
        if msg is not None and msg.get("id") == req_id and "method" not in msg:
            return None if "error" in msg else msg
        if _no_room_to_hold(line, held, sum(map(len, held))):
            return None
        held.append(line)
    return None


def _model_tools(result: Any) -> bool:
    """Drop the app-only tools from a ``tools/list`` *result*, as the shared backend
    does; True when one was dropped."""
    from kiro_crew.mcp_gateway.apps import strip_model_hidden_tools

    tools = result.get("tools") if isinstance(result, dict) else None
    return isinstance(tools, list) and any(strip_model_hidden_tools(result))


def _handshake(session: StubSession, child_in: IO[bytes], child_out: IO[bytes], held: list) -> bool:
    """Replay ``initialize`` and check the child answers it as the server did, the check a
    reconnect makes, and lists the tools this session holds."""
    if session.captured_init is None or session.init_result is None or not session.tools_seen:
        return False
    child_in.write(session.captured_init)
    child_in.flush()
    init = _reply(child_out, session.captured_init_id(), held)
    if init is None or init.get("result") != session.init_result:
        return False
    for frame in (
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": _LATE_TOOLS_ID, "method": "tools/list"},
    ):
        child_in.write(json.dumps(frame).encode("utf-8") + b"\n")
    child_in.flush()
    answer = _reply(child_out, _LATE_TOOLS_ID, held)
    result = answer.get("result") if answer is not None else None
    if (
        not isinstance(result, dict)
        or not isinstance(result.get("tools"), list)
        or "nextCursor" in result
    ):
        return False
    _model_tools(result)
    told = json.dumps(session.narrow_tools(result["tools"]), sort_keys=True)
    return told == session.tools_seen


def _pump_out(
    session: StubSession, child_out: IO[bytes], held: list, pending: set, gone: Any
) -> None:
    """The *held* frames, then every child frame to kiro-cli, through the session's
    tool-list checks; *gone* is called when this ends."""
    try:
        with contextlib.suppress(OSError, ValueError):
            for line in itertools.chain(held, iter(child_out.readline, b"")):
                msg = parse_json_object_line(line)
                if msg is not None and "id" in msg and "method" not in msg:
                    with contextlib.suppress(ValueError, TypeError):
                        pending.discard(msg["id"])
                        if msg["id"] in session._tools_list_ids and _model_tools(msg.get("result")):
                            line = json.dumps(msg).encode("utf-8") + b"\n"
                        line = session.granted_tools_list_line(line, msg)
                _write_stdout_line(line)
    finally:
        gone()


def _watch_exit(proc: "subprocess.Popen[bytes]", gone: Any) -> None:
    """Call *gone* once the child itself has exited and its last replies had time to
    come out, even when a process it started still holds its stdout open."""
    proc.wait()
    threading.Event().wait(_LATE_EXIT_GRACE_SECS)
    with contextlib.suppress(RuntimeError):  # the session's loop may be gone by now
        gone()


def _end(proc: "subprocess.Popen[bytes]") -> int:
    """Close the child's stdin, the way an MCP server is told to stop; then end it, and
    kill it if it ignores that, so the child never outlives the session."""
    threading.Thread(target=_close, args=(proc.stdin,), daemon=True).start()
    for end in (None, proc.terminate, proc.kill):
        if end is not None:
            with contextlib.suppress(OSError):
                end()
        try:
            return proc.wait(_LATE_EXIT_GRACE_SECS)
        except subprocess.TimeoutExpired:
            continue
    return proc.wait()


async def serve_late_fallback(
    session: StubSession,
    stop_event: asyncio.Event,
    args: argparse.Namespace,
    *,
    pool_label: str,
) -> Optional[int]:
    """Serve the session from the stub's own copy until kiro-cli hangs up.

    Returns the exit code, or ``None`` when the copy cannot take over (it cannot start,
    or it lists other tools) or stops while kiro-cli is still there: the caller then
    ends as it did before, and answers each call left in :attr:`outstanding_ids` with
    one error. The copy is never started again.
    """
    try:
        argv, env = fallback_launch(args)
        proc = _start_filtered_child(argv, env)
    except (OSError, RuntimeError, ValueError, SystemExit) as exc:
        logger.warning("late fall-back could not start the server (%s) pool=%s", exc, pool_label)
        return None
    child_in, child_out = cast(IO[bytes], proc.stdin), cast(IO[bytes], proc.stdout)
    held: list = []
    # kiro-cli's calls stay under the disconnected deadline until the copy takes over.
    stop_draining = asyncio.Event()
    drain = asyncio.ensure_future(
        _drain_while_disconnected(
            session,
            pool_label=pool_label,
            grace_secs=_QUEUED_GRACE_SECS,
            stop=stop_draining,
        )
    )
    try:
        took_over = await asyncio.wait_for(
            _on_daemon_thread(_handshake, session, child_in, child_out, held),
            # The bound a reconnect gives the replayed ``initialize``.
            _REPLAY_INIT_TIMEOUT_SECS,
        )
    except (asyncio.TimeoutError, OSError, ValueError):
        took_over = False
    finally:
        stop_draining.set()
        await drain
    if not took_over:
        logger.warning(
            "late fall-back refused: the server's handshake or tools differ pool=%s", pool_label
        )
        await asyncio.to_thread(_end, proc)
        return None
    logger.info("late fall-back: this session now runs its own copy pool=%s", pool_label)
    pending: set = set()
    child_gone = asyncio.Event()
    loop = asyncio.get_running_loop()
    on_gone = functools.partial(loop.call_soon_threadsafe, child_gone.set)
    pump = threading.Thread(
        target=_pump_out, args=(session, child_out, held, pending, on_gone), daemon=True
    )
    pump.start()
    threading.Thread(target=_watch_exit, args=(proc, on_gone), daemon=True).start()
    stop: "asyncio.Future[Any]" = asyncio.ensure_future(stop_event.wait())
    gone: "asyncio.Future[Any]" = asyncio.ensure_future(child_gone.wait())
    crashed = False
    try:
        while True:
            read: "asyncio.Future[bytes]" = asyncio.ensure_future(session.next_line())
            done, _ = await asyncio.wait({read, stop, gone}, return_when=asyncio.FIRST_COMPLETED)
            if read not in done:
                read.cancel()
                crashed = stop not in done
                break
            line = read.result()
            if not line:
                break
            msg = parse_json_object_line(line)
            if msg is not None:
                session.note_outbound(line, msg)
                with contextlib.suppress(TypeError, AttributeError):  # an id no set can hold
                    if "id" in msg and "method" in msg:
                        pending.add(msg["id"])
                    elif msg.get("method") == "notifications/cancelled":
                        pending.discard((msg.get("params") or {}).get("requestId"))
            sent = asyncio.ensure_future(_on_daemon_thread(_send, child_in, line))
            done, _ = await asyncio.wait({sent, stop, gone}, return_when=asyncio.FIRST_COMPLETED)
            if sent not in done:
                crashed = stop not in done
                break
            sent.result()
    except (OSError, ValueError):
        crashed = not stop_event.is_set()
    finally:
        stop.cancel()
        gone.cancel()
    rc = await asyncio.to_thread(_end, proc)
    await asyncio.to_thread(pump.join, _LATE_EXIT_GRACE_SECS)
    if crashed:
        session.outstanding_ids = list(pending)
        logger.warning(
            "late fall-back: the server's own copy stopped (rc=%s) pool=%s", rc, pool_label
        )
        return None
    return 0 if rc == 0 else 1


async def _on_daemon_thread(fn: Any, *args: Any) -> Any:
    """``fn(*args)`` on a daemon thread. ``asyncio.to_thread`` uses the default executor,
    which ``asyncio.run`` joins at exit, so a call stuck on a pipe would keep the stub
    alive after its chat (as :meth:`StubSession.next_line` says)."""
    done: "concurrent.futures.Future[Any]" = concurrent.futures.Future()

    def run() -> None:
        try:
            done.set_result(fn(*args))
        except Exception as exc:  # noqa: BLE001 -- raised again in the waiting task
            done.set_exception(exc)

    threading.Thread(target=run, daemon=True).start()
    return await asyncio.wrap_future(done)


def _close(stream: Any) -> None:
    """Close *stream* in a thread of its own: a write stuck on a full pipe holds it."""
    with contextlib.suppress(OSError, ValueError):
        stream.close()


def _send(child_in: IO[bytes], line: bytes) -> None:
    child_in.write(line)
    child_in.flush()
