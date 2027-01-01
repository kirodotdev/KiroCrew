"""The sessions this runtime holds and how each one leaves.

Init frames staged before a session id is known, the start-stall MCP diagnostics, turn-active
marks, and terminate, evict, release, record delete and unregister.

Each function here whose first parameter is ``self`` is an ``AcpRuntime`` method: the class
binds it by name, so it reads and writes the runtime's own state on the instance, and a patch
of the method on the class or on an instance reaches every caller.

Instance fields written: ``_announced_children``, ``_announced_overflow``,
``_mcp_consent_hooks``, ``_mcp_sign_in_ended_hooks``, ``_mcp_sign_in_offers``,
``_pending_init_notifications``,
``_prompt_request_ids``, ``_routed_requests``, ``_session_activity_at``, ``_session_cwds``,
``_session_harness_states``, ``_session_inits_in_flight``, ``_session_mcp_reports``,
``_session_queues``,
``_subagent_owner``, ``_subagent_roster_overflow``, ``_subagent_sessions``,
``_turn_active_sessions``, ``_workflow_step_nodes``.

Instance fields read: ``_agent_capabilities``, ``_dead``, ``_mcp_reports``, ``_process``,
``_record_keeping_sessions``, ``_start_collectors``.

The chat turn gate scope also reads the runtime's backend and its chat turn lock,
through the runtime it holds rather than through a self parameter.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew import kas_registry_loopback
from kiro_crew.acp import kas_mcp_apps as _kas_mcp_apps
from kiro_crew.acp.kas_hung_start import session_answered
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.runtime_start import _split_init_frames
from kiro_crew.acp.session_frame_queue import set_parked
from kiro_crew.acp.session_handle import AcpRequestTimeout
from kiro_crew.acp.types import (
    MCP_ROSTER_COMPLETE_NOTE,
    METHOD_KAS_SESSION_DELETE,
    METHOD_MCP_OAUTH_REQUEST,
    METHOD_MCP_SERVER_INIT_FAILURE,
    METHOD_MCP_SERVER_INITIALIZED,
    METHOD_SESSION_CLOSE,
    JsonRpcMessage,
)
from kiro_crew.bot_chat_ending_fence import note_start_teardown
from kiro_crew.edition_locks import runtime_fabric_on

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

#: The runtime's logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.runtime")


# Caps for the MCP progress line attached to a session-start timeout: a
# 70-server agent must not turn one error into a multi-kilobyte string, and
# neither a server's own error text nor its NAME is trusted for length. Both are
# config-derived, and an installed app supplies its own server names.
_MCP_PROGRESS_NAME_CAP = 8
_MCP_PROGRESS_ERROR_CAP = 120
_MCP_PROGRESS_NAME_LEN_CAP = 64

#: Pattern an RPC error ``message`` or ``data`` field matches when the host reports
#: that it does not hold the requested session.  Matching is case-insensitive.
#: Only this answer marks the session as positively absent; any other RPC error
#: (including ``"Internal error"`` with unrelated detail) does NOT confirm closure.
#:
#: Each host words it differently (recorded in
#: ``test/fixtures/acp_frames/<harness>/session-evict-live.jsonl``):
#:   - kiro-cli: ``data: "Session not found"``
#:   - KAS: ``message: "Session '<sid>' not found"``
#:   - codex-acp: ``message: "Session <sid> not found"`` (up to 2.3.0:
#:     ``data: {"details": "Session <sid> not found"}``)
_RPC_SESSION_ABSENT_RE = re.compile(
    r"\bsession(?:\s+(?:'[^']*'|\"[^\"]*\"|[\w.:-]+))?\s+not found\b",
    re.IGNORECASE,
)


def _rpc_error_is_session_absent(rpc_error: object) -> bool:
    """True when *rpc_error* positively identifies the session as absent on the host.

    Only returns True for recognised ``session not found`` answers.  An internal
    error, a timeout or any unclassified failure returns False so the caller
    retains a retry handle rather than silently dropping it.
    """
    if not isinstance(rpc_error, dict):
        return False
    # Check both `message` and `data`; codex-acp up to 2.3.0 nests the text inside
    # a `data` dict.
    parts: list[str] = []
    for field in ("message", "data"):
        value = rpc_error.get(field)
        if isinstance(value, dict):
            parts.extend(str(v) for v in value.values() if isinstance(v, str))
        elif value:
            parts.append(str(value))
    return any(_RPC_SESSION_ABSENT_RE.search(part) for part in parts)


def _strip_unprintable(text: str) -> str:
    """Drop the control characters a whitespace collapse cannot reach.

    ``str.split`` removes whitespace controls (newline, tab, CR), but ESC and
    the other non-whitespace controls survive it, and a terminal rendering the
    gateway log interprets them -- an MCP server's failure text could forge or
    recolor terminal output. Spaces are printable, so a collapsed string keeps
    its word separation.
    """
    return "".join(ch for ch in text if ch.isprintable())


def _sanitize_progress_name(name: str) -> str:
    """Make one MCP server name safe to put in a log line and an exception.

    A name is config-derived, so an installed app chooses it. Four hazards, all
    closed here rather than at each use: an embedded newline would forge a line
    in the gateway log, a non-whitespace control (ESC) would inject terminal
    escapes into it, an unbounded name would defeat the count cap that keeps
    one error from becoming a wall of text, and a name carrying
    credential-shaped text would leak it into a sink the error message reaches.
    Whitespace collapse and the control strip run AFTER redaction so a
    redaction marker cannot reintroduce a break.
    """
    from kiro_crew.security import redact

    scrubbed = redact(name)
    return _strip_unprintable(" ".join(scrubbed.split()))[:_MCP_PROGRESS_NAME_LEN_CAP]


def _capped_names(names: list[str]) -> str:
    """Join names for an error line, truncating the tail to a countable summary.

    A pure formatter: names arrive already sanitized from the two points that
    admit them, so a composite like ``name (error)`` keeps its own error cap
    instead of being re-truncated to a name's length.
    """
    head = names[:_MCP_PROGRESS_NAME_CAP]
    rest = len(names) - len(head)
    joined = ", ".join(head)
    return f"{joined} (+{rest} more)" if rest > 0 else joined


def _queued_behind_note(ahead: list[tuple[str, float]]) -> str:
    """Describe the requests a timed-out session start was queued behind.

    ``ahead`` holds ``(method, seconds sent before this start)`` for each request
    in :data:`_ONE_AT_A_TIME_METHODS` that was outstanding when the start went out
    and was STILL unanswered at its deadline. An empty list says nothing.
    """
    if not ahead:
        return ""
    counts: dict[str, int] = {}
    for method, _age in ahead:
        counts[method] = counts.get(method, 0) + 1
    kinds = ", ".join(f"{n} {m}" for m, n in sorted(counts.items()))
    oldest = max(age for _m, age in ahead)
    return (
        f"queued behind {len(ahead)} earlier request(s) this agent process had not "
        f"answered by the deadline ({kinds}; oldest sent {oldest:.0f}s earlier), "
        "and it answers those one at a time"
    )


# Teardown must be snappy: a session is usually terminated on a hot path
# (background task done, subagent reaped). kiro-cli's terminate handler responds
# as soon as it enqueues the eviction (the actual shutdown runs in its actor
# loop), so a healthy runtime acks well under this bound; a slow/dead one must
# not turn teardown into a multi-second stall.
_TERMINATE_TIMEOUT = 5.0

#: The bound on a ``session/close``. KAS disposes the session's MCP servers before
#: it answers, and answers closes of one process in turn, so a wave of sessions
#: leaving at once queues: on a test host (KAS 0.66.117) one of 128
#: sequential closes took the whole 5 s, and 11 of 64 sub-agents closing together
#: did. A close that times out leaves its session unconfirmed for the runtime's
#: life (only a success reply clears it), so the bound is the queue's, not the
#: hot path's.
_CLOSE_TIMEOUT = 30.0


def _set_close_in_flight(runtime: Any, session_id: str, on: bool) -> None:
    """Mark (or clear) *session_id* as having a teardown request on the wire."""
    closing = getattr(runtime, "_closes_in_flight", None)
    if closing is None:
        closing = set()
        runtime._closes_in_flight = closing
    if on:
        closing.add(session_id)
    else:
        closing.discard(session_id)


def settled_unconfirmed_teardowns(runtime: Any) -> frozenset[str]:
    """The ids whose teardown ENDED without the host's answer.

    ``_unconfirmed_teardowns`` also lists a teardown whose request is still on the
    wire (it is listed before it is sent, so a cancellation cannot leave it
    unlisted). Such a session is on its way out, not a session the host may still
    hold, so a caller deciding whether a process can take more work reads this.
    """
    unconfirmed = getattr(runtime, "_unconfirmed_teardowns", None)
    if not isinstance(unconfirmed, (set, frozenset)) or not unconfirmed:
        return frozenset()
    closing = getattr(runtime, "_closes_in_flight", None) or ()
    return frozenset(unconfirmed) - frozenset(closing)


def _teardown_acknowledged(method: str, result: Any) -> bool:
    """Whether *result*, the answer to the teardown verb *method*, confirms it.

    KAS answers ``_kiro/session/delete`` with ``{"success": <bool>}`` and a
    ``false`` is a refusal or a missing record, not a delete, so only a literal
    ``true`` confirms it there. Every other host's verb is confirmed by any
    answer that is not a JSON-RPC error, as before.
    """
    if method != METHOD_KAS_SESSION_DELETE:
        return True
    return isinstance(result, dict) and result.get("success") is True


def _when_answered_late(
    exc: BaseException,
    what: str,
    then: Callable[[], None],
    method: str = "",
) -> None:
    """Run *then* if the request *exc* timed out on is answered with success later.

    ``_send_and_await`` keeps listening for a teardown verb it lists in
    ``_LATE_ANSWER_METHODS`` and hands the caller the request's future as
    ``late_answer``. Any other failure carries none. A late error answer, a late
    answer *method* does not count as confirmed (:func:`_teardown_acknowledged`)
    and the runtime's death run nothing, so the caller's unconfirmed state and
    retry stand.
    """
    late = getattr(exc, "late_answer", None)
    if late is None:
        return
    since = time.monotonic()

    def settle(answer: "asyncio.Future[Any]") -> None:
        if answer.cancelled() or answer.exception() is not None:
            return
        if not _teardown_acknowledged(method, answer.result()):
            logger.info("%s was answered late without confirming it", what)
            return
        logger.info(
            "%s answered %.1fs after the %gs wait ended",
            what,
            time.monotonic() - since,
            _TERMINATE_TIMEOUT,
        )
        then()

    late.add_done_callback(settle)


def session_activity_at(self: AcpRuntime, session_id: str) -> float | None:
    """Monotonic time of the last backend frame attributable to *session_id*.

    Counts only frames with an owner: a session-tagged frame, or a child's
    frame observed for the session that owns the child, even if dropped.
    An ownerless broadcast says nothing about which tenant is working,
    so it is not counted, and neither is a re-sent state frame
    (``session_frame_queue.is_resent_state``), which reaches idle sessions too.
    """
    return self._session_activity_at.get(session_id)


def unregister_session(self: AcpRuntime, session_id: str) -> None:
    """Unregister a session queue (called by AcpSessionHandle.destroy)."""
    if runtime_fabric_on():
        from kiro_crew.mcp_gateway.http_session import revoke_http_session  # noqa: PLC0415

        # Its HTTP grant for Kiro Crew's own MCP servers ends with it.
        revoke_http_session(self, session_id)
    self._session_queues.pop(session_id, None)
    self._session_cwds.pop(session_id, None)
    self._mcp_reports().pop(session_id, None)
    self._switched_model_record().pop(session_id, None)
    self._session_activity_at.pop(session_id, None)
    self._mcp_sign_in_ended_hooks.pop(session_id, None)
    self._mcp_consent_hooks.pop(session_id, None)
    self._mcp_sign_in_offers.pop(session_id, None)
    _kas_mcp_apps.forget_app_asks(self, session_id)
    # Its registry loopback record too: a load the host refused is evicted with
    # no handle to tear down, and the fresh session that replaces it on this
    # runtime must not find that record beside its own.
    kas_registry_loopback.forget(pid=self.pid, session_id=session_id)
    # Clean up any pending routed requests for this session
    stale = [k for k, v in self._routed_requests.items() if v == session_id]
    for k in stale:
        del self._routed_requests[k]
    # The departing session takes its subagent ownership with it: a later
    # session on this warm runtime must never inherit a stale child's
    # approvals (the announce set is re-learned from the next
    # subagent/list_update, which re-establishes ownership explicitly).
    self._turn_active_sessions.discard(session_id)
    # Children announced on this session leave with it, for the same reason.
    if self._announced_children:
        self._announced_children = {
            child: owner for child, owner in self._announced_children.items() if owner != session_id
        }
    # The workflow-step map is filled only with the runtime fabric on
    # (runtime_frame_accounting._note_workflow_step), so off it is not read.
    if runtime_fabric_on() and self._workflow_step_nodes:
        self._workflow_step_nodes = {
            step: key
            for step, key in self._workflow_step_nodes.items()
            if step in self._announced_children
        }
    if not self._announced_children:
        self._announced_overflow = 0
    if self._subagent_owner == session_id:
        self._subagent_owner = None
        self._subagent_sessions = set()
        # The overflow count describes the set that just went away, so it
        # travels with it: a stale non-zero value would keep auditing later
        # unknown-session denials as cap truncations on a runtime whose
        # roster is empty.
        self._subagent_roster_overflow = 0
        # Same boundary for the log: the departing roster's truncation
        # episode is over, so its residual repeat count is flushed and the
        # next owner's first truncation is loud again.
        self._end_roster_overflow_episode()
    logger.debug("Removed session %s", session_id)


def mark_turn_active(self: AcpRuntime, session_id: str, active: bool) -> None:
    """Record whether a session's prompt dispatch loop is consuming.

    Called by ``AcpSessionHandle.prompt()`` on entry and (in a finally)
    on every exit path. Child permission requests are routed only while
    the owner is marked active; otherwise they are answered fail-closed
    immediately, because nothing reads the queue until the next turn. The
    session's queue is parked between turns and read during one
    (``session_frame_queue``).
    """
    if active:
        self._turn_active_sessions.add(session_id)
    else:
        self._turn_active_sessions.discard(session_id)
    set_parked(self._session_queues.get(session_id), not active)
    if not active and runtime_fabric_on():
        from kiro_crew.acp import kas_unread_hooks_fabric

        kas_unread_hooks_fabric.answer_left(self, session_id)


def forget_routed_request(self: AcpRuntime, req_id: int) -> None:
    """Stop routing *req_id*: the engine ended that request without answering it.

    For a terminal the engine signals in band and never answers (kiro-cli's
    tool-interrupted marker: it waits for the next prompt). A late answer then
    falls to "Unmatched response id", and the session reads as owing nothing.
    """
    self._routed_requests.pop(req_id, None)
    self._prompt_request_ids.discard(req_id)


def session_prompt_unanswered(self: AcpRuntime, session_id: str) -> bool:
    """Whether the engine still owes *session_id* the answer to a prompt it was sent.

    The engine's own view of "this session's turn is still running". The reader
    pops a prompt's routed id when the engine's answer arrives, before the answer
    reaches the session queue, so this turns False at a real terminal whatever the
    consumer is still doing. A synthetic terminal (the cancel-unacked recovery, a
    tool stall, the turn ceiling, an abandoned consumer) gets no answer, so the id
    stays routed. It is keyed by the session id, so it does not depend on any
    handle's ``_cancelled`` / ``_turn_done`` flags and survives a handle swap.
    Death and ``unregister_session`` drop the ids with the session.
    """
    return any(
        self._routed_requests.get(req_id) == session_id for req_id in self._prompt_request_ids
    )


async def terminate_session(self: AcpRuntime, session_id: str) -> None:
    """Evict a session from kiro-cli (freeing its memory), then unregister locally.

    Sends the ``_kiro.dev/session/terminate`` request so the multiplexed
    kiro-cli process drops this session from its in-memory session map and
    shuts the session's agent down (reaping its MCP child processes). WITHOUT
    this, a finished session's transcript + context stay resident in the
    shared process for its entire lifetime — so RSS grows without bound as
    background tasks and subagents accumulate (the multiplexed design has no
    per-turn compaction, so per-session eviction is the only reclaim signal).

    This is co-tenant-safe: it targets exactly one ``sessionId`` and never
    touches the process, unlike ``kill()`` (which would take every sibling
    session down with it).

    Best-effort and bounded: teardown must never hang or raise. If the
    runtime is already dead the session's memory died with the process, so
    the round-trip is skipped. The local ``unregister_session`` ALWAYS runs
    (``finally``) so the reader loop stops routing to an abandoned queue even
    when the terminate request could not be delivered — including when the
    enclosing task is cancelled mid-await (``asyncio.CancelledError`` is a
    ``BaseException``, so it would otherwise slip past the ``except Exception``).

    The DELIVERY comes from the harness's own ``TeardownPolicy``, not from one
    shape applied to every host: a verb the host answers is a request bounded by
    ``_TERMINATE_TIMEOUT``, and a verb it does not answer is a notification. The
    distinction is invisible in the method name, and getting it wrong is expensive
    in the direction that looks like nothing is wrong — the eviction still happens,
    just a whole budget later, with a timeout logged against it.
    """
    from kiro_crew.acp.session_provider_shared import is_local_close_token

    if is_local_close_token(session_id):
        self._unconfirmed_teardowns.add(session_id)  # a local token: nothing to send
        return
    if session_id in getattr(self, "_record_keeping_sessions", ()):
        # A load that re-injects a LIVE conversation's projection: every failure arm
        # on that path ends the session through this method, and on KAS the
        # teardown verb removes the stored record -- the very conversation the
        # re-injection exists to keep. The eviction keeps the record instead.
        await self.evict_session(session_id)
        return
    try:
        if self._dead:
            # A dead transport says nothing about the child: a stdin-stall death
            # leaves it running, and a detached descendant can outlive the root.
            # The same rule as ``evict_session``: confirmed only when the process
            # exited and the whole tree is confirmed dead; otherwise the close
            # stays recorded as unconfirmed for ``teardown_confirmed``.
            _exited = _root_exited(self._process)
            if not (_exited and await _tree_confirmed_dead_now(self)):
                self._unconfirmed_teardowns.add(session_id)
        if not self._dead and self._process is not None:
            policy = self._harness.teardown
            unclaimed = session_id in self._unclaimed_new_sessions
            if policy.local_only and not unclaimed:
                return
            self._unconfirmed_teardowns.add(session_id)
            _set_close_in_flight(self, session_id, True)
            try:
                if runtime_fabric_on() and policy.method == METHOD_KAS_SESSION_DELETE:
                    from kiro_crew import kas_session_end_fabric  # noqa: PLC0415 -- on only

                    ended = await kas_session_end_fabric.end(self, session_id, _TERMINATE_TIMEOUT)
                    if ended is not None:
                        return
                if policy.notification:
                    # A verb the host does not answer. Awaiting a reply here would
                    # spend the whole teardown budget on every eviction and report
                    # it as a control-plane timeout, so the delivery follows what
                    # the harness declares rather than one shape for every host.
                    await self.send_notification(policy.method, {"sessionId": session_id})
                else:
                    answer = await self._send_and_await(
                        policy.method,
                        {"sessionId": session_id},
                        timeout=_TERMINATE_TIMEOUT,
                    )
                    if _teardown_acknowledged(policy.method, answer):
                        self._unconfirmed_teardowns.discard(session_id)
                    else:
                        logger.debug("the host did not confirm the teardown of %s", session_id)
            except Exception as exc:
                _when_answered_late(
                    exc,
                    f"the teardown of {session_id}",
                    lambda: self._unconfirmed_teardowns.discard(session_id),
                    policy.method,
                )
                logger.debug(
                    "session teardown failed for %s (runtime dead/slow); "
                    "proceeding with local unregister",
                    session_id,
                    exc_info=True,
                )
    finally:
        _set_close_in_flight(self, session_id, False)
        self._unclaimed_new_sessions.discard(session_id)
        self.unregister_session(session_id)
        # What the harness prepared for this session (``HarnessAdapter.end_session``).
        # A host without per-session state recorded nothing, so nothing is awaited.
        harness_state = self._session_harness_states.pop(session_id, None)
        if harness_state is not None:
            await self._harness.end_session(harness_state)
        note_start_teardown(self, session_id)


class _RecordKeepingScope:
    """The scope :func:`keep_record_on_teardown` opens; see it for the why.

    A class rather than a ``contextlib.contextmanager`` generator so the bound
    member keeps its own code object and qualname (the owner-binding contract the
    runtime's members are held to). Re-entrant for one id: the record is
    released when the outermost scope ends.
    """

    def __init__(self, runtime: AcpRuntime, session_id: str) -> None:
        self._runtime = runtime
        self._session_id = session_id
        self._already = False

    def __enter__(self) -> None:
        keeping = getattr(self._runtime, "_record_keeping_sessions", None)
        if keeping is None:
            keeping = set()
            self._runtime._record_keeping_sessions = keeping
        self._already = self._session_id in keeping
        keeping.add(self._session_id)

    def __exit__(self, *exc: Any) -> None:
        if not self._already:
            self._runtime._record_keeping_sessions.discard(self._session_id)


def keep_record_on_teardown(self: AcpRuntime, session_id: str) -> _RecordKeepingScope:
    """While the returned scope is open, a teardown of *session_id* through
    :func:`terminate_session` evicts instead of deleting its stored record.

    For the re-injection load (``acp/session_provider_mcp_reinject.py``): the
    load path ends the session on an activation refusal, a stale spec or a
    timed-out ``set_mode`` by calling :func:`terminate_session`, which on KAS is
    ``_kiro/session/delete``. Inside this scope that call is
    :func:`evict_session`, so a failed re-injection leaves the conversation
    where the next attempt -- or a plain resume -- can load it.
    """
    return _RecordKeepingScope(self, session_id)


def _root_exited(process: Any) -> bool:
    """Whether the root process is known to have exited: none is held, or it has a
    reaped return code. A process object that cannot say (no ``returncode``) is not
    known to have exited, so a close judged on it stays unconfirmed."""
    return process is None or getattr(process, "returncode", None) is not None


async def _tree_confirmed_dead_now(runtime: AcpRuntime) -> bool:
    """Whether *runtime*'s whole tree is confirmed dead, re-checking what its kill left.

    A kill that left survivors wrote ``_unreaped_pids``; once every one of them is
    gone (the orphan sweep reaped it, or it exited), the tree is confirmed dead from
    then on. With no PID recorded nothing new can be shown, and the verdict stands.
    """
    if getattr(runtime, "process_tree_confirmed_dead", False) is True:
        return True
    from kiro_crew.acp.session_provider_shared import windows_receipt_retired

    if windows_receipt_retired(getattr(runtime, "_windows_cleanup_receipt", None)):
        # The cleanup sweep drained the Windows tree the kill left pending.
        runtime._process_tree_confirmed_dead = True
        return True
    pids = tuple(getattr(runtime, "_unreaped_pids", ()) or ())
    if not pids:
        return False
    from kiro_crew.session_pid_tracking import _pid_gone_or_unmanaged

    if await asyncio.to_thread(lambda: all(_pid_gone_or_unmanaged(p) for p in pids)):
        runtime._process_tree_confirmed_dead = True
        runtime._unreaped_pids = ()
        return True
    return False


async def evict_session(self: AcpRuntime, session_id: str) -> bool:
    """Make the host drop a RESIDENT session while keeping its stored record.

    The standard ``session/close`` as a bounded request, then the local
    unregister. Distinct from :func:`terminate_session`, whose verb on KAS is
    ``_kiro/session/delete`` -- that frees the session AND removes the record a
    later ``session/load`` would restore. This one frees only the resident
    copy, which is the precondition for re-loading the same id with a changed
    projection: the engine takes a new ``_meta.kiro.customAgents`` batch on
    ``session/load`` only for a session it is not already holding
    (``test/fixtures/acp_frames/kas/mcp-live-apply-live.jsonl``).

    Best-effort on the wire for the reasons terminate is: a dead runtime took
    the resident copy with it, and a close the host refuses (an id it does not
    hold) is the state this call was reaching for. The local unregister always
    runs, so the reader loop stops routing to the departing queue even when the
    request could not be delivered.

    Returns ``True`` when ``session/close`` was acknowledged by the host, when
    the host rejects the id (it does not hold the session), or when the
    runtime's transport died AND the child process has actually exited
    (the resident copy is gone regardless).
    Returns ``False`` when the request timed out, failed with an unknown
    error, or when only the transport died while the child process is still
    running (stdin-stall death): the session may still be resident; callers
    that need a confirmed teardown should treat ``False`` as unconfirmed.
    """
    from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeDead as _AcpRuntimeDead
    from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeError as _AcpRuntimeError
    from kiro_crew.acp.session_provider_shared import is_local_close_token
    from kiro_crew.acp.transport_errors import AcpError as _AcpError

    if is_local_close_token(session_id):
        # A local tracking token names no session the host holds: never sent, and
        # never confirmed by the "not found" the host would answer.
        return False

    # When the transport is already dead, decide up-front whether the child has
    # actually exited.  A stdin-stall death marks ``_dead`` while the process is
    # still running; in that case the session may still be resident, so we start
    # unconfirmed and return False.  When the process has exited (or there is no
    # process object) AND the whole process tree is confirmed dead, the resident
    # copy is gone regardless of transport state, so we start confirmed and skip
    # the wire request.  Requiring process_tree_confirmed_dead prevents a
    # detached app-server descendant (one that survived the KAS parent's exit)
    # from being misreported as stopped.
    if self._dead:
        _proc = self._process
        _process_exited = _root_exited(_proc)
        if _process_exited and await _tree_confirmed_dead_now(self):
            confirmed = True
            logger.debug(
                "session/close for %s skipped: runtime is dead, process exited, "
                "and process tree confirmed dead; session is gone",
                session_id,
            )
        else:
            confirmed = False
            self._unconfirmed_teardowns.add(session_id)
            logger.debug(
                "session/close for %s skipped: transport is dead but process tree "
                "not fully confirmed dead (process_running=%s, tree_confirmed=%s); "
                "session may still be resident — retaining unconfirmed state",
                session_id,
                not _process_exited,
                self.process_tree_confirmed_dead,
            )
    else:
        confirmed = True
    try:
        if not self._dead and self._process is not None:
            self._unconfirmed_teardowns.add(session_id)
            _set_close_in_flight(self, session_id, True)
            confirmed = False  # Assume unconfirmed until the host responds.
            try:
                # With the runtime fabric off the close waits main's terminate bound.
                bound = _CLOSE_TIMEOUT
                if not runtime_fabric_on():
                    bound = min(bound, _TERMINATE_TIMEOUT)
                else:
                    from kiro_crew import kas_session_end_fabric  # noqa: PLC0415 -- on only

                    bound = kas_session_end_fabric.close_bound(self, session_id, bound)
                await self._send_and_await(
                    METHOD_SESSION_CLOSE, {"sessionId": session_id}, timeout=bound
                )
                self._unconfirmed_teardowns.discard(session_id)
                confirmed = True
            except _AcpError as exc:
                # Host answered with a JSON-RPC error.  It does not hold this id,
                # so the session is already freed — count as confirmed.
                if getattr(exc, "code", None) is not None:
                    logger.debug(
                        "session/close for %s rejected by host (code %s); session already freed",
                        session_id,
                        exc.code,
                    )
                    confirmed = True
                else:
                    logger.debug(
                        "session/close failed for %s (AcpError, no code); proceeding with local unregister",
                        session_id,
                        exc_info=True,
                    )
            except _AcpRuntimeDead:
                # Only confirm when the process has actually exited (returncode set
                # or no process object) AND the whole process tree is confirmed
                # dead.  A stdin-stall death marks the transport dead while the
                # child is still running; a detached app-server descendant may
                # survive even after the KAS parent exits.  In either case the
                # session may still be resident, so we return False and keep the
                # retry handle.
                _proc = self._process
                _process_exited = _root_exited(_proc)
                if _process_exited and await _tree_confirmed_dead_now(self):
                    logger.debug(
                        "session/close for %s: runtime died mid-request, process exited "
                        "and process tree confirmed dead; session is gone",
                        session_id,
                    )
                    confirmed = True
                else:
                    logger.debug(
                        "session/close for %s: runtime died mid-request but process tree "
                        "not fully confirmed dead (process_running=%s, tree_confirmed=%s); "
                        "session may still be resident — retaining unconfirmed state",
                        session_id,
                        not _process_exited,
                        self.process_tree_confirmed_dead,
                    )
            except _AcpRuntimeError as exc:
                # _runtime_rpc_exception raises AcpRuntimeError (not a subclass of
                # AcpError) when the host answers with a JSON-RPC error frame.
                # Only confirm when the rpc_error positively identifies the session
                # as absent: the host says "Session not found" (or equivalent).
                # An internal-error or other failure does NOT confirm: the session
                # may still be resident, so keep the unconfirmed record and return
                # False so callers retain a retry handle.
                if exc.rpc_error is not None and _rpc_error_is_session_absent(exc.rpc_error):
                    logger.debug(
                        "session/close for %s rejected by host (rpc_error: session absent); session already freed",
                        session_id,
                    )
                    self._unconfirmed_teardowns.discard(session_id)
                    confirmed = True
                else:
                    logger.debug(
                        "session/close failed for %s (AcpRuntimeError, rpc_error=%r); "
                        "retaining unconfirmed state — session may still be resident",
                        session_id,
                        exc.rpc_error,
                        exc_info=True,
                    )
            except Exception:
                logger.debug(
                    "session/close failed for %s (runtime dead/slow); proceeding with local unregister",
                    session_id,
                    exc_info=True,
                )
    finally:
        _set_close_in_flight(self, session_id, False)
        self.unregister_session(session_id)
        # What the harness prepared for this session (``HarnessAdapter.end_session``).
        # A host without per-session state recorded nothing, so nothing is awaited.
        harness_state = self._session_harness_states.pop(session_id, None)
        if harness_state is not None:
            await self._harness.end_session(harness_state)
        note_start_teardown(self, session_id)
    return confirmed


def can_release(self: AcpRuntime) -> bool:
    """Whether this process can free a session and keep its record on disk.

    The harness answers from this process's own ``initialize`` handshake,
    so an engine older than the verb answers no. Before the handshake there
    is nothing to ask, and the answer is no as well.
    """
    return self._harness.release(self._agent_capabilities) is not None


async def release_session(self: AcpRuntime, session_id: str) -> bool:
    """Free a session from the process and keep its persisted record.

    The counterpart of :func:`terminate_session` for a caller that will
    delete the record later, with :func:`delete_session_record`. It sends
    the harness's release verb, which reclaims the session's memory as the
    teardown does and leaves the record on disk. Unlike :func:`evict_session`,
    it sends nothing to a host whose handshake did not advertise the verb, and
    it says whether the host answered.

    Returns ``True`` once the host has answered. ``False`` means the session
    may still be resident: the host has no release verb, the runtime is
    dead, or the request failed. The caller then ends the session with
    :func:`terminate_session`, as it would have without a release. Like the
    teardown it never raises past a cancellation, and the local
    ``unregister_session`` always runs.
    """
    policy = self._harness.release(self._agent_capabilities)
    try:
        if policy is None or self._dead or self._process is None:
            return False
        try:
            if policy.notification:
                await self.send_notification(policy.method, {"sessionId": session_id})
            else:
                await self._send_and_await(
                    policy.method,
                    {"sessionId": session_id},
                    timeout=_TERMINATE_TIMEOUT,
                )
        except Exception:
            logger.debug(
                "session release failed for %s; the caller ends it with the teardown",
                session_id,
                exc_info=True,
            )
            return False
        return True
    finally:
        self.unregister_session(session_id)


async def delete_session_record(
    self: AcpRuntime, session_id: str, *, timeout: float = _TERMINATE_TIMEOUT
) -> bool:
    """Delete the persisted record of a session this process need not hold.

    Sends the harness's teardown verb for a session that was released
    earlier, possibly by another process that has since exited. On KAS that
    is ``_kiro/session/delete``, which finds the record by its id alone.
    Returns ``True`` only when the host confirmed the delete within *timeout*
    (on KAS, ``{"success": true}``), so the caller keeps the record's entry
    and tries again on any failure. A host whose teardown is a notification
    cannot confirm a delete, and answers ``False``.
    """
    policy = self._harness.teardown
    if self._dead or self._process is None or policy.notification:
        return False
    try:
        if runtime_fabric_on() and policy.method == METHOD_KAS_SESSION_DELETE:
            from kiro_crew import kas_session_end_fabric  # noqa: PLC0415 -- on only

            ended = await kas_session_end_fabric.end(self, session_id, timeout)
            if ended is not None:
                return ended
        answer = await self._send_and_await(
            policy.method,
            {"sessionId": session_id},
            timeout=timeout,
        )
    except Exception:
        logger.debug("deleting the record of %s failed", session_id, exc_info=True)
        return False
    if not _teardown_acknowledged(policy.method, answer):
        logger.debug("the host did not confirm deleting the record of %s", session_id)
        return False
    return True


def _session_teardown_method(self: AcpRuntime) -> str:
    """The verb that frees one session on this backend.

    kiro-cli's terminate evicts the session from the process and leaves the
    transcript on disk for the caller to deal with. KAS's delete does both at
    once; its evict-only half, ``session/close``, is a separate verb that
    :func:`release_session` and :func:`evict_session` send.

    That difference is invisible here but matters to the caller: on KAS the
    local ``AcpSessionHandle._cleanup_transcript`` is a NO-OP, because it
    unlinks from kiro-cli's sessions dir and KAS keeps its own store. So the
    ``keep_transcript`` guard does not protect anything on KAS — a KAS
    session's record is gone once this verb returns. A session meant to be
    continued is not ended with it: a shared subagent or chat leaves inside
    :func:`keep_record_on_teardown`, which sends ``session/close`` instead.
    """
    return self._harness.teardown.method


def _mcp_init_progress(self: AcpRuntime, expected: Any, *, queued_behind: bool = False) -> str:
    """Describe MCP registration progress for a session start that stalled.

    Reads the frames the reader loop already staged in
    ``_pending_init_notifications`` so a session-start timeout can name the
    servers that never reported, instead of reporting only the elapsed
    budget. Must run BEFORE ``_finish_session_init``, which drops that
    buffer once the last in-flight init closes.

    ``expected`` is the ``mcpServers`` array sent with the request. Its
    entries carry the roster names, and that is what makes the ABSENT
    servers nameable rather than only the present ones.

    The text says what that roster IS. On kiro-cli the array holds only the
    broker stubs Kiro Crew injects (``pooled_session_servers``); the agent
    spec's own servers are started by the backend and are not in it, and
    the backend's session-start steps after MCP init are not observable
    from here at all. A bare ``4/4 MCP server(s) reported`` therefore read
    as "all MCP is up, so MCP is the problem" -- a field report was
    triaged that way on the strength of the suffix alone -- when it only
    ever meant that the four injected servers had spoken. The count is
    now labelled ``session-injected``, and a complete roster is followed
    by what it does and does not cover, so a reader is not sent to chase
    MCP for a stall that is past it.

    Reports are runtime-wide rather than per-session: a request that never
    answered has no session id to match its frames against, so a concurrent
    init is called out in the text instead of being silently folded in. A
    start whose caller already gave up counts as one of those: its
    :class:`StartCollector` keeps its own frames, but while this init is open
    the same frames are staged here as well, and un-keyed by name they would
    otherwise be read as this attempt's progress and hide the servers that
    never reported.
    Likewise the staging deque is bounded, so on a very large fleet the
    reported count is a floor, not an exact tally.

    Each server is named by its LAST frame, as the session's own report keeps
    it (:class:`McpSessionReport`): ``failure`` then ``initialized`` is the
    normal shape of a server that needed authorization, so a server that came
    up is not named failed or awaiting authorization for what it said before.
    Frames of different sessions (a frame with no session id is a source of
    its own) are folded apart and the worst state wins.
    """
    roster = [
        _sanitize_progress_name(str(e.get("name") or ""))
        for e in (expected if isinstance(expected, list) else [])
        if isinstance(e, dict) and e.get("name")
    ]
    # The last frame wins within one session. Across sessions (another start's
    # frames share this deque) the worst state wins, so a server another
    # session brought up never hides a failure this start may own. A frame
    # with no session id is a source of its own.
    by_session: dict[tuple[str, str], tuple[str, str]] = {}
    for msg in self._pending_init_notifications:
        params = msg.params if isinstance(msg.params, dict) else {}
        name = _sanitize_progress_name(str(params.get("serverName") or params.get("name") or ""))
        if not name:
            continue
        key = (str(params.get("sessionId") or ""), name)
        if msg.is_method(METHOD_MCP_SERVER_INITIALIZED):
            by_session[key] = ("ready", "")
        elif msg.is_method(METHOD_MCP_SERVER_INIT_FAILURE):
            # A failed server's error text can carry connection strings or
            # tokens from its startup, so it takes the same scrub the
            # dashboard banner applies before it lands in an exception.
            from kiro_crew.security import redact

            err = redact(str(params.get("error") or ""))
            err = _strip_unprintable(" ".join(err.split()))[:_MCP_PROGRESS_ERROR_CAP]
            by_session[key] = ("failed", err)
        elif msg.is_method(METHOD_MCP_OAUTH_REQUEST):
            by_session[key] = ("auth", "")
    rank = {"ready": 1, "auth": 2, "failed": 3}
    state: dict[str, str] = {}
    failure_text: dict[str, str] = {}
    for (_sid, name), (kind, err) in by_session.items():
        held = rank.get(state.get(name, ""), 0)
        if rank[kind] > held or (rank[kind] == held and err and not failure_text.get(name)):
            state[name] = kind
            if err:
                failure_text[name] = err
            else:
                failure_text.pop(name, None)
    ready = [n for n, s in state.items() if s == "ready"]
    failed = [n for n, s in state.items() if s == "failed"]
    awaiting_auth = [n for n, s in state.items() if s == "auth"]

    reported = set(ready) | set(failed)
    # A start whose caller gave up is still in flight on the host: its collector
    # owns the unanswered request, and while this init is open the frames its
    # session sends land in the same deque (``_stage_init_frame``). This start's
    # own collector is registered only after this text is built.
    in_flight = self._session_inits_in_flight + len(self._start_collectors)
    parts: list[str] = []
    if roster:
        # Count only reports that belong to the roster. kiro-cli initializes
        # the agent spec's own servers as well as the session-injected ones,
        # so the staged frames are a SUPERSET of the roster and a raw
        # len(reported) can exceed the denominator -- "2/1 reported". The
        # out-of-roster servers still appear by name in the failed and
        # awaiting-authorization buckets, where naming them is the point.
        parts.append(
            f"{len(reported & set(roster))}/{len(roster)} session-injected "
            "MCP server(s) reported"
        )
        silent = [n for n in roster if n not in reported]
        if silent:
            parts.append(f"no report from {_capped_names(silent)}")
        elif not set(failed) & set(roster) and not queued_behind and in_flight <= 1:
            # Every roster member reported READY. A member that reported an
            # init failure counts as reported (so it is never chased as
            # silent) but is named under ``failed:`` below, and the stall
            # may be in it -- so the "not in those servers" verdict is
            # withheld then. It is withheld too when the start was sent
            # behind unanswered requests: the budget may have gone to those
            # before this start ran at all, which is not "later in startup".
            # And it is withheld while another start is in flight: the reports
            # may all be that start's, so they prove nothing about this one.
            parts.append(MCP_ROSTER_COMPLETE_NOTE)
    else:
        # No roster to attribute against: these reports belong to the agent
        # spec's own servers or to a concurrent start, so the count is not
        # labelled "session-injected" here.
        parts.append(f"{len(reported)} MCP server report(s), roster unknown")
    if failed:
        parts.append(
            "failed: "
            + _capped_names(
                [f"{n} ({failure_text[n]})" if n in failure_text else n for n in failed]
            )
        )
    if awaiting_auth:
        parts.append(f"awaiting authorization: {_capped_names(awaiting_auth)}")
    if in_flight > 1:
        parts.append(f"{in_flight} session inits in flight, so these reports are runtime-wide")
    return "; ".join(parts)


def _session_start_stalled(
    self: AcpRuntime, exc: AcpRequestTimeout, method: str, expected: Any
) -> AcpRequestTimeout:
    """Attach MCP progress to a session-start timeout before it reaches the user.

    Session start is the one request whose cost is dominated by work the
    runtime can observe, so the bare budget is the least useful half of the
    answer. Returns a replacement to raise rather than raising here, so the
    caller keeps the ``from exc`` chain.
    """
    queued = _queued_behind_note(getattr(exc, "queued_behind", None) or [])
    progress = "; ".join(
        part
        for part in (queued, self._mcp_init_progress(expected, queued_behind=bool(queued)))
        if part
    )
    logger.warning("%s stalled: %s", method, progress or "no MCP reports staged")
    # Tag the exception the caller will raise as a SESSION-START failure,
    # whichever of the two it is: both reach a self-driving caller as "the
    # cycle never got a session", and the tag is how that caller counts the
    # streak without reading the message text.
    exc.session_start_failed = True
    if not progress:
        return exc
    replacement = AcpRequestTimeout(f"{exc} ({progress})")
    replacement.session_start_failed = True
    return replacement


def _stage_init_frame(self: AcpRuntime, msg: JsonRpcMessage) -> None:
    """Hold one MCP-init frame until the session id that claims it is known.

    ``session/new`` can emit OAuth and MCP registration frames before its
    response, and the response is what gives ``create_session`` the id needed
    to register the queue. Registration frames matter beyond logging:
    ``drain_init()`` arms its idle shortcut on the first one, so dropping them
    here makes the session look report-less and pay the full no-report
    ceiling.

    Two holders, and a frame goes to both — the in-flight init scope's deque,
    which ``_mcp_init_progress`` also reads un-keyed, and every live
    :class:`StartCollector`, which owns a start whose id is still unknown.
    Neither can hand a frame to the other's session (both claim by the id in
    the frame, and two ``session/new`` answers never carry the same one), and
    both are bounded, so a frame nobody claims cannot accumulate.
    """
    if self._session_inits_in_flight:
        self._pending_init_notifications.append(msg)
    for collector in self._start_collectors.values():
        collector.stage_init_frame(msg)


def _open_mcp_report(self: AcpRuntime, session_id: str, servers: Any) -> McpSessionReport:
    """Begin and register the MCP report of a session about to get its queue.

    Called with no ``await`` between it and the queue's registration, so no
    frame can reach the session before its report exists, and nothing a frame
    reported can be wiped by a later reset. *servers* is the roster the session
    put on the wire, so the report reads as "of the N we sent, these reported".
    """
    report = McpSessionReport(folded_on_arrival=True)
    report.begin_session(servers)
    report.gateway_stub_names = _kas_mcp_apps.gateway_stub_names(servers)
    self._mcp_reports()[session_id] = report
    return report


def _mcp_reports(self: AcpRuntime) -> dict[str, McpSessionReport]:
    """The per-session MCP reports, created on first use.

    Read through this rather than the attribute for the reason
    ``_switched_model_record`` gives: a runtime built with ``object.__new__``
    never ran ``__init__``, and a start must not fail for want of an empty record.
    """
    reports: dict[str, McpSessionReport] | None = getattr(self, "_session_mcp_reports", None)
    if reports is None:
        reports = {}
        self._session_mcp_reports = reports
    return reports


def _fold_mcp_frame(self: AcpRuntime, session_id: Any, msg: JsonRpcMessage) -> None:
    """Fold one MCP registration frame into the report of the session it names.

    THE fold on the shared runtime (``McpSessionReport.fold_frame``): the reader
    loop calls it for every frame that carries a ``sessionId``, before routing
    it, and the two session-start paths call it for the frames staged while
    that id was unknown. Whoever takes the frame off the session's queue later
    (the start drain, the pre-turn drain, a turn, or nobody between turns) does
    not fold it again. A frame names its owner or is not folded: one with no
    ``sessionId`` is broadcast, and crediting it would give a session a
    co-tenant's server.

    Never raises: the reader serves every session on the runtime, and a frame is
    whatever the backend sent. One the report cannot read is left out of it.
    """
    report = self._mcp_reports().get(session_id) if isinstance(session_id, str) else None
    method = msg.method
    if report is None or msg.id is not None or not isinstance(method, str) or "mcp" not in method:
        return
    params = msg.params if isinstance(msg.params, dict) else {}
    if params.get("sessionId") != session_id:
        return
    try:
        report.fold_frame(msg)
    except Exception:  # noqa: BLE001 - an unreadable frame never stops the shared reader
        logger.debug("MCP report fold failed for session %s", session_id, exc_info=True)


def _finish_session_init(self: AcpRuntime, session_id: str) -> list[JsonRpcMessage]:
    """Take staged init frames for one session and close its init scope.

    *session_id* is empty for a request that failed."""
    if session_id:
        session_answered(self)
    matched, self._pending_init_notifications = _split_init_frames(
        self._pending_init_notifications, session_id
    )
    self._session_inits_in_flight -= 1
    if self._session_inits_in_flight == 0:
        # Anything unmatched belongs to a failed/abandoned init. Never let
        # it survive into the next session creation attempt.
        self._pending_init_notifications.clear()
    return matched
