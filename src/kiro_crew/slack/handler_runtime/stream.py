"""How a turn's answer reaches Slack.

``_AnswerStream`` carries one turn's answer onto Slack: the stream message and its
rotation, the rolling credential redactor, the delivery debt, the task cards and their
elapsed-time timer, the text, reasoning and tool-call projections, the pause for an
approval prompt, and the final flush and seal. Beside it sit the OPTIONS and control-tag
holds that keep a trailer off the append-only stream until the stream can tell it is one,
and the bounded message edits the non-streaming fallback uses.

Composed onto :mod:`kiro_crew.slack.handler`; see
:mod:`kiro_crew.slack.handler_runtime`.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.slack.handler import (
        _COMMENT_HOLD_MAX,
        _CURSOR,
        _EDIT_INTERVAL,
        _NO_RESPONSE,
        _REVIEW_PLACEHOLDER_TS,
        _STATUS_WORKING,
        _STREAM_CONTINUED,
        _THINKING,
        _THINKING_PLACEHOLDER,
        ACTIVATION_REVIEW,
        CONTINUES_BELOW,
        DELIVERY_DEBT_NOTICE,
        LINE_BREAKS,
        MARKER_WRAPPERS,
        OPTIONS_RE_LINE,
        SLACK_MSG_LIMIT,
        TRUNCATION_NOTICE,
        LLMEvent,
        QuotedDirectiveFilter,
        SlackClientOps,
        StreamRedactor,
        _convert_tables,
        _SteeringMarkerFilter,
        could_be_echo,
        echo_prefix_len,
        edit_into_markdown,
        ends_plain_sentence,
        format_raw_command,
        is_control_tag_tail,
        is_echo,
        is_wait_identity,
        logger,
        markdown_table_parts,
        message_landed_since,
        messages_noted,
        redact,
        redact_credentials,
        redact_exfiltration_urls,
        relocate_glued_tail_marker,
        seal_stream,
        split_message,
        stream_clock,
        stream_due_for_renewal,
        strip_control_comments,
        strip_thinking_tags,
    )


def _at_tag_line_start(stream_buffer: str) -> bool:
    """Whether the next character lands where a control-tag LINE may begin.

    The tag grammar is line-leading with at most three characters of indent
    (CommonMark: four is an indented code block). The current line is whatever
    follows the buffer's last newline; an EMPTY buffer is admitted too, because
    the buffer is cleared at every flush and the hold cannot see what was
    already appended. That over-approximates once per flush boundary -- a
    quoted tag whose ``<`` is the first byte after a flush is judged as if
    line-leading -- and costs at most a hold that the tail rule below releases
    the moment content follows it; an ordinary comment or prose is released
    either way.
    """
    line = stream_buffer[stream_buffer.rfind("\n") + 1 :]
    return len(line) <= 3 and line.strip(" \t") == ""


def _comment_hold_is_protocol(hold: str) -> bool:
    """Whether the held span, from its line-leading ``<``, is so far NOTHING
    BUT a control-tag tail: complete recognized tag lines (stacked, with their
    bounded trailing whitespace) and at most one still-arriving tag prefix.

    Decided by the ONE backend grammar (``constants.is_control_tag_tail``,
    the anchored form of the streaming strip). Any other byte -- a diverging
    opener (``<div``), an ordinary comment body (``<!-- ordin``), a line break
    inside a tag, or CONTENT after a complete tag -- makes the span text, and
    the caller releases it verbatim.
    """
    return len(hold) <= _COMMENT_HOLD_MAX and is_control_tag_tail(hold)


def _filter_options_brackets(
    text: str, bracket_hold: str, stream_buffer: str, line_start: bool = True
) -> tuple[str, str]:
    """Filter ``[OPTIONS: ...]`` tags and control-tag comments from streaming
    text character-by-character.

    Returns the updated *(bracket_hold, stream_buffer)* tuple. The hold is one
    string and its first character says what it holds: a line-leading ``<``
    opens the comment hold, anything else the OPTIONS hold. *line_start* says
    whether the text already sent ends a line, which an empty buffer cannot
    show; it is read only while the buffer is empty.

    Slack streams by APPENDING and appended text is final (``chat.stopStream``
    does not replace it), so a control tag can only be kept off the stream by
    holding the bytes that might be one until the stream can tell. The comment
    hold is the bracket-hold's twin for ``<!-- keep-visible -->`` and its
    siblings, with one difference that matters: a recognized tag is NOT
    dropped when its ``-->`` arrives. Control tags are TAIL-anchored -- the
    same tag quoted mid-message (a fenced example, a line of prose after it)
    is visible content -- and an append-only stream learns which one it has
    only from what follows. So a complete tag stays held while it is still a
    possible tail (``_comment_hold_is_protocol``), is released verbatim the
    moment any content follows it, and is settled at the end of the turn by
    ``_resolve_comment_hold`` against the whole reply. Only what the tail
    grammar recognizes can ever be withheld: every other comment, a hold that
    diverges from ``<!--``, or one that spans a line break is released as soon
    as the diverging byte arrives -- and that byte is then processed on its
    own, so a ``[`` that ends a hold still opens the bracket-hold.
    """
    # A hold that opens at its line's start keeps the whole line, so the line
    # grammar sees it as delivery does (``_settle_marker_line``). Mid-line, a
    # ``[`` is held only while it can still spell an OPTIONS head; once it
    # cannot, it is ordinary text and is released at once. A head ends at the
    # closer that balances it; one still open at its line's end, or at the end of
    # the turn, is decided by the line grammar (``OPTIONS_RE_LINE``).
    head = "[OPTIONS:"
    for ch in text:
        if bracket_hold and bracket_hold[0] == "<":
            if _comment_hold_is_protocol(bracket_hold + ch):
                bracket_hold += ch
                continue
            # The held span is content. It goes out as written, and the byte
            # that proved it falls through to be judged on its own.
            stream_buffer += bracket_hold
            bracket_hold = ""
        at_line_start = stream_buffer[-1] in LINE_BREAKS if stream_buffer else line_start
        if bracket_hold and at_line_start:
            released = _settle_marker_line(bracket_hold, ch)
            if released is None:
                bracket_hold += ch
                continue
            # Decided: send what the line grammar leaves, and judge the byte that
            # decided it on its own.
            stream_buffer += released
            bracket_hold = ""
        elif bracket_hold:
            bracket_hold += ch
            if not bracket_hold.startswith(head):
                if head.startswith(bracket_hold):
                    continue
                # Not an OPTIONS tag: release the bracket as written, and judge
                # the byte that proved it on its own (it may open the next one).
                stream_buffer += bracket_hold[:-1]
                bracket_hold = ""
            elif ch == "]" and bracket_hold.count("[") == bracket_hold.count("]"):
                # The tag ends at the closer that balances it, so a label's own
                # pair (``list[0]``) never ends it early; a candidate the grammar
                # refuses (a pair nested deeper than one level) is text.
                if OPTIONS_RE_LINE.search(bracket_hold) is None:
                    stream_buffer += bracket_hold
                bracket_hold = ""
                continue
            elif ch in LINE_BREAKS:
                # A head still open at its line's end: the line grammar decides it,
                # dropping a marker it accepts (a lookalike closer) and releasing
                # every other byte; then the break is judged on its own.
                stream_buffer += OPTIONS_RE_LINE.sub("", bracket_hold[:-1])
                bracket_hold = ""
            else:
                continue
        at_line_start = stream_buffer[-1] in LINE_BREAKS if stream_buffer else line_start
        if ch == "[" or (at_line_start and _could_open_marker_line(ch)):
            bracket_hold = ch
        elif ch == "<" and _at_tag_line_start(stream_buffer):
            bracket_hold = ch
        else:
            stream_buffer += ch
    return bracket_hold, stream_buffer


def _could_open_marker_line(line: str) -> bool:
    """Whether *line*, read from its start, can still open a marker line:
    indentation, at most three wrapper characters, then a prefix of the head."""
    body = line.lstrip(" \t")
    rest = body.lstrip(MARKER_WRAPPERS)
    return len(body) - len(rest) <= 3 and "[OPTIONS:".startswith(rest)


def _settle_marker_line(hold: str, ch: str) -> str | None:
    """Feed *ch* to *hold*, a hold that opened at its line's start.

    Returns ``None`` while the line is undecided (the caller adds *ch* to the
    hold), else the text to send for *hold*; *ch* is then judged on its own.

    Once the line holds the head it is held to its end, where an accepted
    marker is dropped with its wrapper. A glued line (prose right after the
    closer) is a marker only when it ends the reply (``relocate_glued_tail_marker``),
    so it stays held while only whitespace and a control-tag tail, which delivery
    strips first, follow it; the end of the turn or a ``wait`` settles it
    (``_resolve_options_hold``).
    """
    if ch.isspace() and (hold[-1] in LINE_BREAKS or (ch not in LINE_BREAKS and hold[-1].isspace())):
        # A whitespace run decides nothing inside a line; past a glued line, no whitespace does.
        return None
    if "[OPTIONS:" not in hold:
        return None if _could_open_marker_line(hold + ch) else hold
    end = min((i for i in map(hold.find, LINE_BREAKS) if i >= 0), default=-1)
    if end >= 0:
        # Past the end of a glued line: only whitespace and a control-tag tail may follow it.
        tail = (hold[end + 1 :] + ch).lstrip()
        return None if not tail or _comment_hold_is_protocol(tail) else hold
    if ch not in LINE_BREAKS:
        return None
    cleaned = OPTIONS_RE_LINE.sub("", hold)
    if cleaned != hold:
        return cleaned
    return None if relocate_glued_tail_marker(hold) != hold else hold


def _resolve_options_hold(bracket_hold: str) -> tuple[str, str]:
    """Settle an OPTIONS hold when the message ENDS; returns *(hold, release)*.

    The hold is the reply's last line (or that line's tail) with any control-tag
    tail after it, a head that never balanced, or a bare head prefix, so the
    shared grammar decides it the way delivery does: a control-tag tail is
    dropped and a glued tail is moved above its marker first, then an accepted
    marker is dropped and every other byte is sent. A comment hold is not this
    function's.
    """
    if not bracket_hold or bracket_hold[0] == "<":
        return bracket_hold, ""
    line = strip_control_comments(bracket_hold)
    return "", OPTIONS_RE_LINE.sub("", relocate_glued_tail_marker(line))


def _resolve_comment_hold(bracket_hold: str, accumulated: str) -> tuple[str, str]:
    """Settle a comment hold when the stream ENDS; returns *(hold, release)*.

    The stream is over, so the held span is the reply's tail, and the tail
    grammar can now be asked directly on the whole reply -- fence parity and
    all: when ``strip_control_comments`` removes something from *accumulated*,
    the held tail IS the control tag and is dropped; when it removes nothing
    (an unterminated fence swallows the tail, a tag prefix that never
    completed, a body over the bound) the span is content and is released for
    one last append. An OPTIONS hold is not this function's: it keeps the
    OPTIONS hold's own end-of-turn outcome.
    """
    if not bracket_hold or bracket_hold[0] != "<":
        return bracket_hold, ""
    if strip_control_comments(accumulated) != accumulated:
        return "", ""
    return "", bracket_hold


def _shown_tool_name(title: str) -> str:
    """A tool call's title as the thread shows it: no ``Running:`` lead, redacted."""
    tool_name, _ = redact_exfiltration_urls(title.removeprefix("Running: "))
    tool_name, _ = redact_credentials(tool_name)
    return tool_name


def _tool_line(tool_name: str) -> str:
    """The line a tool call adds to the answer when the turn does not stream."""
    return f"\n🫆 `{tool_name}`\n"


async def _safe_update(slack: SlackClientOps, channel: str, ts: str, text: str) -> None:
    """Update a Slack message, truncating if too long.

    Used for progressive streaming edits — truncation is fine here since
    the final message uses _final_update_landed which splits instead.
    """
    text, _ = redact_exfiltration_urls(text)
    if len(text) > SLACK_MSG_LIMIT:
        text = text[:SLACK_MSG_LIMIT] + TRUNCATION_NOTICE
    try:
        await slack.update_message(channel, ts, text)
    except Exception:
        logger.debug("Failed to update message %s", ts, exc_info=True)


async def _safe_final_update(
    slack: SlackClientOps,
    channel: str,
    ts: str,
    text: str,
    thread_ts: str | None = None,
    *,
    raise_on_primary_failure: bool = False,
) -> None:
    """Final message update — splits into multiple messages if too long.

    ``raise_on_primary_failure`` controls the FIRST (answer-carrying) part only.
    Left False (the default) the primary send is best-effort — the caller uses
    this when the answer is already on screen and this call is a redaction
    overwrite, so a failed overwrite must not fail an already-delivered turn. Set
    True on the no-stream path where this call is the ONLY delivery of the answer:
    a failed primary send then propagates so the caller can book a failure rather
    than a success for a reader who received nothing. Overflow continuations are
    best-effort regardless (a dropped tail is a truncated answer, not a missing
    one), matching the streaming path's overflow handling.
    """
    await _final_update_landed(
        slack, channel, ts, text, thread_ts, raise_on_primary_failure=raise_on_primary_failure
    )


async def _final_update_landed(
    slack: SlackClientOps,
    channel: str,
    ts: str,
    text: str,
    thread_ts: str | None = None,
    *,
    raise_on_primary_failure: bool = False,
    markdown: str = "",
) -> bool:
    """``_safe_final_update``, reporting whether every part of *text* landed.

    *markdown* is the same reply before its mrkdwn render. mrkdwn has no table, so
    a reply ``markdown_table_parts`` gives parts for is edited in as ``markdown``
    blocks, where Slack draws it; an edit that fails is made with *text* instead.
    """
    tables = markdown_table_parts(markdown)
    if tables:
        try:
            return await edit_into_markdown(slack, channel, ts, tables, thread_ts)
        except Exception:
            logger.warning("Slack table edit failed; editing the reply in as text", exc_info=True)
    text, _ = redact_exfiltration_urls(text)
    parts = split_message(text)
    complete = True
    # First part updates the existing streaming message
    try:
        await slack.update_message(channel, ts, parts[0])
    except Exception:
        logger.debug("Failed to update message %s", ts, exc_info=True)
        if raise_on_primary_failure:
            raise
        complete = False
    # Overflow parts posted as follow-up messages in the same thread
    for part in parts[1:]:
        try:
            await slack.post_message(channel, part, thread_ts)
        except Exception:
            logger.debug("Failed to post continuation message", exc_info=True)
            complete = False
    return complete


def _ts_before(ts: str) -> str | None:
    """The Slack ts one microsecond before *ts*, as an exclusive lower bound."""
    secs, _, micros = ts.partition(".")
    if not secs.isdigit() or not micros.isdigit() or len(micros) > 6:
        return None
    total = int(secs) * 1_000_000 + int(micros.ljust(6, "0")) - 1
    if total < 0:
        return None
    return f"{total // 1_000_000}.{total % 1_000_000:06d}"


def _add_to_rich_text(block: dict[str, Any], run: str) -> bool:
    """Add *run* to the last text of a ``rich_text`` block, in place."""
    elements = block.get("elements")
    if not isinstance(elements, list) or not elements or not isinstance(elements[-1], dict):
        return False
    leaf = elements[-1]
    if leaf.get("type") == "rich_text_list":
        items = leaf.get("elements")
        if not isinstance(items, list) or not items or not isinstance(items[-1], dict):
            return False
        leaf = items[-1]
    inline = leaf.get("elements")
    if not isinstance(inline, list):
        return False
    last = inline[-1] if inline else None
    if isinstance(last, dict) and last.get("type") == "text" and isinstance(last.get("text"), str):
        last["text"] += run
    else:
        inline.append({"type": "text", "text": run})
    return True


def _blocks_with_run(blocks: Any, run: str) -> list[dict[str, Any]] | None:
    """A copy of a message's own blocks with *run* added where its text ends.

    Every other block is kept as it is, so the message keeps its formatting.
    None when the blocks are not a shape this can edit.
    """
    if not isinstance(blocks, list) or not blocks:
        return None
    try:
        out = json.loads(json.dumps(blocks))  # Slack's blocks are JSON; this is a deep copy
    except (TypeError, ValueError):
        return None
    for block in reversed(out):
        if not isinstance(block, dict):
            return None
        kind = block.get("type")
        if kind == "markdown" and isinstance(block.get("text"), str):
            block["text"] += run
            return out
        if kind == "rich_text":
            return out if _add_to_rich_text(block, run) else None
        # A task plan, a task card or a divider holds no answer text, so the
        # message's text may end before it. Any other block is not known here.
        if kind not in ("plan", "task_card", "divider"):
            return None
    return None


class _AnswerStream:
    """The Slack wire one native turn's answer is written to.

    ``_run_turn`` (``turn.py``) builds one per turn, before its prompt opens. It holds every
    piece of per-turn state the Slack projection of the answer reads and writes: the
    stream message (``stream_ts``) and whether streaming is live, the reasoning
    placeholder posted above it, the answer and reasoning text accumulated so far, the
    unsent buffer and the OPTIONS / control-tag hold, the rolling credential redactor,
    the redaction and delivery-debt flags the end of the turn reads, and the task card
    of the tool that is running. The turn loop hands each event to the matching
    ``on_*`` method; the approval ladder is ``_answer_permission_request``'s
    (``permission_ladder.py``), and the verdict and the persistence are
    ``_deliver_answer``'s (``delivery.py``), which reads this object's flags.
    """

    def __init__(
        self,
        slack: SlackClientOps,
        channel: str,
        reply_ts: str,
        *,
        team_id: str,
        user_id: str,
        channel_activation: str | None,
        show_thinking: bool,
    ) -> None:
        self.slack = slack
        self.channel = channel
        self.reply_ts = reply_ts
        self.team_id = team_id
        self.user_id = user_id
        self.channel_activation = channel_activation
        self.use_slack_stream = False
        self.stream_ts: str | None = None
        # ``stream_clock()`` reading when the live stream was opened; 0 when none is open. Slack
        # ends a stream 10 minutes after it starts (``stream_window``).
        self.stream_started_at = 0.0
        # ``messages_noted()`` count when the live stream was opened; None when none
        # is open. A message recorded after it sits below the stream.
        self.stream_messages_noted: int | None = None
        self.text_since_step = False
        self.renewal: asyncio.Task | None = None  # the ``renew_if_due`` in flight, if any
        self.rotated_ts: list[str] = []  # stream messages ``rotate`` replaced, oldest first
        self.thinking_ts: str | None = None  # 💭 reasoning placeholder, posted above the answer
        self.show_thinking = show_thinking
        # kiro-cli's [STEERING steer-…] ack is protocol: held across chunks and
        # dropped before it reaches Slack, ahead of redaction as TurnDriver does.
        self.steer_filter = _SteeringMarkerFilter()
        # A line that only quotes a directive tool's marker is dropped the same way;
        # ``release_quoted_hold`` hands on the line it holds when the text breaks off.
        self.quoted_filter = QuotedDirectiveFilter()
        self.had_redaction = False  # True when per-chunk redaction modified a streamed chunk
        self.delivered = False  # True once ANY real-text append is confirmed on the stream
        # Delivery debt: real answer text Slack refused for good — the append failed
        # AND its post-rotation retry failed, so those characters are on no message.
        #
        # Never cleared, including at a wait boundary. That boundary discards
        # ``accumulated`` and abandons the message, so text lost before it can no
        # longer be restated from anything the turn still holds — which is exactly why
        # the debt has to outlive it and be disclosed at the end.
        #
        # Only the streaming finalize reads it. A refused append always attempts a
        # rotation, so a for-good loss leaves the turn in one of two states: the
        # rotation succeeded and the answer now spans two messages, where the loss is
        # disclosed because restating the whole text in the message the reader is
        # watching would repeat the abandoned one; or the rotation failed and the
        # stream was demoted, where the end-of-turn ``chat.update`` already re-sends
        # that segment's complete text and there is nothing left to disclose.
        self.debt = False
        # Rolling-buffer redactor for the live Slack wire: withholds the trailing
        # credential-class run so a credential split across streaming chunks can't
        # reach Slack unredacted (issue 3). The run still held when the turn ends is
        # settled by ``settle_tail`` at the seal: sent when the final text is clean,
        # dropped when the final copy replaces the message.
        self.redactor = StreamRedactor()
        self.accumulated = ""
        # The turn's first text, held while it could still be the backend's
        # alternation placeholder (``messaging.alternation_echo``): the model repeats
        # it at the start of a turn after one that ended on a tool result. ``None``
        # once the answer's text has started.
        self.echo_held: str | None = ""
        self.carried = ""  # the held run carried across a ``wait`` (see ``take_carried``)
        # The message a run held at a ``wait`` ended, and that run. The first text
        # sent after the wait puts the run back on that message (see ``_give_back``).
        self.move_back: tuple[str, str] | None = None
        self.given_back = ""  # a run given back after the final copy was taken (see ``seal``)
        self.finishing = False  # True from ``finish``: the final copy is already taken
        self.streamed_at_finish = False  # whether the stream was up when ``finish`` began
        self.thinking_accumulated = ""
        self.stream_buffer = (
            ""  # unsent chunks for streaming API (buffered between rate-limited appends)
        )
        self.bracket_hold = ""  # held back while it may be an [OPTIONS:] marker or a control tag
        # Whether the text already sent ends a line, so the hold knows where the
        # next byte lands once the buffer is empty (see ``_filter_options_brackets``).
        self.line_start = True
        self.last_edit = 0.0
        self.task_counter = 0  # incrementing task ID for task cards
        self.active_task_id = ""  # current in-progress task
        self.active_task_title = ""  # display title (purpose or tool name)
        self.active_task_has_details = False  # opened with the tool name as details
        self.active_task_has_purpose = False  # titled with its call's purpose
        # What a refined title (``on_tool_title``) renames: the running call's
        # ``tool_call_id`` and, when the turn does not stream, the line it added.
        self.active_tool_call_id = ""
        self.tool_line = ""
        self.tool_start_time = 0.0  # monotonic time when current tool started
        self.tool_timer_task: asyncio.Task | None = None  # periodic elapsed-time updater
        self.status_dirty = False  # True when status needs reset to base on next text chunk
        self.tool_gap = False
        # A V2 refusal fallback dropped the refused model's streamed text this
        # turn (``on_model_fallback``). It forces the final seal to OVERWRITE the
        # visible copy, because the refused text was already appended to the live
        # stream and only the redaction-overwrite path rewrites it.
        self.refused_drop = False
        # The last refused text dropped above, kept so a refusal the fallback did
        # NOT recover from still shows the provider's own words rather than an
        # empty reply (``_deliver_answer`` restores it when nothing answered).
        self.last_refused = ""

    async def rotate(self) -> str | None:
        """Stop the dead stream and start a fresh one. Returns new ts or None.

        Best-effort: MUST NOT raise. The
        ``RealSlackClient`` swallows its own API errors, but a client or
        transport that does not would send the exception up into the streaming
        loop, where the typed ``except`` arms are all ``kiro_crew.acp.client``
        errors — it reaches the generic ``except Exception`` catch-all, renders
        the terminal "🔧 Something went wrong" message, and records a session
        failure on a turn that is still live. A failed rotation is the existing,
        handled outcome (``new_ts`` None → demote to chat.update), so map a
        raise onto it.
        """
        if self.stream_ts:
            try:
                await self.slack.stop_stream(self.channel, self.stream_ts)
            except Exception:
                logger.warning(
                    "Slack stop_stream failed during rotation — abandoning old stream",
                    exc_info=True,
                )
        # Read before the request: a message that lands while Slack opens the
        # stream is below it.
        noted = messages_noted()
        try:
            new_ts = await self.slack.start_stream(
                self.channel,
                self.reply_ts,
                initial_text=_STREAM_CONTINUED,
                team_id=self.team_id or None,
                user_id=self.user_id or None,
            )
        except Exception:
            logger.warning("Slack start_stream failed during rotation", exc_info=True)
            new_ts = None
        if new_ts:
            if self.stream_ts:
                self.rotated_ts.append(self.stream_ts)
            self.stream_ts = new_ts
            self.stream_started_at = stream_clock()
            self.stream_messages_noted = noted
            logger.info("Stream rotated: new ts=%s", new_ts)
        else:
            self.stream_started_at = 0.0
            self.stream_messages_noted = None
            self.use_slack_stream = False
            logger.warning("Stream rotation failed — falling back to chat.update")
        return new_ts

    async def append(self, text: str) -> bool:
        """Append text to stream, rotating on failure.

        Streams through the rolling redactor (``redactor``) so a credential split
        across streaming chunks can't reach Slack unredacted (issue 3): only the
        confirmed-safe prefix is sent now; the trailing (possible-partial-
        credential) run is withheld until the next append, or until
        ``settle_tail`` decides it when the message ends.
        """
        if not self.stream_ts:
            return True
        if self.channel_activation == ACTIVATION_REVIEW:
            return True  # Suppress streaming text in review mode
        safe = self.redactor.feed(text)  # redacts the confirmed-safe prefix internally
        if not safe:
            return True  # whole delta withheld (partial credential) — nothing to send yet
        return await self._deliver(safe)

    async def release_at_boundary(self) -> None:
        """Send what only the structured detectors' fixed tail hold kept back.

        A ``wait``, a tool card or the turn's end is where the reader would
        otherwise wait for the message's last words. The redactor commits what it would commit without
        that fixed hold, redacted as any streamed text; a run it holds for its own
        reasons stays held for the next text.
        """
        if not self.stream_ts or self.channel_activation == ACTIVATION_REVIEW:
            return
        released = self.redactor.release_at_boundary()
        if released:
            await self._deliver(released)

    async def settle_tail(self, *, redacted: bool) -> None:
        """Send or drop what the redactor still holds, because the turn's text ends here.

        The redactor withholds the last run of every chunk until more text shows it
        is safe. At the end of the turn that text never comes, so decide now: when
        the final text is clean, send the held run so the last word is not lost;
        when it is not, drop it, because the seal replaces the visible copy.

        Only the seal calls this. At a tool card or a ``wait`` the held run may be
        the first half of a value the next text completes, so it stays held until
        the redactor can see both halves. A ``wait`` also carries it in
        ``carried``, so a turn that ends there posts it with the final text, and
        a turn that goes on gives it back to the message it ended once the joined
        text is cleared (``_give_back``).
        """
        # What streams before the seal is what main streams: the part only the
        # detectors' fixed tail hold kept back goes out first, redacted.
        await self.release_at_boundary()
        if redacted:
            self.redactor.reset()
            return
        tail = self.redactor.flush()
        if not tail or not self.stream_ts or self.channel_activation == ACTIVATION_REVIEW:
            return
        await self._deliver(tail)

    async def release_sentence_end(self) -> None:
        """Send the held run now when it is one plain word ending a sentence.

        Called before a tool card or an approval prompt. The run there is
        usually the sentence's last word, and holding it left the message
        without that word until the model wrote again, often minutes later. No
        text after the boundary can make such a word part of a credential
        (``ends_plain_sentence``), so it goes out before the card. A run carried
        across a ``wait`` stays held: it may join text from the closed message,
        and ``_give_back`` settles it.
        """
        held = self.redactor.held
        if (
            not held
            or self.carried
            or self.move_back is not None
            or not self.stream_ts
            or self.channel_activation == ACTIVATION_REVIEW
            or not ends_plain_sentence(held)
        ):
            return
        tail = self.redactor.flush()
        if tail:
            await self._deliver(tail)

    async def _deliver(self, safe: str) -> bool:
        """Put already-redacted text on the stream, rotating once on a refusal."""
        self.text_since_step = True
        await self.renew_if_due()
        assert self.stream_ts is not None
        if self.move_back is not None:
            ts, run = self.move_back
            self.move_back = None
            if await self._give_back(ts, run, safe):
                self.delivered = True
                self.accumulated = self.accumulated[len(run) :]
                # The final copy is taken from ``accumulated`` before ``finish``.
                # Given back after that, the copy still opens with the run, so the
                # seal trims it there. Given back earlier, the copy never had it.
                if self.finishing:
                    self.given_back = run
                safe = safe[len(run) :]
                if not safe:
                    return True
        if "[REDACTED" in safe:
            self.had_redaction = True
        # Best-effort: MUST NOT raise. A raising append is the same event as a refused
        # append — the text is not on the stream — and the refusal path below (rotate,
        # then retry once) already handles it. Letting it raise would escape into the
        # turn loop's generic catch-all in ``_run_turn`` and fake a terminal error
        # on a live turn.
        try:
            ok = await self.slack.append_stream(self.channel, self.stream_ts, safe)
        except Exception:
            logger.warning("Slack append_stream failed — attempting rotation", exc_info=True)
            ok = False
        if not ok and self.use_slack_stream:
            if await self.rotate():
                assert self.stream_ts is not None
                try:
                    ok = await self.slack.append_stream(self.channel, self.stream_ts, safe)
                except Exception:
                    logger.warning("Slack append_stream failed after rotation", exc_info=True)
                    ok = False
        # A delta that failed both the append and the post-rotation retry is on no
        # message. Record the debt rather than dropping it silently, so finalize
        # can tell the reader. The early returns above are not deliveries and never
        # reach here, so a withheld partial-credential run and a review-mode
        # suppression do not count as lost text.
        #
        # Record whether this real-text delivery was CONFIRMED. The finalize path
        # reads it to tell a used stream (answer reached, refused remainder is
        # delivery debt) from a stream that delivered NOTHING (every append
        # refused -- the reader got no answer, which is a failed turn).
        if ok:
            self.delivered = True
        else:
            self.debt = True
        return ok

    async def _give_back(self, ts: str, run: str, safe: str) -> bool:
        """Put the run held at a ``wait`` back at the end of the message it came from.

        *safe* is the first text the filter let out after the wait: the run joined
        to the text that continues it. Only when that joined text came out whole
        and unchanged is the run known to be a word of its own, so only then is it
        moved. The message is edited from its own blocks, so it keeps its
        formatting. True when the edit landed; on False the caller sends *safe*
        as it is, so the run opens the next message, whole.
        """
        if (
            not run
            or not self.use_slack_stream
            or not safe.startswith(run)
            or not self.accumulated.startswith(run)
            or "[REDACTED" in safe
            or redact(safe) != safe
        ):
            return False
        oldest = _ts_before(ts)
        if oldest is None:
            return False
        try:
            replies = await self.slack.fetch_thread_replies(
                self.channel, self.reply_ts, limit=20, warn_on_pagination=False, oldest=oldest
            )
            message = next((m for m in replies if isinstance(m, dict) and m.get("ts") == ts), None)
            blocks = _blocks_with_run(message.get("blocks"), run) if message else None
            if message is None or blocks is None:
                logger.debug("Slack: no editable blocks on the message before a wait")
                return False
            text = message.get("text")
            await self.slack.update_message(
                self.channel, ts, (text if isinstance(text, str) else "") + run, blocks=blocks
            )
        except Exception as exc:
            logger.debug("Slack: editing the message before a wait failed (%s)", type(exc).__name__)
            return False
        return True

    async def settle_debt(self, ts: str) -> None:
        """Disclose answer text Slack refused for good, on the message that lost it.

        Called at every point a stream is abandoned, so the notice goes out while
        an append can still reach the message the hole is in. Clearing the debt is
        part of settling it: a second notice on a later message would report a gap
        the reader has already been shown.

        Sent directly rather than through ``append``: the notice is not
        answer text, so it must not raise ``delivered`` and make a stream
        that delivered no answer look like one that did.

        ``append_stream`` reports a refusal by RETURNING False -- the client turns
        every exception into that return -- so the return value is the whole
        signal, and leaving it unread hides the very loss this notice exists to
        disclose. The two refusals that takes fall inside one Slack rate-limit or
        outage window, so they are correlated rather than independent. On refusal
        post a separate message, which does not depend on the stream that just
        refused.
        """
        if not self.debt:
            return
        self.debt = False
        _notice_ok = False
        try:
            _notice_ok = await self.slack.append_stream(self.channel, ts, DELIVERY_DEBT_NOTICE)
        except Exception:
            logger.warning("Slack: appending the delivery-debt notice failed")
        if not _notice_ok:
            try:
                await self.slack.post_message(self.channel, DELIVERY_DEBT_NOTICE, self.reply_ts)
            except Exception:
                logger.warning(
                    "Slack: the delivery-debt notice reached neither the "
                    "stream nor a separate message"
                )

    async def append_task(self, task_id: str, title: str, status: str, details: str = "") -> bool:
        """Append task card to stream. Never rotates on a refusal — see below.

        A task card is progress decoration: the tool's name, its state, and the
        elapsed-time refresh ``_tool_elapsed_updater`` fires every 30s for as
        long as a tool runs. During a several-minute tool phase it is the ONLY
        thing appending to the stream, which makes it by far the likeliest call
        to meet a rate limit or a stream Slack has already closed.

        Rotating on that failure costs the reader their in-progress message and
        moves the rest of the answer into a new one, so a transient refusal on a
        decorative refresh renders as a failed reply plus a second reply minutes
        later. Skipping the card costs nothing: no answer text is withheld, and
        ``append`` still rotates when there is real text to deliver and
        the stream refuses it, which is the moment a rotation is worth its price.
        An old stream is still renewed first (``renew_if_due``), before Slack ends it.
        """
        if not self.stream_ts:
            return False
        if self.channel_activation == ACTIVATION_REVIEW:
            return True  # Suppress task cards in review mode
        # Best-effort, and it MUST NOT raise. ``RealSlackClient.append_task`` swallows
        # its own API errors and returns False, but a client that does not (or a
        # transport that raises before that guard) would send the exception up
        # into the streaming loop, where nothing catches a non-ACP error: the
        # typed ``except`` arms of the turn loop in ``_run_turn`` are all
        # ``kiro_crew.acp.client`` errors, so it reaches the generic
        # ``except Exception`` catch-all, which
        # renders the terminal "🔧 Something went wrong" message and records a
        # session failure — on a turn that is still live and will finish. The
        # card is decorative (no answer text is withheld), so swallow the failure
        # here, logging the traceback at WARNING for diagnosis.
        # A closing card stays on the message that showed its step; the next
        # running one is what goes below a newer message.
        await self.renew_if_due(step=status == "in_progress")
        if not self.stream_ts:
            return False
        try:
            return await self.slack.append_task(
                self.channel, self.stream_ts, task_id, title, status, details=details
            )
        except Exception:
            logger.warning("Slack append_task failed — skipping progress card", exc_info=True)
            return False

    async def renew_if_due(self, *, step: bool = False) -> None:
        """Move to a fresh stream before Slack's 10-minute limit closes this one.

        Slack would close it itself and mark the running step's card as an error
        on a turn that is still going (``stream_window``). The running step is
        closed on the old message with a "continues below" title and opened
        again on the new one, so the reader sees it go on rather than fail. Not
        once the final copy is taken (``finishing``): the seal owns the stream
        from there.

        A caller drawing a running step (``step``) also moves once a person's
        message has landed in the thread below this stream, so the steps go on
        under that message. Text never moves for one: an answer already being
        written stays in one piece above it.

        One renewal at a time: a caller that comes while one is under way waits
        for it, ``finish`` included, so its card or text lands on the new
        message and a second rotation does not leave an empty message behind.
        Shielded, because the 30 s card refresh that usually starts it is
        cancelled when its tool ends, and the next caller would otherwise stop
        and close the old message a second time. Best-effort: MUST NOT raise, as
        ``rotate``.
        """
        renewal = self.renewal
        if renewal is None or renewal.done():
            if (
                self.finishing
                or not self.use_slack_stream
                or not self.stream_ts
                or not (
                    stream_due_for_renewal(self.stream_started_at, stream_clock())
                    or (
                        step
                        # The elapsed refresh outlives its tool; it must not split a reply.
                        and not self.text_since_step
                        and message_landed_since(
                            self.channel, self.reply_ts, self.stream_messages_noted
                        )
                    )
                )
            ):
                return
            renewal = self.renewal = asyncio.ensure_future(self._renew())
        await asyncio.shield(renewal)

    async def _renew(self) -> None:
        """Close the running step on the old message, rotate, open it on the new one."""
        assert self.stream_ts is not None
        old_ts = self.stream_ts
        task_id, title = self.active_task_id, self.active_task_title
        if task_id:
            try:
                await self.slack.append_task(
                    self.channel, old_ts, task_id, title + CONTINUES_BELOW, "complete"
                )
            except Exception:
                logger.warning("Slack append_task failed closing a renewed stream", exc_info=True)
        logger.info("Renewing the Slack stream: its age, or a newer message below it")
        if await self.rotate() and task_id:
            assert self.stream_ts is not None
            try:
                await self.slack.append_task(
                    self.channel, self.stream_ts, task_id, title, "in_progress"
                )
            except Exception:
                logger.warning("Slack append_task failed on a renewed stream", exc_info=True)

    async def _tool_elapsed_updater(self) -> None:
        """Periodically update the active task card with elapsed time (every 30s)."""
        while True:
            await asyncio.sleep(30)
            if self.active_task_id and self.tool_start_time and self.use_slack_stream:
                elapsed = time.monotonic() - self.tool_start_time
                mins, secs = divmod(int(elapsed), 60)
                time_str = f"{mins}m {secs}s" if mins else f"{secs}s"
                # Elapsed goes in the TITLE (Slack replaces title on same
                # task_id) — NOT details, which Slack APPENDS, causing the
                # "⏱ 30s ⏱ 1m 0s ⏱ 1m 30s" accumulation bug.
                await self.append_task(
                    self.active_task_id,
                    f"{self.active_task_title}  ⏱ {time_str}",
                    "in_progress",
                )

    def start_tool_timer(self) -> None:
        """Start the 30s elapsed-time updater for the current tool."""
        self.cancel_tool_timer()
        self.tool_start_time = time.monotonic()
        self.tool_timer_task = asyncio.ensure_future(self._tool_elapsed_updater())

    def cancel_tool_timer(self) -> None:
        """Cancel the tool elapsed-time updater."""
        if self.tool_timer_task and not self.tool_timer_task.done():
            self.tool_timer_task.cancel()
        self.tool_timer_task = None

    async def abandon(self) -> None:
        """Stop background writes when the turn exits without delivering its answer."""
        self.finishing = True
        self.cancel_tool_timer()
        renewal = self.renewal
        if renewal is not None:
            renewal.cancel()
            # ``wait`` never raises the renewal's own outcome, so only this task's
            # cancellation can leave here.
            await asyncio.wait([renewal])

    def tool_elapsed_str(self) -> str:
        """Return formatted elapsed time for the current tool, or empty string."""
        if not self.tool_start_time:
            return ""
        elapsed = time.monotonic() - self.tool_start_time
        if elapsed < 1:
            return ""
        mins, secs = divmod(elapsed, 60)
        if mins:
            return f"⏱ {int(mins)}m {secs:.1f}s"
        return f"⏱ {secs:.1f}s"

    async def ensure_started(self) -> None:
        """Lazy-start the stream on first event. Falls back to chat.update."""
        if self.stream_ts is not None:
            return
        if self.channel_activation == ACTIVATION_REVIEW:
            # No visible message — only thread status indicator is shown
            self.stream_ts = _REVIEW_PLACEHOLDER_TS
            self.use_slack_stream = False
            return
        # Reserve the 💭 reasoning slot ABOVE the answer *before* the response
        # message is created. This must run regardless of which
        # event arrived first: if a text/tool event precedes the first
        # reasoning chunk, posting the placeholder here is the only way to keep
        # reasoning above the answer (the reasoning-chunk branch never got the
        # chance). Guarded on thinking_ts is None so we never double-post when
        # the reasoning branch already claimed the slot. An empty placeholder
        # (no reasoning this turn) is cleaned up at end of turn.
        if self.show_thinking and self.thinking_ts is None:
            try:
                self.thinking_ts = await self.slack.post_message(
                    self.channel, _THINKING_PLACEHOLDER, self.reply_ts
                )
            except Exception:
                logger.debug("Failed to reserve thinking slot", exc_info=True)
        # Best-effort: MUST NOT raise. ``RealSlackClient.start_stream``
        # swallows its own errors and returns None, but a client or transport
        # that raises instead would escape into the loop's generic catch-all
        # from the first TEXT_CHUNK or TOOL_CALL event. A raise is the same
        # event as a None return — streaming is unavailable — so map it onto
        # the existing demotion path below.
        noted = messages_noted()  # before the request, as in ``rotate``
        try:
            self.stream_ts = await self.slack.start_stream(
                self.channel,
                self.reply_ts,
                team_id=self.team_id or None,
                user_id=self.user_id or None,
            )
        except Exception:
            logger.warning("Slack start_stream failed — demoting to chat.update", exc_info=True)
            self.stream_ts = None
        self.use_slack_stream = self.stream_ts is not None
        self.stream_started_at = stream_clock() if self.use_slack_stream else 0.0
        self.stream_messages_noted = noted if self.use_slack_stream else None
        if not self.use_slack_stream:
            # ``RealSlackClient.start_stream`` swallows its own errors and returns
            # None, but the ``chat.update`` fallback below goes through the base
            # ``post_message``, which raises (``resp["ts"]``) on a Slack refusal.
            # A raise here escapes the streaming loop while the ACP turn is still
            # live and reaches the turn loop's generic ``except Exception`` catch-all in
            # ``_run_turn`` (the typed arms are all ``kiro_crew.acp.client`` errors),
            # rendering the terminal "🔧 Something went wrong" message on a run
            # that is still succeeding. Keep it best-effort. On failure leave
            # ``stream_ts`` as ``None``: there is no placeholder to update, and
            # every downstream reader treats falsy as "no placeholder"
            # (``append`` returns early; the end-of-turn delivery takes
            # its ``else`` branch and posts the final answer with a fresh
            # ``post_message`` rather than editing a ts that does not exist). Do
            # NOT substitute a truthy sentinel here — that routes end of turn into
            # the placeholder-edit branch against a non-existent message and loses
            # a single-part reply silently.
            try:
                self.stream_ts = await self.slack.post_message(
                    self.channel, _THINKING, self.reply_ts
                )
            except Exception:
                logger.warning("Failed to post chat.update placeholder", exc_info=True)
                self.stream_ts = None

    async def flush(self) -> None:
        """Send the buffered text, minus inline ``<thinking>`` tags, and empty the buffer."""
        if self.stream_buffer:
            self.stream_buffer, _ = strip_thinking_tags(self.stream_buffer, strip_whitespace=False)
            await self.append(self.stream_buffer)
            if self.stream_buffer:
                self.line_start = self.stream_buffer[-1] in LINE_BREAKS
            self.stream_buffer = ""

    async def on_text(self, event: LLMEvent) -> None:
        """Project one answer chunk: redact it, hold back what may be a trailer, and edit
        the message at most once per ``_EDIT_INTERVAL``."""
        text = self.quoted_filter.feed(
            "".join(
                payload for kind, payload in self.steer_filter.feed(event.text) if kind == "text"
            )
        )
        await self._hold_opening(text)

    async def release_quoted_hold(self) -> None:
        """Project what the text holds back, before a tool call, an approval prompt or
        the turn's end breaks it off, so it is never lost: the text the steer-ack
        filter holds behind a frame still waiting for its own ``]``, the line the
        quoted-marker filter holds, then the turn's held opening unless it is the
        whole alternation placeholder, which is dropped."""
        steered = "".join(payload for kind, payload in self.steer_filter.flush() if kind == "text")
        held = (self.quoted_filter.feed(steered) if steered else "") + self.quoted_filter.flush()
        if held:
            await self._hold_opening(held)
        opening = self.echo_held
        if not opening:
            return
        if is_echo(opening):
            self.echo_held = ""
            return
        self.echo_held = None
        await self._project_text(opening)

    async def _hold_opening(self, text: str) -> None:
        """Hold the turn's first text while it could still be the alternation placeholder;
        project the rest."""
        if self.echo_held is not None:
            held = self.echo_held + text
            if could_be_echo(held):
                self.echo_held = held
                return
            self.echo_held = None
            # The placeholder, then the model's own words after it.
            cut = echo_prefix_len(held)
            text = held[cut:].lstrip() if cut else held
        await self._project_text(text)

    async def _project_text(self, text: str) -> None:
        self.take_carried()
        if self.tool_gap and self.accumulated and self.accumulated[-1:] not in ("\n", " "):
            first = text[:1]
            if first and first not in ("\n", " "):
                text = "\n\n" + text
        text, _exfil_w = redact_exfiltration_urls(text)
        text, _cred_w = redact_credentials(text)
        if _exfil_w or _cred_w:
            self.had_redaction = True

        if text:
            self.tool_gap = False
        self.accumulated += text

        if self.status_dirty and self.use_slack_stream:
            # Best-effort: MUST NOT raise. The thread
            # status is decoration, and a raise here escapes into the
            # turn loop's generic ``except Exception`` catch-all in ``_run_turn``,
            # faking a terminal error on a live turn.
            try:
                await self.slack.set_thread_status(self.channel, self.reply_ts, _STATUS_WORKING)
            except Exception:
                logger.warning(
                    "Slack set_thread_status failed — skipping status refresh",
                    exc_info=True,
                )
            self.status_dirty = False

        # Open the stream first: it decides ``use_slack_stream``, so the turn's
        # first chunk is filtered like every later one.
        await self.ensure_started()

        # ── Hold-back: filter [OPTIONS: ...] and control tags from the stream ──
        # See ``_filter_options_brackets`` for what is held and when it is decided.
        if self.use_slack_stream:
            self.bracket_hold, self.stream_buffer = _filter_options_brackets(
                text, self.bracket_hold, self.stream_buffer, self.line_start
            )
        else:
            self.stream_buffer += text

        now = time.monotonic()
        if now - self.last_edit >= _EDIT_INTERVAL:
            if self.use_slack_stream:
                await self.flush()
            else:
                # ``stream_ts`` may be None: the chat.update fallback in
                # ``ensure_started`` failed, so there is no
                # placeholder to edit. Skip the cursor edit — the final
                # answer is posted at end of turn from ``accumulated``.
                if self.stream_ts and self.channel_activation != ACTIVATION_REVIEW:
                    await _safe_update(
                        self.slack, self.channel, self.stream_ts, redact(self.accumulated) + _CURSOR
                    )
            self.last_edit = now

    async def on_thinking(self, event: LLMEvent) -> None:
        """Accumulate a reasoning chunk and claim the 💭 slot above the answer."""
        self.thinking_accumulated += event.text
        # Claim the 💭 slot as soon as reasoning starts so it appears
        # promptly during a long thinking phase (early feedback). This
        # is an optimization for the common reasoning-first case; the
        # ordering guarantee itself lives in ensure_started,
        # which reserves the slot before the answer message whenever it
        # hasn't been claimed yet (handles text/tool-first turns).
        if (
            self.show_thinking
            and self.thinking_ts is None
            and self.stream_ts is None
            and self.channel_activation != ACTIVATION_REVIEW
        ):
            try:
                self.thinking_ts = await self.slack.post_message(
                    self.channel, _THINKING_PLACEHOLDER, self.reply_ts
                )
            except Exception:
                logger.debug("Failed to post thinking placeholder", exc_info=True)

    async def on_tool_call(self, event: LLMEvent) -> None:
        """Project a tool call the provider is already running: show its task card (or
        an inline line without streaming), and seal the message before a ``wait``."""
        tool_name = _shown_tool_name(event.title)
        tool_kind = event.tool_kind or ""
        tool_detail = event.tool_purpose or tool_kind
        tool_status = _tool_line(tool_name)
        self.active_tool_call_id = event.tool_call_id or ""
        self.tool_line = ""
        # Keyed on the tool's programmatic identity when the transport
        # sent one (same rule as SlackRenderer); the title compare is the
        # fallback for a frame without ``_meta.kiro``.
        _is_wait = is_wait_identity(event.tool_name) if event.tool_name else tool_name == "wait"
        await self.ensure_started()
        if self.use_slack_stream:
            # Best-effort: MUST NOT raise. Decoration
            # only — a raise escapes to the catch-all and fakes a
            # terminal error on a live turn.
            try:
                await self.slack.set_thread_status(
                    self.channel, self.reply_ts, f"is using {tool_name}"
                )
            except Exception:
                logger.warning(
                    "Slack set_thread_status failed — skipping tool status",
                    exc_info=True,
                )
            self.status_dirty = True
        if self.use_slack_stream:
            if _is_wait:
                # A wait ends this message, so an open OPTIONS hold is its tail:
                # settle it by the grammar the end of the turn uses, before the
                # card, instead of carrying it to the next message. A marker
                # dropped here makes no buttons: delivery reads only the text
                # after the last wait.
                self.bracket_hold, _released = _resolve_options_hold(self.bracket_hold)
                self.stream_buffer += _released
            # Flush any buffered text before the tool status
            await self.flush()
            await self.release_at_boundary()
            await self.release_sentence_end()
            # Mark previous task complete, start new one
            if self.active_task_id:
                _elapsed = self.tool_elapsed_str()
                self.cancel_tool_timer()
                _ct = (
                    f"{self.active_task_title}  {_elapsed}" if _elapsed else self.active_task_title
                )
                await self.append_task(self.active_task_id, _ct, "complete")
                self.active_task_id = ""
            # Renewed before the new step is named, so a renewal never carries a
            # step the old message did not show. A review channel draws no steps,
            # so a newer message moves nothing there.
            self.text_since_step = False
            await self.renew_if_due(step=self.channel_activation != ACTIVATION_REVIEW)
            self.task_counter += 1
            self.active_task_id = f"tool_{self.task_counter}"
            self.active_task_title = event.tool_purpose or tool_name
            self.active_task_title, _ = redact_exfiltration_urls(self.active_task_title)
            self.active_task_title, _ = redact_credentials(self.active_task_title)
            # One line, cut after redaction, or the ``⏱`` suffix falls off the card.
            self.active_task_title = format_raw_command(self.active_task_title)
            self.active_task_has_purpose = bool(event.tool_purpose)
            _details = tool_name if tool_detail else ""
            self.active_task_has_details = bool(_details)
            await self.append_task(
                self.active_task_id,
                title=self.active_task_title,
                status="in_progress",
                details=_details,
            )
            self.start_tool_timer()
        else:
            self.accumulated += tool_status
            self.tool_line = tool_status
            # ``stream_ts`` may be None here: ``ensure_started``
            # demoted (``use_slack_stream`` False) AND its chat.update
            # fallback post failed, so there is no placeholder to edit.
            # Skip the cursor edit — the final answer is posted by the
            # end-of-turn ``else`` branch with a fresh ``post_message``.
            if self.stream_ts and self.channel_activation != ACTIVATION_REVIEW:
                await _safe_update(
                    self.slack, self.channel, self.stream_ts, redact(self.accumulated) + _CURSOR
                )
        self.last_edit = time.monotonic()

        # wait tool blocks MCP for up to 30min — finalize the
        # streaming message now so Slack doesn't show an error.
        # ensure_started() will open a new message when
        # the next text chunk arrives after wait returns.
        if _is_wait and self.use_slack_stream and self.stream_ts:
            if self.active_task_id:
                _elapsed = self.tool_elapsed_str()
                self.cancel_tool_timer()
                _ct = (
                    f"{self.active_task_title}  {_elapsed}" if _elapsed else self.active_task_title
                )
                await self.append_task(self.active_task_id, _ct, "complete")
                self.active_task_id = ""
            # Best-effort: MUST NOT raise. The stream is being
            # abandoned either way (``stream_ts`` is cleared just
            # below, and ``ensure_started`` opens a fresh
            # message after wait returns), so a raising ``stop_stream``
            # changes nothing except — unguarded — faking a terminal
            # error on a live turn via the catch-all.
            # This message ends here: a held comment is its tail, so
            # settle it against the source before that is discarded.
            self.bracket_hold, _released = _resolve_comment_hold(
                self.bracket_hold, self.accumulated
            )
            if _released:
                await self.append(_released)
            await self.release_at_boundary()
            # Last chance to tell the reader: the seal below drops
            # ``stream_ts`` and ``accumulated``, so a turn that ends with
            # no post-wait text opens no further stream and reaches no
            # other disclosure point, while the lost characters are gone
            # from the text a later message could restate. Settling here
            # also puts the notice on the message the gap is in. Ordered
            # after the tail append so a refusal of that tail counts.
            await self.settle_debt(self.stream_ts)
            # The run held now ends this message. A second ``wait`` before any
            # text keeps the message the first one named: the run still ends it.
            if self.redactor.discarding or not self.redactor.held:
                self.move_back = None
            else:
                _target = self.move_back[0] if self.move_back else self.stream_ts
                self.move_back = (_target, self.redactor.held)
            try:
                await self.slack.stop_stream(self.channel, self.stream_ts)
            except Exception:
                logger.warning(
                    "Slack stop_stream failed at wait finalize — abandoning stream",
                    exc_info=True,
                )
            self.stream_ts = None
            self.line_start = True  # the text after the wait opens a new message
            # The text after the wait is a new answer, so it owns no earlier message.
            self.rotated_ts = []
            self.given_back = ""
            # A carried run stays in the redactor, so the text after the wait is
            # joined to it. The final copy is built from ``accumulated``, so it
            # must start from that same run: the full-text pass then sees what
            # the redactor saw. While a value is being dropped there is no run
            # to read, so the whole text is carried instead. It waits in
            # ``carried`` until more text or the turn's end, so an error after
            # the wait still shows its own notice.
            # A second ``wait`` before any text keeps what the first carried.
            self.carried = (
                self.carried + self.accumulated if self.redactor.discarding else self.redactor.held
            )
            self.accumulated = ""
            if self.carried:
                # The next text continues that run, so no gap goes between them.
                self.tool_gap = False

    async def on_tool_title(self, event: LLMEvent) -> None:
        """Rename the running call's step with the title its ``tool_call_update`` sends.

        ``_run_turn`` calls this only on a backend whose capabilities say
        ``refines_tool_call_titles``, and it acts only for the call ``on_tool_call``
        showed last. The open card takes the title in place (same task id) unless
        its call's purpose titles it; without a stream the call's line is rewritten
        while it still ends the answer. A closed card, a line that text has
        followed and the ``is using …`` status keep what they showed.
        """
        if not event.tool_call_id or event.tool_call_id != self.active_tool_call_id:
            return
        tool_name = _shown_tool_name(event.title)
        if not tool_name:
            return
        if self.use_slack_stream:
            if (
                self.active_task_id
                and not self.active_task_has_purpose
                and tool_name != self.active_task_title
            ):
                self.active_task_title = tool_name
                await self.append_task(self.active_task_id, tool_name, "in_progress")
        elif self.tool_line and self.accumulated.endswith(self.tool_line):
            line = _tool_line(tool_name)
            if line == self.tool_line:
                return
            self.accumulated = self.accumulated[: -len(self.tool_line)] + line
            self.tool_line = line
            if self.stream_ts and self.channel_activation != ACTIVATION_REVIEW:
                await _safe_update(
                    self.slack, self.channel, self.stream_ts, redact(self.accumulated) + _CURSOR
                )
                self.last_edit = time.monotonic()

    def take_carried(self) -> None:
        """Put the text carried across a ``wait`` back into the answer.

        It goes at the end, right before the next text, so a tool line added
        since the ``wait`` never lands between the run and the text that
        continues it. No gap goes between them even when another tool call
        came first.
        """
        if self.carried:
            self.accumulated += self.carried
            self.carried = ""
            self.tool_gap = False

    async def prepare_for_approval(self) -> None:
        """Open the stream if it is not, show the approval status, and flush the buffer,
        so the text before a permission prompt is on screen above it."""
        await self.ensure_started()
        if self.use_slack_stream:
            await self.slack.set_thread_status(self.channel, self.reply_ts, "Waiting for approval…")
            self.status_dirty = True
            # Flush buffered text before approval pause
            await self.flush()
            await self.release_sentence_end()

    async def resume_after_approval(self) -> None:
        """The decision is in: an agent session goes back to ``processing``.

        "Waiting for approval…" reads as Slack's ``suspended`` state, which shows no
        loader and no Stop button, and the next text chunk -- the only reset the
        base status gets -- may come only after the approved tool has run. Sent
        through ``set_session_status``, which does nothing unless agent sessions
        are live, so the older thread status is untouched. Gated on the approval
        status alone: a flush that dropped the turn to message posting still left
        the session ``suspended``. Best-effort.
        """
        if not self.status_dirty:
            return
        try:
            # "processing" is agent_sessions.status.SESSION_STATUS_PROCESSING.
            await self.slack.set_session_status(self.channel, self.reply_ts, "processing")
        except Exception:
            logger.debug("agent session resume after approval failed", exc_info=True)

    async def on_tool_rejected(self) -> None:
        """Close the running tool's card as rejected, or note the rejection inline.

        The card closes ``complete`` with ``rejected`` in its details, never
        ``error``: one ``error`` task makes Slack title the whole plan
        "Something went wrong" while the turn keeps running. Slack adds details
        to what the card shows, so after the tool name it starts its own line.
        """
        if self.use_slack_stream and self.active_task_id:
            self.cancel_tool_timer()
            assert self.stream_ts is not None
            details = "\nrejected" if self.active_task_has_details else "rejected"
            await self.append_task(
                self.active_task_id, self.active_task_title, "complete", details=details
            )
            self.active_task_id = ""
        if not self.use_slack_stream:
            self.accumulated += "\n🚫 _Tool use rejected._"

    async def on_model_fallback(self, event: LLMEvent) -> None:
        """Drop the refused model's streamed text when a V2 refusal hop supersedes it.

        On a content-filter refusal the engine streams the refused model's canned
        explanation as ordinary ``agent_message_chunk`` text, THEN a
        ``model_fallback`` hop (``cause: refused``, ``promoted: false``), then the
        fallback model's real answer (see
        ``test/fixtures/acp_frames/kiro/refusal-fallback-live.jsonl``). Everything
        streamed before the hop is the refused model's words, not the turn's
        answer: this discards it so only the fallback's reply remains, and arms
        the seal to rewrite the live message, since the refused text was already
        appended to it. The PROMOTION notice (``promoted: true``) and a
        throttle/capacity hop (``cause`` other than ``refused``) move nothing
        visible and are left alone -- a mid-answer throttle hop keeps its partial.

        Best-effort: MUST NOT raise. A raise here would escape into the turn
        loop's generic ``except Exception`` catch-all and fake a terminal error
        on a turn that is still answering.
        """
        try:
            notice = event.model_fallback
            if notice is None or notice.promoted or notice.cause != "refused":
                return
            # Keep the refused text in case the fallback never answers, so a
            # still-refused turn shows the provider's words, not an empty reply.
            # Only when there is some: a second refused hop or a decline before
            # any new text must not blank the FIRST refusal's words.
            if self.accumulated.strip():
                self.last_refused = self.accumulated
            self.refused_drop = True
            # Discard every content-bearing buffer so the fallback's answer opens
            # a fresh segment. The live-channel state (``stream_ts``,
            # ``use_slack_stream``, ``delivered``) is untouched: the seal's
            # overwrite, forced by ``refused_drop``, replaces the refused text on
            # the single live message in the common case (no rotation, no wait).
            self.accumulated = ""
            self.stream_buffer = ""
            self.bracket_hold = ""
            self.echo_held = ""  # re-arm the alternation-placeholder hold
            self.carried = ""
            # A run held at a ``wait`` boundary, and a for-good delivery loss, are
            # both refused text here, not answer: drop them so ``_give_back``
            # cannot put the refused run back on an earlier message and the debt
            # notice does not claim answer text was lost.
            self.move_back = None
            self.debt = False
            self.line_start = True
            self.tool_gap = False
            self.redactor.reset()
        except Exception:  # noqa: BLE001 — refusal drop is best-effort visibility
            logger.warning(
                "Slack on_model_fallback failed — leaving the reply intact", exc_info=True
            )

    async def finish(self, untrimmed: str) -> None:
        """Complete the last task card and send what the stream still holds.

        An OPTIONS hold is settled by the marker grammar: an accepted marker and a
        control-tag tail held after it are dropped and anything else is sent; a
        comment hold is settled against the whole reply and released when it is
        content.
        """
        # Mark last task complete
        self.finishing = True
        self.streamed_at_finish = self.use_slack_stream
        if self.active_task_id:
            _elapsed = self.tool_elapsed_str()
            self.cancel_tool_timer()
            _ct = f"{self.active_task_title}  {_elapsed}" if _elapsed else self.active_task_title
            await self.append_task(self.active_task_id, _ct, "complete")
        self.bracket_hold, _released = _resolve_comment_hold(self.bracket_hold, untrimmed)
        self.stream_buffer += _released
        self.bracket_hold, _released = _resolve_options_hold(self.bracket_hold)
        self.stream_buffer += _released
        if self.stream_buffer:
            self.stream_buffer, _ = strip_thinking_tags(self.stream_buffer, strip_whitespace=False)
            await self.append(self.stream_buffer)

    async def seal(
        self,
        clean_text: str,
        *,
        redacted: bool,
        footer_blocks: list[dict] | None = None,
        markdown: str = "",
    ) -> bool:
        """Seal the stream with the final text, then overwrite it when redaction ran.

        ``footer_blocks`` asks for the timing footer to ride in the seal itself
        (``chat.stopStream``'s ``blocks``), so it lands inside the answer message.
        Returns True only when it did; on False the caller posts the footer as
        its own message, so it is never lost and never doubled. It is not folded
        when a ``chat.update`` follows the seal (a demoted stream or a redaction
        overwrite), because that update rewrites the message the footer is in.
        ``markdown`` is ``clean_text`` before its mrkdwn render (``_final_update_landed``).

        Disclose real answer text Slack refused for good, while the
        stream is still open (an append after the seal is refused).

        Reaching here with debt means a rotation succeeded, because a
        refused append always attempts one and a failed rotation demotes
        the stream out of this branch. So the answer spans the abandoned
        message and this one: restating the whole text here would repeat
        what the reader already has above, and the characters lost before
        a wait boundary are absent from ``clean_text`` to restate at all.
        Saying so is what a reader can act on -- they can ask again --
        where a complete-looking answer with a hole in it gives them
        nothing to notice.
        """
        assert self.stream_ts is not None
        # The overwrite below carries the whole text when it runs, so the held
        # tail is only sent when it will not.
        _was_streaming = self.use_slack_stream or self.streamed_at_finish
        await self.settle_tail(redacted=self.had_redaction or redacted)
        # A run given back to the message before a ``wait`` is not on this one, so
        # this message's final copy starts after it, as the stream did.
        if self.given_back and clean_text.startswith(self.given_back):
            clean_text = clean_text[len(self.given_back) :]
            markdown = markdown.removeprefix(self.given_back)
        # Sending the last text (in ``finish``) or the held run can fail its retry
        # and demote the stream. Then the update below re-sends the whole text, so
        # there is no gap to disclose.
        _demoted = _was_streaming and not self.use_slack_stream
        if _demoted:
            self.debt = False
        if self.debt:
            await self.settle_debt(self.stream_ts)
        _redact_overwrite = self.had_redaction or redacted
        # The seal is decoration: the answer is already on screen, so a
        # failed stop_stream does not un-deliver it.
        _folded = await seal_stream(
            self.slack,
            self.channel,
            self.stream_ts,
            clean_text or _NO_RESPONSE,
            None if _demoted or _redact_overwrite else footer_blocks,
            self.reply_ts,
        )
        if _demoted:
            # The answer's last text is on no message yet, so this update is what
            # delivers it: a failed send raises and the turn books a failure.
            complete = await _final_update_landed(
                self.slack,
                self.channel,
                self.stream_ts,
                (_convert_tables(clean_text) if clean_text else "") or _NO_RESPONSE,
                self.reply_ts,
                raise_on_primary_failure=True,
                markdown=markdown,
            )
            if complete and _redact_overwrite:
                await self._redact_rotated()
            self.delivered = True
            return False
        # Redaction overwrite is decoration on an already-delivered stream:
        # it corrects the visible copy, it does not deliver the answer.
        if _redact_overwrite:
            fallback_text = _convert_tables(clean_text) if clean_text else _NO_RESPONSE
            complete = await _final_update_landed(
                self.slack,
                self.channel,
                self.stream_ts,
                fallback_text or _NO_RESPONSE,
                self.reply_ts,
                markdown=markdown,
            )
            if complete:
                await self._redact_rotated()
        return _folded

    async def _redact_rotated(self) -> None:
        """Replace old copies only after the whole redacted answer has landed."""
        for ts in self.rotated_ts:
            try:
                await self.slack.update_message(self.channel, ts, CONTINUES_BELOW.strip())
            except Exception:
                logger.warning("Failed to redact rotated message %s", ts, exc_info=True)
