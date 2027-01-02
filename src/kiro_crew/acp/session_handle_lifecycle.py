"""The session outside its turn loop.

Awaited control requests and slash commands, cancel, death attribution, destroy and
transcript cleanup.

Each function here whose first parameter is ``self`` is an ``AcpSessionHandle`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_abandoned_steering``, ``_approved_shell_calls``,
``_awaited_responses``, ``_cancel_grace_secs``, ``_cancel_ts``, ``_cancelled``,
``_ingress_seq``, ``_own_ingress_seq``, ``_release_task``, ``_session_key``, ``_stale_probe``,
``_steering_answers``, ``_stray_cancel``.

Instance fields read: ``_pending_elicitations``, ``_prompt_or_tool_seen``, ``_queue``,
``_runtime``, ``_session_id``, ``_steering_settled``, ``crew_background``,
``defer_record_delete``, ``delete_delay_secs``, ``keep_transcript``, ``memory_mode``,
``start_pin_task``, ``started_servers``, ``stub_session_token``.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from kiro_crew import mediated_request_capability, released_sessions, sandbox_launch_mark
from kiro_crew.acp import raw_sdk_tasks, workflow_steer
from kiro_crew.acp.client import (
    AcpProcessDied,
    AcpTimeoutError,
    parse_slash_command,
    registration_rate_limited_error,
    registration_throttle_line,
)
from kiro_crew.acp.command_refused import AcpCommandRefused
from kiro_crew.acp.session_handle_model_selection import raise_answer_error
from kiro_crew.acp.types import (
    METHOD_CANCEL,
    METHOD_COMMANDS_EXECUTE,
    METHOD_KAS_SESSION_DELETE,
    JsonRpcMessage,
)
from kiro_crew.config.paths import kiro_sessions_dir
from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread
from kiro_crew.mcp_server_policy import bind_session_servers
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle

#: The session handle's logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.session_handle")


# Unresponsive-cancel budget: after cancel() is sent, if kiro-cli does not
# ack (via a cancelled stopReason on the prompt response) within this window,
# the dispatch loop unblocks the caller with a terminal EVENT_COMPLETE. The
# shared runtime is NOT killed (co-tenant sessions keep running) — mirrors
# AcpClient's _CANCEL_GRACE_SECS floor without the process-kill (which is
# impossible on a multiplexed runtime).
_CANCEL_GRACE_SECS = 10.0


def _died(self: AcpSessionHandle, base: str) -> AcpProcessDied:
    """Build an AcpProcessDied carrying the runtime's death attribution.

    The poison sentinel tells a waiting turn only THAT the runtime died;
    the runtime's ``death_summary()`` (reason + returncode + stderr tail,
    composed at ``_mark_dead`` time) says who/why. Field experience: three
    unattributed mid-turn deaths in five days were undiagnosable from the
    bare message alone. ``getattr``-guarded so a minimal runtime double
    without ``death_summary`` degrades to the bare message.

    A death whose retained stderr shows a throttled dynamic registration
    returns the typed transient subclass instead of the generic death — but
    only while this session has seen NO text chunk and NO tool call
    (``prompt_or_tool_seen``). A stale throttle line surviving in the ring
    past real work must not hand the retry ladders a transient verdict for
    a session whose replay could repeat side effects. The tail is read as
    LINES (``redacted_stderr_tail``), because the summary folds them behind
    a prefix that a per-line signature cannot match — the same reason the
    sandbox corroboration reads it. The typed message keeps one retained
    cause instead of the tail's repeated copies, quoted through
    ``shown_stderr_line`` so a key the child wrapped across two lines leaves
    no half in it.

    A stdin-stall death is never re-attributed to a throttle: the host
    knows why the runtime died, and the transient verdict would license
    replaying a prompt the live child may still read. It carries
    ``ambiguous_delivery`` when this session's prompt was outstanding
    (``prompt_outstanding_on_stall``).
    """
    stalled = getattr(self._runtime, "stdin_stall_death", False) is True
    if not stalled and not self._prompt_or_tool_seen:
        tail = getattr(self._runtime, "redacted_stderr_tail", lambda: "")()
        cause = registration_throttle_line(tail) if tail else None
        if cause is not None:
            shown = getattr(self._runtime, "shown_stderr_line", lambda line: line)(cause)
            return registration_rate_limited_error(base, shown)
    summary = getattr(self._runtime, "death_summary", lambda: None)()
    return AcpProcessDied(
        f"{base} — {summary}" if summary else base,
        ambiguous_delivery=self.prompt_outstanding_on_stall,
    )


# ── Cancel ──


async def cancel(
    self: AcpSessionHandle,
    grace_secs: float = 0.0,
    _stale_probe: bool = False,
    *,
    recovery: bool = False,
) -> None:
    """Send session/cancel notification.

    Records the cancel time + grace budget so the dispatch loop can unblock
    the caller if kiro-cli never acks the cancel (no cancelled stopReason on
    the prompt response). On a shared runtime we cannot force-kill the
    process (co-tenant sessions would die), so recovery is a synthesized
    terminal event rather than a hard kill.

    ``_stale_probe`` marks a watchdog probe cancel (internal). A genuine
    (non-probe) cancel SUPERSEDES any pending probe: the flag is cleared so
    the eventual ack is attributed to the user, not reclassified to
    auto-recovery.

    ``recovery`` marks a cancel no person asked for (a stalled tool, a session being
    closed), as in ``AcpClient.cancel_session``: it stops no background Agent.
    """
    self._stale_probe = _stale_probe
    # A cancelled turn's approved mediated-secret calls must not run later on
    # their delivered grants: revoke them before the cancel goes out.
    mediated_request_capability.invalidate_session(self._session_key or "")
    # Nor is a folder round of a command it approved read as a listing.
    self._approved_shell_calls.clear()
    self._cancelled = True
    self._cancel_hook_tasks()
    self._cancel_ts = time.monotonic()
    self._cancel_grace_secs = max(_CANCEL_GRACE_SECS, grace_secs)
    by_person = not (_stale_probe or recovery)
    if by_person:
        workflow_steer.note_stop(self)
    # cancel is a JSON-RPC notification (no id, no response) — use
    # send_notification so we don't register an unanswerable routing entry.
    await self._runtime.send_notification(
        METHOD_CANCEL,
        {"sessionId": self._session_id},
    )
    if by_person:
        await workflow_steer.stop_children(self)
    # An MCP elicitation still waiting on a person is answered ``cancel`` on the
    # same path: the engine holds its tool call open until the ask is answered,
    # and a session/cancel alone would leave that request unanswered on the
    # wire. Same order as ``AcpClient.cancel_session``: the notification, then
    # every open server->client request it leaves behind.
    await self.cancel_pending_elicitations()


# ── Commands & Config ──


async def send_command(
    self: AcpSessionHandle, command: str, args: dict[str, Any] | None = None
) -> str:
    """Execute a kiro slash command (e.g. '/compact', '/effort').

    Returns the response text (if any); raises AcpCommandRefused on a
    ``success: false`` answer. Mirrors AcpClient.send_command.
    """
    if args:
        cmd_name = command.strip().split(None, 1)[0].lstrip("/")
        payload: dict[str, Any] = {
            "sessionId": self._session_id,
            "command": {"command": cmd_name, "args": args},
        }
    else:
        payload = {"sessionId": self._session_id, "command": command}
    req_id = await self._send_awaited(METHOD_COMMANDS_EXECUTE, payload)
    try:
        msg = await self._wait_for_response(req_id, timeout=60.0)
        result = msg.result or {}
        raw = (
            result.get("text", "") or result.get("message", "") if isinstance(result, dict) else ""
        )
        # Two-pass redaction (URLs + credentials) before returning — command
        # output is backend-echoed text that reaches the dashboard. Explicit
        # here (rather than redact_text) so the security control is auditable
        # at the external surface, matching AcpClient.send_command exactly.
        text = str(raw)
        text, _ = redact_exfiltration_urls(text)
        text, _ = redact_credentials(text)
        if isinstance(result, dict) and result.get("success") is False:
            # kiro-cli refuses an /effort level this way, with no JSON-RPC error.
            raise AcpCommandRefused(text or f"{command} refused")
        return text
    except AcpTimeoutError:
        return ""


async def command_result(self: AcpSessionHandle, command: str) -> dict[str, Any]:
    """Execute a native kiro command and return its structured result.

    Mirrors :meth:`AcpClient.command_result`: for internal callers whose
    contract is the command's ``data`` object (the ``/mcp`` and ``/tools``
    inventories). The result is backend output, so a caller must reduce it
    to bounded, typed values before anything reaches an external surface.
    """
    cmd_name, cmd_args = parse_slash_command(command)
    req_id = await self._send_awaited(
        METHOD_COMMANDS_EXECUTE,
        {"sessionId": self._session_id, "command": {"command": cmd_name, "args": cmd_args}},
    )
    msg = await self._wait_for_response(req_id, timeout=60.0)
    result = msg.result
    return result if isinstance(result, dict) else {}


async def _send_awaited(self: AcpSessionHandle, method: str, params: dict[str, Any]) -> int:
    """Send a request whose response a following _wait_for_response claims.

    The id joins _awaited_responses before the write: a response that lands
    on the queue while the write drains would otherwise read as owed to
    nobody and be dropped. _wait_for_response's finally removes it; a failed
    send removes it here.
    """
    reserved: list[int] = []

    def _reserve(req_id: int) -> None:
        reserved.append(req_id)
        self._awaited_responses.add(req_id)

    try:
        return await self._runtime.send_request(method, params, on_reserved=_reserve)
    except BaseException:
        for req_id in reserved:
            self._awaited_responses.discard(req_id)
        raise


def bind_session_key(self: AcpSessionHandle, session_key: str) -> None:
    """Rebind the owning Kiro Crew session on a warm-pool claim.

    The listed-hook record is keyed by that session, so ids listed before the
    claim are unreachable from the new key, and its next list answer replaces
    them.
    """
    from kiro_crew.aws_vend import state as aws_state

    # A process handed from one chat to another loses its AWS hand-out bearer
    # (see ``AcpClient.rekey``). A first claim, from no key, keeps it.
    if self._session_key and self._session_key != session_key:
        aws_state.forget_host(self._runtime)
    self._session_key = session_key
    if self.started_servers is not None:
        bind_session_servers(session_key, self.started_servers)


# NOTE: resume is done via AcpRuntime.load_session() (issues session/load
# DIRECTLY under the transcript's own sid). The old per-handle load() is
# intentionally removed: it issued session/load with sessionId=this handle's
# sid — which on the resume path is a FRESH session/new sid, not the
# transcript's — so kiro-cli replayed the old transcript on top of a freshly
# primed session and died / refused. See AcpRuntime.load_session for the fix.


async def destroy(self: AcpSessionHandle) -> None:
    """Terminate this session on kiro-cli, delete its transcript, unregister.

    Sends ``_kiro.dev/session/terminate`` (via the runtime) so the shared
    kiro-cli process frees this session's transcript/context and reaps its
    MCP children — NOT just a local queue unregister. Without the terminate,
    a finished session's state stays resident in the multiplexed process
    forever, so RSS climbs with cumulative sessions (the background-runtime
    unbounded-growth bug). ``terminate_session`` is best-effort + bounded and
    ALWAYS unregisters the queue, so teardown neither hangs nor fails on a
    dead or slow runtime -- but see the `finally` below for the one
    exception it cannot swallow.

    Each session on a shared runtime (a ``_bg`` op or a session-sharing
    subagent) is a distinct ``session/new`` with its own persisted
    ``~/.kiro/sessions/cli/{sid}.json``(+``.jsonl``). The shared runtime is
    not killed on teardown, so we also delete the transcript here — otherwise
    these files would accumulate for the gateway lifetime (titles/
    suggestions/folders/nav run on nearly every chat). Only ephemeral
    sessions call destroy(): main-chat sessions are torn down via
    ``owns_runtime=True`` → ``runtime.kill()`` and intentionally keep their
    transcript for ``session/load`` resume, so cleaning up here is safe.

    Exception: ``keep_transcript=True`` (set by SubagentManager before
    teardown) skips the transcript deletion — subagent transcripts are the
    resume material for ``spawn_continue`` and are lifecycle-managed by the
    tombstone pruner / conversation TTL sweep instead. The session is still
    freed from the multiplexed process whatever ``keep_transcript`` says: that
    is the RSS reclaim; only the unlink is deferred. A persistent session with
    a delete delay, on a runtime that can release, is freed with the release
    verb instead of ``terminate_session`` (``_release_ending``), and its record
    is deleted later.
    """
    # The unlink runs in a `finally`, for the same reason
    # `terminate_session` unregisters the queue in one: that method swallows
    # `Exception`, but `asyncio.CancelledError` is a `BaseException` and
    # propagates straight out of the await. Cancellation is exactly when
    # teardown runs -- gateway shutdown, an abandoned turn -- so the
    # sequential form skipped the cleanup on the path that produces the most
    # of these files, and every survivor is permanent: nothing else deletes
    # an ephemeral session's transcript.
    self._cancel_hook_tasks()
    self._stray_cancel = True  # ending the session can end a turn still running on it
    # The harness state ends with ``end_session``; the child rows are this handle's.
    raw_sdk_tasks.end_running_agents(self)
    # A start's early pin can still wait for a late answer (``kas_start_pin``).
    _start_pin = getattr(self, "start_pin_task", None)
    if _start_pin is not None:
        _start_pin.cancel()
    # This session's agent binding leaves with it. On a shared runtime the pid
    # outlives the session, so the dead-pid eviction never fires for it; without
    # this, ``_BOUND_AGENTS`` would grow for every ephemeral session the runtime
    # hosts over its lifetime. A no-op when the session carried no stub token.
    _stub_token = getattr(self, "stub_session_token", "")
    if _stub_token:
        from kiro_crew.mcp_gateway.claim import forget_agent_binding

        forget_agent_binding(_stub_token)
        from kiro_crew.kas_registry_loopback import forget as _forget_loopback

        _forget_loopback(_stub_token)
    # Answers this session will never read again must not stay registered on a
    # runtime that outlives it. ``getattr``: a handle can be torn down before
    # (or without) ``__init__`` having run, and teardown must not raise then.
    held = [a for a, _gen, _text in getattr(self, "_steering_answers", ())]
    held += list(getattr(self, "_abandoned_steering", ()))
    if held:
        for _answer in held:
            self._runtime.forget_request(_answer)
        self._steering_answers = []
        self._abandoned_steering = []
    for _flag in list(getattr(self, "_steering_settled", {}).values()):
        if not _flag.done():
            _flag.set_result(False)
    # An elicitation nobody answered is cancelled on the wire before the
    # session goes: the engine is otherwise left holding its tool call open.
    if getattr(self, "_pending_elicitations", None):
        await self.cancel_pending_elicitations()
    try:
        ending = self._release_ending()
        if ending is not None:
            # Shielded, as ``AcpClient._discard_claude_settings_seed`` is: the
            # release waits for its entry to be written before it sends anything,
            # and a cancellation in that wait would leave the entry written and
            # the session still resident on the engine. As a task, the ending runs
            # to completion even when this awaiter is cancelled.
            await asyncio.shield(ending)
        else:
            await self._runtime.terminate_session(self._session_id)
    finally:
        if self.memory_mode != "persistent" or not getattr(self, "keep_transcript", False):
            # Off the loop, and drained: a cancelled destroy returns only once it is done.
            await drained_to_thread(self._cleanup_transcript)


def _release_ending(self: AcpSessionHandle) -> "asyncio.Future[None] | None":
    """The task that ends this session with a release, or ``None`` for the teardown.

    Only a persistent session whose opener set ``delete_delay_secs``, or whose
    owner set ``defer_record_delete`` (the delete is then due at once), on a
    runtime that can release, is released: an incognito or temporary session's
    record is deleted at once whatever the delay says. So is one in a process the
    sandbox launched, whose ``released-sessions/`` is masked: on Linux the mask is
    a writable stand-in that goes with the sandbox, so the entry would be lost and
    the record kept with nothing left to delete it. The task is made once per
    handle, so a second ``destroy()`` waits for the first one's ending instead of
    writing the entry again with a later due time.
    """
    ending: asyncio.Future[None] | None = getattr(self, "_release_task", None)
    if ending is not None:
        return ending
    delay = getattr(self, "delete_delay_secs", 0.0)
    if delay <= 0 and (
        getattr(self, "defer_record_delete", False) is not True
        or not released_sessions.sweeps(self._runtime.acp_backend)
    ):
        # A deferred delete only where this process's sweep will send it: the
        # sweep acts on the selected backend's entries alone.
        return None
    if self.memory_mode != "persistent" or not self._runtime.can_release():
        return None
    if sandbox_launch_mark.launched_in_sandbox():
        return None
    self._release_task = asyncio.ensure_future(self._release_for_later_delete(delay))
    return self._release_task


async def _release_for_later_delete(self: AcpSessionHandle, delay: float) -> None:
    """Free this session and leave its record for a later delete.

    The entry that schedules the delete (``released_sessions``) is written
    BEFORE the release is sent, so an exit in between leaves an entry the next
    sweep acts on rather than a record nothing deletes. When the entry cannot
    be stored, or the release fails and the session may still be resident, the
    session ends with the teardown as before. A failed release keeps its entry:
    the teardown is best-effort too, so a record it could not delete is still
    deleted by the sweep, and one it did delete is an id the engine answers
    success for. Raises nothing but a cancellation, because it runs as a task
    whose exception nothing else reads.
    """
    session_id = self._session_id
    try:
        try:
            await asyncio.to_thread(
                released_sessions.schedule,
                session_id,
                backend=self._runtime.acp_backend,
                delay_secs=delay,
            )
        except Exception:
            logger.warning(
                "destroy: could not schedule the delete of %s; deleting it now",
                session_id,
                exc_info=True,
            )
            await self._runtime.terminate_session(session_id)
            return
        if not await self._runtime.release_session(session_id):
            await self._runtime.terminate_session(session_id)
    finally:
        # The task itself is cancelled only when the loop shuts down; the session
        # still leaves the reader loop then, as the teardown's own ``finally``
        # guarantees.
        self._runtime.unregister_session(session_id)


def _cleanup_transcript(self: AcpSessionHandle) -> None:
    """Best-effort delete of this session's kiro-cli transcript files.

    A NO-OP on the KAS backend: this unlinks from kiro-cli's sessions dir and
    KAS keeps its own store, so nothing here matches. The ``keep_transcript``
    guard therefore protects nothing on KAS — that backend's session record is
    removed by the same verb that freed the session or, for a released session,
    by the later ``released_sessions`` sweep.

    A host whose teardown verb keeps the record names Crew's own delete in
    ``TeardownPolicy.delete_disposable_record``. On codex that is the thread's
    rollout under the ``CODEX_HOME`` the runtime's child ran with, so the delete
    gets the runtime's ``extra_env``. The rollout is deleted for an incognito or
    temporary session and for Crew's own background one-liner (``crew_background``,
    set by ``create_session`` with ``bg_runtime_start``), which nothing resumes.
    This is the path for those and for a subagent of an incognito or temporary chat
    on the shared runtime, none of which reach ``AcpProvider.cleanup_session``. A
    start that times out (the ``StartCollector``'s late teardown) or fails after
    ``session/new`` answered (``create_session``'s ``terminate_session`` arm) is
    torn down without it. Every other persistent session's rollout stays,
    because ``session/load`` replays it.
    """
    delete_record = _disposable_record_delete(self._runtime.acp_backend)
    if delete_record is not None:
        if self.memory_mode != "persistent" or getattr(self, "crew_background", False) is True:
            delete_record(self._session_id, getattr(self._runtime, "_extra_env", None))
        return
    self.cleanup_transcript_files(self._session_id)


def _disposable_record_delete(
    backend: object,
) -> Callable[[str, Mapping[str, str] | None], bool] | None:
    """The harness's ``delete_disposable_record`` for *backend*, else ``None``.

    ``None`` too for a backend with no harness, which keeps the kiro-cli sweep.
    Imported at call time: the harness package imports this layer.
    """
    from kiro_crew.acp.harness import harness_for

    if not isinstance(backend, str):
        return None
    try:
        return harness_for(backend).teardown.delete_disposable_record
    except ValueError:
        return None


def _teardown_deletes_record(backend: object) -> bool:
    """Whether *backend*'s teardown verb is the one that deletes the stored record.

    True on KAS, whose ``_kiro/session/delete`` removes the record from the
    engine's own store; nothing on disk that Crew could unlink holds it.
    """
    from kiro_crew.acp.harness import harness_for

    if not isinstance(backend, str):
        return False
    try:
        return harness_for(backend).teardown.method == METHOD_KAS_SESSION_DELETE
    except ValueError:
        return False


async def leave_record_to_sweep(runtime: Any, session_id: object) -> bool:
    """Schedule *session_id*'s record delete due now in ``released_sessions``.

    For a disposable session whose owning provider is about to kill *runtime*:
    on KAS the teardown verb deletes the record by scanning the engine's whole
    store, which can outlast the teardown timeout and is then cut off by the
    kill. Returns True once the entry is stored, so the provider can kill first.
    Where this process's sweep serves another main backend it would never send
    the entry (``released_sessions.swept_elsewhere``), so the delete is also sent
    here and the entry dropped once the engine answers it; a delete refused, cut
    off by its bound or cancelled leaves the entry, for the day that backend is
    selected again. False, with nothing written or sent, on a host whose teardown
    keeps the record, in a process the sandbox launched (``released-sessions/`` is
    masked there), or when the entry cannot be stored; the caller then sends the
    delete before the kill.
    """
    if not isinstance(session_id, str) or not session_id:
        return False
    backend = getattr(runtime, "acp_backend", None)
    if not _teardown_deletes_record(backend):
        return False
    from kiro_crew.kas_record_retirement import _schedule

    if not await drained_to_thread(functools.partial(_schedule, session_id, delay_secs=0.0)):
        return False
    # The entry is written first, so no interruption of this delete leaves the
    # record unnamed.
    if released_sessions.swept_elsewhere(str(backend)) and await runtime.delete_session_record(
        session_id
    ):
        await drained_to_thread(functools.partial(released_sessions.forget, session_id))
    return True


async def delete_native_record(runtime: Any, session_id: str) -> None:
    """Delete *session_id*'s native record from the store of the host it ran on.

    The body of ``AcpSessionProvider.cleanup_session``: a caller asks for it
    after the session is done, so the record goes whatever the memory mode.

    - A host whose verb keeps the record and that names Crew's own delete
      (``TeardownPolicy.delete_disposable_record``; codex's rollout) gets that
      delete, with the ``extra_env`` the runtime's child ran with.
    - KAS, where this process's sweep serves KAS (``released_sessions.sweeps``), gets
      its delete scheduled due now in ``released_sessions``, whose sweep removes the
      record, and a session this runtime still holds is closed. Otherwise (another
      main backend, a sandboxed process, an entry that cannot be stored) the delete
      is sent on this runtime, and one that fails is scheduled as before. An engine answers
      success for an id it does not hold, so a record the teardown already deleted
      costs one round trip.
    - Every other host keeps the kiro-cli transcript unlink.
    """
    if not session_id:
        return
    backend = getattr(runtime, "acp_backend", None)
    delete_record = _disposable_record_delete(backend)
    if delete_record is not None:
        await drained_to_thread(delete_record, session_id, getattr(runtime, "_extra_env", None))
        return
    if _teardown_deletes_record(backend):
        sandboxed = sandbox_launch_mark.launched_in_sandbox()
        if not sandboxed and released_sessions.sweeps(str(backend)):
            # The delete reads the engine's whole session store before it answers, so
            # on a large store it outlasts the teardown bound, and the caller is often
            # about to end this process. The entry goes first, so the record is never
            # left with nothing to delete it; the sweep sends the delete with a wait
            # long enough for it. A session this process still holds is closed. Only
            # where this process's sweep serves this backend: it acts on the selected
            # backend's entries alone.
            try:
                await drained_to_thread(
                    functools.partial(
                        released_sessions.schedule,
                        session_id,
                        backend=str(backend),
                        delay_secs=0.0,
                    )
                )
            except (OSError, ValueError):
                logger.warning(
                    "cleanup: could not schedule the delete of %s; deleting it now",
                    session_id,
                    exc_info=True,
                )
            else:
                if session_id in getattr(runtime, "_session_queues", {}) and runtime.can_release():
                    await runtime.release_session(session_id)
                return
        if await runtime.delete_session_record(session_id):
            return
        if sandboxed:
            # ``released-sessions/`` is masked in a sandboxed process: an entry
            # written there is lost with the sandbox (``_release_ending``).
            logger.warning("cleanup: could not delete the record of %s", session_id)
            return
        try:
            await drained_to_thread(
                functools.partial(
                    released_sessions.schedule, session_id, backend=str(backend), delay_secs=0.0
                )
            )
        except (OSError, ValueError):
            logger.warning(
                "cleanup: could not schedule the delete of %s", session_id, exc_info=True
            )
        return
    await drained_to_thread(cleanup_transcript_files, session_id)


def cleanup_transcript_files(sid: str) -> None:
    """Remove only the native transcript belonging to a completed session."""
    if not sid:
        return
    sessions_dir = kiro_sessions_dir().resolve()
    for suffix in (".json", ".jsonl"):
        target = (sessions_dir / f"{sid}{suffix}").resolve()
        # Guard against a crafted sessionId escaping the sessions dir.
        if target.parent != sessions_dir:
            logger.error("transcript cleanup: path traversal blocked for %s", target)
            return
        try:
            target.unlink(missing_ok=True)
        except OSError:
            logger.warning(
                "transcript cleanup: failed to delete transcript %s", target, exc_info=True
            )


async def _wait_for_response(
    self: AcpSessionHandle,
    req_id: int,
    timeout: float = 30.0,
    *,
    observe: Callable[[JsonRpcMessage], None] | None = None,
) -> JsonRpcMessage:
    """Drain queue until we get the response for req_id.

    Non-matching frames are NOT dropped: a command call (send_command /
    compact) can run concurrently with a live prompt turn, and both read this
    shared queue. Silently discarding
    non-matching frames here would steal the in-flight turn's text/tool
    frames (wedging its dispatch loop). Instead we buffer them and re-inject
    them in the finally so the turn's consumer still sees them (mirrors
    AcpClient.wait_for_compaction).

    ``observe`` is shown each frame buffered on the way; one that raises is
    logged and the wait goes on.
    """
    deadline = time.monotonic() + timeout
    buffered: list[JsonRpcMessage] = []
    hold_end: asyncio.Event | None = None
    self._awaited_responses.add(req_id)
    try:
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                msg = await asyncio.wait_for(self._queue.get(), timeout=min(remaining, 5.0))
            except asyncio.TimeoutError:
                continue
            if msg is None:
                # Runtime died: re-poison for the live turn / next consumer.
                self._queue.put_nowait(None)
                raise self._died("Runtime process died while waiting for response")
            if msg.is_response_for(req_id):
                if msg.error:
                    raise_answer_error(self, msg.error)
                return msg
            # Not our response — buffer (do not drop) for re-injection,
            # and advance the ingress sequence for EVERY buffered frame:
            # the TOCTOU guard in _dispatch_events snapshots it before the
            # oracle await and compares after, so frames consumed by this
            # concurrent waiter are still detected regardless of queue
            # depth at the time of the check. Responses count too — a
            # buffered response can be the prompt turn's own terminal
            # frame, and skipping it let the watchdog cancel a turn whose
            # completion was sitting in this buffer. A spurious bump only
            # defers one watchdog tick, so over-counting is fail-safe.
            self._ingress_seq += 1
            if not msg.fanout_no_owner:
                # A frame routed to this session (a response, or a
                # notification that names it) is this session's own
                # progress, so the guard may move the tool-idle clock for
                # it. A co-tenant's fanned-out frame only voids one tick.
                self._own_ingress_seq += 1
            if msg is self._agent_turn_start:
                # The turn opened for it waits until this wait has put it back
                # (``stream_unsolicited``), instead of reading an empty queue.
                hold_end = self._agent_turn_hold_end = asyncio.Event()
            if observe is not None:
                try:
                    observe(msg)
                except Exception:
                    logger.debug("a frame observer failed while awaiting a response", exc_info=True)
            buffered.append(msg)
        raise AcpTimeoutError(f"Timeout waiting for response to request {req_id}")
    finally:
        self._awaited_responses.discard(req_id)
        for _m in buffered:
            self._queue.put_nowait(_m)
        if not self._awaited_responses:
            # Frames that arrived after this response, while it was awaited, were
            # shown to no agent-turn hook; look at them again now nothing waits (a
            # no-op on a queue that reads no agent-started turn).
            self._rearm_agent_turn()
        if hold_end is not None:
            hold_end.set()
