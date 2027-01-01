"""Assistant-role system notices the gateway injects into a slot's feed.

Status reports -- the auto-compaction notices, the session-reload
confirmation, the session-switch boundary rows and the Task Runner notices a
run sends back to the conversation it was started from -- not real turns.
Every scan that walks for "the last real message" (the conversation floor, the
sidebar preview, backfill replay) must skip them, and the frontend keeps a twin of this set
(``website/src/lib/systemNotice.ts``): a kind skipped on one side but not the
other leaves the sidebar showing notice boilerplate while the chat pane shows
the real turn, or vice versa.
"""

import re
from collections.abc import Iterator, Sequence

from kiro_crew.agent_switch_command import switch_announcement
from kiro_crew.constants import (
    SUBAGENT_BATCH_COMPLETION_PREFIX,
    SUBAGENT_COMPLETION_META_KEY,
    SUBAGENT_COMPLETION_PREFIX,
)
from kiro_crew.messaging.alternation_echo import is_stored_echo_row
from kiro_crew.preview_text import drop_format_chars

#: The notice kinds and their test live in :mod:`kiro_crew.system_notice_kinds`,
#: which the context builder reads without importing the dashboard; this module's
#: importers keep this path.
from kiro_crew.system_notice_kinds import (  # noqa: F401 -- the notices' import path
    MEMORY_CHANGE_KIND,
    SESSION_RELOAD_KIND,
    SESSION_SWITCH_KIND,
    SYSTEM_NOTICE_KINDS,
    TASKRUNNER_NOTICE_KIND,
    is_session_boundary_notice,
    is_system_notice,
)

#: The rows a reload appends once the respawn it armed has ended, under the same
#: ``SESSION_RELOAD_KIND`` as its notice: the agent came back, or it starts with
#: the next message (eager spawn is off, or the respawn stood down). A respawn
#: that failed reads ``session_reload_failed_notice``.
SESSION_RELOAD_READY_TEXT = "The reloaded agent is ready."
SESSION_RELOAD_DEFERRED_TEXT = "The reloaded agent starts with the next message."
#: Bound on the error text the failed-respawn row carries into the chat.
_SESSION_RELOAD_ERROR_MAX_CHARS = 500

#: ``meta.kind`` of the notice row an agent harness's advisory is shown as
#: (``dashboard.harness_notice_rows``): text the harness sends in place of reply
#: text, such as a hook's block reason, so it answers the turn as reply text does.
#: ``HARNESS_ADVISORY_KIND`` in ``website/src/store/chat/selectors.ts`` is the twin;
#: ``state_parts.transcript_rows.is_turn_interrupted`` reads it.
HARNESS_ADVISORY_KIND = "harness_advisory"


def is_harness_advisory_row(m: dict) -> bool:
    """True when *m* is the notice row of a harness's advisory."""
    meta = m.get("meta")
    return (
        m.get("role") == "notice"
        and isinstance(meta, dict)
        and meta.get("kind") == HARNESS_ADVISORY_KIND
    )


#: What a switch notice names, per switch. The agent switch has no entry: it
#: reuses ``switch_announcement``, the line the ``/agent`` command and the
#: composer's announced switch already write, so one switch reads one way.
_SESSION_SWITCH_TEXT: dict[str, str] = {
    "model": "Model switched to {value}. Replies from here on use the new model.",
    "reasoning_effort": (
        "Reasoning effort switched to {value}. Replies from here on use the new reasoning effort."
    ),
    "workspace": "Workspace switched to {value}. Replies from here on use the new workspace.",
}

_SWITCH_VALUE_MAX = 80


def session_switch_notice(switch: str, value: str) -> str:
    """The text of the boundary row a session-resetting switch appends.

    Worded for both reset outcomes: when a live agent process existed it was
    torn down, and when none existed nothing was -- either way the next reply
    is the first one under the new value, so the row claims only that. It
    never says the agent "forgets": ``SessionManager.reset`` keeps the resume
    pointer, so the next turn reloads the conversation. An agent switch reads
    ``switch_announcement``'s line.

    *value* is shown on one line and capped: the workspace name reaches here
    from a request body with no grammar of its own.
    """
    shown = " ".join(str(value).split())
    if len(shown) > _SWITCH_VALUE_MAX:
        shown = shown[: _SWITCH_VALUE_MAX - 1] + "…"
    if switch == "agent":
        return switch_announcement(shown)
    return _SESSION_SWITCH_TEXT[switch].format(value=shown)


def session_reload_failed_notice(error: BaseException) -> str:
    """The row a reload appends when its respawn failed to start the agent.

    Led by the warning glyph the chat's notice card reads as its warn tone. The
    error is redacted over its whole text, then bounded: an agent error can carry
    a near-frame-limit payload, and this row is retained and broadcast.
    """
    # Call-time import: the history readers load this module, and the redaction
    # stack imports much of the package.
    from kiro_crew.security import redact_and_truncate

    detail = redact_and_truncate(str(error), _SESSION_RELOAD_ERROR_MAX_CHARS)
    return (
        "Warning: The reloaded agent did not start. The next message starts it again. "
        f"Last error: {detail or type(error).__name__}"
    )


#: ``meta.kind`` of the two system rows a boot leaves in a chat about its Trust or
#: Reads (``dashboard.chat_trust_restart``): the mode was turned off, or it was
#: kept. Wire values: the dashboard keys its localized card on the turned-off kind
#: (``TrustResetNoticeCard.tsx``), and ``RESTART_NOTICE_KINDS`` in
#: ``website/src/hooks/unreadOnAttention.ts`` is the twin of the set.
TRUST_RESET_NOTICE_KIND = "trust_reset_notice"
TRUST_KEPT_NOTICE_KIND = "trust_kept_notice"
RESTART_NOTICE_KINDS: frozenset[str] = frozenset({TRUST_RESET_NOTICE_KIND, TRUST_KEPT_NOTICE_KIND})
#: The modes a chat holds (``chat_trust_restart._MODE_LABELS``), as a kept row's
#: ``approval_mode`` names them.
_RESTART_NOTICE_MODES: frozenset[str] = frozenset({"trust", "trust_reads"})


def is_restart_notice(role: object, meta: object) -> bool:
    """True for a system row a boot wrote about the chat's Trust or Reads.

    The row reports what the restart did while nobody wrote in the chat, so the
    sidebar's activity and unread times skip it (``slot_row_memo.summarize_rows``),
    as the live badge does (``chatMessageMarksUnread``). ``last_ts`` still counts
    it: that is the read watermark, and a read must be able to cover the row.

    A kept row an earlier release wrote carries ``approval_mode`` (one of the two
    modes a chat holds) and no ``kind``; it is the one system row with that field,
    and it sits in the transcripts of exactly the chats this classification is
    for, so it counts as one too.
    """
    if role != "system" or not isinstance(meta, dict):
        return False
    # Saved meta holds whatever JSON a writer put there: a membership test on an
    # unhashable value would raise instead of answering False.
    kind = meta.get("kind")
    if isinstance(kind, str):
        return kind in RESTART_NOTICE_KINDS
    mode = meta.get("approval_mode")
    return kind is None and isinstance(mode, str) and mode in _RESTART_NOTICE_MODES


#: The injected workflow-completion envelope (``workflow_inject.py``) is written
#: under the assistant role, like the system notices above, and is likewise
#: status rather than speech -- but only when its HEADER parses. The frontend
#: (its ``WF_COMPLETION_RE``) deliberately draws a
#: malformed envelope as visible markdown rather than swallowing it, so a
#: prefix-only test here would hide from the roster a row the chat shows. Same
#: header shape as the frontend regex; ``test/fixtures/crewmate_speech_rows.json``
#: pins the two twins to one verdict per row.
WORKFLOW_COMPLETION_PREFIX = "[Workflow completion event]"
WORKFLOW_COMPLETION_HEADER_RE = re.compile(
    r"^\[Workflow completion event\]\s*\nWorkflow `[^`]+` \(wf_[A-Za-z0-9_]+\) → \*\*[a-z]+\*\*"
)

#: The injected sub-agent completion envelope is written under THREE roles --
#: ``subagent`` (the queue-drained injection), ``assistant`` (the Slack
#: gateway's delivery-timeout and orphan-notify variants) and ``user`` in old
#: scrollback -- so a role gate alone lets the assistant-role copy through as
#: the crewmate's own words. Status, not speech, when it parses the way the
#: frontend card parses it (``subagentCompletion.ts``: the ``meta`` facts the
#: gateway stamps, else the header line); a malformed envelope is drawn there
#: as visible markdown and is therefore quoted here too.
_SUBAGENT_OUTCOMES: frozenset[str] = frozenset({"ok", "failed", "stopped", "interrupted"})
_SUBAGENT_AGENT_HEADER_RE = re.compile(r"^Agent `[^`\n]+`(?: \([^)\n]*\))?([^\n]*)$", re.M)
#: The card refuses a per-agent header with no outcome glyph beside the id
#: ("degrade to normal rendering rather than guessing an outcome"), so a user who
#: pastes `[Subagent completion event]\nAgent \`demo\`` back into the chat is
#: drawn -- and must be quoted here too. Same glyph set as the frontend: the
#: glyphs are what saved history carries, the leading outcome word what current
#: gateways write.
_SUBAGENT_OUTCOME_GLYPH_RE = re.compile("[\u2705\u274c\u23f9\u26a0]")  # emoji-ok: old saved lead
_SUBAGENT_OUTCOME_WORD_RE = re.compile(r"^\s*(?:completed|failed|stopped|interrupted)\b")
_SUBAGENT_WAVE_RE = re.compile(
    r"^Batch results \d+/\d+ — wave finished: \d+ (?:\u2705|completed) · \d+ (?:\u274c|failed)"
    r" · \d+ (?:\u23f9|stopped) of \d+ agents\.",
    re.M,
)
_SUBAGENT_CHUNK_RE = re.compile(
    r"^Batch results \d+/\d+ — \d+ of \d+ delivered, \d+ still running\.", re.M
)


def is_subagent_completion_row(content: object, meta: object) -> bool:
    """True for a sub-agent completion envelope whose header parses.

    Twin of ``isSubagentCompletionMessage`` (``subagentCompletion.ts``): the
    ``meta`` facts win when they name a matching kind, else the wire header is
    matched -- the per-agent ``Agent <id>`` line for a single event, the
    wave / chunk digest line for a batch.
    """
    if not isinstance(content, str):
        return False
    single = content.startswith(SUBAGENT_COMPLETION_PREFIX)
    batch = content.startswith(SUBAGENT_BATCH_COMPLETION_PREFIX)
    if not (single or batch):
        return False
    facts = meta.get(SUBAGENT_COMPLETION_META_KEY) if isinstance(meta, dict) else None
    if isinstance(facts, dict):
        if single and facts.get("kind") == "single":
            agent_id = facts.get("agentId")
            if (
                isinstance(agent_id, str)
                and agent_id
                and facts.get("outcome") in _SUBAGENT_OUTCOMES
            ):
                return True
        if batch and facts.get("kind") == "batch":
            return True
    head = content.split("\n\n", 1)[0]
    if batch:
        return bool(_SUBAGENT_WAVE_RE.search(head) or _SUBAGENT_CHUNK_RE.search(head))
    header = _SUBAGENT_AGENT_HEADER_RE.search(head)
    if header is None:
        return False
    status = header.group(1)
    return bool(
        _SUBAGENT_OUTCOME_GLYPH_RE.search(status) or _SUBAGENT_OUTCOME_WORD_RE.match(status)
    )


def is_gateway_subagent_card(m: dict) -> bool:
    """True for a sub-agent card the gateway wrote under the assistant role.

    A run a restart cut, or a report that could not be delivered, leaves one. It is
    no reply and opens no turn, so a scan for how the chat's newest turn ended reads
    past it. The drained completion (role ``subagent``) opens a turn and is not one.
    Twin of ``isGatewaySubagentCard`` (``subagentCompletion.ts``).
    """
    return m.get("role") == "assistant" and is_subagent_completion_row(
        m.get("content"), m.get("meta")
    )


#: Roles whose text is something a person or the agent SAID to the other.
SPEECH_ROLES: frozenset[str] = frozenset({"user", "assistant"})


def is_workflow_completion_row(role: object, content: object) -> bool:
    return (
        role == "assistant"
        and isinstance(content, str)
        and content.startswith(WORKFLOW_COMPLETION_PREFIX)
        and WORKFLOW_COMPLETION_HEADER_RE.match(content) is not None
    )


def is_gateway_completion_row(row: dict) -> bool:
    """True for a workflow or sub-agent completion the gateway wrote into the chat
    under the assistant role, told by the tag it puts on the row: a person can paste
    one, and a model's reply can be worded like one."""
    meta = row.get("meta")
    return (
        row.get("role") == "assistant"
        and isinstance(meta, dict)
        and (meta.get("kind") == "workflow_result" or SUBAGENT_COMPLETION_META_KEY in meta)
    )


def is_speech_row(role: object, content: object, meta: object, *, variants: object = None) -> bool:
    """True for a row that is speech: a user or assistant row with visible text
    that is neither a system notice, nor a sub-agent completion envelope, nor
    -- under the assistant role only -- a well-formed workflow-completion
    envelope. The gateway injects workflow envelopes under the assistant role;
    a user who PASTES one has said something, and the chat draws it.

    The one backend spelling of what a crew member's chat DRAWS (crew-mode.md,
    "A crewmate's chat"; the frontend twin is ``isCrewmateSpeech`` in
    ``website/src/components/chat/crewmateBubbles.ts``). The Crew Members
    roster preview reads it so the row beside the chat quotes what the chat
    shows -- a compaction summary or a workflow envelope would otherwise
    overwrite the last thing the member said while the chat hides it.

    *variants* are the row's own: a placeholder an older Regenerate kept with
    variants stays speech, as the chat draws it.
    """
    if role not in SPEECH_ROLES:
        return False
    if is_system_notice(role, meta):
        return False
    # The say-nothing reply a quiet patrol ends on is a bare U+200B: format
    # characters only, truthy as a string, invisible on screen. Not speech.
    # Nor is a reply that is only kiro-cli's [STEERING steer-…] ack: the chat
    # strips it and draws no Steered chip there.
    if not isinstance(content, str):
        return False
    from kiro_crew.messaging.driver import strip_steering_markers

    visible = strip_steering_markers(content) if role == "assistant" else content
    if not drop_format_chars(visible).strip():
        return False
    # The backend's alternation placeholder, which the chat sends as the say-nothing reply.
    if is_stored_echo_row({"role": role, "content": content, "meta": meta, "variants": variants}):
        return False
    return not (
        is_subagent_completion_row(content, meta) or is_workflow_completion_row(role, content)
    )


#: The roles of the rows a turn writes as it runs; notice and status rows are not
#: among them.
TURN_ROW_ROLES = frozenset(
    {
        "user",
        "assistant",
        "nudge",
        "subagent",
        "inject",
        "tool",
        "tool_call",
        "tool_result",
        "error",
    }
)


def is_file_changes_row(m: dict) -> bool:
    """True for the row a turn's file changes ride on when it wrote no reply.

    ``chat_turn/file_changes._attach_file_changes`` writes it: an assistant row with
    no text whose ``meta.file_changes`` lists the files. It is no reply.
    """
    meta = m.get("meta")
    return (
        m.get("role") == "assistant"
        and not m.get("content")
        and isinstance(meta, dict)
        and isinstance(meta.get("file_changes"), list)
    )


def is_turn_row(m: dict) -> bool:
    """True for a row a turn writes as it runs, not a notice or status row."""
    role = m.get("role")
    meta = m.get("meta")
    return (
        role in TURN_ROW_ROLES
        and not is_system_notice(role, meta if isinstance(meta, dict) else {})
        and not is_gateway_subagent_card(m)
    )


def newest_first_past_file_changes_row(messages: Sequence[dict]) -> Iterator[dict]:
    """*messages* newest-first, without a file-changes row that follows an error row.

    The row a turn's file changes ride on (:func:`is_file_changes_row`) comes after
    the turn's error row when the turn ended on one, with only notice or status rows
    between. A scan for the row a turn ended on reads past it to that error row.
    After any other turn row (a tool row of an agent-started turn, which writes no
    opener) it is that later turn's quiet ending and is kept.
    """
    held: dict | None = None
    between: list[dict] = []
    for m in reversed(messages):
        if held is None:
            if is_file_changes_row(m):
                held = m
            else:
                yield m
            continue
        if not is_turn_row(m):
            between.append(m)
            continue
        if m.get("role") != "error":
            yield held
        yield from between
        held, between = None, []
        if is_file_changes_row(m):
            held = m
        else:
            yield m
    if held is not None:
        yield held
    yield from between
