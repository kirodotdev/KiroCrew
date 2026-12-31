"""Which parts of a markdown text are literal text: indented code and image markers.

The literal-text readers -- the prompt builder's image scan, the replay
scrubber (:func:`kiro_crew.image_refs.mask_literal_spans`) and a channel reply's
upload scan (:func:`kiro_crew.messaging.outbound_files.iter_local_refs`) -- treat
literal text as text ABOUT a path, never a picture. They share these tests so
they cannot disagree about a line or a marker.
"""

from __future__ import annotations

import bisect
import re

from kiro_crew.widget_parse import mask_inline_code

#: A list marker on a line whose tabs are expanded: at most three columns of
#: indent, a bullet or an ordered-list number, then the blanks before its content.
#: A bare ``-`` under a paragraph is a heading underline and an empty item cannot
#: interrupt a paragraph, so a marker needs content after it.
_LIST_MARKER_RE = re.compile(r" {0,3}(?:[-*+]|\d{1,9}[.)])( +)(?=\S)")
#: Columns of blanks after a marker that open indented code in the item.
_ITEM_CODE_COLUMNS = 5
#: A thematic break (``* * *``, ``- - -``), which outranks a list item.
_THEMATIC_BREAK_RE = re.compile(r" {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*")
#: An ATX heading or a block quote: each starts a block of its own.
_OTHER_BLOCK_RE = re.compile(r" {0,3}(?:#{1,6}(?:[ \t]|$)|>)")
#: An ATX heading alone (a quote on an item's own line continues as prose).
_HEADING_RE = re.compile(r" {0,3}#{1,6}(?:[ \t]|$)")
#: A setext underline or an empty item: only ``=``, only ``-`` or a bare list
#: marker after the indent.
_UNDERLINE_RE = re.compile(r"[ \t]*(?:=+|-+|[*+]|\d{1,9}[.)])[ \t]*")
#: A fence line at any indent (one nested in a list item opens code there too):
#: its delimiter run, then the rest of the line.
_FENCE_RE = re.compile(r"[ \t]*(`{3,}|~{3,})(.*)")


def is_code_indent(line_head: str) -> bool:
    """Whether *line_head*, the start of a line, indents it as code (four columns).

    Four columns depend on at most the first four characters, since every
    character expands to at least one column.
    """
    return line_head[:4].expandtabs(4).startswith("    ")


def list_content_lines(text: str) -> frozenset[int]:
    """Start offsets of the four-column-indented lines of *text* that are list content.

    Indented code cannot interrupt a paragraph, so such a line right after a list item's line
    is that item's content (a nested bullet, a continuation), not code: a third-level bullet
    in two-space nesting sits four columns in. A blank line, a thematic break, a fence (nested
    or not), a heading or a block quote ends the run, so an indented block after one stays
    code, and nothing inside a fence is list content: a fence left open runs to the end. A
    closer counts only up to three columns past the content column holding its opener
    (:func:`_fence_bound`); one indented further is the fence's content. A list run holding a
    blank line, a fence or indented code keeps none of its lines (:func:`_plain_runs_only`).
    """
    return _plain_runs_only(text, _structural_content_lines(text))


def _structural_content_lines(text: str) -> set[int]:
    """The lines :func:`list_content_lines` reads from list structure alone,
    before the conservative rule of :func:`_plain_runs_only`."""
    lines: set[int] = set()
    in_list = False
    # Whether a list item may still be open: a blank line keeps one open, and only a line under
    # four columns that is not a list item, after a blank (or one that starts a break, heading
    # or quote), ends it. A fence four columns in opens in such an item; with none open it is
    # indented code.
    item_open = after_blank = False
    # The open fence's delimiter run, and the furthest column its closer may sit at.
    fence: tuple[str, int] | None = None
    end = 0
    for raw in text.split("\n"):
        start, end = end, end + len(raw) + 1
        line = raw.removesuffix("\r")
        delimiter = _FENCE_RE.match(line)
        if fence is not None and line.strip() and _indent_columns(line) < fence[1] - 3:
            # A line below the content column holding the fence ends that item, and
            # its fence with it: the line is read again outside it.
            fence = None
        elif fence is not None:
            # Fence content is code whatever it looks like, up to its closer.
            if (
                delimiter
                and delimiter[1].startswith(fence[0])
                and not delimiter[2].strip()
                and _indent_columns(line) <= fence[1]
            ):
                fence = None
            after_blank = False
            continue
        blank = not line.strip()
        if (
            not blank
            and _indent_columns(line) < 4
            and not _LIST_MARKER_RE.match(line.expandtabs(4))
            and (after_blank or _THEMATIC_BREAK_RE.fullmatch(line) or _OTHER_BLOCK_RE.match(line))
        ):
            item_open = False
        after_blank = blank
        if delimiter and (item_open or _indent_columns(line) < 4):
            fence = _fence_bound(delimiter, max(_indent_columns(line) - 3, 0))
            in_list = False
        elif blank:
            in_list = False
        elif is_code_indent(line[:4]):
            if in_list:
                nested = line.expandtabs(4).lstrip(" ")
                if (
                    _THEMATIC_BREAK_RE.fullmatch(nested)
                    or _OTHER_BLOCK_RE.match(nested)
                    or _UNDERLINE_RE.fullmatch(nested)
                ):
                    # shortcut: a nested quote, heading, break or underline ends the run and
                    # stays literal; reading the blocks nested in a list item needs more state.
                    in_list = False
                elif (opens := _item_opens(line)) is None:
                    lines.add(start)
                else:
                    fence = opens or None
                    in_list = False
        elif (
            _THEMATIC_BREAK_RE.fullmatch(line)
            or _OTHER_BLOCK_RE.match(line)
            or _UNDERLINE_RE.fullmatch(line)
        ):
            in_list = False
        elif _LIST_MARKER_RE.match(line.expandtabs(4)):
            item_open = True
            opens = _item_opens(line)
            fence = opens or None
            in_list = opens is None
    return lines


#: A line that starts a list run: a marker at most three columns in, then a blank
#: or the line's end (an empty item counts).
_RUN_START_RE = re.compile(r" {0,3}(?:[-*+]|\d{1,9}[.)])(?:[ \t]|$)")
#: A fence delimiter anywhere on a line, after an item's marker included.
_FENCE_ANYWHERE_RE = re.compile(r"`{3}|~{3}")
#: A line whose first character after its blanks, list markers and quote
#: markers is ``<``: an HTML block may open there at any open item's content
#: column, on an item's own line too, and one can hold a list or end one.
_HTML_START_RE = re.compile(r"\A(?:[ \t]|[-*+>]|\d{1,9}[.)])*<")
#: A line whose first character after its blanks and list markers is ``>``: a
#: block quote, which can make the line after it code in the item holding it.
_QUOTE_LEAD_RE = re.compile(r"\A(?:[ \t]|[-*+]|\d{1,9}[.)])*>")
#: A carriage return that is a line ending of its own, which the reader's split
#: on newlines does not see.
_LONE_CR_RE = re.compile(r"\r(?!\n)")


def _plain_runs_only(text: str, marked: set[int]) -> frozenset[int]:
    """*marked* less every line of a list run that is not plain.

    A list run starts at a list item line at most three columns in and lasts up to a line at
    column zero that is not an item and follows a blank line, which ends every list. A run
    holding a blank line between its lines, a fence delimiter, a block quote or a four-column
    line that is not list content is read entirely as literal. A text keeps nothing when a
    line's first character after its blanks, list markers and quote markers is ``<`` (an HTML
    block may open there, and it can hold a list or end one), or when it holds a carriage
    return that ends a line on its own. In such a list or text, which lines are code depends
    on each item's content column.

    shortcut: such a run keeps every picture literal, as an unmarked text does;
    reading it would need each open item's content column.
    """
    if _keeps_nothing(text):
        return frozenset()
    kept: set[int] = set()
    run: list[int] = []
    plain = pending_blank = False
    end = 0
    for raw in text.split("\n"):
        start, end = end, end + len(raw) + 1
        line = raw.removesuffix("\r")
        if not line.strip():
            pending_blank = True
            continue
        if run and pending_blank and line[0] not in " \t" and not _RUN_START_RE.match(line):
            if plain:
                kept.update(run)
            run, plain = [], False
        if run:
            if pending_blank:
                plain = False
        elif _RUN_START_RE.match(line.expandtabs(4)):
            plain = True
        pending_blank = False
        if run or plain:
            run.append(start)
            if (
                _FENCE_ANYWHERE_RE.search(line)
                or _QUOTE_LEAD_RE.match(line)
                or (is_code_indent(line[:4]) and start not in marked)
            ):
                plain = False
    if plain:
        kept.update(run)
    return frozenset(kept & marked)


def _keeps_nothing(text: str) -> bool:
    """Whether :func:`_plain_runs_only` keeps no line of *text*, whatever is marked."""
    return bool(_LONE_CR_RE.search(text)) or any(
        _HTML_START_RE.match(raw) for raw in text.split("\n")
    )


def _item_opens(line: str) -> tuple[str, int] | tuple[()] | None:
    """What a line's list item content opens: a fence (as :func:`_fence_bound`
    gives it, bound to the item's content column), ``()`` for indented code, or
    None for prose (and for a line that is not a list item, after its indent).

    Columns are counted with tabs expanded to a stop of four. Five or more blank
    columns after a marker open indented code in the item; fewer lead to its
    content, which may itself be an item (``- - ~~~``) and is read the same way.
    An item whose content is a thematic break, a heading or an empty item gives no
    prose, so it reads as code too, and a break is never taken for three markers.
    """
    expanded = line.expandtabs(4)
    start = pos = len(expanded) - len(expanded.lstrip(" "))
    # The chain is walked by offset, and whether the rest of the line is a break, a heading or
    # an underline is read from facts gathered once per line, so a line of thousands of markers
    # costs one pass, not one per marker.
    tail = len(expanded.rstrip(" \t"))
    # An underline holds no blank, so only a rest after the line's last one can be.
    last_blank = max(expanded.rfind(" ", 0, tail), expanded.rfind("\t", 0, tail))
    uniform: tuple[str, int, int] | None = None
    while True:
        if pos != start:
            if uniform is None:
                uniform = _uniform_tail(expanded, tail)
            char, first, third = uniform
            if (
                (char in "-*_" and first <= pos <= third)
                or _HEADING_RE.match(expanded[pos : pos + 7])
                or (pos > last_blank and _UNDERLINE_RE.fullmatch(expanded, pos, tail))
            ):
                return ()
        end = _marker_end(expanded, pos)
        if end is None:
            break
        if end < 0:
            return ()
        pos = end
    inner = _FENCE_RE.match(expanded, pos) if pos != start else None
    if inner is None:
        return None
    # The item's content starts where the fence does: its closer is bound there.
    return _fence_bound(inner, pos)


#: A list marker alone, without the blanks after it (see :data:`_LIST_MARKER_RE`).
_MARKER_HEAD_RE = re.compile(r"[-*+]|\d{1,9}[.)]")
#: One character that is not a blank, as ``\S`` reads it.
_NON_BLANK_RE = re.compile(r"\S")


def _marker_end(expanded: str, pos: int) -> int | None:
    """Where the content after a list marker at *pos* starts, as
    :data:`_LIST_MARKER_RE` reads it; -1 when five or more blanks follow the
    marker (indented code in the item), None when *pos* holds no marker. Reads
    only the marker and the blanks after it.
    """
    head = _MARKER_HEAD_RE.match(expanded[pos : pos + 10])
    if head is None:
        return None
    at = end = pos + head.end()
    while end < len(expanded) and expanded[end] == " ":
        end += 1
        if end - at >= _ITEM_CODE_COLUMNS:
            # The regex would match here too: its blanks run on to content.
            while end < len(expanded) and expanded[end] == " ":
                end += 1
            return -1 if _NON_BLANK_RE.match(expanded[end : end + 1]) else None
    if end == at or not _NON_BLANK_RE.match(expanded[end : end + 1]):
        return None
    return end


def _uniform_tail(expanded: str, tail: int) -> tuple[str, int, int]:
    """The line's last non-blank character, where the longest run of the line's
    end holding only it and blanks starts, and the start of the shortest such run
    holding three of it (-1 without three): a rest of the line starting inside
    both is a thematic break when the character is ``-``, ``*`` or ``_``.
    """
    char = expanded[tail - 1] if tail else ""
    first, third, count = tail, -1, 0
    while first > 0 and expanded[first - 1] in (char, " ", "\t"):
        first -= 1
        if expanded[first] == char:
            count += 1
            if count == 3:
                third = first
    return char, first, third


def _fence_bound(delimiter: re.Match[str], content_column: int) -> tuple[str, int] | None:
    """The fence a fence line opens: its delimiter run and the furthest column its
    closer may sit at, three past *content_column*, the content column of the
    block holding the opener. None for a backtick run whose info string holds a
    backtick (inline code, not a fence).

    A bare fence line cannot tell which list item holds it, so its caller passes
    the narrowest container it could have (its own column less three, the most
    an opener may sit past one, never below zero): a closer indented further
    reads as the fence's content, which is literal.
    """
    if delimiter[1][0] == "`" and "`" in delimiter[2]:
        return None
    return delimiter[1], content_column + 3


def _indent_columns(line: str) -> int:
    """Columns of indent before *line*'s first non-blank, tabs at a stop of four."""
    expanded = line.expandtabs(4)
    return len(expanded) - len(expanded.lstrip(" "))


def list_content_at(text: str, offset: int) -> bool:
    """Whether *offset* sits on a four-column-indented line that is list content."""
    line_start = text.rfind("\n", 0, offset) + 1
    return is_code_indent(
        text[line_start : min(offset, line_start + 4)]
    ) and line_start in list_content_lines(text)


def conservative_fallback_at(text: str, offset: int) -> bool:
    """Whether the conservative rule, not list structure, decides that *offset*'s
    line is not list content.

    True when list structure makes the line list content and the conservative rule drops it:
    its run is not plain, or the text keeps no list content at all (:func:`_plain_runs_only`).
    A line list structure leaves out is code by structure, whatever else the text holds.
    """
    line_start = text.rfind("\n", 0, offset) + 1
    marked = _structural_content_lines(text)
    return line_start in marked and line_start not in _plain_runs_only(text, marked)


#: Blank-line block divider -- a lone paragraph break, the same boundary the
#: upload extraction reader uses to bound an inline-code block.
_BLANK_LINE_RE = re.compile(r"\n[ \t]*\r?\n")


class _MarkerReader:
    """Whether a marker in one text is literal, in O(log n) per marker after one linear pass.

    The verdict is :func:`~kiro_crew.messaging.outbound_files._literal_image_marker`'s: an odd
    backslash run before the marker, a fenced span, a four-wide indent that is not list content
    (:func:`list_content_lines`), or an inline-code span in the marker's block. The whole-text
    work behind it -- block boundaries, line starts, the inline-code mask of each block -- is
    done once per text and reused, so a scan that asks about every marker in a long text stays
    linear instead of re-reading the text once per marker.
    """

    def __init__(self, text: str, fenced: list[tuple[int, int]]) -> None:
        self._text = text
        self._fenced_starts = [start for start, _end in fenced]
        self._fenced_ends = [end for _start, end in fenced]
        boundaries = [*fenced, *(m.span() for m in _BLANK_LINE_RE.finditer(text))]
        self._boundary_starts = sorted(start for start, _end in boundaries)
        self._boundary_ends = sorted(end for _start, end in boundaries)
        self._newlines = [m.start() for m in re.finditer("\n", text)]
        self._masks: dict[tuple[int, int], str] = {}
        self._list_lines: frozenset[int] | None = None

    def _list_content(self, line_start: int) -> bool:
        # Built on the first indented marker only: most texts never ask.
        if self._list_lines is None:
            self._list_lines = list_content_lines(self._text)
        return line_start in self._list_lines

    def block_bounds(self, offset: int) -> tuple[int, int]:
        # Latest boundary end at or before *offset*; earliest boundary start after it.
        i = bisect.bisect_right(self._boundary_ends, offset)
        start = self._boundary_ends[i - 1] if i else 0
        j = bisect.bisect_right(self._boundary_starts, offset)
        end = self._boundary_starts[j] if j < len(self._boundary_starts) else len(self._text)
        return start, end

    def _fenced(self, offset: int) -> bool:
        # Fenced spans are ordered and never overlap, so only the last one
        # starting at or before *offset* can hold it.
        i = bisect.bisect_right(self._fenced_starts, offset) - 1
        return i >= 0 and offset < self._fenced_ends[i]

    def literal(self, offset: int, *, first_line_indent_is_code: bool = True) -> bool:
        """Whether the marker at *offset* is literal text.

        ``first_line_indent_is_code=False`` reads an indent on the text's first
        line as prose; an escape, a fence or inline code still makes it literal.
        """
        text = self._text
        backslashes = 0
        while offset - backslashes > 0 and text[offset - backslashes - 1] == "\\":
            backslashes += 1
        if backslashes % 2 == 1 or self._fenced(offset):
            return True
        i = bisect.bisect_left(self._newlines, offset)
        line_start = self._newlines[i - 1] + 1 if i else 0
        # Slice at most four characters: the indent depends on no more, and a
        # whole-line slice per marker would re-read a long line once per marker.
        if (
            (first_line_indent_is_code or line_start > 0)
            and is_code_indent(text[line_start : min(offset, line_start + 4)])
            and not self._list_content(line_start)
        ):
            return True
        bounds = self.block_bounds(offset)
        mask = self._masks.get(bounds)
        if mask is None:
            mask = self._masks[bounds] = mask_inline_code(text[bounds[0] : bounds[1]])
        return mask[offset - bounds[0]] == " "
