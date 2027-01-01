"""Publish a child's stderr tail only when no credential could hide in it.

A harness's stderr reaches the process-exit ``AcpError`` and the runtime's death
summary, and from there the dashboard, chat cards, persisted errors and bug
reports. It is untrusted subprocess output that can echo a credential.

Redacting the JOINED tail is not enough. The ring buffer holds one entry per
line, so a secret the harness wrapped across two lines comes back with the
separator inside it, and the bare-secret patterns (a contiguous 40-character
run) do not match it: every character of the key is published, and deleting the
separator recovers it whole.

So the tail is offered to the redactor in BOTH spellings: as published, and with
the line breaks removed so an interrupted run rejoins. The second is judged
twice, from the lines as written and from each line stripped, so an indented
continuation rejoins too. When either spelling is rewritten, the tail is
withheld entirely and a fixed marker says so. Only a tail neither spelling flags
is published, and it is bounded in characters, because the ring buffer bounds
lines, not their length. A caller that quotes part of the tail instead uses
:func:`join_redacting_wrapped`, which masks such a secret in place, and
:func:`shown_line` to quote from it a line it classified elsewhere.
"""

from __future__ import annotations

import bisect
import functools
import itertools
from collections.abc import Callable, Iterable, Sequence

#: Published in place of a tail the redactor flagged in either spelling.
STDERR_WITHHELD = "stderr withheld: redacted content"

#: Upper bound on a published tail, in characters. The ring buffer bounds the
#: LINE count only, so twenty long lines could otherwise make a very large error
#: string. The cut keeps the end, where a harness writes its verdict.
STDERR_TAIL_MAX_CHARS = 2000


def safe_stderr_tail(
    lines: Iterable[str],
    sep: str,
    *,
    max_chars: int = STDERR_TAIL_MAX_CHARS,
    redact: Callable[[str], str] | None = None,
) -> str:
    """*lines* joined with *sep*, or :data:`STDERR_WITHHELD`, or ``""``.

    ``""`` when there is nothing to publish. Both spellings are checked whole and
    the bound is applied only to a tail that passed, so a secret straddling the
    cut is judged before the cut can leave an unrecognisable fragment of it.
    *redact* is the credential judge, ``security.redact`` when omitted, and a URL the
    exfiltration scan flags withholds the tail as well (``security.refuses``).
    """
    from kiro_crew.security import refuses

    if redact is None:
        from kiro_crew.security import redact as default_redact

        redact = default_redact

    kept = [line for line in lines if isinstance(line, str)]
    if not kept:
        return ""
    joined = sep.join(kept)
    if not joined.strip():
        return ""
    # The separator-free spelling: the characters a reader recovers by deleting
    # the separators. Rebuilt from the lines rather than by deleting *sep* from
    # *joined*, so a separator that also occurs INSIDE a line is not mistaken for
    # a line break.
    rejoined = "".join(kept)
    unindented = "".join(line.strip() for line in kept)
    # Both spellings are judged WHOLE, before any cut: a cut can start the window
    # mid-secret, leaving a fragment with neither its prefix nor its full run,
    # which no pattern recognises.
    if (
        refuses(joined, redact)
        or refuses(rejoined, redact)
        or (unindented != rejoined and refuses(unindented, redact))
    ):
        return STDERR_WITHHELD
    return joined[-max_chars:]


#: How far either side of a line break :func:`join_redacting_wrapped` reads for a
#: wrapped secret, in characters as each reading of the redaction shows them (as
#: written, without default-ignorable characters, and past control codes as each reader
#: takes them), which also bounds its cost on a tail of very long lines. shortcut: sized
#: above the longest token of a format with a length limit (a signed web token of about
#: 16,000 characters); a longer run of a format without one is read only inside its
#: windows. Raise it if a format's limit grows past it.
_WRAP_WINDOW_CHARS = 16384


def join_redacting_wrapped(lines: Sequence[str]) -> str:
    """*lines* newline-joined and redacted, each secret wrapped across a break too.

    For a caller that quotes part of the tail, rather than withholding it whole as
    :func:`safe_stderr_tail` does. Joined with a newline, a wrapped secret has the
    break inside it and the redactor sees two harmless halves; redacting first would
    also mask a half it recognises alone and leave the other half unrecognisable. So
    the ORIGINAL lines are read once with the breaks removed, and every secret the
    detectors find there across a break is masked where it lies, piece by piece in
    each line it touches. No piece covers a line break (only a secret the redaction
    masks whole, a PEM block, takes the breaks inside it): two secrets on neighbouring
    lines are masked apart and never merge their lines, so a per-line signature still
    reads only its own line.

    A secret the text before a break already shows whole, up to characters a
    reader of that line does not see, is not read past that break, so the next
    line's first word, glued on by the removed break, keeps its line. The whole
    secret counts only when a window that finds it starts on a line no earlier than
    every window that finds the wrapped one (a bare label line reads the half key
    after it as a whole value), and the window around a break is also read from the
    start of the line it ends, where a run of whole lines can start, so a secret on
    such a line has a window starting on it. The rest of the text is redacted as
    ``security.redact`` redacts it, in the same rewrite.
    """
    from kiro_crew.security import REDACTED_CREDENTIAL_TAG
    from kiro_crew.security.redaction import (
        _CONTROL_READERS,
        _IGNORABLE_RE,
        _control_reading,
        _ControlReading,
        _credential_redaction_plan,
        redact_credentials_and_spans,
    )
    from kiro_crew.security.redaction_structured import compat
    from kiro_crew.security.redaction_switch import credential_pass_bypassed

    if credential_pass_bypassed():
        return "\n".join(lines)
    rejoined = "".join(lines)
    starts = [0, *itertools.accumulate(len(line) for line in lines)]
    breaks = set(starts[1:-1])
    # Character windows, so a secret wrapped over any number of lines is read whole.
    # A removed break glues text onto both ends of a secret: the line before onto its
    # label, the line after onto its last piece, and either can hide it. So besides
    # one window around each break (a line longer than a window), every run of whole
    # lines that fits a window is read: it starts at a line start and stops at a
    # break or the end, so one such run holds the secret with nothing glued on.
    # The windows are counted in each reading the redaction applies: as written, without
    # default-ignorable characters, and past control codes as each reader takes them, so a
    # secret decorated character by character still fits one. A span found in a reading
    # is mapped back onto the text as the redaction maps it.
    reach = _WRAP_WINDOW_CHARS
    readings = [
        (None, _ControlReading(rejoined, lambda offset: offset, {})),
        *((r, _control_reading(r, rejoined)) for r in (_IGNORABLE_RE, *_CONTROL_READERS)),
    ]
    # Each span found, with the latest line a window that finds it starts on.
    found: dict[tuple[int, int], int] = {}
    read: set[str] = set()
    for reader, reading in readings:
        # Read by name, as a reading may carry more fields. Each reading here is the text
        # itself or a pattern's, which reads every character: none leaves a stretch unread.
        view, to_text, struck = reading.view, reading.to_text, reading.struck
        # After the first, a reading that removes nothing or repeats one adds nothing.
        if view in read or (read and len(view) == len(rejoined)):
            continue
        read.add(view)
        at = [bisect.bisect_left(range(len(view)), s, key=to_text) for s in starts]
        windows = {(max(0, b - reach), b + reach) for b in at[1:-1]}
        # A run of whole lines neither starts nor ends at a line start inside a code that
        # joins the two lines in this reading: either part of it, read alone, shows text.
        edges = [
            v
            for v, s in zip(at, starts)
            if not reader
            or not 0 < s < len(rejoined)
            or not (
                reader.sub("", rejoined[to_text(v - 1) + 1 if v else 0 : s])
                or reader.sub("", rejoined[s : to_text(v)])
            )
        ]
        # The window around each break is read from the start of the line it ends as well,
        # where a run can start: a secret on that line is then found from a window starting
        # on it even when no run that holds it fits.
        windows.update(
            (max(s, b - reach), b + reach) for s, b in itertools.pairwise(at[:-1]) if s in edges
        )
        windows.update(
            (s, e) for i, s in enumerate(edges) for e in edges[i + 1 :] if e - s <= 2 * reach
        )
        # Each window is read as the redaction reads its reading: as written by the plan,
        # past what a reader does not see; in any other reading by the rule table alone.
        for base, stop in windows:
            window = view[base:stop]
            plan = compat.credential_plan(window) if reader else _credential_redaction_plan(window)
            line = bisect.bisect_right(at, base) - 1
            for s, e, _tag in plan[0]:
                first = to_text(base + s)
                while first in struck:
                    first = struck[first]
                span = (first, to_text(base + e - 1) + 1)
                found[span] = max(found.get(span, line), line)

    @functools.cache
    def shown_to(lo: int, hi: int) -> int:
        # Where the text [lo, hi) of one line ends to the reading of control codes the
        # redaction applies that shows least of it: past the last character it keeps.
        readings = [_control_reading(reader, rejoined[lo:hi]) for reader in _CONTROL_READERS]
        return min(lo + r.to_text(len(r.view) - 1) + 1 if r.view else lo for r in readings)

    def break_reached(end: int) -> int:
        # The first break at or after *end*, or -1 if every reading of control codes the
        # redaction applies shows text between. Each reads the line from its start, so a
        # code a found span ends inside is read whole, and each also drops every
        # character the ignorable reading drops.
        b = min((b for b in breaks if b >= end), default=-1)
        if b <= end:
            return b
        return b if shown_to(max(s for s in starts if s <= end), b) <= end else -1

    reached = {g_end: break_reached(g_end) for g_end in {g_end for _g_start, g_end in found}}

    def glued(start: int, end: int) -> bool:
        # The text before a break this secret crosses already shows a secret whole, up
        # to characters a reader of that line does not see: nothing wrapped there, the
        # removed break only glued the next line's first word on. Not when every window
        # finding that one starts on a line before one finding this secret (a bare label
        # read a half key). Shortcut: that also reads as glue a secret whose first piece
        # is recognised alone; the redaction below masks that piece, not the rest.
        line = found[start, end]
        return any(
            0 <= reached[g_end] < end and max(g_start, start) < g_end and line <= g_line
            for (g_start, g_end), g_line in found.items()
        )

    # Only a secret that crosses a break or begins right after one (its label can
    # end the line before): a secret inside one line is the redaction's below to
    # judge, with every exemption it applies.
    secrets = [
        (start, end)
        for start, end in found
        if any(start <= b < end for b in breaks) and not glued(start, end)
    ]
    # Each piece is placed in the newline-joined text (line i sits i characters on)
    # and written in ONE rewrite with every credential the redaction finds there, in
    # each reading it applies, so a piece that overlaps one grows to all of it and no
    # mask leaves a remainder that redaction cannot recognise.
    pieces = [
        (max(start, lo) + i, min(end, hi) + i)
        for i, (lo, hi) in enumerate(itertools.pairwise(starts))
        for start, end in secrets
        if start < hi and end > lo
    ]
    return redact_credentials_and_spans("\n".join(lines), pieces, REDACTED_CREDENTIAL_TAG)[0]


def shown_line(classified: str, shown: str, line: str) -> str:
    """The line of *shown* at the position of *line*, the first match in *classified*.

    A reader classifies the text it always classified and publishes the matched
    line as :func:`join_redacting_wrapped` shows it. When the redaction changed the
    line count (a PEM block masked whole), or nothing matched, the position means
    nothing and :data:`STDERR_WITHHELD` is published instead.
    """
    rows, shown_rows = classified.splitlines(), shown.splitlines()
    at = next((i for i, row in enumerate(rows) if row.strip() == line), None)
    if at is None or len(rows) != len(shown_rows):
        return STDERR_WITHHELD
    return shown_rows[at].strip()
