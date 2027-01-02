"""The holds that keep an OPTIONS marker or a control tag off the append-only stream.

Slack streams by appending and appended text is final, so ``_AnswerStream``
(:mod:`kiro_crew.slack.handler_runtime.stream`) holds the bytes that may be an
``[OPTIONS: ...]`` line or a control-tag tail until the stream can tell, then sends or
drops them: ``_filter_options_brackets`` for each chunk, ``_resolve_options_hold`` and
``_resolve_comment_hold`` where a message ends.

Composed onto :mod:`kiro_crew.slack.handler`; see
:mod:`kiro_crew.slack.handler_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.slack.handler import (
        _COMMENT_HOLD_MAX,
        LINE_BREAKS,
        MARKER_WRAPPERS,
        OPTIONS_RE_LINE,
        FencePairing,
        after_last_unicode_break,
        comments_only,
        cut_after_unicode_breaks,
        is_control_tag_tail,
        may_be_comments_only,
        opens_quote_or_item,
        relocate_glued_tail_marker,
        strip_control_comments,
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


def _filter_streamed(
    pairing: FencePairing,
    text: str,
    bracket_hold: str,
    stream_buffer: str,
    line_start: bool,
    fence_hold: tuple[list[str], list[str], str, bool] | None,
) -> tuple[str, str, tuple[list[str], list[str], str, bool] | None]:
    """Filter a streamed chunk the way the finished reply reads its code fences and quotes.

    Returns *(bracket_hold, stream_buffer, fence_hold)*. Each piece of *text* goes through
    ``_filter_options_brackets``, as on a line outside a fence. Inside a fence *pairing*
    may still close, the first piece the filter drops some of starts a hold: from there
    the text waits for the fence's fate (``_settle_fenced``). A fence that closes makes it
    code, sent as written, as the finished reply shows a sample of the footer; one that
    does not (the pairing stops, or the message ends inside it) sends the filter's
    output, as the finished reply reads that marker as its footer. A piece the filter
    drops some of on a block quote or list item line starts a hold too: reply text after
    that line makes the line a quote, sent as written, and the message ending first makes
    it the footer. *fence_hold* is that text, the filter's output for it, both in pieces,
    the output's last characters, the part of it the filter reads, and whether it is a
    quote's hold.
    """
    for piece, inside in pairing.pieces(text):
        # The parsers also end a line at U+2028 and U+2029, so the quote rule reads
        # each part between them as its own line.
        before = pairing.line
        for part in cut_after_unicode_breaks(piece):
            line = after_last_unicode_break(before) + part
            before += part
            if fence_hold is not None and fence_hold[3]:
                if not may_be_comments_only("".join(fence_hold[0][2:]) + part):
                    # More reply text: the held line is a quote, and it and the blanks after
                    # it go out as written; this part is then filtered on its own.
                    bracket_hold, stream_buffer = _settle_fenced(
                        fence_hold, bracket_hold, stream_buffer, True
                    )
                    fence_hold = None
            elif fence_hold is not None and not inside:
                bracket_hold, stream_buffer = _settle_fenced(
                    fence_hold, bracket_hold, stream_buffer, not pairing.stopped
                )
                fence_hold = None
            if fence_hold is None:
                held = bracket_hold
                bracket_hold, sent = _filter_options_brackets(part, held, stream_buffer, line_start)
                out = sent[len(stream_buffer) :]
                # The filter only holds and drops, so it dropped none of the part when what
                # it sent and holds is what it was given.
                quoted = not inside and opens_quote_or_item(line)
                if (not inside and not quoted) or held + part == out + bracket_hold:
                    stream_buffer = sent
                    continue
                fence_hold = ([held, part], [out], sent[-5:], quoted)
                continue
            # The filter reads only its output's last character and whether the line that
            # ends it is at most three blanks long, which the last five characters tell.
            raw, outs, tail, quoted = fence_hold
            bracket_hold, sent = _filter_options_brackets(part, bracket_hold, tail, line_start)
            raw.append(part)
            outs.append(sent[len(tail) :])
            fence_hold = (raw, outs, sent[-5:], quoted)
    if fence_hold is not None and not fence_hold[3] and not pairing.inside:
        bracket_hold, stream_buffer = _settle_fenced(
            fence_hold, bracket_hold, stream_buffer, not pairing.stopped
        )
        fence_hold = None
    return bracket_hold, stream_buffer, fence_hold


def _settle_fenced(
    fence_hold: tuple[list[str], list[str], str, bool],
    bracket_hold: str,
    stream_buffer: str,
    closed: bool,
) -> tuple[str, str]:
    """Send what a fence held once its fate is known; returns *(bracket_hold, stream_buffer)*.

    A fence that *closed* for certain makes the held text code: it is sent as written and
    nothing of it stays held. Otherwise what the filter sent for it is sent, and the
    filter's own hold is kept, as outside a fence.
    """
    raw, out, _tail, _quoted = fence_hold
    if closed:
        return "", stream_buffer + "".join(raw)
    return bracket_hold, stream_buffer + "".join(out)


def _end_fenced(
    pairing: FencePairing,
    fence_hold: tuple[list[str], list[str], str, bool] | None,
    bracket_hold: str,
    stream_buffer: str,
) -> tuple[str, str]:
    """Settle what a fence holds where its message ends, by whether the message's last line
    closes that fence (``FencePairing.end``); returns *(bracket_hold, stream_buffer)*. A
    quote's hold is the footer when only blanks and comments followed its line, and the
    filter's output goes; else the line is a quote, sent as written."""
    if fence_hold is None:
        return bracket_hold, stream_buffer
    closed = pairing.end()
    if fence_hold[3]:
        closed = not comments_only("".join(fence_hold[0][2:]))
    return _settle_fenced(fence_hold, bracket_hold, stream_buffer, closed)
