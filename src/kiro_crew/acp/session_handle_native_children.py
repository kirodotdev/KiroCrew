"""Harness-native child sessions.

The KAS sub-agent roster and child chunks, the codex-acp announced-child roster, the
child-session bookkeeping, the resume refusal and the uncharged report (harness-parity
row H16).

Each function here whose first parameter is ``self`` is an ``AcpSessionHandle`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_announced_subagent_roster``, ``_kas_subagent_roster``,
``_legacy_subagent_tool_ids``, ``_native_child_overflow``, ``_native_child_redactors``,
``_native_child_sids``, ``_prompt_or_tool_seen``.

Instance fields read: ``_native_child_rows``, ``_native_child_turn``, ``_session_id``.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Protocol

from kiro_crew.acp import kas_wire
from kiro_crew.acp._dispatch import liveness_key, parse_text_chunk, redact_text
from kiro_crew.acp.codex_subagent_wire import UPDATE_SUBAGENT_SPAWNED, UPDATE_SUBAGENT_STATE
from kiro_crew.acp.types import (
    EVENT_SUBAGENT_ACTIVITY,
    EVENT_SUBAGENT_LIST,
    AcpEvent,
)
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.security import StreamRedactor
from kiro_crew.validation import MAX_ACP_SESSION_ID_LEN

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle


# Harness-native subtask boundary (RFC §14.8, SPEC-ADDENDUM §7, parity row H16).
#: Typed refusal prefix for a ``spawn_continue``-style resume that names a
#: native child session id: the child has no conversation, task row or
#: runtime of its own, so the only resumable identity is its parent's.
NATIVE_CHILD_NOT_RESUMABLE = "native_child_not_resumable"
#: ``HostBudget.snapshot()["uncharged"]`` key under which observed native
#: children are REPORTED — never charged (they live inside the parent's
#: already-charged runtime process).
NATIVE_CHILDREN_UNCHARGED_KIND = "native_children"
#: Bound on distinct native child ids remembered per turn. Ids are
#: backend-controlled bytes; past the cap they are counted in
#: ``native_child_overflow`` rather than stored, so a flooding harness cannot
#: grow gateway memory through this set. The same number bounds
#: ``AcpRuntime._subagent_sessions``: recognition there decides a child's
#: approvals, and a roster the handle counts in full but the runtime recognises
#: only part of would split one announced roster into two governance classes.
NATIVE_CHILD_ROSTER_CAP = 4096
#: Bound on each backend-authored display string STORED in a native-child
#: roster row (name, title, status). The row count cap bounds memory only when
#: every field is bounded too — 4096 rows of an unbounded title is unbounded.
#: Far above any real sub-agent name, so a clipped label means a hostile or
#: broken payload rather than a long one.
NATIVE_CHILD_LABEL_CAP = 512
#: The status types a native child's card stays open on. The dashboard's roster sync
#: closes a card on any other type, and a child's redactor is flushed on the same
#: test (:func:`closed_child_sid`), so the two cannot drift apart.
NATIVE_CHILD_RUNNING_STATUSES = ("working", "running", "pending", "queued", "in_progress", "")
#: :attr:`AcpEvent.auto_reject_reason`: why the handle auto-rejected a child's request.
AUTO_REJECT_STRANDED_BETWEEN_TURNS = "stranded_between_turns"
AUTO_REJECT_MISSING_SECURITY_CONTEXT = "missing_security_context"
#: The length a card shows of the task a KAS dispatch frame gave.
NATIVE_CHILD_TASK_CAP = 2000
#: How far past its display bound a KAS dispatch's shown string is kept on the row,
#: and an asker's name on its request. The card cuts each for display
#: (``dashboard.engine_subagent_cards.shown_cut``) and masks what that cut would
#: split, which it can only tell by reading past the cut: this is how far it reads,
#: the longest tail the stream redactor holds back for one credential. Kept as the
#: engine sent it, so this module scans nothing and a session whose cards never show
#: these strings pays for none of it.
NATIVE_CHILD_SHOWN_LOOKAHEAD = 4096


class NativeChildIds(Protocol):
    """The child-id store :func:`_note_native_child` admits into and
    :func:`native_child_resume_refusal` reads: an ``AcpSessionHandle``'s, or an
    ``AcpClient``'s on the claude backend (``client_native_children``)."""

    @property
    def _session_id(self) -> str | None: ...

    _native_child_sids: set[str]
    _native_child_overflow: int


def _bounded_label(value: object) -> str:
    """One backend-authored display string, bounded for STORAGE.

    Applied at the point a native-child roster row is written, because that is
    the only place the string is RETAINED: a per-row byte bound plus the row
    cap is what makes the roster's memory claim true, and a bound applied at a
    render site downstream would leave the store itself unbounded.
    """
    return str(value)[:NATIVE_CHILD_LABEL_CAP]


def _handle_kas_subagent(self: AcpSessionHandle, update: dict) -> list[AcpEvent] | None:
    """Route KAS PARENT sub-agent frames to EVENT_SUBAGENT_LIST.

    Returns a list of events when the frame is a PARENT sub-agent lifecycle
    frame (``kind:"agent-subtask"`` or ``pipeline``), or ``None`` when it is
    a child nested tool or an ordinary frame that should fall through to the
    shared parser (so caches populate and tool events render).
    """
    kiro = kas_wire.kiro_meta(update)
    if kiro is None:
        return None

    agent_subtask_id = kiro.get(kas_wire.FIELD_AGENT_SUBTASK_ID)
    pipeline = kiro.get(kas_wire.FIELD_PIPELINE)

    if not agent_subtask_id and not pipeline:
        return None

    # ANY frame carrying subtask lineage means the wave has started: a
    # spawned child can mutate state before its first activity frame is
    # observed, so the parent lifecycle frame itself closes the
    # registration-throttle window. Placed at the acceptance gate so the
    # pipeline arm, the parent arm and the child fall-through all close it.
    self._prompt_or_tool_seen = True

    # Pipeline frame: one entry per stage.
    if isinstance(pipeline, dict):
        stages = pipeline.get(kas_wire.FIELD_STAGES)
        if isinstance(stages, list):
            for stage in stages:
                if not isinstance(stage, dict):
                    continue
                s_id = stage.get(kas_wire.FIELD_AGENT_SUBTASK_ID)
                if not isinstance(s_id, str) or not s_id:
                    continue
                s_status = _bounded_label(stage.get("status") or "in_progress")
                s_name = _bounded_label(stage.get("name") or stage.get("role") or "")
                # Native-subtask residency seam (RFC §14.8): counted on
                # the parent, never charged — see native_child_sessions.
                # The set's admission answer also gates the display row, so
                # this dict cannot hold an id the count refused (over-long,
                # the parent's own, or past NATIVE_CHILD_ROSTER_CAP) and
                # cannot outgrow the cap within a turn.
                if not self._note_native_child(s_id):
                    continue
                self._kas_subagent_roster[s_id] = {
                    "sessionId": s_id,
                    "sessionName": s_name,
                    "agentName": s_name,
                    "initialQuery": s_name,
                    "status": {"type": s_status, "message": ""},
                }
        return _kas_roster_event(self)

    # Individual agent-subtask frame (kind == "agent-subtask") → PARENT.
    is_parent = kiro.get(kas_wire.FIELD_KIND) == kas_wire.KIND_AGENT_SUBTASK

    if is_parent:
        from kiro_crew.acp.kas_engine_child_grants import note_start_frame

        # Which sub-agent this call starts, for the gate's reading of who is above it.
        note_start_frame(self, update)
        subtask_id = str(agent_subtask_id)
        status = _bounded_label(update.get("status") or "in_progress")
        prior: dict[str, Any] = {}
        if runtime_fabric_on():
            # A dispatch's ``tool_call_update`` frames carry no title (0.66.117): keep the
            # one its ``tool_call`` gave, else this row loses the name every card reads.
            prior = self._kas_subagent_roster.get(subtask_id) or {}
        title = _bounded_label(update.get("title") or prior.get("sessionName") or "")
        name = title.replace("Sub-agent: ", "") if title.startswith("Sub-agent: ") else title
        # Native-subtask residency seam (RFC §14.8): counted on the
        # parent, never charged — see native_child_sessions. Same
        # admission answer gates the row as in the stage loop above; the
        # frame is still a PARENT sub-agent frame either way, so the list
        # event is emitted (returning None would re-render it as an
        # ordinary tool call).
        if self._note_native_child(subtask_id):
            self._kas_subagent_roster[subtask_id] = {
                "sessionId": subtask_id,
                "sessionName": title,
                "agentName": name,
                "initialQuery": title,
                "status": {"type": status, "message": ""},
                **{k: prior[k] for k in ("dispatch_call", "target", "prompt") if k in prior},
                **_dispatch_details(update, status),
            }
        return _kas_roster_event(self)

    # Child nested tool_call/tool_call_update (has agentSubtaskId but NOT
    # kind:"agent-subtask" or pipeline) → return None so the caller falls
    # through to parse_session_update (populates caches + renders tool
    # events). The caller prepends the activity prefix separately.
    return None


def _kas_roster_event(handle: AcpSessionHandle) -> list[AcpEvent]:
    """The KAS roster, after the text each subtask it settles still holds."""
    rows = list(handle._kas_subagent_roster.values())
    return flush_closed_child_text(handle, rows) + [
        AcpEvent(kind=EVENT_SUBAGENT_LIST, subagents=rows)
    ]


def _dispatch_details(update: dict, status: str) -> dict[str, str]:
    """What a KAS dispatch frame says beyond its title, for the roster row.

    ``dispatch_call`` is the frame's ``toolCallId``; ``target`` and ``prompt`` are the
    agent and the task the parent named
    (``rawInput.name`` / ``rawInput.prompt``); ``failure`` is the engine's reason on
    a ``failed`` frame (``rawOutput``, a string there). Each is kept only when the
    frame holds it as a string, and bounded for storage like every other row field.
    Nothing but a KAS engine turn's card reads them (``dashboard.engine_subagent_cards``).

    ``target``, ``prompt`` and ``failure`` are shown, each cut to its display bound by
    the card, never here: a cut made here would split a credential before anything
    could tell it was one. So each is kept as the engine sent it, to its display bound
    plus :data:`NATIVE_CHILD_SHOWN_LOOKAHEAD`, and nothing here scans it.
    ``dispatch_call`` is an id a request is matched by and is never shown, so it is
    kept as its liveness key: a cut would merge two long ids and miss the request.
    """
    details: dict[str, str] = {}
    call = update.get("toolCallId")
    if isinstance(call, str) and call:
        # The id the dispatch's own approval request names, so its card can show the task.
        details["dispatch_call"] = liveness_key(call)
    raw = update.get("rawInput")
    if isinstance(raw, dict):
        if isinstance(raw.get("name"), str) and raw["name"]:
            details["target"] = _kept_to_show(raw["name"], NATIVE_CHILD_LABEL_CAP)
        if isinstance(raw.get("prompt"), str) and raw["prompt"]:
            details["prompt"] = _kept_to_show(raw["prompt"], NATIVE_CHILD_TASK_CAP)
    reason = update.get("rawOutput")
    if status == "failed" and isinstance(reason, str) and reason:
        details["failure"] = _kept_to_show(reason, NATIVE_CHILD_LABEL_CAP)
    return details


def _kept_to_show(text: str, shown: int) -> str:
    """*text* as the engine sent it, kept for a card that shows *shown* characters of it."""
    return text[: shown + NATIVE_CHILD_SHOWN_LOOKAHEAD]


logger = logging.getLogger("kiro_crew.acp.session_handle")

#: The longest asking sub-agent's name a permission card shows.
REQUESTER_NAME_CAP = 80


def kas_requesting_subagent(params: object) -> str:
    """The sub-agent a KAS ``session/request_permission`` names as its asker, or ``""``.

    ``_meta.kiro.requester.subagent.agentName``: a child's call carries it; the
    parent's own call and the dispatch of a child name only the session. An engine
    that does not report it gives ``""``, and the card stays as it was. Display only:
    nothing decides on it. The card shows :data:`REQUESTER_NAME_CAP` characters of it
    and makes that cut itself, so it is kept like the row's own display fields
    (:func:`_dispatch_details`).
    """
    kiro = kas_wire.kiro_meta(params) if isinstance(params, dict) else None
    requester = kiro.get("requester") if kiro is not None else None
    child = requester.get("subagent") if isinstance(requester, dict) else None
    name = child.get("agentName") if isinstance(child, dict) else None
    return _kept_to_show(name, REQUESTER_NAME_CAP) if isinstance(name, str) else ""


def kas_asking_subagent(handle: AcpSessionHandle, params: object, tool_call_id: str) -> str:
    """The sub-agent that raised a KAS permission request on *handle*, or ``""``.

    The engine's own ``requester`` when it sends one (:func:`kas_requesting_subagent`).
    An engine that does not (0.66.117 sends none) still names the call: every child
    ``tool_call`` frame carrying its ``agentSubtaskId`` arrives before the request
    for that call, so the call id leads to the sub-agent and the roster to its name.
    Display only, like :func:`kas_requesting_subagent`.
    """
    named = kas_requesting_subagent(params)
    # With the runtime fabric off, main's label: the engine's own requester or none.
    if named or not runtime_fabric_on():
        return named
    from kiro_crew.acp._dispatch import scoped_tool_cache_key

    roster = getattr(handle, "_kas_subagent_roster", None) or {}
    # The sub-agent's id where the request itself carries one without a name.
    subtask = _requested_subtask(params)
    if not subtask and tool_call_id:
        calls = getattr(handle, "_native_child_call_subtask", None) or {}
        subtask = str(calls.get(scoped_tool_cache_key(handle._session_id, tool_call_id)) or "")
    row = roster.get(subtask) if subtask else None
    # The dispatch's title names it; a dispatch with no title still named its agent.
    name = (row.get("agentName") or row.get("target")) if isinstance(row, dict) else None
    if isinstance(name, str) and name:
        return _kept_to_show(name, REQUESTER_NAME_CAP)
    if roster:
        # Sub-agents are running and this request named none of them: say what the
        # request carried (field names only), so the engine's shape can be read.
        kiro = kas_wire.kiro_meta(params) if isinstance(params, dict) else None
        logger.info(
            "KAS permission request with %d sub-agent(s) running names no sub-agent: "
            "meta=%s call_known=%s",
            len(roster),
            sorted(kiro) if isinstance(kiro, dict) else [],
            bool(subtask),
        )
    return ""


def _requested_subtask(params: object) -> str:
    """The ``agentSubtaskId`` a KAS request names without a name, or ``""``.

    ``_meta.kiro.requester.subagent.agentSubtaskId``, else the request's own
    ``toolCall._meta.kiro.agentSubtaskId`` (the shape the child's ``tool_call``
    frame carries).
    """
    if not isinstance(params, dict):
        return ""
    kiro = kas_wire.kiro_meta(params)
    requester = kiro.get("requester") if isinstance(kiro, dict) else None
    child = requester.get("subagent") if isinstance(requester, dict) else None
    sid = child.get(kas_wire.FIELD_AGENT_SUBTASK_ID) if isinstance(child, dict) else None
    if isinstance(sid, str) and sid:
        return sid
    call = params.get("toolCall")
    call_kiro = kas_wire.kiro_meta(call) if isinstance(call, dict) else None
    sid = call_kiro.get(kas_wire.FIELD_AGENT_SUBTASK_ID) if isinstance(call_kiro, dict) else None
    return sid if isinstance(sid, str) and sid else ""


def _handle_kas_subagent_chunk(self: AcpSessionHandle, update: dict) -> list[AcpEvent] | None:
    """Route a KAS agent_message_chunk or agent_thought_chunk with agentSubtaskId.

    Returns a list when the chunk belongs to a child sub-agent, else None
    (fall through to normal chunk handling). A child's text becomes its card's
    activity; its thinking, in either chunk kind, becomes nothing.
    """
    kiro = kas_wire.kiro_meta(update)
    if kiro is None:
        return None
    subtask_id = kiro.get(kas_wire.FIELD_AGENT_SUBTASK_ID)
    if not isinstance(subtask_id, str) or not subtask_id:
        return None
    # Must NOT have kind:"agent-subtask" or pipeline — those are parent frames
    if kiro.get(kas_wire.FIELD_KIND) == kas_wire.KIND_AGENT_SUBTASK or kiro.get(
        kas_wire.FIELD_PIPELINE
    ):
        return None
    text, _thinking = parse_text_chunk(update)
    if not text or _thinking:
        # A child's private reasoning (thinking/reasoning content) must not
        # surface as visible sub-agent activity — parity with the kiro native
        # subagent path, which only forwards non-thinking agent_message_chunk.
        return []
    # Observed child output: the wave did work, so the registration-throttle
    # window closes — the same closure the tool prefix builder applies.
    self._prompt_or_tool_seen = True
    return self._child_text_activity(subtask_id, text)


def _build_child_tool_activity_prefix(self: AcpSessionHandle, update: dict) -> list[AcpEvent]:
    """Build an EVENT_SUBAGENT_ACTIVITY prefix for a child nested tool frame.

    Called when ``_handle_kas_subagent`` returns None (child tool) so the
    activity attribution is emitted BEFORE the tool events from
    ``parse_session_update``.
    """
    kiro = kas_wire.kiro_meta(update)
    if kiro is None:
        return []
    subtask_id = kiro.get(kas_wire.FIELD_AGENT_SUBTASK_ID)
    if not isinstance(subtask_id, str) or not subtask_id:
        return []
    tool_call_id = str(update.get("toolCallId") or "")
    if not tool_call_id:
        return []
    # A KAS child's nested tool call is this session's side effect for
    # replay purposes — the same closure every other child tool route
    # applies. Latched here, in the one builder every caller shares, so a
    # new call site cannot forget it.
    self._prompt_or_tool_seen = True
    title = redact_text(str(update.get("title") or ""))
    return [
        AcpEvent(
            kind=EVENT_SUBAGENT_ACTIVITY,
            sub_session_id=subtask_id,
            tool_call_id=tool_call_id,
            title=title,
        )
    ]


#: Roster status types for the lifecycle states codex-acp reports. Every value
#: that is not in ``_native_subagent_sync``'s running set closes the card, and a
#: ``failed`` with a message shows that message as the card's error.
_RUNNING = {"type": "working", "message": ""}
_COMPLETED = {"type": "completed", "message": ""}


def _failed(message: str) -> dict[str, str]:
    return {"type": "failed", "message": _bounded_label(message or "failed")}


#: codex-acp 2.2.x ``subagent_state_update.state`` values.
_LEGACY_STATE_STATUS: dict[str, dict[str, str]] = {
    "completed": _COMPLETED,
    "failed": _failed("failed"),
    "cancelled": _failed("cancelled"),
    # Sent for a child still open when a history replay ends: its end was not
    # observed, so the card closes without claiming it succeeded.
    "disconnected": _failed("disconnected"),
}


def _name_from_agent_path(path: str, fallback: str) -> str:
    """``/root/probe_worker`` -> ``Probe worker``, the name codex-acp itself shows."""
    leaf = path.strip().rstrip("/").rsplit("/", 1)[-1].strip()
    words = " ".join(leaf.replace("_", " ").replace("-", " ").split())
    return words[:1].upper() + words[1:] if words else fallback


def _announced_row(
    self: AcpSessionHandle, child_sid: str, parent_sid: str, name: str, task: str
) -> dict[str, Any] | None:
    """Get or create the roster row for ``child_sid``; None when the cap refuses it."""
    row = self._announced_subagent_roster.get(child_sid)
    if row is not None:
        return row
    if not self._note_native_child(child_sid):
        return None
    # Redacted whole BEFORE the storage cut: a credential the cut splits (a
    # connection URI clipped before its ``@host``) does not read as one, so
    # redacting the clipped string downstream would let it through.
    name = _bounded_label(redact_text(name) or f"Agent {child_sid[-8:]}")
    row = {
        "sessionId": child_sid,
        "sessionName": name,
        "agentName": name,
        "initialQuery": _bounded_label(redact_text(task) or f"Delegated task for {name}"),
        "status": dict(_RUNNING),
        # The session the child was announced on: this handle's own for a
        # direct child, a child's for a nested one.
        "parentSessionId": "" if parent_sid == self._session_id else parent_sid,
    }
    self._announced_subagent_roster[child_sid] = row
    return row


def _roster_event(self: AcpSessionHandle) -> list[AcpEvent]:
    # Observed children mean the wave started: a spawned child can act before
    # its first frame reaches this handle, so the announcement itself closes
    # the registration-throttle window, as the KAS lifecycle frame does.
    self._prompt_or_tool_seen = True
    return [
        AcpEvent(
            kind=EVENT_SUBAGENT_LIST,
            subagents=[dict(row) for row in self._announced_subagent_roster.values()],
        )
    ]


def _handle_announced_subagent(
    self: AcpSessionHandle, update: dict, frame_sid: str
) -> list[AcpEvent]:
    """Turn a native-subagent lifecycle ``session/update`` into the card roster.

    codex-acp announces each native child on the session that spawned it and
    reports its state there; the child's own work arrives under the child's id
    and is re-tagged as activity by ``_handle_update``. The shape read is
    codex-acp 2.2.x's ``subagent_spawned`` / ``subagent_state_update``, keyed on
    ``subagentSessionId``.

    The roster is emitted whole, as kiro-cli's ``subagent/list_update`` is, so
    ``_native_subagent_sync`` sees one shape from every harness. A state for a
    child this turn never announced is dropped: it has no card to settle, and
    a row created from it would be unbounded by any announcement.
    """
    kind = update.get("sessionUpdate")
    parent_sid = frame_sid or self._session_id
    if kind == UPDATE_SUBAGENT_SPAWNED:
        child = update.get("subagentSessionId")
        if not isinstance(child, str) or not child:
            return []
        row = self._announced_row(
            child, parent_sid, str(update.get("name") or ""), str(update.get("task") or "")
        )
        return self._roster_event() if row is not None else []
    if kind == UPDATE_SUBAGENT_STATE:
        child = update.get("subagentSessionId")
        row = self._announced_subagent_roster.get(child) if isinstance(child, str) else None
        status = _LEGACY_STATE_STATUS.get(str(update.get("state") or ""))
        if row is None or status is None:
            return []
        row["status"] = dict(status)
        # Every state read here closes the card, so the text the child's
        # redactor still holds goes onto the card first.
        return self._flush_announced_child_text(str(child)) + self._roster_event()
    return []


def _child_text_activity(self: AcpSessionHandle, child_sid: str, text: str) -> list[AcpEvent]:
    """One chunk of a routed child's text as card activity.

    A known child's text goes through that child's own ``StreamRedactor``: a
    chunk redacted alone would let a credential split across two chunks reach
    the card, so the redactor holds back a tail that could still be the start of
    one, and an empty list means it held the whole chunk. Only a child this
    handle admitted (``_note_native_child``), announced, or a claude child with a
    row (``session_handle_claude_children``) gets a redactor, so the store is
    bounded by ``NATIVE_CHILD_ROSTER_CAP``. Any other child's chunk is redacted
    alone.
    """
    if (
        child_sid in self._native_child_sids
        or child_sid in self._announced_subagent_roster
        or child_sid in self._native_child_rows
    ):
        redactor = self._native_child_redactors.get(child_sid)
        if redactor is None:
            redactor = self._native_child_redactors[child_sid] = StreamRedactor()
        text = redactor.feed(text)
        if not text:
            return []
    else:
        text = redact_text(text)
    return [AcpEvent(kind=EVENT_SUBAGENT_ACTIVITY, sub_session_id=child_sid, text=text)]


def closed_child_sid(row: object) -> str:
    """The child id of a roster *row* whose card the dashboard closes, else ``""``.

    Read as ``dashboard.chat_turn.native_cards._native_subagent_sync`` reads it: a
    dict row, a non-empty ``sessionId``, a status type outside
    :data:`NATIVE_CHILD_RUNNING_STATUSES`. Never raises on a backend row.
    """
    if not isinstance(row, dict):
        return ""
    sid = str(row.get("sessionId") or "")
    status = row.get("status")
    stype = str((status if isinstance(status, dict) else {}).get("type") or "").lower()
    return sid if sid and stype not in NATIVE_CHILD_RUNNING_STATUSES else ""


def flush_closed_child_text(handle: AcpSessionHandle, rows: object) -> list[AcpEvent]:
    """The text each child a roster closes still holds in its redactor, before that roster."""
    out: list[AcpEvent] = []
    redactors = getattr(handle, "_native_child_redactors", None) or {}
    for row in rows if isinstance(rows, list) else []:
        sid = closed_child_sid(row)
        if sid and sid in redactors:
            out.extend(handle._flush_announced_child_text(sid))
    return out


def _flush_announced_child_text(self: AcpSessionHandle, child_sid: str) -> list[AcpEvent]:
    """The text ``child_sid``'s redactor holds, as one activity event, and drop the redactor."""
    redactor = self._native_child_redactors.pop(child_sid, None)
    tail = redactor.flush() if redactor is not None else ""
    if not tail:
        return []
    return [AcpEvent(kind=EVENT_SUBAGENT_ACTIVITY, sub_session_id=child_sid, text=tail)]


def flush_native_child_text(
    self: AcpSessionHandle, *, keep_working_claude: bool = False
) -> list[AcpEvent]:
    """The text each announced child's redactor still holds, flushed as activity events.

    For a turn cut short (a Stop, a timeout, a provider error): the state frame
    that flushes a child's tail never arrives, and the cards close.
    ``native_cards._native_flush_cut_short`` calls this through the provider,
    as it calls ``AcpClient.flush_native_child_text`` for a Claude turn.

    A claude child that still runs keeps its redactor: it outlives the parent turn,
    however that ended, so a credential its text splits across that boundary is still
    read whole. Its own end flushes it. *keep_working_claude* keeps that of one the
    adapter grants no cancel for too, for a turn that ended normally.
    """
    from kiro_crew.acp.client_native_children import running_native_children

    running = running_native_children(self)
    out: list[AcpEvent] = []
    for child_sid in list(self._native_child_redactors):
        if child_sid in running or (
            keep_working_claude and _is_working_claude_child(self, child_sid)
        ):
            continue
        out.extend(self._flush_announced_child_text(child_sid))
    return out


def _is_working_claude_child(handle: AcpSessionHandle, child_sid: str) -> bool:
    """Whether *child_sid* is a claude child of this session that is still working."""
    row = handle._native_child_rows.get(child_sid)
    return (
        row is not None
        and handle._claude_children_declared()
        and row["status"].get("type") == "working"
    )


def _keep_working_claude_redactors(handle: AcpSessionHandle) -> None:
    """The turn-start reset of the child redactors: a working claude child keeps its
    own, every other one goes with the card the last turn closed."""
    for child_sid in list(handle._native_child_redactors):
        if not _is_working_claude_child(handle, child_sid):
            del handle._native_child_redactors[child_sid]


def _is_claude_subagent_update(handle: AcpSessionHandle, msg: Any) -> bool:
    """Whether *msg* is a claude child's ``subagent_update`` on a session that reads them."""
    from kiro_crew.acp.client_native_children import UPDATE_SUBAGENT_UPDATE

    params = getattr(msg, "params", None)
    update = params.get("update") if isinstance(params, dict) else None
    return (
        isinstance(update, dict)
        and update.get("sessionUpdate") == UPDATE_SUBAGENT_UPDATE
        and handle._claude_children_declared()
    )


#: ``rawInput.activityKind`` of codex-acp's legacy subagent activity rows.
_LEGACY_ACTIVITY_STATUS: dict[str, dict[str, str]] = {
    "started": _RUNNING,
    "completed": _COMPLETED,
    "interrupted": _failed("cancelled"),
}


def _handle_legacy_codex_subagent(self: AcpSessionHandle, update: dict) -> list[AcpEvent] | None:
    """Read codex-acp's legacy "Start/Complete subagent" rows as card lifecycle.

    An adapter whose ACP SDK predates ``clientCapabilities.subagents`` drops the
    declaration and reports a native child only as generic tool rows on the
    parent, ``rawInput`` carrying ``agentThreadId``, ``agentPath`` and
    ``activityKind``. Those rows still give the child an identity and a
    lifecycle, so they feed the same roster; the child's own work is not sent
    by such an adapter at all, so its card has no output.

    Returns None for every other frame, which then takes the ordinary path.
    A row read here is not also rendered as a tool call, and its trailing
    ``tool_call_update`` is dropped with it.
    """
    tool_call_id = update.get("toolCallId")
    if not isinstance(tool_call_id, str) or not tool_call_id:
        return None
    if tool_call_id in self._legacy_subagent_tool_ids:
        return []
    raw = update.get("rawInput")
    if not isinstance(raw, dict):
        return None
    child = raw.get("agentThreadId")
    path = raw.get("agentPath")
    status = _LEGACY_ACTIVITY_STATUS.get(str(raw.get("activityKind") or ""))
    if not isinstance(child, str) or not child or not isinstance(path, str) or status is None:
        return None
    # The path is redacted before it is turned into a name: the leaf and the
    # ``_``/``-`` folding would break a token apart so it does not read as one.
    row = self._announced_row(
        child, self._session_id, _name_from_agent_path(redact_text(path), ""), ""
    )
    if row is None:
        return []
    # Remembered only for a child that got a row, and only while the id is a
    # plausible call id: the set is bounded in count AND in bytes per entry.
    if (
        len(tool_call_id) <= MAX_ACP_SESSION_ID_LEN
        and len(self._legacy_subagent_tool_ids) < NATIVE_CHILD_ROSTER_CAP
    ):
        self._legacy_subagent_tool_ids.add(tool_call_id)
    row["status"] = dict(status)
    return self._roster_event()


def _note_native_child(self: NativeChildIds, child_sid: object) -> bool:
    """Count one native child id on this handle (bounded, type-checked).

    ``AcpClient`` admits a Claude child through this same function on its own store
    (``client_native_children._note_subagent_update``), so both keep one cap.

    Ids are backend-controlled: non-strings, empties, over-long values and
    this handle's own id are ignored; past the roster cap the id is
    counted in ``native_child_overflow`` instead of stored.

    Returns whether the id is TRACKED in ``native_child_sessions`` after
    the call — True for an id already known, which is the ordinary
    re-report of a status change. A caller that keeps its own per-child row
    (:attr:`_kas_subagent_roster`) keys that row on this answer, so this
    set is the single bound on every native-child store on the handle and
    no such store can outgrow :data:`NATIVE_CHILD_ROSTER_CAP`. An id this
    set refused must get no row: a row for an unremembered id could never
    be recognised as a duplicate, so it would reintroduce exactly the
    unbounded growth the cap refuses.
    """
    if not isinstance(child_sid, str) or not child_sid or len(child_sid) > MAX_ACP_SESSION_ID_LEN:
        return False
    if child_sid == self._session_id:
        # A parent is never its own sub-agent, in the count or in a roster row.
        return False
    if child_sid in self._native_child_sids:
        return True
    if len(self._native_child_sids) >= NATIVE_CHILD_ROSTER_CAP:
        self._native_child_overflow += 1
        if runtime_fabric_on():
            _note_never_parks(self)
        return False
    self._native_child_sids.add(child_sid)
    if runtime_fabric_on():
        # A native sub-agent runs in this turn: it never parks.
        _note_never_parks(self)
    return True


def _note_never_parks(handle: Any) -> None:
    """With the switch on, tell the agent budget *handle*'s turn cannot park."""
    if runtime_fabric_on():
        from kiro_crew.acp.turn_park import note_park_state  # noqa: PLC0415 -- on only

        note_park_state(handle, parkable=False)


def _note_native_roster(self: AcpSessionHandle, subagents: object) -> None:
    """Count every child id in a roster notification (kiro-cli
    ``subagent_list`` shape: ``sessionId`` / ``session_id`` per entry).

    Every entry is offered to :meth:`_note_native_child`, whose cap is the
    only entry bound: an id is stored below :data:`NATIVE_CHILD_ROSTER_CAP`
    and counted in ``native_child_overflow`` past it. A tighter slice here
    would drop a long roster's tail from BOTH the set and the counter, and
    drop it invisibly — a truncated tail reads exactly like a roster that
    never named the child, so the residency number would under-report and
    those children would lose their typed
    :meth:`native_child_resume_refusal`. Memory is bounded by the cap and
    not by the entry count, and the per-frame work is proportional to a
    payload the reader has already parsed — the same shape as the KAS stage
    loop in :meth:`_handle_kas_subagent`.
    """
    if not isinstance(subagents, list):
        return
    for entry in subagents:
        if isinstance(entry, dict):
            self._note_native_child(entry.get("sessionId") or entry.get("session_id"))


def native_child_resume_refusal(self: NativeChildIds, conversation_id: str) -> str | None:
    """The typed reason a ``spawn_continue``-style resume of
    ``conversation_id`` must be refused, or None when the id is not one of
    this handle's native children.

    A native child has no conversation, task row or runtime of its own —
    resuming "it" can only mean resuming its parent — so the refusal names
    the parent and the lever that exists. Structured (prefix
    :data:`NATIVE_CHILD_NOT_RESUMABLE`) so a caller can act on it rather
    than on the generic ``conversation_gone`` a lookup miss would produce.
    """
    # Imported here: ``raw_sdk_tasks`` imports this module's roster cap.
    from kiro_crew.acp.raw_sdk_tasks import workflow_card_ids

    if conversation_id not in self._native_child_sids and conversation_id.removeprefix(
        "native:"
    ) not in workflow_card_ids(self):
        return None
    return native_child_refusal(conversation_id, self._session_id)


def native_child_refusal(conversation_id: str, session_id: str | None) -> str:
    """The ``native_child_not_resumable`` reason for *conversation_id*, a harness-native
    child of the session *session_id*."""
    return (
        f"{NATIVE_CHILD_NOT_RESUMABLE}: {conversation_id} is a harness-native "
        f"child of session {session_id}; it has no conversation of its "
        "own and cannot be resumed, steered or cancelled independently -- "
        "continue or cancel the parent session instead"
    )


def report_native_children(self: AcpSessionHandle, budget: Any) -> int:
    """Report this turn's native children to a ``HostBudget``-shaped
    ``budget`` as UNCHARGED residency, returning the count reported.

    Reporting only: the budget's ``procs`` / ``rss_mb`` / ``fds`` counters
    and its admission decisions are untouched, because the children run
    inside the parent's runtime process, which is already charged. Duck-
    typed on ``report_uncharged(kind, count)`` so the daemon's budget and
    a gateway-side health mirror take the same call.
    """
    # Imported here, as in ``native_child_resume_refusal``.
    from kiro_crew.acp.raw_sdk_tasks import live_card_ids

    # Claude child ids outlive the turn (``_run_turn`` keeps them), so a claude
    # session counts this turn's children, as the per-chat client does.
    children = (
        self._native_child_turn if self._claude_children_declared() else self._native_child_sids
    )
    count = len(children) + self._native_child_overflow + len(live_card_ids(self))
    report = getattr(budget, "report_uncharged", None)
    if callable(report):
        report(NATIVE_CHILDREN_UNCHARGED_KIND, count, label=self._session_id)
    return count
