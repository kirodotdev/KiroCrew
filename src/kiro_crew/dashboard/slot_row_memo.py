"""Per-slot memos behind the sidebar row projection (``SlotProjection.to_dict``).

Every slots frame and every ``GET /api/chat/slots`` re-projects every open
slot on the event loop. Most of a row is plain attribute reads, but the
transcript scan (last message, options, activity stamps), the display redaction of the title and preview, and the channel-link
rows cost tens of microseconds a slot, and on a sidebar of thousands of tabs
where one slot changed that is almost all wasted work.

Each memo here is keyed on the inputs of the value it stands for:

- the transcript summary on the row count plus a copy of every row the scan
  READ, each row's ``meta`` included (``RowsProbe`` records how far from the
  end it looked); the scan is a pure function of those rows, so equal rows
  give an equal answer even after an in-place edit that bumped nothing. A
  scan that read more than ``MAX_MEMO_TAIL`` rows stores nothing, so a slot
  mid tool-heavy turn or mid stream is recomputed every pass, as before;
- redacted strings on the text plus ``display_redaction_stamp()``, which names
  every rule the display battery reads, or that the battery hands this pass's
  text back as written;
- the channel-link rows on the session map's mutation counter, the slot's
  own legacy Slack fields, the registered transports and what masks a link
  target. The counter is the one key a writer must move; a source guard checks
  that every map writer does;
- the bare audience's source-link chips (``slot_transcript.to_dict``) on the
  identity of the extracted link list, which extraction rebuilds on every
  rerun. The owner and dashboard-user chips read the check-status and
  public-repo caches and audit, so they are rebuilt every pass.

The owner reads the rows as written while redaction is off and every other
reader reads them masked, so passes for the two differ in their stamp alone. A
memo keeps the answers of the last :data:`MEMO_ANSWERS` stamps, and neither
reader is ever given the other's: an answer is found only under its own stamp.
The stamp names how often the setting changed, so no answer outlives a change,
and a pass the setting changes under computes the rows it has left
(:func:`pass_memo`).

The summary and title memos are not stored when what they would keep counts
more than ``MAX_MEMO_TEXT``, so a very long reply or title is recomputed each
pass instead of staying pinned on the slot. The other two hold bounded values:
the chips memo keeps the slot's own extracted link list (at most 64 links) and
at most three chips, and the link memo one row per channel binding.

Memos are consulted only inside a pass that set :data:`ROW_MEMO`
(``serialize_slots``), which reads the global parts of the keys once per pass.
Any other caller projects from scratch, exactly as before.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from itertools import chain
from typing import Any, NamedTuple

from kiro_crew import redaction_seams
from kiro_crew.clear_command import CONVERSATION_RESET_KIND, CONVERSATION_RESET_ROLE
from kiro_crew.constants import (
    _TRAILING_CONTROL_LINES_RE,
    OPTIONS_RE_LINE,
    _in_open_fence,
    _is_string_tag_line,
)
from kiro_crew.dashboard.gateway_notice import (
    GATEWAY_NOTICE_BOT_CHAT_NOT_SAVED,
    GATEWAY_NOTICE_CHAT_NOT_SAVED,
)
from kiro_crew.dashboard.run_yourself_fence import RUN_YOURSELF_LANG
from kiro_crew.dashboard.slot_buffers import OPTION_ACTION_META_KEY, OPTION_ACTION_NOTE
from kiro_crew.dashboard.system_notices import (
    is_file_changes_row,
    is_restart_notice,
    is_speech_row,
    is_system_notice,
    is_turn_row,
)
from kiro_crew.messaging.alternation_echo import is_stored_echo_row
from kiro_crew.messaging.steer_ack import close_open_ack, strip_steering_acks
from kiro_crew.option_marker_scan import option_labels
from kiro_crew.preview_text import hidden_invisible_assistant_row


def published_setting() -> tuple[bool, int]:
    """The owner's redaction setting as last published here, and how often it changed."""
    return redaction_seams.published_off(), redaction_seams.generation()


@dataclass(frozen=True)
class RowMemoContext:
    """The per-pass halves of the memo keys, read once by ``serialize_slots``."""

    #: ``display_redaction_stamp()``.
    redaction: tuple[object, ...]
    #: Session-map generation, registered transports and what masks a link target,
    #: or ``None`` when the session manager offers no generation (a test double):
    #: links unmemoized.
    links: tuple[object, ...] | None
    #: Hits and misses per memo in this pass, logged at debug level when it ends.
    counts: Counter[str] = field(default_factory=Counter, compare=False)
    #: :func:`published_setting` from before the other fields were read.
    published: tuple[bool, int] = field(default_factory=published_setting, compare=False)


ROW_MEMO: ContextVar[RowMemoContext | None] = ContextVar("slot_row_memo", default=None)


def pass_memo() -> RowMemoContext | None:
    """The running pass's memo context, or ``None`` when a redacted value must be computed.

    ``None`` outside a pass, and for the rest of a pass the owner's redaction setting
    changed under: a yielding pass lets a request change it between two rows, and
    every row built from then on reads the new setting.
    """
    ctx = ROW_MEMO.get()
    if ctx is None or ctx.published != published_setting():
        return None
    return ctx


def row_memo_context(state: Any) -> RowMemoContext:
    """The global halves of the per-slot memo keys for a pass over *state*'s slots.

    The link part is ``None`` (links unmemoized) unless the session manager reports a
    real ``(map id, counter)`` generation: a test double answers with a mock. It names
    what ``slots_frame._redacted_link_target`` reads besides the target: that pass runs
    in this context, not in the chat seam the redaction stamp stands for.
    """
    # circular import: chat_utils_display imports dashboard.state, which imports this module.
    from kiro_crew.dashboard.chat_utils_display import display_redaction_stamp
    from kiro_crew.security import redaction
    from kiro_crew.security.redaction_switch import credential_pass_bypassed

    # Read first: a setting that changes after this line ends the memo (``pass_memo``).
    published = published_setting()
    stamp = display_redaction_stamp()
    sessions = getattr(state, "sessions", None)
    reader = getattr(sessions, "session_map_generation", None)
    generation = reader() if callable(reader) else None
    links: tuple[object, ...] | None = None
    if type(generation) is tuple:
        transports = getattr(state, "channel_transports", None) or {}
        links = (
            id(sessions),
            generation,
            credential_pass_bypassed(),
            redaction._token_param_exempt_prefixes(),
            tuple(
                (
                    channel_type,
                    id(transport),
                    bool(
                        getattr(
                            getattr(transport, "capabilities", None),
                            "supports_proactive_send",
                            False,
                        )
                    ),
                )
                for channel_type, transport in list(transports.items())
            ),
        )
    return RowMemoContext(redaction=stamp, links=links, published=published)


#: How many stamps a memo keeps an answer for: the owner's and everybody else's.
MEMO_ANSWERS = 2

#: A memo's answers, newest first, each under the key it was computed for.
Answers = tuple[tuple[object, Any], ...]

#: What :func:`recall` returns when no answer is held under the key.
MISSING = object()


def recall(answers: Answers | None, key: object) -> Any:
    """The value *answers* hold under *key*, or :data:`MISSING`."""
    for held, value in answers or ():
        if held == key:
            return value
    return MISSING


def remember(answers: Answers | None, key: object, value: Any) -> Answers:
    """*value* under *key* and the newest other answers, :data:`MEMO_ANSWERS` in all."""
    return ((key, value), *(answers or ())[: MEMO_ANSWERS - 1])


class RowsProbe(Sequence[Any]):
    """A read-only view of a row list that records the oldest row a reader saw.

    ``low`` is the index of the oldest row read: a newest-first walk lowers it
    one row at a time, and anything else (forward iteration, indexing) reads as
    the whole list, so ``rows[low:]`` always covers every row that was read.
    """

    __slots__ = ("_rows", "low")

    def __init__(self, rows: Sequence[Any]) -> None:
        self._rows = rows
        self.low = len(rows)

    def __len__(self) -> int:
        return len(self._rows)

    def __bool__(self) -> bool:
        return bool(self._rows)

    def __reversed__(self) -> Iterator[Any]:
        rows = self._rows
        for index in range(len(rows) - 1, -1, -1):
            if index < self.low:
                self.low = index
            yield rows[index]

    def __iter__(self) -> Iterator[Any]:
        self.low = 0
        return iter(self._rows)

    def __getitem__(self, index: Any) -> Any:
        self.low = 0
        return self._rows[index]


class RowSummary(NamedTuple):
    """What the sidebar row reads from the transcript, as a pure function of the rows."""

    last_ts: Any
    last_msg: str
    has_options: bool
    options_ts: str
    #: Already redacted.
    options: tuple[str, ...]
    prompt_preview: str
    last_conv_role: str
    last_activity_ts: str
    last_agent_ts: str
    #: The newest durable row somebody wrote (not a boot's Trust row): what the
    #: session list orders the chat by (``last_turn_ts`` while no turn runs).
    last_written_ts: str = ""
    #: The newest assistant reply the crewmate's chat draws, what badges a crewmate thread.
    last_reply_ts: str = ""
    #: The newest durable row that badges any other chat: not a prompt, a recycle
    #: notice or a restart's Trust row.
    last_unread_ts: str = ""
    unread_failed: bool = False
    #: The newest reply's time, when it may hand the owner a command; the owner's views of the
    #: list read which (``run_yourself_fence``). Nothing of the reply is kept here.
    run_yourself_ts: str | None = None


def is_option_note_row(row: Any) -> bool:
    """Whether *row* is a note a follow-up note chip wrote (``meta.optionAction``)."""
    meta = row.get("meta") if isinstance(row, dict) else None
    return (
        is_posted_note_row(row)
        and isinstance(meta, dict)
        and meta.get(OPTION_ACTION_META_KEY) == OPTION_ACTION_NOTE
    )


def _offered_note_labels(text: str) -> list[str]:
    """The ``note=`` labels in *text*'s trailing control-tag block, in reading order.

    Mirrors the dashboard's ``findTags``: blank lines and the other control-tag
    families are skipped, any other line ends the block, and a block inside an
    open code fence offers nothing.
    """
    lines = text.split("\n")
    labels: list[str] = []
    top: int | None = None
    for k in range(len(lines) - 1, -1, -1):
        line = lines[k]
        if not line.strip() or _TRAILING_CONTROL_LINES_RE.fullmatch(line):
            continue
        if not _is_string_tag_line(line):
            break
        top = k
        body = line.strip()[4:-3].strip()
        _, _, rest = body.partition(":")
        action, eq, label = rest.partition("=")
        if eq and action.strip().lower() == "note" and label.strip():
            labels.insert(0, label.strip())
    if top is None or _in_open_fence(text, sum(len(line) + 1 for line in lines[:top])):
        return []
    return labels


def _is_retry_notice(row: dict) -> bool:
    """Whether error *row* is an auto-retry notice, as the dashboard's ``isRetryNotice`` reads it."""
    # circular import: chat_utils_injected_rows imports dashboard.state, which imports this module.
    from kiro_crew.dashboard.chat_utils_injected_rows import TRANSIENT_RETRY_KIND

    meta = row.get("meta")
    return row.get("kind") == TRANSIENT_RETRY_KIND or (
        isinstance(meta, dict) and meta.get("kind") == TRANSIENT_RETRY_KIND
    )


def _served_text(content: object) -> str:
    """*content* as ``serialize_wire_content`` serves it."""
    # circular import: chat_utils_display imports dashboard.state, which imports this module.
    from kiro_crew.dashboard.chat_utils_display import serialize_wire_content

    return serialize_wire_content(content)


def note_offer_is_current(rows: Sequence[Any], label: str) -> bool:
    """Whether the newest reply in *rows* still offers the note chip *label*.

    The newest user or assistant row must be the agent's reply and its first
    ``note=`` tag must carry *label*, with no chip note, no posted note that
    offers choices, no terminal error and no Stop card written after it. A pick
    from an older reply fails, so it cannot land below a newer one and answer it.
    It answers as ``deriveFollowUpOptions(...).followUpNotes`` does; the note-offer
    parity fixture holds both to one table.
    """
    # circular import: dashboard.state imports this module.
    from kiro_crew.dashboard.state import is_stop_event_row

    for message in reversed(rows):
        if not isinstance(message, dict):
            continue
        if is_option_note_row(message):
            return False
        # A newer note's own [OPTIONS:] ask is the offer the dashboard now draws.
        if is_posted_note_row(message) and _text_offers_options(
            _served_text(message.get("content"))
        ):
            return False
        role = message.get("role")
        # The turn ended unanswered, so nothing is running to wait for: the dashboard
        # offers that reply's choices as sends, never as a note.
        if is_stop_event_row(message) or (role == "error" and not _is_retry_notice(message)):
            return False
        if role == "user":
            return False
        meta = message.get("meta") or {}
        # Served as the say-nothing reply (``_prepare_messages``), so the chip above stays.
        if role != "assistant" or is_system_notice(role, meta) or is_stored_echo_row(message):
            continue
        # A client is served a structured content as its JSON text, so that is what the
        # chip reads; it is a drawn reply.
        text = _served_text(message.get("content"))
        # As deriveFollowUpOptions calls it (steerChip: false): the chip above
        # such a row stays on screen, so a pick of it must be accepted.
        if not text or hidden_invisible_assistant_row(message, steer_chip=False):
            continue
        labels = _offered_note_labels(_strip_inline_thinking(text))
        return bool(labels) and labels[0] == label
    return False


#: Every marker head the dashboard's ``parseOptions`` reads: singular or plural, any case.
_OPTION_HEAD_RE = re.compile(r"\[OPTIONS?:", re.IGNORECASE)


def _text_offers_options(text: str) -> bool:
    """Whether note text *text* carries an ``[OPTION(S):]`` marker with any choice."""
    # The backend pattern reads only the uppercase plural head, so fold the rest into it.
    text = _OPTION_HEAD_RE.sub("[OPTIONS:", text)
    if "[OPTIONS:" not in text:
        return False
    matches = list(OPTIONS_RE_LINE.finditer(text))
    return bool(matches) and bool(option_labels(matches[-1].group("labels")))


_THINKING_TAG_NAMES = ("thinking", "antml:thinking")


def _strip_inline_thinking(text: str) -> str:
    """*text* with the inline ``<thinking>`` blocks the dashboard hides removed.

    Mirrors ``extractInlineThinking(text).cleaned``: a block counts only when its
    opener starts a line (at most three spaces in) outside a fenced code block.
    A finished reply keeps an unclosed opener and everything after it, which is
    why a fence inside such a block still vetoes a trailing tag.
    """
    if "thinking>" not in text:
        return text
    out = ""
    cursor = 0
    removed = False
    line_start = 0
    fence: tuple[str, int] | None = None
    while line_start < len(text):
        nl = text.find("\n", line_start)
        line_end = len(text) if nl < 0 else nl
        nxt = len(text) if nl < 0 else nl + 1
        indent = 0
        while indent < 4 and line_start + indent < line_end and text[line_start + indent] == " ":
            indent += 1
        first = text[line_start + indent] if indent < 4 and line_start + indent < line_end else None
        if fence is not None:
            if first == fence[0]:
                run = 0
                while (
                    line_start + indent + run < line_end
                    and text[line_start + indent + run] == fence[0]
                ):
                    run += 1
                if run >= fence[1] and not text[line_start + indent + run : line_end].strip():
                    fence = None
            line_start = nxt
            continue
        if first in ("`", "~"):
            run = 0
            while line_start + indent + run < line_end and text[line_start + indent + run] == first:
                run += 1
            if run >= 3:
                fence = (first, run)
            line_start = nxt
            continue
        name = next(
            (
                n
                for n in _THINKING_TAG_NAMES
                if first == "<" and text.startswith(f"<{n}>", line_start + indent)
            ),
            None,
        )
        if name is None:
            line_start = nxt
            continue
        close = f"</{name}>"
        close_at = text.find(close, line_start + indent + len(name) + 2)
        if close_at < 0:
            break
        out += text[cursor:line_start]
        cursor = close_at + len(close)
        removed = True
        if cursor < len(text) and text[cursor] == "\n":
            cursor += 1
        if not out or out.endswith("\n\n"):
            while cursor < len(text) and text[cursor] == "\n":
                cursor += 1
        if cursor == 0 or text[cursor - 1] == "\n":
            line_start = cursor
        else:
            nl = text.find("\n", cursor)
            line_start = len(text) if nl < 0 else nl + 1
    if not removed:
        return text
    return out + text[cursor:]


def is_posted_note_row(row: Any) -> bool:
    """Whether *row* is the visible line a ``POST .../note`` wrote.

    Both writers (the immediate append and the held-note flush) stamp
    ``meta.noteSession`` on the row, and that stamp is what reaches disk; the
    ``reconcile-note`` class lives only on the in-memory row. Other ``inject``
    rows (hook continuations, recovery prompts, cron and tool-block notices)
    carry neither, so ``role == "inject"`` alone would let them through.

    The class is matched as a whole class of the list, as the dashboard's
    ``isReconcileNote`` matches it: ``reconcile-note-draft`` is another class.
    """
    if not isinstance(row, dict) or row.get("role") != "inject":
        return False
    cls = row.get("cls")
    if isinstance(cls, str) and "reconcile-note" in _CLASS_LIST_SPLIT_RE.split(cls):
        return True
    meta = row.get("meta")
    return isinstance(meta, dict) and bool(meta.get("noteSession"))


#: A ``cls`` class list splits on ASCII whitespace only, as the DOM's does.
_CLASS_LIST_SPLIT_RE = re.compile(r"[\t\n\f\r ]+")

_NOT_SAVED_NOTICES = (GATEWAY_NOTICE_CHAT_NOT_SAVED, GATEWAY_NOTICE_BOT_CHAT_NOT_SAVED)


def _nobody_wrote(role: object, meta: object) -> bool:
    """A bookkeeping row that counts as neither activity nor unread."""
    return is_restart_notice(role, meta) or (
        isinstance(meta, dict)
        and (
            meta.get("notice") in _NOT_SAVED_NOTICES
            or (role == CONVERSATION_RESET_ROLE and meta.get("kind") == CONVERSATION_RESET_KIND)
        )
    )


def summarize_rows(
    rows: Sequence[Any],
    *,
    transient_roles: frozenset[str],
    redact: Callable[[str], str],
    parse_options: Callable[[str], list[str]],
    strip_options: Callable[[str], str],
    is_system_notice: Callable[[str, dict], bool],
    last_message_preview: Callable[[str], str],
    retry_kind: str,
) -> RowSummary:
    """Scan *rows* newest-first for every transcript-derived field of the row."""
    # The newest DURABLE row: a transient row (the turn-end ``done`` row
    # among them) is never persisted, so a slot rebuilt from disk after a
    # gateway restart lacks it. Projecting from one would move ``last_ts``
    # backwards across the restart, and the dashboard stores ``last_ts`` as
    # the unread watermark it can only clear with a covering ``last_ts``.
    last_ts = next(
        (
            message.get("ts", "")
            for message in reversed(rows)
            if message.get("role") not in transient_roles
        ),
        "",
    )
    # The same row, unless it is a boot's Trust row: nobody wrote that, so the
    # list must not rank the chat by it, while the watermark above still covers it.
    # shortcut: the rows scanned are the transcript's tail (100 rows for a restored
    # row, 500 once its window loads), and a restart adds one such row each boot, so
    # a chat left idle through that many restarts reads as having no written row;
    # fix when the row is written once per chat and replaced, not once per boot.
    last_written_ts = next(
        (
            message.get("ts", "")
            for message in reversed(rows)
            if message.get("role") not in transient_roles
            and not _nobody_wrote(message.get("role"), message.get("meta"))
        ),
        "",
    )
    last_msg = ""
    has_options = False
    options_ts = ""
    options: list[str] = []
    run_yourself_ts: str | None = None
    prompt_preview = ""
    last_conv_role = ""
    # When the session last moved: the newest durable row of any role that is
    # not a system notice (a reload card is not activity) nor a boot's Trust row
    # (skipped below with the say-nothing reply). The scan runs
    # newest-first, so the first match IS the newest row by position; no
    # timestamp text is compared (rows mix naive and offset-aware formats).
    last_activity_ts = ""
    # When the AGENT last acted: the newest assistant / tool row. Kept apart
    # for readers that ask "did the agent act after X", which a user prompt
    # must not answer (the artifact freshness nudge).
    last_agent_ts = ""
    last_reply_ts = ""
    last_unread_ts = ""
    unread_failed = False
    failure_from_older_row = False
    found_conv = False
    # A goal-loop cycle's prompt is a ``nudge`` row, and a cycle that ends with
    # ``nothing_to_do`` writes no reply after it. The loop has run past an
    # ``[OPTIONS:]`` ask older than that row, so that ask does not hold it.
    cycle_after_reply = False
    # A note a follow-up note chip wrote answers the ask above it, as the dashboard's
    # chip scan reads it, so that ask does not wait on the person.
    note_answered = False
    for message in reversed(rows):
        # Sent as the say-nothing reply: no preview, reply, unread mark or activity.
        # ``last_ts`` above still counts it, so the unread watermark covers it.
        if is_stored_echo_row(message):
            continue
        role = message.get("role")
        msg_meta = message.get("meta") or {}
        # A boot's row about the chat's Trust, or the line that says the chat is not
        # saved: nobody wrote in the chat, so it is neither activity nor unread, and
        # no other field reads such a row.
        # ``last_ts`` above still counts it, so the unread watermark covers it.
        if _nobody_wrote(role, msg_meta):
            continue
        notice = is_system_notice(role, msg_meta)
        if role == "nudge" and not found_conv and not notice:
            cycle_after_reply = True
        if not found_conv and is_option_note_row(message):
            note_answered = True
        if not last_activity_ts and role not in transient_roles and not notice:
            last_activity_ts = message.get("ts") or ""
        if (
            not last_agent_ts
            and role in ("tool", "tool_call", "tool_result", "assistant")
            and not notice
        ):
            last_agent_ts = message.get("ts") or ""
        # Only speech (``is_speech_row``, what the crewmate's chat draws) moves the
        # reply time: a quiet turn's file-chip row, the say-nothing reply, a bare
        # steer ack or a workflow envelope shows nothing new in that chat.
        if (
            not last_reply_ts
            and role == "assistant"
            and not notice
            and is_speech_row(
                role, message.get("content"), msg_meta, variants=message.get("variants")
            )
        ):
            last_reply_ts = message.get("ts") or ""
        kind = msg_meta.get("kind") if isinstance(msg_meta, dict) else None
        failed = role == "error" and retry_kind not in (kind, message.get("kind"))
        recycled = isinstance(msg_meta, dict) and msg_meta.get("notice") == "session_recycled"
        # A prompt badges live only when mirrored from a channel, which the row does not record.
        if not last_unread_ts and role != "user" and role not in transient_roles and not recycled:
            last_unread_ts, unread_failed = message.get("ts") or "", failed
            # The row a turn's file changes ride on can follow its error row, so the
            # failure is read from the nearest older turn row.
            failure_from_older_row = is_file_changes_row(message)
        elif failure_from_older_row and is_turn_row(message):
            unread_failed, failure_from_older_row = failed, False
        if role in ("user", "assistant") and not notice:
            text = message.get("content") or ""
            if text:
                # What the bubble draws: a reply's inline ``<thinking>`` blocks are
                # hidden there, and its chips are read from the rest.
                if role == "assistant":
                    text = _strip_inline_thinking(text)
                if not found_conv:
                    found_conv = True
                    last_conv_role = role
                    if role == "assistant" and not cycle_after_reply and not note_answered:
                        # A workflow's report is kept under this role too, and hands nothing over.
                        if RUN_YOURSELF_LANG in text and is_speech_row(
                            role, text, msg_meta, variants=message.get("variants")
                        ):
                            run_yourself_ts = str(message.get("ts") or "")
                        options = parse_options(text)
                        has_options = bool(options)
                        if has_options:
                            options_ts = str(message.get("ts") or "")
                            stripped = redact(strip_steering_acks(strip_options(text)).strip())
                            prompt_preview = (
                                stripped[:240] + "…" if len(stripped) > 240 else stripped
                            )
                if not last_msg:
                    # Stripped, redacted and cut by the caller, which strips
                    # before redacting so markdown cannot split a credential
                    # signature and then rejoin it on the wire.
                    last_msg = last_message_preview(
                        close_open_ack(text, choices_out=True) if role == "assistant" else text
                    )
        elif not last_msg and is_posted_note_row(message):
            # Preview text only: a note is not the agent speaking, so it moves
            # neither ``last_conv_role`` nor the options ask.
            text = message.get("content") or ""
            if text:
                last_msg = last_message_preview(text)
        # An agent row is durable and not a notice, so once `last_agent_ts`
        # is set `last_activity_ts` is too.
        if found_conv and last_msg and last_agent_ts and last_reply_ts:
            break
    return RowSummary(
        last_ts=last_ts,
        last_msg=last_msg,
        has_options=has_options,
        options_ts=options_ts,
        options=tuple(redact(option) for option in options),
        prompt_preview=prompt_preview,
        last_conv_role=last_conv_role,
        last_activity_ts=last_activity_ts,
        last_agent_ts=last_agent_ts,
        last_written_ts=last_written_ts,
        last_reply_ts=last_reply_ts,
        last_unread_ts=last_unread_ts,
        unread_failed=unread_failed,
        run_yourself_ts=run_yourself_ts,
    )


#: The most rows a summary memo keeps a copy of. The scan breaks within a row or
#: two of the newest user or assistant row, but tool and chunk rows match none
#: of the roles it stops on, so during a tool-heavy turn or a long streamed
#: reply it reads back to the previous assistant row. Past this many rows the
#: copy and the compare cost more than the scan they would save, so the pass
#: computes and stores nothing; it is also what bounds the memory a slot holds.
MAX_MEMO_TAIL = 32

#: The most text a memo may keep, counted over everything the memo stores: every
#: value counts one, and a string or bytes value counts its length when longer. A memo outlives
#: the pass that built it, and some of what it stores is allocated for it alone
#: (an option label, the redacted title), so without a bound one long reply would
#: stay pinned on its slot. Past the budget the value is returned and nothing is
#: stored, so that slot is recomputed every pass, as before the memo.
MAX_MEMO_TEXT = 64 * 1024

_END = object()


def _within_budget(values: Iterable[Any], budget: int) -> bool:
    """Whether *values*, walked to their leaves, count at most *budget* (see above).

    The walk stops as soon as the count passes the budget, so its cost is bounded
    by the budget, not by the size of what it walks.
    """
    stack: list[Iterator[Any]] = [iter(values)]
    total = 0
    while stack:
        value = next(stack[-1], _END)
        if value is _END:
            stack.pop()
            continue
        if isinstance(value, (str, bytes)):
            # At least one, so a container of empty strings is counted too and
            # the walk stops after at most ``budget + 1`` values.
            total += max(1, len(value))
        else:
            total += 1
            if isinstance(value, dict):
                stack.append(chain.from_iterable(value.items()))
            elif isinstance(value, (list, tuple, set, frozenset)):
                stack.append(iter(value))
        if total > budget:
            return False
    return True


def _copy_row(row: dict) -> dict:
    """*row* and its ``meta`` dict copied; a row without ``meta`` keeps that shape."""
    copied = dict(row)
    meta = copied.get("meta")
    if isinstance(meta, dict):
        copied["meta"] = dict(meta)
    return copied


def memo_row_summary(
    slot: Any, rows: Sequence[Any], compute: Callable[[Sequence[Any]], RowSummary]
) -> RowSummary:
    """``compute(rows)``, reused while the rows it read are unchanged."""
    ctx = pass_memo()
    if ctx is None:
        return compute(rows)
    size = len(rows)
    memo = slot._row_summary_memo
    tail: list[Any] = []
    answers: Answers = ()
    if memo is not None and memo[0] == size and memo[1] == list(rows[size - len(memo[1]) :]):
        _, tail, answers = memo
        summary = recall(answers, ctx.redaction)
        if summary is not MISSING:
            ctx.counts["summary_hit"] += 1
            return summary
    ctx.counts["summary_miss"] += 1
    probe = RowsProbe(rows)
    summary = compute(probe)
    if size - probe.low > MAX_MEMO_TAIL:
        slot._row_summary_memo = None
        return summary
    if size - probe.low > len(tail):
        # Each row and its ``meta`` are copied, so an in-place edit of either (a
        # streamed chunk's content, ``meta["done"]`` on a finished stream) shows as
        # a difference at the next compare. No writer edits anything deeper. The
        # longest tail a scan read stands for every answer kept beside it.
        tail = [_copy_row(row) for row in rows[probe.low :]]
    answers = remember(answers, ctx.redaction, summary)
    while answers and not _within_budget((tail, answers), MAX_MEMO_TEXT):
        answers = answers[:-1]
    slot._row_summary_memo = (size, tail, answers) if answers else None
    return summary


def memo_redacted(
    slot: Any, texts: tuple[str, ...], redact: Callable[[str], str]
) -> tuple[str, ...]:
    """``redact`` of each of *texts* (the row's title fields), memoized per slot."""
    ctx = pass_memo()
    if ctx is None:
        return tuple(redact(text) for text in texts)
    memo = slot._row_redacted_memo
    answers: Answers = memo[1] if memo is not None and memo[0] == texts else ()
    out = recall(answers, ctx.redaction)
    if out is not MISSING:
        ctx.counts["redacted_hit"] += 1
        return out
    ctx.counts["redacted_miss"] += 1
    out = tuple(redact(text) for text in texts)
    answers = remember(answers, ctx.redaction, out)
    while answers and not _within_budget((texts, answers), MAX_MEMO_TEXT):
        answers = answers[:-1]
    slot._row_redacted_memo = (texts, answers) if answers else None
    return out
