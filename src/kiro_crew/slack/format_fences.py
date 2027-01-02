"""Fence reading for Slack mrkdwn conversion, split out of :mod:`kiro_crew.slack.format`.

Which lines of a reply sit inside a fenced block, and which fence a block ends in, so a
fence that crosses a block cut is carried to the next block. The grammar is the shared
splitter's (:func:`~kiro_crew.messaging.split.iter_fence_lines`).
"""

from __future__ import annotations

import functools
import re

from kiro_crew.messaging.split import (
    FENCE_BODY,
    FENCE_CLOSE,
    FENCE_OPEN,
    FENCE_OUTSIDE,
    iter_fence_lines,
)


def ends_inside_code_fence(text: str, start: bool | str = False) -> bool:
    """Whether *text* leaves the reader inside a fenced block.

    Companion to ``to_slack_mrkdwn(..., in_code=...)``: a caller that converts
    text in blocks uses this to carry fence state from one block to the next.
    Counts the same toggles the converter does, so the two cannot disagree.
    """
    return bool(open_fence_after(text, start))


def open_fence_after(text: str, start: bool | str = False) -> str:
    """The opener line of the fence *text* ends inside, or ``""`` when it ends outside.

    Pass it as ``in_code`` for the next block: a ``~~~`` or four-backtick fence
    closes only on a run of its own kind and length, so a bare ``True`` would read
    the next block behind the wrong opener.
    """
    return _fence_flags(text, start)[1]


def _fence_flags(text: str, in_code: bool | str) -> tuple[list[bool], str]:
    flags, opener = _read_fences(text, in_code)
    return list(flags), opener


@functools.lru_cache(maxsize=8)
def _read_fences(text: str, in_code: bool | str) -> tuple[tuple[bool, ...], str]:
    """Per line of ``text.split("\\n")``: whether it is inside or on a fence line.

    Also returns the opener line of the fence the text ends inside (``""`` if none).
    The grammar is the shared splitter's
    (:func:`~kiro_crew.messaging.split.iter_fence_lines`): ``~~~`` and longer
    backtick fences count, and a one-line ```` ```x``` ```` is inline code. A text
    that begins in a fence is read behind a synthetic opener: ``in_code`` is that
    opener line, or ``True`` for a plain three-backtick one.
    """
    carried = "```" if in_code is True else (in_code or "")
    source = f"{carried}\n{text}" if carried else text
    originals = source.split("\n")
    pairs = _fence_roles(source)
    if carried:
        pairs, originals = pairs[1:], originals[1:]
    lines = text.count("\n") + 1
    flags = [role != FENCE_OUTSIDE for _line, role in pairs[:lines]]
    ends_inside = bool(carried) if not pairs else pairs[-1][1] not in (FENCE_OUTSIDE, "close")
    opener = ""
    if ends_inside:
        at = next((i for i in range(len(pairs) - 1, -1, -1) if pairs[i][1] == FENCE_OPEN), None)
        opener = carried if at is None else originals[at]
    flags += [ends_inside] * (lines - len(flags))
    return tuple(flags), opener


_PLAIN_OPEN = re.compile(r"^ {0,3}```(?!`)")
#: Any line starting with three or more backticks closes a plain fence, as on
#: main; only the opener must be exactly three.
_PLAIN_CLOSE = re.compile(r"^ {0,3}```")


def _fence_roles(source: str) -> list[tuple[str, str]]:
    """``(line, role)`` per row of *source*: the shared reader's, but for one rule.

    A plain three-backtick fence closes at the next line that starts with three
    backticks (up to three spaces in), as the Slack conversion read it before this reader existed, so a
    ```` ```bash ```` line inside it closes it. ``~~~`` and longer fences keep the
    shared grammar. The reader is restarted after such a close, which only happens
    where the two readings differ.

    shortcut: a block full of such lines re-reads its tail once per close (bounded
    by the block size); move this into the shared reader if that ever shows up.
    """
    lines = _dedent_nested_fences(source).split("\n")
    out: list[tuple[str, str]] = []
    pos = 0
    while pos < len(lines):
        rows = list(iter_fence_lines("\n".join(lines[pos:])))
        cut = None
        plain = False
        for k, (line, role) in enumerate(rows):
            if role == FENCE_OPEN:
                plain = bool(_PLAIN_OPEN.match(line))
            elif role == FENCE_BODY and plain and _PLAIN_CLOSE.match(line):
                cut = k
                break
            elif role != FENCE_BODY:
                plain = False
        if cut is None:
            out.extend(rows)
            break
        out.extend(rows[:cut])
        out.append((rows[cut][0], FENCE_CLOSE))
        pos += cut + 1
    return out


def _dedent_nested_fences(source: str) -> str:
    """*source* with each fence indented four or more spaces (or a tab) read from column 0.

    The shared reader allows three spaces of indent. A fence under a list item sits
    deeper and Slack still draws it as code, so its opener and its closer are dedented.
    A fence opened at column 0 to three spaces keeps its indented lines as body.
    """
    lines = source.split("\n")
    candidates = [
        i
        for i, row in enumerate(lines)
        if len(row.expandtabs(4)) - len(row.expandtabs(4).lstrip()) >= 4
        and row.lstrip().startswith(("```", "~~~"))
    ]
    pos = 0
    cache: tuple[int, list[str]] | None = None  # roles of rows from `base`, until a dedent

    def _read(rows: list[str]) -> list[str]:
        found = [role for _line, role in iter_fence_lines("\n".join(rows))]
        # The reader yields nothing for a trailing empty row; it leaves the state as it was.
        inside = bool(found) and found[-1] in (FENCE_OPEN, FENCE_BODY)
        return found + [FENCE_BODY if inside else FENCE_OUTSIDE] * (len(rows) - len(found))

    for at in candidates:
        if at < pos:
            continue
        if cache is not None and cache[0] <= at < cache[0] + len(cache[1]):
            role = cache[1][at - cache[0]]
        else:
            if cache is not None:
                # The open fence of the last window ended before this row: restart
                # after its last settled row rather than replaying it.
                settled = max(
                    (k for k, r in enumerate(cache[1]) if r in (FENCE_OUTSIDE, "close")),
                    default=-1,
                )
                pos = max(pos, cache[0] + settled + 1)
                cache = None
                if at < pos:
                    continue
            role = _read(lines[pos : at + 1])[-1]
            if role != FENCE_OUTSIDE:
                # Inside a fence: read ahead in doubling windows until the fence settles,
                # so every candidate in that fence is answered from one read.
                size = max(64, 2 * (at + 1 - pos))
                while True:
                    end = min(len(lines), pos + size)
                    roles = _read(lines[pos:end])
                    if end == len(lines) or any(
                        r in (FENCE_OUTSIDE, "close") for r in roles[at - pos :]
                    ):
                        break
                    size *= 2
                cache = (pos, roles)
                role = roles[at - pos]
        opener = next(iter_fence_lines(lines[at].lstrip()), ("", ""))[1] == FENCE_OPEN
        if role != FENCE_OUTSIDE:
            continue
        if not opener:
            pos = at + 1
            cache = None
            continue
        cache = None
        opener_indent = len(lines[at].expandtabs(4)) - len(lines[at].expandtabs(4).lstrip())
        lines[at] = lines[at].lstrip()
        run = re.match(r"`{3,}|~{3,}", lines[at])
        closer = (
            re.compile(rf"\s*{re.escape(run.group(0)[0])}{{{len(run.group(0))},}}\s*")
            if run
            else None
        )
        pos = len(lines)
        for j in range(at + 1, len(lines)):
            # A closing line sits within three columns of its opener (the list body's own
            # indent allowance); a line deeper than that is body.
            deeper = len(lines[j].expandtabs(4)) - len(lines[j].expandtabs(4).lstrip())
            if closer and closer.fullmatch(lines[j]) and deeper <= opener_indent + 3:
                lines[j] = lines[j].lstrip()
                pos = j + 1
                break
    return "\n".join(lines)
