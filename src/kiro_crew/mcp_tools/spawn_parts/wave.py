"""The batch spawn: ``spawn_sub_agents`` and the deferred step that waits for its members.

``spawn_sub_agents`` validates a batch and hands the dispatch loop a
:class:`_SubAgentsStep`, which submits one member per step, polls the children, holds for
the parent's slot (:class:`_ResumeHold`) and builds the reply, so a large batch never holds
the shared MCP worker. The audit owner and the per-entry refusal bound it records live here
too.

This module is an owner of :mod:`kiro_crew.mcp_tools.spawn`, which serves every name here
and stays the import path and the patch seam: a patch through it reaches this module too
(:mod:`kiro_crew._facade_mirror`). It never imports the facade.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from collections.abc import Callable, Mapping
from typing import Any

from kiro_crew import mcp_core
from kiro_crew.constants import LEAKED_TOOL_CALL_NOTE, NO_TOOL_CALLS_NOTE, UNVERIFIED_MODEL_NOTE
from kiro_crew.context_management import COMPLETION_KEEP_DEFAULT_CHARS
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mcp_caller import heartbeat_fields
from kiro_crew.mcp_shared import DEFERRED_STEP_WORKERS, DeferredTool
from kiro_crew.mcp_tools.spawn_parts.listing import _queued_why, stopped_run_note
from kiro_crew.platform import redact_via_context as redact
from kiro_crew.subagent_read_collected import post_mark_collected
from kiro_crew.validation import (  # noqa: F401 -- MAX_MEDIUM_STRING: the facade serves it
    MAX_LONG_STRING,
    MAX_MEDIUM_STRING,
    MAX_RESPONSE_LEN,
    MAX_SHORT_STRING,
    SPAWN_SUB_AGENTS_SCHEMA,
    sanitize_string,
    validate_tool_args,
)

# A parked batch retains one refusal per entry, each bounded to this many
# characters: room for the 60-char task prefix, an ``agent_not_found`` refusal
# carrying its full bounded roster (``_MAX_AVAILABLE_IN_ERROR`` names) and the
# ``(+N more, call spawn_list)`` pointer, which the model needs to correct itself.
_SA_ERROR_MAX_CHARS = 800

# The facade's logger, by name: every module of the spawn family must bind
# ``logger`` to the same object (kiro_crew._facade_mirror checks it).
logger = logging.getLogger("kiro_crew.mcp_tools.spawn")


# Owner recorded on an audit record when the resolver named no session. An empty
# owner is ambiguous by construction: a resolver whose every identity source
# failed and a spawn with genuinely no owning session both produce ``""``, and
# nothing downstream can recover which one it was. This marker names the failed
# resolution where it happens, so the audit trail says "the owner was lost"
# rather than naming no session at all.
#
# Same ``unresolved:<pid>`` wire format the computer-use shim already writes
# (``mcp_computer.UNRESOLVED_SESSION_PREFIX``), so one audit-reader vocabulary
# covers both producers. Deliberately NOT trustworthy attribution -- the prefix
# says it is not, so a reader cannot mistake a pid for a session identity.
_OWNER_UNRESOLVED_PREFIX = "unresolved:"


_ALSO_TOLD = "\n\n[Every sub-agent of this batch was also told]\n"


def member_text(own: str, shared: str) -> str:
    """What one sub-agent of a call is asked: its *own* part, then the call's *shared* brief.

    Its own part comes first because every place that names a run by the start of its task
    would otherwise show the same words for each sibling.
    """
    if not shared.strip():
        return own
    return f"{own.rstrip()}{_ALSO_TOLD}{shared.strip()}"


def own_words(text: str) -> str:
    """The own part of a :func:`member_text`, by which a tool's reply names that sub-agent."""
    return text.partition(_ALSO_TOLD)[0]


def _audit_owner(parent_session: str) -> str:
    """The owner to record on an audit record for *parent_session*.

    A resolved key is recorded verbatim. An empty one becomes the unresolved
    marker for THIS process, read at call time so a forked child cannot report
    its parent's pid.

    Audit-only. The spawn REQUEST keeps the empty owner, because
    ``parent_session_key`` addresses per-slot frame delivery and a synthetic key
    there would route frames at a slot that does not exist.
    """
    if parent_session:
        return parent_session
    return f"{_OWNER_UNRESOLVED_PREFIX}{os.getpid()}"


def _held_by_a_deferral(record: Mapping[str, Any]) -> bool:
    """A queued, not-started member the gate DEFERRED (not one waiting for a slot).

    Read off the row's OWN deferral sentence (``reason_detail``), which the
    gateway sends only while that deferral is in force. ``reason`` is the
    parent's wait label, last writer wins, so a sibling's deferral would
    relabel a member that only waits behind the cap.
    """
    return (
        record.get("queued") is True
        and record.get("resuming") is not True
        and bool(str(record.get("reason_detail") or "").strip())
    )


def _carried_in_reply(
    blocks: list[str], block_of: Mapping[str, int], *, max_len: int = MAX_RESPONSE_LEN
) -> list[str]:
    """The members whose whole result block the answered reply still carries.

    The reply is *blocks* joined by blank lines, and the dispatcher answers with
    ``sanitize_response`` of it, which cuts the TAIL off a reply over *max_len*
    (``MAX_RESPONSE_LEN``, the cut ``build_tool_response`` applies). A member
    whose block ends past the cut never reaches the parent, so it is left for its
    ordinary completion. Each member is judged by where its block ends
    (*block_of*: member -> index), never by its text, since two members can
    return identical text. Omitted members are counted and logged once.
    """
    from kiro_crew.mcp_reply_limit import length

    ends: list[int] = []
    end = -2
    for block in blocks:
        end += 2 + length(sanitize_string(block))
        ends.append(end)
    if not ends or ends[-1] <= max_len:
        return sorted(block_of)  # nothing is cut
    carried = sorted(aid for aid, i in block_of.items() if ends[i] <= max_len)
    omitted = len(block_of) - len(carried)
    if omitted:
        # The facade's logger: no owner of ``mcp_tools.spawn`` binds its own.
        logging.getLogger("kiro_crew.mcp_tools.spawn").warning(
            "spawn_sub_agents: the reply is cut at %d chars; %d result(s) past the cut "
            "are delivered as ordinary completions",
            max_len,
            omitted,
        )
    return carried


#: The release route's retryable answer (the gateway's ``TASK_STORE_UNAVAILABLE_CODE``);
#: spelled here so this MCP-side module does not import the gateway's admission package.
_TASK_STORE_UNAVAILABLE_CODE = "task_store_unavailable"

#: Server-side hold per resume-poll request (seconds); under the client GET
#: timeout so a held request never reads as a hang.
RESUME_HOLD_SECS = 8.0

#: Step-pool threads that may sit in a held status read at once. A held read keeps
#: its thread until the member ends or ``POLL_INTERVAL`` passes, and one pool serves
#: every parked call of the process (on a pooled backend, every session), so half of
#: it stays free for the steps that do not wait. A wave that finds none free reads
#: without holding and is stepped again on the interval.
_HELD_READS = threading.BoundedSemaphore(DEFERRED_STEP_WORKERS // 2)


class _ResumeHold:
    """Wait, one probe at a time, for the subagent parent's slot to be granted back.

    Only a ``subagent:<id>`` parent has a lane slot to wait for; a chat-turn
    parent is done at once. The gateway answers ``known=False`` for a run it
    does not hold (finished, other incarnation), which also releases the hold.
    Split into probes so the deferred ``spawn_sub_agents`` can take one per
    step: each probe is one server-held request of at most ``RESUME_HOLD_SECS``,
    never the whole wait. The deadline passing with the slot still not granted
    yields a note for the tool result.
    """

    def __init__(self, parent_session: str, deadline: float) -> None:
        self.parent_id = ""
        if parent_session.startswith("subagent:"):
            self.parent_id = parent_session[len("subagent:") :]
        self.deadline = deadline
        self.held = False
        # The release is sent once, and again only after an answer that says
        # acceptance is unknown, the request was never sent, or the task store
        # could not complete it.
        self.released = False
        # A release that still owes the gateway a send: until a final answer
        # lands, a failed probe must not end the hold and drop it (see probe).
        self.release_pending = False

    def release_deferred(self, ids: set[str]) -> None:
        """Tell the gateway to stop awaiting *ids*, the members settled as deferral-held.

        Without this, a deferred member would hold the parent's resume until it
        ends. Sent once before the first probe. A transport failure (sent or
        not) or retryable store outage sends it again on the next probe; every
        final answer, a refusal included, is sent only once.
        """
        if self.released or not self.parent_id or not ids:
            return
        self.release_pending = True
        try:
            res = mcp_core._post(
                f"/api/spawn/{self.parent_id}/release-deferred",
                {"ids": sorted(ids)},
                timeout=10,
                session_key=f"subagent:{self.parent_id}",
            )
        except Exception:
            return  # transport: try again on the next probe
        # A refused connection proves nothing reached the gateway
        # (_retry_refused), so the release is still owed: resend it.
        if isinstance(res, dict) and res.get("refused"):
            return
        if isinstance(res, dict) and (
            res.get("transport_error")
            or res.get("not_sent")
            or res.get("retry")
            or res.get("code") == _TASK_STORE_UNAVAILABLE_CODE
        ):
            return
        self.released = True
        self.release_pending = False

    def probe(self) -> tuple[bool, dict[str, Any] | None]:
        """``(done, note)``: ``done`` False means ask again; ``note`` is the
        result note when the deadline passed with the slot still not granted."""
        if not self.parent_id:
            return True, None
        remaining = self.deadline - mcp_core.time.monotonic()
        if remaining <= 0:
            if not self.held:
                # The deadline was already spent on the children (still_running
                # is reported for them); nothing about the slot was observed.
                return True, None
            return True, {
                "status": "resume_pending",
                "parent": self.parent_id,
                "note": (
                    "The children finished but this run's execution slot was not granted "
                    "back before the wait deadline; it re-enters through admission by "
                    "capacity."
                ),
            }
        hold = max(0.0, min(RESUME_HOLD_SECS, remaining))
        try:
            st = mcp_core._get(f"/api/spawn/{self.parent_id}/resume?wait_secs={hold:.1f}")
        except Exception:
            # Unless a deferred release is still owed: advancing to collection
            # would drop it for good, so hold another step and resend first.
            if self.release_pending:
                return False, None
            return True, None  # a gateway that cannot answer is not a reason to hold
        if not isinstance(st, dict) or st.get("error"):
            if self.release_pending:
                return False, None
            return True, None
        if st.get("known") is not True or st.get("granted") is not False:
            return True, None
        # ``granted`` False with the hold consumed: the pump has not reached
        # this parent yet; ask again (the request itself was the wait).
        self.held = True
        return False, None


def spawn_sub_agents(name: str, args: dict[str, Any]) -> "str | DeferredTool":
    """Spawn the agents, then wait for them without holding the MCP worker.

    Submission, polling the children, the parent's slot grant and collection
    are :class:`_SubAgentsStep` phases the dispatch loop times. Each submission
    posts one member, so a large batch never holds the shared worker for its
    cumulative submission time (see ``mcp_shared.DeferredTool``).
    """
    raw = mcp_core.current_call_raw_args() or (args if isinstance(args, dict) else {})
    # Same rule as spawn_run: an unset include_memory follows agent.subagent_memory.
    memory_default = not isinstance(raw.get("include_memory"), bool)
    args = validate_tool_args(args, SPAWN_SUB_AGENTS_SCHEMA)
    agents_input = args.get("agents")
    if not agents_input or not isinstance(agents_input, list):
        return "Error: 'agents' array is required"
    cwd = args.get("cwd") or ""
    silent = args.get("silent") is True
    # Context scope: batch-wide, absent ⇒ true (same rule as spawn_run).
    sa_groups = {
        k: False
        for k in ("include_memory", "include_lessons", "include_project")
        if args.get(k, True) is False
    }
    if memory_default:
        # Rides with the context flags into every member's body (``api_spawn``).
        sa_groups["memory_default"] = True
    parent_session = mcp_core._resolve_session_key()

    def _redact_sa(text: str) -> str:
        return redact(text)

    def _inline_result(result_path: str, raw: str) -> str:
        """A finished child's retained output as this reply carries it.

        Redacted, and past ``COMPLETION_KEEP_DEFAULT_CHARS`` replaced by the same
        summary plus disk path that ``spawn_run`` gives, so a large transcript
        does not fill the caller's context window. One rule for a child that
        completed and one that ended in error. The path is the gateway's, from
        the status read: this process runs on the resolved data home, so a path
        built here would not carry the configured ``KIROCREW_HOME`` spelling.
        """
        result_text = _redact_sa(raw)
        if result_path and len(result_text) > COMPLETION_KEEP_DEFAULT_CHARS:
            result_text = mcp_core.summarize_result(result_text, result_path)
        return result_text

    # Validate individual agent entries (schema guarantees dict entries)
    shared_brief = args.get("shared_brief") or ""
    refused: dict[int, str] = {}
    for i, entry in enumerate(agents_input):
        p = entry.get("prompt", "")
        if not isinstance(p, str):
            return "Error: each agents[] member's 'prompt' must be a string"
        if p.strip():
            p = entry["prompt"] = member_text(p, shared_brief)
        if len(p) > MAX_LONG_STRING:
            # A brief takes spawn_run's bound. Past it this member alone is refused,
            # in the validator's words, and never posted: a cut one loses its end.
            refused[i] = (
                f"agents[{i}].prompt{' with shared_brief' if shared_brief else ''}: "
                f"exceeds max length {MAX_LONG_STRING} "
                f"(got {len(p)}, trim {len(p) - MAX_LONG_STRING} chars)"
            )
        a = entry.get("agent_or_mode") or ""
        if not isinstance(a, str):
            # A non-string here is unbounded by the length clamp below and
            # would be retained by the parked step until submission.
            return "Error: each agents[] member's 'agent_or_mode' must be a string"
        if len(a) > MAX_SHORT_STRING:
            entry["agent_or_mode"] = a[:MAX_SHORT_STRING]

    # The parked step retains its members until each is submitted, so it keeps
    # only the two bounded fields it reads; any other key a caller sent is
    # dropped here, as the blocking tool ignored it.
    pending = [
        {"prompt": entry["prompt"], "agent_or_mode": entry.get("agent_or_mode") or ""}
        for i, entry in enumerate(agents_input)
        if i not in refused and entry.get("prompt", "").strip()
    ]
    if refused and not pending:
        # No member is left to spawn, so the call itself is the refusal.
        return "Error: " + "\n".join(refused.values())

    # One-line allowed-only audit, mirroring spawn_run: a one-task call is only
    # visible here now that the solo gate is gone, so log it to keep the
    # one-task rate measurable without reviving the removed gate.
    if len(pending) == 1:
        mcp_core.sel().log_api_access(
            caller="internal",
            operation="spawn.solo",
            outcome="allowed",
            source="spawn_sub_agents",
            resources=parent_session or "",
        )

    mcp_core.sel().log_tool_invocation(
        session_key=_audit_owner(parent_session),
        source="mcp_core",
        tool_name="spawn_sub_agents",
        outcome="attempt",
        metadata={"agent_count": len(agents_input)},
    )

    try:
        max_wait = float(os.environ.get("KIROCREW_SPAWN_SUB_AGENTS_MAX_WAIT", "7200"))
    except (TypeError, ValueError):
        max_wait = 7200.0
    max_wait = max(60.0, min(7200.0, max_wait))  # clamp: 1 min .. 2 hours
    mcp_servers = None  # call-wide MCP servers: the runtime fabric's field only
    if runtime_fabric_on():
        mcp_servers = args.get("mcp_servers")
    return _SubAgentsStep(
        sa_ids=[],
        # The refused members did not start; the reply lists them with the others.
        sa_errors=list(refused.values()),
        parent_session=parent_session,
        max_wait=max_wait,
        inline_result=_inline_result,
        agents_input=pending,
        sa_groups=sa_groups,
        cwd=cwd,
        call_id=uuid.uuid4().hex[:12],
        silent=silent,
        mcp_servers=mcp_servers,
    )


class _SubAgentsStep(DeferredTool):
    """Submit the batch, then poll, hold and collect without owning the worker.

    One submission step posts one member. Later steps wait for the children, probe
    the parent's slot (``hold``) and build the final reply (``collect``); a phase
    that finishes hands over to the next in the same step, so the reply is not held
    for a dispatch-loop tick between them.
    """

    #: Longest one pass waits on the gateway for the children, and the seconds
    #: between passes when it could not wait there: the member has no live run to
    #: wait on (queued, or its read failed), no held read was free, or the gateway
    #: answered without holding.
    POLL_INTERVAL = 2.0
    #: Seconds between session keepalives, in every phase. Pinging
    #: ``/api/session-keepalive`` keeps the gateway's ``is_responsive()`` from
    #: flagging this session as stale and SIGTERMing the ACP subprocess
    #: mid-wait, which would abort the very sub-agents being waited on. It is
    #: also this call's heartbeat (:meth:`_heartbeat`).
    KEEPALIVE_SECS = 30.0
    #: Bound on one keepalive POST: it shares the step's thread with a
    #: submission or a poll, so a gateway that stops answering costs one short
    #: wait, and the next beat retries.
    KEEPALIVE_TIMEOUT_SECS = 5.0

    def __init__(
        self,
        *,
        sa_ids: list[str],
        sa_errors: list[str],
        parent_session: str,
        max_wait: float,
        inline_result: Callable[[str, str], str],
        agents_input: list[dict[str, Any]] | None = None,
        sa_groups: dict[str, bool] | None = None,
        cwd: str = "",
        call_id: str = "",
        silent: bool = False,
        mcp_servers: list[str] | None = None,
    ) -> None:
        self.agents_input = agents_input or []
        # Call-wide, forwarded with every member; the gateway's note on what each
        # child was not given is printed once in the reply.
        self.mcp_servers = mcp_servers
        self.mcp_notes: list[str] = []
        # The agent budget's forecast line, asked on the wave's first request only.
        self.forecast = ""
        self.sa_groups = sa_groups or {}
        self.cwd = cwd
        self.silent = silent
        # One id for this call, sent with every member POST: the gateway anchors
        # the call to the turn attempt its first member named, so a member posted
        # after that turn was cut never records the attempt that holds the
        # parent's permit next. Not ``batch_id``, which carries wave semantics.
        self.call_id = call_id
        self._submit_index = 0
        self.sa_ids = sa_ids
        self.sa_errors = sa_errors
        # Members whose POST failed in transport: the gateway may have accepted
        # them, so they are neither ids nor plain refusals, and a retry could
        # run them twice. Bounded like ``sa_errors``.
        self.sa_unknown: list[str] = []
        self.parent_session = parent_session
        self.max_wait = max_wait
        self._inline_result = inline_result
        now = mcp_core.time.monotonic()
        self.deadline = now + max_wait
        self.next_ping = now + self.KEEPALIVE_SECS  # first keepalive after one interval
        self.next_due = now
        self.wait_settled: set[str] = set()
        # The part of ``wait_settled`` settled because a gate deferral holds it;
        # the hold releases these from the parent's wait (``release_deferred``).
        self.deferral_settled: set[str] = set()
        self.phase = "submit" if agents_input is not None else "poll"
        self.hold = _ResumeHold(parent_session, self.deadline)
        self.resume_note: dict[str, Any] | None = None
        # Members whose whole result block the collect step's reply carries
        # (``_carried_in_reply``), and the same ids once ``on_settled`` accepted
        # that reply. Only ``on_answered`` marks them delivered, after the frame
        # holding them was written.
        self._carried_ids: list[str] = []
        self._answered_ids: list[str] = []
        # Per-child tallies the collect step computes for this call's own SEL
        # row (``outcome`` and ``metadata``), written at settle. ``None`` until a
        # collect ran: a batch the gateway refused outright settles from the
        # submit phase with an error text and gets no outcome row, as the
        # blocking tool returned before writing one.
        self._counts: dict[str, int] | None = None

    #: What a ``subagent:`` caller is told instead of a promise of completion events.
    _NO_EVENTS_NOTE = (
        "[Subagent completion event] messages will not reach this caller; "
        "read a listed run with spawn_status for its result."
    )

    def _events_reach(self) -> bool:
        """False for a ``subagent:`` parent, which its children's completions reach by
        the bell only (``spawn._completion_ends_in_bell``; this module may not import it)."""
        return not self.parent_session.startswith("subagent:")

    def due_at(self) -> float:
        return self.next_due

    def abandon(self) -> str | None:
        """This wait cannot be continued -- the serving process is exiting,
        the parked table is full, or the step pool could not start -- and the
        loop will never step it again. The children were already spawned and
        keep running, so "retry the call" would run them twice: answer with
        their ids instead, worded without naming a cause this step cannot
        see. Nothing is marked collected, so each child's completion event
        still arrives (none reaches a ``subagent:`` parent, which is told to use
        ``spawn_status``). With no child accepted yet AND no member whose POST
        failed in transport (acceptance unknown) -- turned away before its
        first member was submitted, or every member plainly refused -- nothing
        runs, so the whole call may safely be retried: ``None`` keeps the
        loop's retryable refusal. A member of unknown acceptance is reported
        as such, since resubmitting it could run it twice."""
        if not self.sa_ids and not self.sa_unknown:
            return None
        self.phase = "abandoned"
        sa_results = [
            json.dumps(
                {
                    "status": "still_running",
                    "task_ids": list(self.sa_ids),
                    "query": "spawn_status/spawn_list",
                    "note": (
                        "This wait could not be continued; these sub-agents were already "
                        "spawned, were NOT cancelled and keep running. Do not "
                        "spawn them again. "
                        + (
                            "Their [Subagent completion event] messages still "
                            "arrive; poll spawn_list or spawn_status for progress."
                            if self._events_reach()
                            else self._NO_EVENTS_NOTE
                        )
                    ),
                }
            )
        ]
        remaining = len(self.agents_input) - self._submit_index
        if remaining:
            sa_results.append(
                json.dumps(
                    {
                        "status": "not_submitted",
                        "count": remaining,
                        "note": (
                            f"{remaining} batch member(s) were NOT submitted or spawned. "
                            "Only these unsubmitted members may be submitted again."
                        ),
                    }
                )
            )
        self._append_unsettled(sa_results)
        if self.mcp_notes:
            sa_results.append(json.dumps({"status": "mcp_servers", "notes": self.mcp_notes}))
        return "\n\n".join(sa_results)

    def _append_unsettled(self, sa_results: list[str]) -> None:
        """The members of unknown acceptance, then the plain refusals."""
        if self.sa_unknown:
            sa_results.append(
                json.dumps(
                    {
                        "status": "unknown_acceptance",
                        "count": len(self.sa_unknown),
                        "members": self.sa_unknown,
                        "note": (
                            "These members' spawn requests failed in transport, so the "
                            "gateway may or may not have accepted them. Do not resubmit "
                            "them blindly; check spawn_list first."
                        ),
                    }
                )
            )
        if self.sa_errors:
            sa_results.append(json.dumps({"status": "spawn_errors", "errors": self.sa_errors}))

    def _submit_one(self) -> str | None:
        if self._submit_index < len(self.agents_input):
            entry = self.agents_input[self._submit_index]
            prompt = entry["prompt"].strip()
            body = {
                "task": prompt,
                "agent": entry.get("agent_or_mode") or "",
                "parent_session": self.parent_session,
                **self.sa_groups,
            }
            if self.cwd:
                body["cwd"] = self.cwd
            if self.call_id:
                body["call_id"] = self.call_id
            if self.silent:
                body["silent"] = True
            if self.mcp_servers is not None:
                body["mcp_servers"] = self.mcp_servers
            # The agent budget's forecast: the runtime fabric's only, asked once a wave.
            first = self._submit_index == 0 and len(self.agents_input) > 1
            if first and runtime_fabric_on():
                body["forecast_n"] = len(self.agents_input)
                data = mcp_core._post("/api/spawn", body)
                from kiro_crew import budget_report  # noqa: PLC0415 -- on only

                self.forecast = budget_report.forecast_line(data.get("forecast"))
            else:
                data = mcp_core._post("/api/spawn", body)
            self._submit_index += 1
            named = redact(own_words(prompt))[:60]
            if data.get("transport_error"):
                line = f"{named}: {redact(str(data.get('error', '')))}"
                # Never in ``sa_errors`` too: that list reads as "did not start".
                self.sa_unknown.append(line[:_SA_ERROR_MAX_CHARS])
            elif data.get("error"):
                self.sa_errors.append(f"{named}: {redact(data['error'])}"[:_SA_ERROR_MAX_CHARS])
            elif data.get("id"):
                self.sa_ids.append(data["id"])
                note = data.get("mcp_note")
                if isinstance(note, str) and note and note not in self.mcp_notes:
                    self.mcp_notes.append(note[:400])
            else:
                self.sa_errors.append(f"{named}: spawn returned no agent id")
        now = mcp_core.time.monotonic()
        self.next_due = now
        if self._submit_index < len(self.agents_input):
            return None
        if not self.sa_ids and self.sa_unknown:
            # No confirmed start, yet some may run: ``spawn_run``'s wording.
            refused = "".join(f"  - {e}\n" for e in self.sa_errors)
            return (
                (f"Error spawning sub-agents:\n{refused}" if refused else "")
                + f"Error: acceptance status is unknown for {len(self.sa_unknown)} "
                + "sub-agent(s):\n"
                + "".join(f"  - {e}\n" for e in self.sa_unknown)
                + "The gateway may have accepted these before the response failed. Do not "
                "retry automatically. Check spawn_list"
                # A ``subagent:`` parent gets no completion event (``spawn_run`` too).
                + (
                    " and wait for completion events"
                    if self.parent_session and not self.parent_session.startswith("subagent:")
                    else " and read a listed run with spawn_status"
                )
                + " before spawning them again."
            )
        if not self.sa_ids and self.sa_errors:
            return "Error spawning sub-agents:\n" + "\n".join(f"  - {e}" for e in self.sa_errors)
        if not self.sa_ids:
            return "Error: no valid agent entries found in 'agents' array"
        # Submission time is not part of the children's blocking wait budget.
        self.deadline = now + self.max_wait
        self.next_ping = now + self.KEEPALIVE_SECS
        self.hold = _ResumeHold(self.parent_session, self.deadline)
        self.phase = "poll"
        # Every member is posted: a parked, polling step retains no prompts.
        self.agents_input = []
        self._submit_index = 0
        return None

    def _heartbeat(self) -> None:
        """Send this call's heartbeat when one is due, whatever the phase.

        While polling it names the members still waited on, so the call's
        silence timer runs from their own activity, not from this poll. While
        the batch is submitted or the parent waits for its slot back it names
        none, and the beat itself is the activity: a long submission or a long
        hold is this call working, and the hold has its own deadline.
        """
        now = mcp_core.time.monotonic()
        if now < self.next_ping:
            return
        self.next_ping = now + self.KEEPALIVE_SECS
        waited_on = (
            [a for a in self.sa_ids if a not in self.wait_settled] if self.phase == "poll" else []
        )
        try:
            mcp_core._post(
                "/api/session-keepalive",
                {**heartbeat_fields(self.phase), "subagent_ids": waited_on},
                timeout=self.KEEPALIVE_TIMEOUT_SECS,
            )
        except Exception:
            pass  # keepalive is best-effort

    def step(self) -> str | None:
        self._heartbeat()
        if self.phase == "submit":
            return self._submit_one()
        if self.phase == "poll":
            self._poll_once()
            if self.phase == "poll":
                return None
        if self.phase == "hold":
            # Hold the result until the PARENT holds its execution slot again. A
            # subagent parent blocked here yielded its lane slot
            # (waiting_children); its last child ending wakes it in the store,
            # but the slot comes back through admission's pump by capacity.
            # Handing the result over before the grant would let the parent run
            # on without a slot. Event-driven: each request is held server-side
            # until the grant or its bound, so a grant is seen at once. Bounded
            # by the same deadline; on expiry the results are still returned,
            # with the pending resume named.
            self.hold.release_deferred(self.deferral_settled)
            done, self.resume_note = self.hold.probe()
            self.next_due = mcp_core.time.monotonic()
            if not done and self.hold.release_pending:
                # The probe failed at once rather than holding server-side;
                # pace the release resend instead of spinning until deadline.
                self.next_due += min(1.0, max(0.0, self.deadline - self.next_due))
            if not done:
                return None
            self.phase = "collect"
        return self._collect()

    def _read_member(self, aid: str, hold_until: float) -> dict[str, Any]:
        """One member's status, held by the gateway until the member ends or
        *hold_until* passes; read at once when there is no time left to hold."""
        wait = hold_until - mcp_core.time.monotonic()
        if wait <= 0:
            return mcp_core._get(f"/api/spawn/{aid}")
        # The hold is the gateway's, so the answer keeps a plain read's margin.
        return mcp_core._get(f"/api/spawn/{aid}?wait_secs={wait:.2f}", timeout=10 + wait)

    def _poll_once(self) -> None:
        now = mcp_core.time.monotonic()
        if now >= self.deadline:
            self.phase = "hold"
            return
        # Settled for this wait, and not polled again: done, or held by a gate
        # DEFERRAL -- that can wait far longer than this call should hold the
        # parent's turn, and its completion event arrives on its own later. A
        # member queued only behind the concurrency cap is NOT settled: it
        # drains with the wave itself, and the tool's contract is to return its
        # result. An error settles only THIS pass (an agent that never sets
        # done=True would otherwise spin the loop until max_wait), since it can
        # be one failed poll of a member that is still running.
        #
        # The members are read in order and each read is held by the gateway
        # until that member ends, so the pass returns the moment the last one
        # does. One budget of POLL_INTERVAL covers the whole pass: a step never
        # keeps its pool thread longer, and the next pass is due when it is spent.
        held = _HELD_READS.acquire(blocking=False)
        hold_until = min(now + self.POLL_INTERVAL, self.deadline) if held else now
        all_settled = True
        try:
            for aid in [a for a in self.sa_ids if a not in self.wait_settled]:
                sa_st = self._read_member(aid, hold_until)
                if sa_st.get("done"):
                    self.wait_settled.add(aid)
                elif _held_by_a_deferral(sa_st):
                    self.wait_settled.add(aid)
                    self.deferral_settled.add(aid)
                elif not sa_st.get("error"):
                    all_settled = False
                    break
        finally:
            if held:
                _HELD_READS.release()
        if all_settled:
            self.phase = "hold"
            self.next_due = mcp_core.time.monotonic()
            return
        self.next_due = now + self.POLL_INTERVAL

    #: What ``sanitize_response`` puts where it cuts a reply.
    _CUT_MARK = "\n…[response truncated]"

    @classmethod
    def _fit_reply(
        cls,
        results: list[str],
        records: list[str],
        block_of: Mapping[str, int],
        *,
        max_len: "int | None" = None,
    ) -> tuple[str, list[str]]:
        """The reply text and the members it carries, with every closing record whole.

        ``sanitize_response`` cuts the TAIL off a reply over *max_len*, where the
        call's own *records* follow the member *results*, and the records reach the
        caller nowhere else. So over the cap the cut is made in the results, with the
        same mark, and the records follow it whole within *max_len*. Records that
        alone do not fit leave the reply to a later cut: the transport's keeps the
        first *max_len*, so members are judged against that, while an engine that takes
        less may show only the two ends, so none is carried. On the class: a module-level name
        would need an entry in the ``mcp_tools.spawn`` facade manifest. Without *max_len*
        the cut is what the calling engine takes (``mcp_reply_limit``); below the
        transport's it is always made here, so a member counted as carried is.
        """
        from kiro_crew.mcp_reply_limit import length, limited, reply_limit

        max_len = reply_limit() if max_len is None else max_len
        blocks = results + records
        whole = "\n\n".join(blocks)
        if (records or limited()) and length(sanitize_string(whole)) > max_len:
            tail = "\n\n" + sanitize_string("\n\n".join(records)) if records else ""
            budget = max_len - len(cls._CUT_MARK) - length(tail)
            if budget > 0:
                head = sanitize_string("\n\n".join(results))
                carried = _carried_in_reply(results, block_of, max_len=budget)
                kept = head[:budget]
                while length(kept) > budget:
                    kept = kept[: len(kept) - (length(kept) - budget + 1) // 2]
                return kept + cls._CUT_MARK + tail, carried
            if limited():
                return whole, []
        return whole, _carried_in_reply(blocks, block_of, max_len=max_len)

    def _collect(self) -> str:
        # Collect results
        sa_results: list[str] = []
        # Settled member (done, or ended in error) -> index of its block in
        # ``sa_results``; judged against the reply's cut in ``_carried_in_reply``.
        _block_of: dict[str, int] = {}
        # Children the wait ended on, with the state each was last seen in. The
        # wait expiring is a fact about THIS call, not about them: they keep their
        # own execution budget, are never cancelled here, and are not marked
        # collected, so the caller is told how to keep following them
        # rather than told they failed.
        _unsettled: dict[str, str] = {}
        # Members accepted and still not started when the wait ended (gate-deferred,
        # or waiting for a slot), with the reason they wait. Each is reported ONCE,
        # in the ``queued`` record below, and never as an error: a caller that sees
        # an error for accepted work dispatches it again, and then it runs twice.
        never_started: dict[str, str] = {}
        completed = still_running = errored = stopped = 0
        for aid in self.sa_ids:
            sa_st = mcp_core._get(f"/api/spawn/{aid}")
            sa_name = redact(sa_st.get("agent", ""))
            label = sa_name if sa_name else aid
            if not sa_st.get("done") and sa_st.get("queued") is True:
                still_running += 1
                if sa_st.get("resuming") is True:
                    # It ran before and waits to go on: running work, not unstarted.
                    _unsettled[aid] = "waiting_to_resume"
                else:
                    never_started[aid] = _queued_why(sa_st)
                continue
            if not sa_st.get("done"):
                still_running += 1
                if sa_st.get("error"):
                    # The gateway sends ``error`` only on a finished row, so this is a
                    # read that failed (a timeout, a 404, a 503) and says nothing about
                    # the child, which may still be running. Reported as an error, the
                    # caller would move on and its completion would land in a busy turn.
                    _unsettled[aid] = "unread"
                elif sa_st.get("awaiting_approval"):
                    _unsettled[aid] = "waiting_permission"
                else:
                    _unsettled[aid] = "running"
                continue
            if sa_st.get("error"):
                errored += 1
                # ``error`` is why the run ended badly, sent next to the output the
                # run retained (a timed-out run keeps its partial work). This call
                # marks the child collected, so its completion event is not injected
                # either: the reply is where that output reaches the caller.
                record: dict[str, Any] = {
                    "agent": label,
                    "id": aid,
                    "status": "error",
                    "error": redact(sa_st["error"]),
                    "text": self._inline_result(
                        sa_st.get("result_path", ""), sa_st.get("result", "")
                    ),
                }
            else:
                was_stopped = sa_st.get("stopped") is True
                if was_stopped:
                    stopped += 1
                else:
                    completed += 1
                result_text = self._inline_result(
                    sa_st.get("result_path", ""), sa_st.get("result", "")
                )
                record = {
                    "agent": label,
                    "id": aid,
                    "status": "completed",
                    "text": result_text,
                }
                if was_stopped:
                    # A stop leaves ``error`` unset, so it lands here. This call marks the
                    # child collected, so the completion event that says it was stopped is
                    # not injected either: the record has to say it.
                    record["status"] = "stopped"
                    record["note"] = stopped_run_note(sa_st)
                # Exactly True: a status read that does not say (a run recovered
                # from disk, a stopped or failed run) attaches nothing.
                if sa_st.get("made_no_tool_calls") is True:
                    record["unverified"] = f"This agent {NO_TOOL_CALLS_NOTE}"
                if sa_st.get("leaked_tool_call") is True:
                    record["leaked_tool_call"] = f"This agent {LEAKED_TOOL_CALL_NOTE}"
                if sa_st.get("served_model_unverified") is True:
                    record["served_model_unverified"] = f"This agent {UNVERIFIED_MODEL_NOTE}"
                stale = sa_st.get("stale_turn_end")
                if isinstance(stale, str) and stale:
                    record["stale_turn_end"] = f"This agent {stale}"
                downgrade = sa_st.get("served_model_downgrade")
                if isinstance(downgrade, str) and downgrade:
                    record["served_model_downgrade"] = f"This agent ran on {downgrade}."
                withheld = sa_st.get("crew_tools_withheld")
                if isinstance(withheld, str) and withheld:
                    record["crew_tools_withheld"] = f"This agent {withheld}"
            guard_note = sa_st.get("guard_note")
            if isinstance(guard_note, str) and guard_note:
                record["guard_note"] = guard_note
            _block_of[aid] = len(sa_results)
            sa_results.append(json.dumps(record))
        # Every block from here on is a closing record, kept whole by ``_fit_reply``.
        member_blocks = len(sa_results)
        if _unsettled:
            # The wait can end before max_wait (a failed read settles its pass).
            waited = mcp_core.time.monotonic() - (self.deadline - self.max_wait)
            sa_results.append(
                json.dumps(
                    {
                        "status": "still_running",
                        "task_ids": list(_unsettled),
                        "states": _unsettled,
                        "waited_secs": int(min(self.max_wait, waited)),
                        "query": "spawn_status/spawn_list",
                        "note": (
                            "The blocking wait ended; these sub-agents were NOT cancelled and "
                            "keep running on their own budget. "
                            + (
                                "Their [Subagent completion event] messages still arrive; "
                                "poll spawn_list or spawn_status for progress."
                                if self._events_reach()
                                else self._NO_EVENTS_NOTE
                            )
                        ),
                    }
                )
            )
        # Members still queued and not started (collected above). They have no run
        # yet, so without this record the reason -- the one fact that says what to
        # change -- would stay in the gateway log.
        if never_started:
            sa_results.append(
                json.dumps(
                    {
                        "status": "queued",
                        "agents": never_started,
                        "note": (
                            "Queued, not started: accepted, and waiting for the reason given. "
                            + (
                                "They start on their own once it clears and their [Subagent "
                                "completion event] messages arrive as usual; nothing was "
                                "cancelled. Do not spawn them again."
                                if self._events_reach()
                                else "They start on their own once it clears; nothing was "
                                "cancelled. Do not spawn them again. " + self._NO_EVENTS_NOTE
                            )
                        ),
                    }
                )
            )
        if self.forecast:
            sa_results.append(json.dumps({"status": "budget_forecast", "note": self.forecast}))
        if runtime_fabric_on() and self.mcp_notes:
            notes = list(dict.fromkeys(self.mcp_notes))
            sa_results.append(json.dumps({"status": "mcp_servers", "notes": notes}))
        if self.resume_note:
            sa_results.append(json.dumps(self.resume_note))
        self._append_unsettled(sa_results)
        results, records = sa_results[:member_blocks], sa_results[member_blocks:]
        reply, self._carried_ids = self._fit_reply(results, records, _block_of)
        if not self._events_reach() and len(self._carried_ids) < len(_block_of):
            # No completion event brings a result past the cut to a ``subagent:``
            # parent, so the reply names those members. The cut is judged with room
            # held for a record naming every member, then made at that same budget.
            note = "These results did not fit in this reply. " + self._NO_EVENTS_NOTE

            def past(ids: list[str]) -> str:
                record = {"status": "past_the_cut", "task_ids": ids, "query": "spawn_status"}
                return json.dumps({**record, "note": note})

            from kiro_crew.mcp_reply_limit import reply_limit

            widest = past(sorted(_block_of))
            _, carried = self._fit_reply(results, records + [widest], _block_of)
            named = past(sorted(set(_block_of) - set(carried)))
            reply, self._carried_ids = self._fit_reply(
                results,
                records + [named],
                _block_of,
                max_len=reply_limit() - len(widest) + len(named),
            )
        self._counts = {
            "completed": completed,
            "still_running": still_running,
            "errored": errored,
            "stopped": stopped,
        }
        return reply

    def on_settled(self, text: str) -> None:
        # Only the driver's accepted-result commit writes this tool's own row and
        # hands the carried members to ``on_answered``: a cancelled collection or
        # an abandon reply has delivered no child output. The generic
        # ``call_tool_with_logging`` row is _AuditedDeferred's; this one carries
        # the per-child tallies and the ``partial`` outcome, as the blocking
        # tool's did.
        if self.phase == "abandoned":
            return
        if self._carried_ids:
            self._answered_ids, self._carried_ids = self._carried_ids, []
        counts, self._counts = self._counts, None
        if counts is not None:
            mcp_core.sel().log_tool_invocation(
                session_key=_audit_owner(self.parent_session),
                source="mcp_core",
                tool_name="spawn_sub_agents",
                outcome=(
                    "completed"
                    if not (counts["still_running"] or counts["errored"] or counts["stopped"])
                    else "partial"
                ),
                metadata={"spawned": len(self.sa_ids), **counts},
            )

    def on_answered(self, written: bool) -> None:
        # The reply that carries these members is now in the parent's pipe, so
        # their completion events must not play as a second turn. Marked only
        # then: a torn write, a cancel or a crash before the write marks nothing,
        # and each member is delivered as an ordinary completion -- a duplicate at
        # worst, never a loss. A pooled backend's whole write is ``on_relayed``.
        ids, self._answered_ids = self._answered_ids, []
        if not written or not ids or not self.parent_session:
            return
        self._mark_collected(ids)

    def on_relayed(self, text: str) -> None:
        # A pooled backend's whole write reached the MCP broker, not kiro-cli. The
        # mark says so (``relayed_ids`` and the digest of the text written, never
        # ``written``): the gateway holds it under the spawning attempt and confirms
        # it only when that attempt landed and kiro-cli reported, in the parent's
        # session, a completed call with the same text. The text names each child
        # by its run id, so no other call's reply has that digest.
        ids, self._answered_ids = self._answered_ids, []
        if not ids or not self.parent_session:
            return
        post_mark_collected(ids, self.parent_session, tool="spawn_sub_agents", relayed=text)

    def _mark_collected(self, ids: list[str]) -> None:
        """Tell the gateway these children's results were returned inline.

        A missed mark leaves each child's completion event enabled, so the
        parent gets the same result a second time as an extra turn. A transport
        failure (a read timeout on a loaded gateway, a reset connection) leaves
        the outcome unknown, so it is sent again: the gateway leaves a child it
        already reported to the parent out of the collected set, so a repeat of
        a mark that did land changes nothing. A definite refusal is not retried: the same request would be
        refused again. This runs from :meth:`on_answered`, after the frame
        carrying the reply was written: a mark for a reply that never reached
        the parent would drop the result.
        """
        # One sender for both the blocking tool and a full ``spawn_status`` read.
        post_mark_collected(ids, self.parent_session, tool="spawn_sub_agents")
