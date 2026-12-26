"""Windows around each change of a large file, for the turn record's cut sides.

``file_changes`` keeps a side's first ``_MAX_SNAPSHOT`` characters on the message.
``_excerpt_pair`` cuts both whole sides to the lines around each change instead,
so an edit past that point still shows; ``_budgeted_opcodes`` is its line diff,
bounded so a file of repeated rows cannot take minutes.
"""

from __future__ import annotations

import difflib
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.file_change_gap import excerpt_gap_line

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_turn.file_changes import (
        _EXCERPT_CONTEXT_LINES,
        _EXCERPT_DIFF_BUDGET,
        _MAX_SNAPSHOT,
    )


def _budgeted_opcodes(
    a: list[str], b: list[str], budget: int
) -> Sequence[tuple[str, int, int, int, int]] | None:
    """``SequenceMatcher(None, a, b).get_opcodes()``, or None past ``budget``.

    ``find_longest_match`` walks, for each line of its ``a`` range, every place
    that line occurs in ``b``. On a file of repeated rows (a log, a CSV, fixture
    data) no line is rare enough for autojunk and too common to be skipped, so
    the walk grows with lines times repeats, and many changes repeat it per
    block: a 1.3 MB file with one line in fifty changed took minutes. Each call
    is charged that walk's upper bound before it runs; once the total passes
    ``budget`` the diff stops and returns None. The charge is computed in one
    pass over the range, never more than the walk itself costs.
    """

    class _OverBudget(Exception):
        pass

    class _Matcher(difflib.SequenceMatcher):
        spent = 0

        def find_longest_match(
            self, alo: int = 0, ahi: int | None = None, blo: int = 0, bhi: int | None = None
        ) -> difflib.Match:
            # ``a`` and ``b2j`` are set by ``set_seqs``; the stubs do not declare them.
            seqs: Any = self
            ahi = len(seqs.a) if ahi is None else ahi
            occurs = seqs.b2j
            self.spent += (ahi - alo) + sum(len(occurs.get(line, ())) for line in seqs.a[alo:ahi])
            if self.spent > budget:
                raise _OverBudget
            return super().find_longest_match(alo, ahi, blo, bhi)

    try:
        return _Matcher(None, a, b).get_opcodes()
    except _OverBudget:
        return None


def _excerpt_pair(before: str, after: str) -> tuple[str, str] | None:
    """Cut both whole sides to windows around each change, or None if they won't fit.

    The per-file cap keeps a large file's FIRST ``_MAX_SNAPSHOT`` characters, so
    an edit past that point leaves two identical prefixes: the diff is empty and
    the entry reads as unchanged. Here each changed line run (``difflib``
    opcodes) gets a window with ``_EXCERPT_CONTEXT_LINES`` of context, windows
    that touch are merged, and every run of lines left out -- above, between,
    below -- becomes one in-band ``... (N lines not shown)`` line. Left-out runs
    are equal on both sides, so the windowed diff shows exactly the lines the
    turn changed and counts them correctly.

    Returns None when the sides are identical, a side would exceed
    ``_MAX_SNAPSHOT``, or the line diff passes ``_EXCERPT_DIFF_BUDGET``; the
    caller then keeps the top cut and the truncated flag. Runs off the event
    loop (``_read_turn_afters``), over up to two megabytes per side. The lines
    both sides share at the top and bottom are set aside before the diff, so a
    turn's usual one or two nearby edits diff only the lines between them.
    """
    if before == after:
        return None
    # The longer side holds at least the length gap in changed text, so its
    # window cannot fit; no diff needed to know.
    if abs(len(before) - len(after)) > _MAX_SNAPSHOT:
        return None
    a, b = before.splitlines(keepends=True), after.splitlines(keepends=True)
    shortest = min(len(a), len(b))
    head = 0
    while head < shortest and a[head] == b[head]:
        head += 1
    tail = 0
    while tail < shortest - head and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    opcodes = _budgeted_opcodes(
        a[head : len(a) - tail], b[head : len(b) - tail], _EXCERPT_DIFF_BUDGET
    )
    if opcodes is None:
        return None
    ctx = _EXCERPT_CONTEXT_LINES
    # Changed runs as [a_start, a_end, b_start, b_end]; a gap of at most two
    # contexts joins the run to the one before it.
    runs: list[list[int]] = []
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "equal":
            continue
        i1, i2, j1, j2 = i1 + head, i2 + head, j1 + head, j2 + head
        if runs and i1 - runs[-1][1] <= 2 * ctx:
            runs[-1][1], runs[-1][3] = i2, j2
        else:
            runs.append([i1, i2, j1, j2])
    # Widen each run by its context. The lines it takes are equal on both
    # sides, and every gap left between runs is longer than two contexts.
    for run in runs:
        lead = min(ctx, run[0], run[2])
        trail = min(ctx, len(a) - run[1], len(b) - run[3])
        run[0], run[2] = run[0] - lead, run[2] - lead
        run[1], run[3] = run[1] + trail, run[3] + trail
    sides = []
    for lines, lo, hi in ((a, 0, 1), (b, 2, 3)):
        out, shown_to = [], 0
        for run in runs:
            if run[lo] > shown_to:
                out.append(excerpt_gap_line(run[lo] - shown_to))
            out.extend(lines[run[lo] : run[hi]])
            shown_to = run[hi]
        if shown_to < len(lines):
            # Only the file's last line can lack a newline, and it is hidden here.
            out.append(excerpt_gap_line(len(lines) - shown_to))
        sides.append("".join(out))
    if max(len(sides[0]), len(sides[1])) > _MAX_SNAPSHOT or sides[0] == sides[1]:
        return None
    return sides[0], sides[1]
