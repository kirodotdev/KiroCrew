"""What a transcript row is: role sets, row identities and counts, and the row predicates.

Also the ``chat_message`` frame and note both broadcast doors serialise through,
``append_and_surface`` for the dual writers, and the permission-row resolution
marker. Module functions only; nothing here holds dashboard state.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.gateway_notice import (
    GATEWAY_NOTICE_DECISION_CARD_SAVE_FAILED,
    GATEWAY_NOTICE_META_KEY,
    GATEWAY_NOTICE_WORKFLOW_NO_REPLY,
)
from kiro_crew.dashboard.system_notices import (
    is_gateway_subagent_card,
    is_harness_advisory_row,
    is_system_notice,
    newest_first_past_file_changes_row,
)
from kiro_crew.history_schema import transcript_sort_key
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

if TYPE_CHECKING:
    from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
    from kiro_crew.dashboard.state_parts.dashboard_state import DashboardState

logger = logging.getLogger("kiro_crew.dashboard.state")


# ── Shared helpers ──


def parse_cls_meta(cls_val: str) -> dict | None:
    """Parse a JSON-encoded ``cls`` string into a meta dict.

    Returns the parsed dict (with ``tool_input`` sanitized) or ``None``
    if ``cls_val`` is not valid JSON or not a dict.  Used by both
    ``_prepare_messages`` (HTTP history) and ``_broadcast_chat_message``
    (live WS push) so the frontend sees an identical ``meta`` structure.
    """
    if not cls_val:
        return None
    # Only a JSON object becomes meta, and its text opens with "{" after any
    # whitespace. Most rows carry a CSS class ("msg msg-a"), answered here
    # without a json.loads that can only fail.
    if isinstance(cls_val, str) and not cls_val.lstrip().startswith("{"):
        return None
    try:
        meta = json.loads(cls_val)
        if not isinstance(meta, dict):
            return None
    except (json.JSONDecodeError, TypeError):
        return None

    # Defence-in-depth: sanitize LLM-controlled content at every read boundary
    if isinstance(meta.get("tool_input"), str):
        sanitized, _ = redact_exfiltration_urls(meta["tool_input"])
        sanitized, _ = redact_credentials(sanitized)
        meta["tool_input"] = sanitized

    # Normalize: backend stores as request_id, frontend expects approval_id
    if "request_id" in meta and "approval_id" not in meta:
        meta["approval_id"] = meta.pop("request_id")

    return meta


def chat_message_frame(note: dict, *, include_metadata: bool) -> dict[str, Any]:
    """Serialise a broadcast note into the wire ``chat_message`` frame.

    ONE serialiser for both delivery doors — the WebSocket arm in
    ``slots_push._broadcast`` and the SSE arm in ``handlers/updates_streams.py:api_stream``.
    They are fed the same note by ``_broadcast()``, so a field added here
    reaches both; building the frame twice is how the SSE door drifts into
    dropping ``meta`` while the WS one carries it.

    ``include_metadata`` is a REQUIRED keyword and names a property of the
    TRANSPORT, not a preference: whether that door has per-client authorization
    downstream of this call.

    * The WS door does (``_send_ws_all`` -> ``_ws_client_allowed``, a
      deny-by-default event-scope gate, then ``_serialize_for_client``), so it
      passes ``True`` and lets the gate decide per socket.
    * The SSE queue does NOT. ``_broadcast()`` fans the raw note out to every
      registered queue with no per-app filtering, so ``api_stream`` must make
      the decision itself and passes ``include_metadata`` only for a
      dashboard-user token.

    That asymmetry is load-bearing. ``meta`` carries tool/LLM content
    (``tool_input``, a live ``oauth_url``, ``approval_id``), so putting it on an
    unfiltered queue exposes it to any app token granted that route regardless
    of its ``slots:*`` scope — the same class as leaking public-repo status onto
    ``/api/stream`` by enriching a payload that feeds both doors. Keep enrichment
    on the door that filters.

    ``cls``/``meta`` are conditional in BOTH directions when included: carried
    when the note has them (``meta.mid`` is the per-row delivery identity a
    client dedups on, so a frame without it cannot be recognised as a
    redelivery), and omitted entirely when it does not — an absent value must
    not arrive as a ``null`` or ``{}`` key a consumer has to special-case.
    """
    frame: dict[str, Any] = {
        "slot": note["slot"],
        "role": note["role"],
        "content": note["content"],
        "ts": note.get("ts", ""),
    }
    if not include_metadata:
        return frame
    if note.get("background") is True:
        frame["background"] = True
    if note.get("cls"):
        frame["cls"] = note["cls"]
    if note.get("meta"):
        frame["meta"] = note["meta"]
    return frame


#: The tool row a turn ends on when the agent called ``nothing_to_do``. Read from
#: the runner's ``ends_turn`` stamp plus whatever TRUSTED identity the backend
#: sent (``_tool_identity_fields``), never from the row's title text, so a shell
#: command printing the tool's name cannot close a turn.
QUIET_END_TOOL = "nothing_to_do"


QUIET_END_SERVER = "kirocrew-core"


def is_quiet_end_row(m: dict) -> bool:
    """True when *m* is the APPLIED ``nothing_to_do`` directive's tool row.

    A quiet end is a FINISHED turn: the agent ran its checks, had nothing the
    user needs to read, and said so through the directive rather than by
    stopping bare. Without this the transcript tail is ``[user|nudge, tool…]``
    -- shape-identical to a gateway that died mid-turn -- so the composer
    would offer Resume and the sidebar would flag the session as interrupted
    on every quiet patrol cycle.

    The deciding fact is ``meta.ends_turn``: the runner stamps it only on the
    row of a terminal directive the applier APPLIED
    (``DirectiveOutcome.ends_turn``), never from model text or the title. A
    REFUSED call (a person opened the turn) carries no flag, so it stays an
    unanswered turn.

    The backend's identity halves are checked when present and may be absent:
    KAS names only the server on its ``tool_call`` frame and no tool, and
    opencode sends no ``_meta.kiro`` at all -- the runner resolved the directive
    from the wire title and its parked record instead, so a required tool name
    would read every applied quiet end there as interrupted. A half that IS
    present and names something else still refuses the row.

    Mirrors ``isQuietEndRow`` in ``website/src/store/chat/selectors.ts``.
    """
    if m.get("role") != "tool":
        return False
    meta = m.get("meta")
    if not isinstance(meta, dict) or meta.get("ends_turn") is not True:
        return False
    tool = meta.get("tool_name")
    server = meta.get("mcp_server")
    return tool in (None, "", QUIET_END_TOOL) and server in (None, "", QUIET_END_SERVER)


def chat_message_note(slot_key: str, msg: dict, *, workspace: str | None = None) -> dict[str, Any]:
    """Build the ``chat_message`` broadcast note for an appended row.

    The ONE builder shared by the append door (``_broadcast_chat_message``) and
    the reader-suppressed frame in ``append_and_surface``, so a row leaves the
    backend in one form whichever door delivers it. *workspace* scopes the
    allowed link hosts of the row's blocked-link records, as in
    ``_prepare_messages``.
    """
    role = msg.get("role", "")
    content = msg.get("content", "")
    # This site and _prepare_messages (the HTTP history path) share ONE
    # helper — chat_utils.redact_display_content — so a row's *content*
    # leaves the backend in one byte form regardless of which consumer
    # receives it, including structured (list/dict) legacy content, which
    # is redacted recursively rather than skipped. Scope: content only —
    # `cls` / `meta` and the live `chat_chunk` stream are deliberately not
    # covered (see the direct_meta comment below). Gate is `!= "user"` for
    # the same reason as there: every non-user role can carry model/tool
    # output, and user-authored content stays raw (the user typed it and
    # is the only one who sees it back).
    # Deferred import: chat_utils imports from this module at module
    # level, so the reverse import must stay function-level.
    from kiro_crew.dashboard.chat_utils import (
        redact_display_content,
        serialize_wire_content,
    )

    if role != "user" and content:
        content = redact_display_content(content)
    else:
        # The wire-string invariant covers EVERY row: a structured user
        # row or a falsy container serializes to text without redaction.
        content = serialize_wire_content(content)
    payload: dict[str, Any] = {
        "_type": "chat_message",
        "slot": slot_key,
        "role": role,
        "content": content,
        "ts": msg.get("ts", ""),
    }
    # Include cls for backward compatibility
    cls_val = msg.get("cls", "")
    if cls_val:
        payload["cls"] = cls_val
        # Parse cls as JSON to send structured meta field for new frontend
        meta = parse_cls_meta(cls_val)
        if meta is not None:
            payload["meta"] = meta
    # Also include direct meta (e.g. tool_call_id on tool messages).
    #
    # Deliberately NOT redacted here, unlike the `cls` branch above (which is
    # sanitised by parse_cls_meta). Two reasons, both load-bearing:
    #
    # 1. Generic redaction would blank a real consent URL, which is high
    #    entropy by design. An `mcp_oauth` row is the one exception, and it is
    #    gated below by _redact_meta_for_role, whose URL gate is the same one the
    #    emit site applies, so a live banner keeps its link.
    # 2. chat_utils imports from this module, so importing the redactors the
    #    other way would be a cycle.
    #
    # What makes that safe: live tool meta is redacted at source (_tool_meta),
    # and a DISK-LOADED message reaches this path only when the caller opts
    # in per-role. Both restore loops pass broadcast=False, and the ONE
    # exception is refresh_channel_window, which replays a channel
    # transcript's tail and passes broadcast_user=True so a message typed in
    # Slack renders at all (nothing rendered it optimistically here).
    # ConversationLog.append writes only role/content/ts/source_thread/
    # source_user for such a row -- no meta dict -- and the row's content is
    # human-typed, which is deliberately raw at every other boundary too. A
    # line written by anything other than that writer can carry meta, which
    # is why the `mcp_oauth` arm below gates the link it would draw. The invariant is pinned by
    # test_rehydrate_does_not_broadcast_replayed_messages and
    # test_restore_recent_sessions_does_not_broadcast_either. Do not relax
    # it further without re-checking that meta is still absent.
    direct_meta = msg.get("meta")
    if direct_meta and isinstance(direct_meta, dict):
        from kiro_crew.dashboard.crew_tool_data import without_tool_data
        from kiro_crew.dashboard.decision_card_face import without_held_page

        sent = without_held_page(without_tool_data(direct_meta))
        payload["meta"] = {**(payload.get("meta") or {}), **sent}
    # The blocked-link records of the text this frame sends, under the same
    # allowed-host scope as _prepare_messages, so the live frame and the history
    # agree on which links render as a Blocked link card. A value the row's meta
    # carries under the key is dropped either way (with_blocked_links).
    from kiro_crew.dashboard.chat_utils import allowed_hosts_for, with_blocked_links
    from kiro_crew.security.blocked_links import allowed_host_audit_epoch, allowed_link_hosts
    from kiro_crew.security.redaction_allow import normalize_workspace

    held = payload.get("meta")
    base = held if isinstance(held, dict) else {}
    from kiro_crew.dashboard.chat_utils_display import _renders_links

    if _renders_links(role, content):
        epoch = allowed_host_audit_epoch()
        with allowed_link_hosts(
            allowed_hosts_for(workspace), normalize_workspace(workspace), epoch
        ):
            shown = with_blocked_links(base, content)
    else:
        shown = with_blocked_links(base, None)
    if shown is not base:
        payload["meta"] = shown
    if role == "mcp_oauth" and isinstance(payload.get("meta"), dict):
        # An `mcp_oauth` row's meta carries the Authorize link the client draws.
        # A replayed transcript line (refresh_channel_window broadcasts the
        # rows it re-appends) can be agent-written, cls and meta alike, so the
        # link leaves here only under the same provenance and shape gates as
        # the HTTP history path. A banner the emit site just appended is
        # recorded before its append and passes unchanged.
        from kiro_crew.dashboard.chat_utils import _redact_meta_for_role

        payload["meta"] = _redact_meta_for_role(role, payload["meta"])
    return payload


def is_stop_event_row(m: dict) -> bool:
    """True when *m* is the card recorded because the user pressed Stop.

    Three carriers, and the in-memory one is the easy miss: the stop is appended
    as ``slot.append("system", stop_msg, stop_msg)`` with **no** ``meta=`` kwarg,
    so ``_ChatSlot.append`` never creates a ``meta`` key and the discriminator
    exists ONLY inside the JSON-encoded ``cls``/``content``. ``parse_cls_meta()``
    is what unpacks it, and it runs on the way OUT to a client
    (``_prepare_messages`` / ``_broadcast_chat_message``) — which is why the
    frontend sees ``meta.kind`` while the live window does not. Checking only
    ``kind``/``meta.kind`` here therefore matched a restored row but never a
    freshly-stopped one, silently diverging from the frontend mirror in exactly
    the case the two must agree on.

    Mirrors ``isStopEvent`` in ``website/src/store/chatSlice.ts``.
    """
    if m.get("kind") == "stop_event":
        return True
    # A truthy non-dict `meta` (a corrupt or foreign transcript row) is data,
    # not a match: `.get` on it would raise into every caller — including the
    # disk-tail preview walk, which already tolerates unparseable lines,
    # non-dict rows, and the non-string `cls` refused below. Same guard, same
    # sibling field.
    meta = m.get("meta") or {}
    if isinstance(meta, dict) and meta.get("kind") == "stop_event":
        return True
    # Live window: the discriminator is still JSON inside `cls`. Prefilter on
    # the literal before parsing — this runs from `to_dict()` on the
    # push_slots_update path for every walked tail row, and `parse_cls_meta`
    # costs a json.loads plus credential/URL redaction when the row carries a
    # string tool_input (permission cards). `"stop_event"` is the literal
    # discriminator, so a cls without the substring can never parse to a match.
    # Non-string `cls` (an object-valued row from a foreign writer or a
    # corrupted transcript) is refused up front: the membership test would
    # raise on it, and `parse_cls_meta` would only swallow it into None anyway.
    cls_val = m.get("cls") or ""
    if not isinstance(cls_val, str) or "stop_event" not in cls_val:
        return False
    parsed = parse_cls_meta(cls_val)
    return bool(parsed and parsed.get("kind") == "stop_event")


#: ``meta.injectKind`` values stamped on an ``inject`` row that DISPATCHED a
#: turn (the queue drain, the cron injectors, the synthesis kick-off, an app
#: message's delivery). Every other inject row -- a ``/note`` breadcrumb, a
#: Stop-hook halt card, a policy refusal notice -- is appended without one and
#: opens nothing. Mirrors ``TURN_INJECT_KINDS`` in
#: ``website/src/store/chat/selectors.ts``, which is keyed by the ``InjectKind``
#: type so a new kind cannot be stamped without being classified there.
#: Wider than ``_TURN_OPENING_INJECT_KINDS`` in ``chat_handlers.py`` on
#: purpose: that set counts turns for the session-start failure streak and
#: walks past ``recovery`` / ``user_replay`` because they resume the SAME
#: turn; here the question is whether a dispatch happened that got no reply,
#: and a recovery or replay dispatch that died is exactly such a turn.
_TURN_INJECT_KINDS: frozenset[str] = frozenset(
    {
        "cron",
        "mcp_app",
        "resource",
        "recovery",
        "user_replay",
        "synthesis",
        "automation_notice",
        "workflow",
        "heartbeat",
        "subagent_health",
        "terminal_run",
        "card_result",
        "approval_answered",
        "webhook",
    }
)


#: The dispatching inject kinds that CONTINUE the turn above them rather than
#: opening one of their own: a recovery (Resume, an automatic retry) and a replay
#: of the user's own words. The rest of ``_TURN_INJECT_KINDS`` begin new work.
_TURN_CONTINUING_INJECT_KINDS: frozenset[str] = frozenset({"recovery", "user_replay"})


TURN_OPENING_INJECT_KINDS: frozenset[str] = _TURN_INJECT_KINDS - _TURN_CONTINUING_INJECT_KINDS


def _is_turn_inject(meta: object) -> bool:
    """Whether an ``inject`` row's meta says it dispatched a turn."""
    return isinstance(meta, dict) and meta.get("injectKind") in _TURN_INJECT_KINDS


#: ``chat_utils.MODEL_UNAVAILABLE_KIND``, spelled here because ``chat_utils``
#: imports this module (``test_model_unavailable_settles_turn.py`` pins the two
#: equal, and ``MODEL_UNAVAILABLE_KIND`` in ``website/src/lib/modelUnavailable.ts``
#: is the frontend twin).
_MODEL_UNAVAILABLE_KIND = "model_unavailable"


def is_model_unavailable_row(m: dict) -> bool:
    """True when *m* is the terminal card a spent ladder leaves on a refused model.

    The row a capacity or rollout refusal ends on once the retry ladder and the
    ``agent.fallback_model`` chain are spent. It SETTLES the turn rather than
    interrupting it: the backend has already refused the same turn on the same
    model several times, so Resume would only repeat it, and the fix is the
    model picker the card offers. Read from ``meta.kind`` (every row appended
    with ``meta=``) or a top-level ``kind`` (a rebuilt row), never from prose.
    """
    if m.get("role") != "error":
        return False
    if m.get("kind") == _MODEL_UNAVAILABLE_KIND:
        return True
    meta = m.get("meta")
    return isinstance(meta, dict) and meta.get("kind") == _MODEL_UNAVAILABLE_KIND


def is_workflow_no_reply_row(m: dict) -> bool:
    """True when *m* says Kiro Agent sent no reply to a workflow in this chat.

    The row a workflow's own turn ends on when it read nothing
    (``GATEWAY_NOTICE_WORKFLOW_NO_REPLY``). That turn sent no prompt, so it is
    complete and there is nothing to resume.
    """
    meta = m.get("meta")
    return (
        m.get("role") == "notice"
        and isinstance(meta, dict)
        and meta.get(GATEWAY_NOTICE_META_KEY) == GATEWAY_NOTICE_WORKFLOW_NO_REPLY
    )


def is_turn_interrupted(messages: list[dict]) -> bool:
    """True when the transcript shows a turn that ended without a reply.

    Two shapes qualify: the last turn-opening row is the USER's, a monitor
    loop's NUDGE, or a runner-authored INJECT's (nothing came back at all — a gateway restart
    mid-turn leaves exactly this), or the last conversational row is the
    ASSISTANT's but an error row follows it (the turn streamed partway then died,
    which is otherwise shape-identical to a clean completion). An inject counts
    as an opener only when it carries a dispatching ``meta.injectKind`` (see
    ``_TURN_INJECT_KINDS``): a queued continuation, a recovery or a synthesis
    turn IS a turn, and without it the scan walks past an interrupted one and
    can reach the previous turn's Stop card, which then hides the newer
    interruption. An untagged inject -- a ``/note`` breadcrumb, a Stop-hook halt
    card, a refusal notice -- dispatched nothing and is looked through.

    Two shapes are explicitly excluded. A trailing ``stop_event``: the user
    pressing Stop is a deliberate ending, not an interruption, and stopping
    before the reply emitted any text produces the same ``[user, ...]`` tail as
    a crash. And a ``/compact`` request answered by its compaction notice (the
    assistant row ``chat_utils._append_compaction_notice`` tags
    ``meta.kind="compaction"``): the slash command IS the whole request and the
    notice IS its result, so nothing is missing. The discriminator is
    deliberately BOTH halves -- the tag alone cannot decide, because an
    automatic compaction can write the same tagged row inside an ordinary turn
    whose real reply never arrived, and that tail is a genuine interruption.
    A third shape settles the turn the same way: the terminal card a spent ladder
    leaves when the backend refused the selected model for capacity or a rollout
    (:func:`is_model_unavailable_row`). Resume would send the same turn to the
    same refused model, so the card offers the model picker instead. So does the
    row a workflow's turn ends on when Kiro Agent sent no reply to it
    (:func:`is_workflow_no_reply_row`): that turn asked for nothing.

    A sub-agent card under the assistant role is looked through. After a restart
    the cards of the runs it cut land below the parent turn's interruption row, and
    a card read as the reply would leave the chat with no resume and no Resume.

    Selects the wording injected for the model (``_MANUAL_RESUME_MSG`` vs
    ``_MANUAL_CONTINUE_MSG``), gates whether the composer offers the Resume
    control (the ``continuable && interrupted`` composition in
    ``website/src/pages/chat/page/ComposerDockView.tsx``), and feeds the ``interrupted`` field of
    the slot summary so the sidebar can stop rendering a goal loop as actively
    working while its session sits behind a Resume button. A False result means
    "as far as the transcript shows, the last turn finished or was ended on
    purpose", NOT "there is nothing to do": a force-quit runs no ``finally``, so
    the error row that would have proved an interruption was never written.

    Mirrors ``selectTurnInterrupted`` in ``website/src/store/chat/selectors.ts`` —
    the two must agree, or the composer promises one thing and the agent is
    told another.

    Deliberately does not distinguish "produced some output" from "produced
    none": ``_MANUAL_RESUME_MSG`` is worded to hold in both cases, so the
    distinction would buy a branch and nothing else.
    """
    saw_trailing_error = False
    saw_compaction_result = False
    # A tool row met AFTER the quiet end (later in time): the model broke the
    # contract and kept working, so the quiet-end row is not the turn's last
    # act and must not close it -- a gateway that died in that later work
    # would otherwise hide behind it. A turn that settled after such work says
    # so on its newest tool row (``turn_settle._mark_quiet_end_settled``).
    saw_later_tool = False
    # A drained sub-agent completion (role ``subagent``) opens a turn of its own,
    # so a refused-model card older than it settles only its own turn.
    saw_later_opener = False
    # A harness's advisory of the newest turn answers it as an assistant row does,
    # whichever side of an error row the runner landed it on.
    saw_advisory = False
    for m in reversed(messages):
        role = m.get("role")
        meta = m.get("meta") or {}
        # A deliberate Stop ENDS the turn; it does not interrupt it. Tested
        # before the user/assistant branch because stopping before the reply
        # emitted any text leaves ``[user, stop_event]`` -- shape-identical to
        # "the gateway died before anything came back". See ``is_stop_event_row``
        # for why the discriminator has to be resolved from three carriers.
        # Only the NEWEST turn's terminator reaches here -- an older stop card
        # is never scanned, because a later user/inject/assistant row returns
        # first.
        if is_stop_event_row(m):
            return False
        # A quiet end (``nothing_to_do``) is the turn's deliberate ending too:
        # same reasoning as the Stop card, same position in the scan. Only the
        # newest turn's row reaches here, for the same reason -- and only when
        # it IS the turn's last tool row.
        if is_quiet_end_row(m):
            if not saw_later_tool:
                return False
        elif role == "tool":
            if (
                meta.get("quiet_end_settled") is True
                and not saw_later_tool
                and not saw_later_opener
                and not saw_trailing_error
            ):
                return False
            saw_later_tool = True
        if is_system_notice(role, meta):
            # Remember a compaction RESULT row on the newest turn. Skipping the
            # row is still right in general (an auto-compaction notice inside
            # an ordinary turn is not that turn's reply), but when the user row
            # this scan lands on IS the ``/compact`` request, this row is that
            # request's whole result -- see the user branch below. The recycle
            # and stuck-turn notices borrow ``kind="compaction"`` for the
            # follow-up scan's skip and mark themselves with ``meta["notice"]``;
            # they report no compaction, so they must not complete one.
            if (
                isinstance(meta, dict)
                and meta.get("kind") == "compaction"
                and not meta.get("notice")
            ):
                saw_compaction_result = True
            continue
        if is_workflow_no_reply_row(m) and not saw_later_opener:
            return saw_trailing_error
        if is_gateway_subagent_card(m):
            continue
        if role == "inject" and m.get("content") and _is_turn_inject(meta):
            return saw_trailing_error if saw_advisory else True
        if role == "subagent":
            saw_later_opener = True
        # A monitor loop's cycle row always dispatches a turn; unanswered, it
        # is the same shape as an unanswered user row.
        if role == "nudge" and m.get("content"):
            return saw_trailing_error if saw_advisory else True
        if is_harness_advisory_row(m) and m.get("content"):
            saw_advisory = True
            continue
        if role in ("user", "assistant") and m.get("content"):
            if role != "user" or saw_advisory:
                return saw_trailing_error
            # A ``/compact`` answered by its compaction notice is a FINISHED
            # turn -- unless an error row trails the notice, which is the same
            # evidence the plain-assistant branch honors. Matched on the first
            # whitespace token, the same rule the runner uses for
            # ``user_requested_compaction``.
            content = m.get("content")
            if (
                saw_compaction_result
                and isinstance(content, str)
                and content.split()[:1] == ["/compact"]
            ):
                return saw_trailing_error
            return True
        if role == "error":
            # The card a refused model's spent ladder ends on settles the turn,
            # like a Stop: Resume would send it to the same refused model again.
            # Only reached as the newest turn's terminator, because a later
            # user, inject or assistant row returns above first.
            if is_model_unavailable_row(m) and not saw_later_opener:
                return False
            # A decision card's news is an error row (a Bot's chat draws no
            # notice row), but no turn ended in it.
            if (
                isinstance(meta, dict)
                and meta.get(GATEWAY_NOTICE_META_KEY) == GATEWAY_NOTICE_DECISION_CARD_SAVE_FAILED
            ):
                continue
            saw_trailing_error = True
    # The walk ran off the start of the window without meeting a conversational
    # row: a long turn can push its own opener and reply into the frozen prefix,
    # leaving only tool rows here. A trailing error row is still the evidence
    # the assistant branch above honors -- the turn ended in it and nothing
    # newer proves completion -- so it decides the same way.
    return saw_trailing_error


def holds_spoken_row(messages: list[dict]) -> bool:
    """True when *messages* hold a user or assistant row with content; a system notice
    such as a compaction notice is scaffolding."""
    return any(
        m.get("role") in ("user", "assistant")
        and bool(m.get("content"))
        and not is_system_notice(m.get("role"), m.get("meta"))
        for m in messages
    )


def unspoken_request_rows(rows: list[dict]) -> list[dict]:
    """The rows of the turn at the end of *rows*, from the message that opened it, when no
    person typed that message (a webhook's, a cron delivery's); else none.

    Not for a heartbeat's prompt, which is the owner's own text.
    """
    for i in range(len(rows) - 1, -1, -1):
        row = rows[i]
        meta = row.get("meta")
        kind = meta.get("injectKind") if isinstance(meta, dict) else None
        if row.get("role") == "inject" and kind in TURN_OPENING_INJECT_KINDS:
            return [] if kind == "heartbeat" else rows[i:]
        if row.get("role") in ("user", "nudge", "subagent"):
            return []
    return []


def holds_conversation(messages: list[dict], *, older_rows: bool) -> bool:
    """True when *messages*, a slot's window, hold a real turn to continue FROM.

    The conversation's floor qualifies: a user or assistant row with content
    (:func:`holds_spoken_row`), or an ``inject`` row that opened a turn of its own
    (:data:`TURN_OPENING_INJECT_KINDS`: a webhook's message, a heartbeat's prompt),
    which delivered to an unused chat is the only request there. A recovery or a
    replay goes on with the rows above it, so alone it is no request. Rows are walked
    with the same skip rules as ``is_turn_interrupted``, so the two cannot disagree
    about what the floor is.

    With *older_rows* (rows older than the window are on disk), a ``tool`` row
    qualifies too: a long turn pushes its own opener and reply out of the window
    and leaves its tool rows here. An error row or notices alone are no turn of
    their own and never qualify.
    """
    if holds_spoken_row(messages):
        return True
    saw_tool = False
    for m in messages:
        meta = m.get("meta")
        if (
            m.get("role") == "inject"
            and m.get("content")
            and isinstance(meta, dict)
            and meta.get("injectKind") in TURN_OPENING_INJECT_KINDS
        ):
            return True
        saw_tool = saw_tool or m.get("role") == "tool"
    return older_rows and saw_tool


#: How long an interrupted turn stays on offer to the bulk Resume: a week, the
#: same window an ``[OPTIONS:]`` ending keeps its session in Waiting. A
#: transcript is restored with its tail on every boot, so a turn cut short once
#: would otherwise be offered for as long as the session exists.
INTERRUPTED_BULK_RESUME_MAX_AGE_SECS = 7 * 24 * 3600


def is_interruption_stale(messages: list[dict], now: float) -> bool:
    """True when the newest durable row is older than the bulk-Resume window.

    Only the bulk Resume (the sidebar's "Resume N sessions" row and
    ``POST /api/chat/slots/resume-all``) reads this. The session still counts as
    interrupted everywhere else, so its own composer keeps offering Resume.

    The newest durable row is the same row the sidebar sorts by (``last_ts``):
    a session someone touched since the turn was cut short is not stale. An
    unreadable stamp is never stale, so the session stays on offer as before.
    """
    for m in reversed(messages):
        if m.get("role") in _TRANSIENT_ROLES:
            continue
        bucket, at = transcript_sort_key(m.get("ts") or "")
        return bucket == 0 and now - at > INTERRUPTED_BULK_RESUME_MAX_AGE_SECS
    return False


#: ``chat_utils.AUTH_REQUIRED_KIND`` and ``KIRO_CLI_SIGN_IN_KIND``, spelled here for the
#: reason ``_MODEL_UNAVAILABLE_KIND`` is (``test_newest_error_is_sign_in.py`` pins them equal).
_SIGN_IN_KINDS = ("auth_required", "kiro_cli_sign_in")


def newest_error_is_sign_in(messages: list[dict]) -> bool:
    """True when the newest error row is a sign-in error and no reply or new turn follows it.

    The sidebar's twin of ``authRequiredIsNewest`` in
    ``website/src/pages/chat/transcriptRenderers.tsx``, so an interrupted
    session's row names the sign-in first, as the composer's hint does.
    ``test/fixtures/sign_in_newest_rows.json`` holds both to the same answers.
    """
    for m in newest_first_past_file_changes_row(messages):
        role = m.get("role")
        meta = m.get("meta")
        if not isinstance(meta, dict):
            meta = {}
        if role == "error":
            return m.get("kind") in _SIGN_IN_KINDS or meta.get("kind") in _SIGN_IN_KINDS
        if is_gateway_subagent_card(m):
            continue
        if role in ("assistant", "nudge", "subagent") or (role == "user" and not meta.get("steer")):
            return False
        if role == "inject" and meta.get("injectKind") in TURN_OPENING_INJECT_KINDS:
            return False
    return False


def _mark_permission_resolved(
    messages: list[dict],
    request_id: str,
    decision: str,
    *,
    only_if_pending: bool = False,
) -> bool:
    """Persist a resolved decision into a permission message's cls JSON.

    Returns True when a permission message was written. Callers holding the
    owning slot MUST set ``slot._dirty = True`` on a True return — the periodic
    flush skips non-dirty slots, so an unflagged in-place mutation can be lost
    on restart and the card comes back as an unanswerable orphan.

    ``only_if_pending`` leaves an already-resolved message untouched (and
    returns False). Use it for backstop callers that must not clobber a richer
    decision already recorded by the primary resolver — e.g. "trust"/"yolo",
    which the UI renders as "Trusted — auto-approving future calls" and would
    otherwise be flattened to a bare "approved".
    """
    for msg in reversed(messages):
        if msg.get("role") == "permission":
            try:
                cls = json.loads(msg.get("cls", "{}"))
                if not isinstance(cls, dict):
                    # Valid JSON but not an object — cannot carry "resolved".
                    # Mirrors parse_cls_meta() / _sweep_stale_permissions().
                    continue
                if cls.get("request_id") == request_id:
                    if only_if_pending and "resolved" in cls:
                        return False
                    cls["resolved"] = decision
                    msg["cls"] = json.dumps(cls)
                    return True
            except (json.JSONDecodeError, TypeError):
                pass
    return False


#: Transient/streaming roles that are never persisted by the save path
#: (``chat_persistence._build_message_entry`` returns ``None`` for them) and are
#: skipped by durable readers. Defined here — beside the trim path that must
#: count the durable rows it folds into the frozen prefix — and re-exported by
#: ``chat_persistence`` as ``_TRANSIENT_ROLES`` for its readers, so there is one
#: definition rather than two that can drift.
_TRANSIENT_ROLES = frozenset({"chunk", "done", "streaming", "queued", "permission", "elicitation"})


def durable_row_count(rows: Iterable[dict]) -> int:
    """How many of *rows* a durable read returns: everything non-transient.

    The one shared counting rule for the durable-only frozen-prefix counter
    (``_disk_older_durable_count``): every site that sets or advances it counts
    with this, so the restore paths, the channel restore and the trim path can
    never disagree about which rows are durable.
    """
    return sum(1 for m in rows if m.get("role") not in _TRANSIENT_ROLES)


#: Roles that exist only on the wire: appended so a reader/flush can see them,
#: never broadcast as a `chat_message` and never persisted (the mirror of
#: ``_TRANSIENT_ROLES`` above minus the rows that ARE broadcast).
#: They get no ``meta.mid`` — see ``_ChatSlot.append``.
_WIRE_ONLY_ROLES = frozenset({"chunk", "done", "streaming"})


def row_mid(row: Any) -> str | None:
    """The delivery identity stamped on an appended window row, or ``None``.

    The ONE extraction of ``meta.mid`` shared by every dual-writer that reads
    the id off a ``_ChatSlot.append`` return to stamp its durable transcript
    copy. Mirrors the read side (``_append_unflushed_tail`` matches only a
    non-empty ``str``): any other shape reads as "no identity" here rather than
    being persisted as an id the reader is structurally unable to match.
    Tolerates a non-dict *row* so a caller handed a test double degrades to
    ``None`` (an id-less durable copy) instead of raising.
    """
    if not isinstance(row, dict):
        return None
    meta = row.get("meta")
    mid = meta.get("mid") if isinstance(meta, dict) else None
    return mid if isinstance(mid, str) and mid else None


def _compaction_keep_record(key: str) -> dict[str, Any] | None:
    """This session's pending ``compaction.keep`` record, or ``None``. Never raises.

    ``None`` is the overwhelmingly common answer -- the seam is off until the owner
    consents to a third, whole-transcript scope -- and it is also what a scoring run
    that missed the compaction produces. The notice row then looks exactly as it does
    without the seam, which is the point's own stated contract: the measurement may
    cost an observation and must never cost the notice.

    The read is DESTRUCTIVE (``take_record``): the record describes ONE compaction, so
    leaving it in place would attach it to the next one on this key.

    Imported inside the function and guarded as a whole: the decisions package is an
    optional subsystem and this module is on the gateway boot path, so a build without
    it -- or with a broken point file -- still appends the notice.
    """
    try:
        from kiro_crew.decisions.points.compaction_keep import take_record

        return take_record(key)
    except Exception:
        logger.debug("compact notice: no decision record for %s", key, exc_info=True)
        return None


def append_and_surface(
    state: "DashboardState",
    slot: "_ChatSlot",
    role: str,
    content: str,
    cls: str = "",
    *,
    meta: dict | None = None,
    broadcast_user: bool = False,
    display_redacted: bool = False,
) -> dict[str, Any]:
    """Append a row and surface it live -- through exactly one identity-carrying door.

    The ONE way to append a window row that must also render in the open chat
    immediately. ``_ChatSlot.append`` already delivers a live ``chat_message``
    (via ``_on_message`` -> ``_broadcast_chat_message``, carrying the minted
    ``meta.mid``) whenever ``not slot._has_reader`` -- so an unconditional
    manual ``broadcast_ws("chat_message", ...)`` after an append ships the SAME
    row a second time. Worse, the hand-built frames carried no ``meta.mid``,
    and the frontend's redelivery guard declines mid-less frames rather than
    guessing (``isRedeliveredMessage``), so each extra copy renders as a new
    bubble.

    The manual frame is emitted only in the one case append's own callback is
    suppressed (``slot._has_reader``: an HTTP stream reader is draining
    ``_pending`` for the actively streaming client, and other windows still
    need the row) -- mirroring the pattern at ``handlers/files.py`` -- and it
    carries the appended row's ``ts`` + ``meta`` (mid included), so a client
    that receives the row through two doors can now recognise "this row again"
    instead of rendering a duplicate.

    ``user`` rows: ``append`` skips broadcasting them by default because the
    composer that submitted them already rendered them optimistically -- true
    only of a message typed in THIS dashboard. Callers surfacing a user row
    that originated elsewhere (a channel mirror, a Go-button label) pass
    ``broadcast_user=True`` and get the same single identity-carrying delivery.

    Redaction is the caller's job (unchanged from the sites this replaces):
    content passed here must already be display-safe. Both doors also run the
    same display pass on non-user content: the reader-suppressed frame below is
    built by ``chat_message_note`` + ``chat_message_frame``, the same builders
    the append door's WebSocket arm uses, so the frame is identical whether or
    not a stream reader is attached. A route kind belongs in ``meta``, which
    both doors carry.

    *display_redacted* is for a ``user`` row no person typed (a program's text,
    which can repeat earlier model output): the row is stored as given, and the one
    live frame carries the display redaction a non-user row gets, on its content
    and on the carried user segment its meta repeats.

    Returns the appended row (so callers can read ``row_mid`` off it).
    """
    if display_redacted and role == "user":
        from kiro_crew.dashboard.chat_utils import redact_display_content
        from kiro_crew.dashboard.chat_utils_injected_rows import CARRIED_USER_SEGMENT_META_KEY

        msg = slot.append(role, content, cls, meta=meta)
        shown = {**msg, "content": redact_display_content(msg.get("content", ""))}
        shown_meta = shown.get("meta")
        if isinstance(shown_meta, dict) and isinstance(
            shown_meta.get(CARRIED_USER_SEGMENT_META_KEY), str
        ):
            shown["meta"] = {
                **shown_meta,
                CARRIED_USER_SEGMENT_META_KEY: redact_display_content(
                    shown_meta[CARRIED_USER_SEGMENT_META_KEY]
                ),
            }
        workspace = getattr(slot, "workspace", None)
        note = chat_message_note(
            slot.key, shown, workspace=workspace if isinstance(workspace, str) else None
        )
        state.broadcast_ws("chat_message", chat_message_frame(note, include_metadata=True))
        return msg
    if broadcast_user:
        msg = slot.append(role, content, cls, broadcast_user=True, meta=meta)
    else:
        msg = slot.append(role, content, cls, meta=meta)
    if getattr(slot, "_has_reader", False):
        workspace = getattr(slot, "workspace", None)
        note = chat_message_note(
            slot.key, msg, workspace=workspace if isinstance(workspace, str) else None
        )
        state.broadcast_ws("chat_message", chat_message_frame(note, include_metadata=True))
    return msg
