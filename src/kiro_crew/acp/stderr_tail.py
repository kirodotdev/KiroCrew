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
the line breaks removed so an interrupted run rejoins. When either spelling is
rewritten, the tail is withheld entirely and a fixed marker says so. Only a tail
neither spelling flags is published, and it is bounded in characters, because
the ring buffer bounds lines, not their length.
"""

from __future__ import annotations

import bisect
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
    # Both spellings are judged WHOLE, before any cut: a cut can start the window
    # mid-secret, leaving a fragment with neither its prefix nor its full run,
    # which no pattern recognises.
    if refuses(joined, redact) or refuses(rejoined, redact):
        return STDERR_WITHHELD
    return joined[-max_chars:]


#: How far either side of a line break :func:`join_redacting_wrapped` reads for a
#: wrapped secret, in characters, which also bounds its cost on a tail of very long
#: lines. shortcut: sized well above the longest single-run credential expected
#: (an AWS session token, about 1,000 characters); raise it if a longer one is.
_WRAP_WINDOW_CHARS = 2048


def join_redacting_wrapped(lines: Sequence[str]) -> str:
    """*lines* newline-joined, with each secret wrapped across a line break masked.

    For a caller that redacts the joined tail and then quotes or classifies part of
    it, rather than withholding it whole as :func:`safe_stderr_tail` does. Joined
    with a newline, a wrapped secret has the break inside it and the redactor sees
    two harmless halves; redacting first would also mask a half it recognises
    alone and leave the other half unrecognisable. So the ORIGINAL lines are read
    once with the breaks removed, and every secret the detectors find there across
    a break is masked where it lies, piece by piece in each line it touches. The line breaks
    themselves always stay: two secrets on neighbouring lines are masked apart and
    never merge their lines, so a per-line signature still reads only its own line.

    A secret the text before a break already shows whole is not wrapped there, so
    the next line's first word, glued on by the removed break, keeps its line. The
    caller redacts the result as before.
    """
    from kiro_crew.security import REDACTED_CREDENTIAL_TAG, redaction_structured
    from kiro_crew.security.redaction_switch import credential_pass_bypassed

    kept = [line for line in lines if isinstance(line, str)]
    if credential_pass_bypassed():
        return "\n".join(kept)
    rejoined = "".join(kept)
    starts = [0, *itertools.accumulate(len(line) for line in kept)]
    breaks = set(starts[1:-1])
    # Character windows, so a secret wrapped over any number of lines is read whole.
    # A removed break glues text onto both ends of a secret: the line before onto its
    # label, the line after onto its last piece, and either can hide it. So besides
    # one window around each break (a line longer than a window), every run of whole
    # lines that fits a window is read: it starts at a line start and stops at a
    # break or the end, so one such run holds the secret with nothing glued on.
    reach = _WRAP_WINDOW_CHARS
    windows = {(max(0, b - reach), b + reach) for b in breaks}
    windows.update(
        (s, e) for i, s in enumerate(starts[:-1]) for e in starts[i + 1 :] if e - s <= 2 * reach
    )
    found = {
        (base + hit.start, base + hit.end)
        for base, stop in windows
        for hit in redaction_structured.redact_hits(rejoined[base:stop])[1]
        if hit.tier == redaction_structured.SECRET
    }

    def glued(start: int, end: int) -> bool:
        # The text before a break this secret crosses is already a secret read on its
        # own: nothing wrapped there, the removed break only glued the next line's
        # first word on. Shortcut: that also reads as glue a secret whose first piece
        # is recognised alone; the caller's redaction masks that piece, not the rest.
        return any(
            g_end in breaks and max(g_start, start) < g_end < end for g_start, g_end in found
        )

    # Only a secret that crosses a break or begins right after one (its label can
    # end the line before): a secret inside one line is the caller's redaction's to
    # judge, with every exemption it applies.
    secrets = [
        (start, end)
        for start, end in found
        if any(start <= b < end for b in breaks) and not glued(start, end)
    ]
    # A mask that covers only part of a secret the newline-joined reading finds (a
    # window cut it) would leave the rest unrecognisable to the caller's redaction,
    # so such a mask grows to that whole secret.
    line_starts = [s + i for i, s in enumerate(starts[:-1])]

    def unjoined(at: int) -> int:
        # A position in the newline-joined text, in the text without the breaks.
        return at - (bisect.bisect_right(line_starts, at) - 1)

    whole = [
        (unjoined(hit.start), unjoined(hit.end))
        for hit in redaction_structured.redact_hits("\n".join(kept))[1]
        if hit.tier == redaction_structured.SECRET
    ]
    secrets += [(ws, we) for ws, we in whole if any(s < we and e > ws for s, e in secrets)]
    out: list[str] = []
    offset = 0
    for line in kept:
        lo, hi = offset, offset + len(line)
        offset = hi
        cuts = sorted((max(s, lo) - lo, min(e, hi) - lo) for s, e in secrets if s < hi and e > lo)
        if not cuts:
            out.append(line)
            continue
        parts, cursor = [], 0
        for start, end in cuts:
            if end <= cursor:
                continue
            parts.append(line[cursor : max(start, cursor)] + REDACTED_CREDENTIAL_TAG)
            cursor = end
        out.append("".join(parts) + line[cursor:])
    return "\n".join(out)
