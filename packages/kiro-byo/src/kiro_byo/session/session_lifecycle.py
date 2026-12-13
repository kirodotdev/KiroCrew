"""ACP session registry, cancellation and retirement lifecycle.

Live sessions are admitted by the ACP host; their runtime resources may only
close once the previous turn has quiesced.  Never infer that a completed
model turn commits or closes a KiroCrew-owned task.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

from ..session.session_state import Session
from ..errors import SessionBusyError


class SessionLifecycleMixin:
    def _get_session(self, session_id: str) -> Session | None:
        return self._live_sessions.get(session_id)

    def _signal_cancel(self, session: "Session", source: str) -> None:
        """Set a session's cancel event while recording *why* it fired.

        Every path that interrupts an in-flight turn (client cancel, session
        replacement, close/delete, runtime teardown, process shutdown) MUST go
        through here so the terminal TurnTelemetry row carries a labelled
        ``cancel_source`` instead of an empty string. Only the first source in a
        teardown wins: a later shutdown sweep must not overwrite the specific
        reason that already explained the cancel.
        """
        emit = False
        now = time.perf_counter()
        with session.state_lock:
            if not session.cancel_source:
                session.cancel_source = source
                if session.cancel_requested_at <= 0.0:
                    session.cancel_requested_at = now
                emit = True
            already_set = session.cancel_event.is_set()
            session.cancel_event.set()
        if emit and not already_set:
            active = bool(getattr(session, "active_turn", False))
            started = float(getattr(session, "turn_started_at", 0.0) or 0.0)
            elapsed_ms = max(0.0, (now - started) * 1000.0) if started > 0.0 else -1.0
            self._runtime_event(
                "control.cancel.requested",
                session,
                data={"source": source, "active_turn": active, "elapsed_ms": elapsed_ms},
            )

    def _put_session(self, session: Session, *, restoring: bool = False) -> None:
        """Atomically replace an idle session; never cancel a running turn.

        The old turn_lock is acquired non-blockingly *while* holding the
        registry lock. A prompt that fetched the old object but has not yet
        acquired its turn_lock sees retired=True after acquisition and refuses
        to execute. No MCP/native runtime is closed before ownership is proven.
        """
        with self._live_sessions.publish(session, restoring=restoring) as old:
            if old is not None:
                self._signal_cancel(old, "session_replaced")
                # The new owner is already published; cleanup cannot undo it.
                self._release_session_resources(old, suppress_errors=True)

    def _pop_session(self, session_id: str) -> Session | None:
        return self._live_sessions.retire(session_id)

    def _quiesce_and_close_runtime(
        self, session: "Session", *, timeout: float = 30.0,
        on_quiesced: Callable[[], None] | None = None,
        source: str = "runtime_quiesce",
    ) -> bool:
        """Cancel then close only after exclusive ownership of the turn_lock.

        A timed-out close is deferred, NEVER forced; retirement blocks re-load
        of the same ID until the old runtime and session data are finalized.
        """
        self._signal_cancel(session, source)
        acquired = session.turn_lock.acquire(timeout=timeout)
        if not acquired:
            self.trace(f"runtime close deferred: turn still active session={session.session_id}")
            worker = threading.Thread(
                target=self._finish_deferred_runtime_close,
                args=(session, on_quiesced),
                name="kiro-byo-session-retirement",
                daemon=True,
            )
            with self._sessions_lock:
                self._retirement_workers.add(worker)
            worker.start()
            return False
        try:
            self._close_quiesced_runtime(session, on_quiesced)
        finally:
            session.turn_lock.release()
        return True

    def _finish_deferred_runtime_close(
        self, session: "Session", on_quiesced: Callable[[], None] | None,
    ) -> None:
        # This Session is already retired and can never admit another turn.
        try:
            with session.turn_lock:
                self._close_quiesced_runtime(session, on_quiesced)
        finally:
            with self._sessions_lock:
                self._retirement_workers.discard(threading.current_thread())

    def _release_session_resources(
        self, session: "Session", *, on_quiesced: Callable[[], None] | None = None,
        suppress_errors: bool = False,
    ) -> None:
        """One teardown order for quiesced or unpublished session runtimes.

        Retire the local Agent executor before releasing the shared tools. An
        exception in one component must not strand the other components. The
        callback (if supplied) runs after Agent shutdown, as before. Diagnostics
        deliberately exclude exception messages, paths and remote credentials.
        """
        failed = []
        try:
            self._shutdown_agent_runtime(session)
            if on_quiesced is not None:
                on_quiesced()
        except Exception as exc:
            failed.append(("agent/finalize", type(exc).__name__))
        for name, runtime in (("mcp", session.mcp), ("native", session.native)):
            if runtime is None:
                continue
            try:
                runtime.close()
            except Exception as exc:
                failed.append((name, type(exc).__name__))
        if failed:
            self.trace("session runtime cleanup incomplete: " + ", ".join(
                f"{name}={kind}" for name, kind in failed
            ))
            if not suppress_errors:
                raise RuntimeError("session runtime cleanup incomplete")

    def _close_quiesced_runtime(
        self, session: "Session", on_quiesced: Callable[[], None] | None,
    ) -> None:
        try:
            self._release_session_resources(session, on_quiesced=on_quiesced)
        finally:
            self._live_sessions.finish_retirement(session)

    def _retire_session_request(self, req_id: Any, params: dict[str, Any], *, delete: bool) -> None:
        """One fenced retirement path; deleting never races an active turn."""
        session_id = str(params.get("sessionId") or "")
        source = "client_session_delete" if delete else "client_session_close"
        try:
            closed = self._pop_session(session_id)
        except SessionBusyError as exc:
            self.error(req_id, -32002, str(exc))
            return
        if closed is not None:
            self._signal_cancel(closed, source)
            self._clear_steers(closed)

            def finalize() -> None:
                # Called only after the retired session's turn has quiesced.
                if delete:
                    self._delete_persisted_session(session_id)
                else:
                    self._persist_session(closed)

            self._quiesce_and_close_runtime(
                closed, on_quiesced=finalize, source=source,
            )
        elif delete:
            # A session may have only a persisted snapshot, not a live runtime.
            self._delete_persisted_session(session_id)
        self.result(req_id, {})

    def _handle_session_close_request(self, req_id: Any, params: dict[str, Any]) -> None:
        self._retire_session_request(req_id, params, delete=False)

    def _handle_session_delete_request(self, req_id: Any, params: dict[str, Any]) -> None:
        self._retire_session_request(req_id, params, delete=True)
