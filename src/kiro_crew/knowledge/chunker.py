"""Token-based text chunker for the Knowledge Library.

Uses recursive separator splitting (LightRAG style): split by separators in
priority order, enforce token limit per chunk, with overlap for context.
"""

from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

# Default separators in priority order (try double-newline first, then single, then space)
_SEPARATORS = ["\n\n", "\n", " "]

CHUNK_TOKEN_SIZE = 800
CHUNK_OVERLAP = 200
MAX_CHUNKS_PER_FILE = 50
#: Most neighbouring chunks one stored chunk may merge. It bounds a stored chunk at
#: a few times the target size, so per-chunk extraction and search-result size stay
#: bounded however long the document is.
MAX_MERGE_WIDTH = 4


def _merge_plan(count: int) -> tuple[int, int]:
    """``(width, kept)``: merge *width* neighbours, keeping the first *kept* of *count*.

    Neighbours merge so a document up to MAX_CHUNKS_PER_FILE x MAX_MERGE_WIDTH
    pieces is stored whole within the cap. shortcut: past that the rest is dropped,
    with a warning and a mark on each kept chunk (``_mark_partial``); raise the cap
    once the per-file bounds that read it allow more.
    """
    width = min(MAX_MERGE_WIDTH, max(1, -(-count // MAX_CHUNKS_PER_FILE)))
    kept = min(count, width * MAX_CHUNKS_PER_FILE)
    if kept < count:
        logger.warning(
            "Knowledge chunker: a document split into %d pieces; only the first %d "
            "are indexed (%d chunks of up to %d pieces)",
            count,
            kept,
            MAX_CHUNKS_PER_FILE,
            width,
        )
    return width, kept


def _mark_partial(chunks: list[dict], cut_start: int, document_lines: int) -> None:
    """Set ``partial`` on every chunk of a document whose tail was dropped.

    It is ``(whole lines kept, the document's last line)``. A cut inside a line
    does not count that line, so a one-line document reads 0 of 1.
    """
    partial = (min(chunks[-1]["line_end"], cut_start - 1), document_lines)
    for chunk in chunks:
        chunk["partial"] = partial


def _fit_cap(chunks: list[dict], joins: list[str] | None = None) -> list[dict]:
    """Merge neighbouring chunks so at most MAX_CHUNKS_PER_FILE remain.

    ``joins[i]`` goes between chunks ``i - 1`` and ``i`` when they merge: nothing
    between two slices of one cut run or line, else (and without *joins*) a newline.
    """
    per, kept = _merge_plan(len(chunks))
    if per == 1:
        return chunks
    dropped = chunks[kept:]
    chunks = chunks[:kept]
    merged: list[dict] = []
    for g in range(0, len(chunks), per):
        group = chunks[g : g + per]
        content = group[0]["content"]
        for k in range(g + 1, g + len(group)):
            content += (joins[k] if joins else "\n") + chunks[k]["content"]
        merged.append(
            {
                "content": content,
                "section_title": next(
                    (c["section_title"] for c in group if c["section_title"]), None
                ),
                "chunk_index": len(merged),
                "line_start": group[0]["line_start"],
                "line_end": group[-1]["line_end"],
            }
        )
    if dropped:
        _mark_partial(merged, dropped[0]["line_start"], dropped[-1]["line_end"])
    return merged


def _skip_space(text: str, pos: int) -> int:
    """Offset of the first non-whitespace character at or after *pos*."""
    while pos < len(text) and text[pos].isspace():
        pos += 1
    return pos


# Scripts written without spaces between words (Thai, Lao, Myanmar, Khmer, CJK
# punctuation, kana, ideographs and full-width forms). A whole paragraph in one is
# a single space-separated "word", so each of these characters is counted as a
# token of its own. Hangul is left out: Korean separates its words with spaces.
_UNSPACED = re.compile(
    "[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3000-\u30ff"
    "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]"
)


#: The most characters a run with no unspaced script is priced as one word (a word,
#: a path, a URL, a hash). A longer run (minified code, base64, a long log line) is
#: priced by its characters, like the rest of an unspaced run. A full piece
#: ``_cut_run`` cuts at the default chunk size is longer than this, so it is still
#: priced by its characters and an overlap taken from it is cut to the overlap budget.
_LONG_RUN = 1000


def _char_tokens(ch: str) -> float:
    """Approximate tokens one character adds to a run priced by its characters."""
    if _UNSPACED.match(ch):
        return 1.0
    return 0.0 if ch.isspace() else 0.25


def _cost(text: str) -> tuple[int, float]:
    """The plain-word count and the cost of the runs ``_word_count`` prices by character.

    Both sum over whitespace-separated runs, so the cost of two texts joined by
    whitespace is the sum of their costs: a caller growing a text piece by piece
    keeps running totals instead of re-reading all of it each time.
    """
    words = 0
    extra = 0.0
    for run in text.split():
        unspaced = len(_UNSPACED.findall(run))
        if unspaced or len(run) > _LONG_RUN:
            extra += unspaced + (len(run) - unspaced) / 4
        else:
            words += 1
    return words, extra


def _price(words: int, extra: float) -> int:
    return int(words * 1.3 + extra)


def _word_count(text: str) -> int:
    """Approximate token count: 1 word ≈ 1.3 tokens, with long and unspaced runs counted.

    A run holding unspaced script, or one longer than ``_LONG_RUN`` characters, is
    priced per character (unspaced script at 1 token each, other characters at about
    4 per token); every other run is one word.
    """
    return _price(*_cost(text))


def _tail_within(text: str, budget: int) -> str:
    """The longest suffix of *text* whose characters cost at most *budget* tokens."""
    cost = 0.0
    start = len(text)
    while start > 0:
        step = _char_tokens(text[start - 1])
        if cost + step > budget and start < len(text):
            break
        cost += step
        start -= 1
    return text[start:].lstrip()


def _span(text: str, piece: str, cursor: int) -> tuple[int, int]:
    """Start and end offsets of *piece* in *text*, searching from *cursor*.

    A split piece is a substring of the source unless it was split on words,
    which re-joins them with single spaces, so any whitespace run between two
    words matches. Pieces come out in source order, so the piece is first tried
    where the next text after *cursor* begins (a linear check); only when it is
    not there is the earliest match searched for. Either way a word-split piece
    is never placed on a later line that repeats the same words exactly. A
    one-run piece found there is taken even when it ends inside a run, since
    ``_cut_run`` cuts a long run into slices.
    """
    words = piece.split()
    if not words:
        return cursor, cursor
    start = pos = _skip_space(text, cursor)
    for n, word in enumerate(words):
        if n:
            gap = _skip_space(text, pos)
            if gap == pos:
                break
            pos = gap
        if not text.startswith(word, pos):
            break
        pos += len(word)
    else:
        if pos == len(text) or text[pos].isspace() or len(words) == 1:
            return start, pos
    found = re.compile(r"\s+".join(map(re.escape, words))).search(text, cursor)
    if found is None:
        return cursor, cursor
    return found.start(), found.end()


def _heading_at(line: str) -> tuple[int, str | None] | None:
    """``(level, title)`` when *line* is an ATX heading, else None.

    A heading is 1-6 ``#`` followed by a space, a tab or the end of the line;
    an empty title is None, and ``#tag`` is body text. A title longer than
    ``_LONG_RUN`` characters (an inline data URI) is None too: every chunk of
    the section carries its title, and the heading stays in the section's text.
    """
    rest = line.lstrip("#")
    level = len(line) - len(rest)
    if not 1 <= level <= 6:
        return None
    if rest and rest[0] not in " \t":
        return None
    title = rest.strip()
    return level, title if 0 < len(title) <= _LONG_RUN else None


class HeadingAwareChunker:
    """Token-based text chunker with recursive separator splitting."""

    def __init__(self, target_size: int = CHUNK_TOKEN_SIZE, overlap: int = CHUNK_OVERLAP):
        self.target_size = target_size
        self.overlap = overlap

    def chunk(self, text: str, source_uri: str | None = None) -> list[dict]:
        """Split text into token-sized chunks using recursive separators."""
        if not text.strip():
            return []

        pieces = self._recursive_split(text, _SEPARATORS)

        # Locate each piece in the source: the separator between two pieces
        # may be one newline, a blank line, or a space, so it cannot be assumed.
        located: list[tuple[str, int, int, int, int]] = []
        cursor, line = 0, 1
        for content in pieces:
            at, end = _span(text, content, cursor)
            line_start = line + text.count("\n", cursor, at)
            line_end = line_start + content.count("\n")
            cursor, line = end, line_start + text.count("\n", at, end)
            located.append((content, at, end, line_start, line_end))

        # Over the cap, neighbours are merged rather than the tail dropped
        # (see _merge_plan for the bound). A merged chunk is the source text it
        # spans, when every piece in it was located.
        per, kept = _merge_plan(len(located))
        dropped = located[kept:]
        located = located[:kept]
        raw_chunks: list[str] = []
        lines: list[tuple[int, int]] = []
        # Whether each chunk starts, and whether it ends, inside a run ``_cut_run`` cut.
        inside: list[tuple[bool, bool]] = []
        for g in range(0, len(located), per):
            group = located[g : g + per]
            if per == 1:
                raw_chunks.append(group[0][0])
            elif all(end > at for _, at, end, _, _ in group):
                raw_chunks.append(text[group[0][1] : group[-1][2]].strip())
            else:
                raw_chunks.append("\n".join(piece[0] for piece in group))
            lines.append((group[0][3], group[-1][4]))
            at, end = group[0][1], group[-1][2]
            inside.append(
                (
                    0 < at < end and not text[at - 1].isspace(),
                    at < end < len(text) and not text[end].isspace(),
                )
            )

        # Build result with overlap
        result = []
        for i, content in enumerate(raw_chunks):
            line_start, line_end = lines[i]
            # Then add overlap (convert token count to word count)
            if i > 0 and self.overlap > 0:
                prev_words = raw_chunks[i - 1].split()
                # Floor at 1: int(self.overlap / 1.3) is 0 for overlap == 1, and
                # prev_words[-0:] is prev_words[0:] — i.e. the ENTIRE previous chunk,
                # which would silently duplicate it into every subsequent chunk.
                overlap_word_count = max(1, int(self.overlap / 1.3))
                overlap_words = prev_words[-overlap_word_count:]
                starts_inside, ends_inside = inside[i - 1]
                if starts_inside and len(overlap_words) == len(prev_words):
                    # The first word is the rest of a cut run, priced as one word when
                    # it is short: the whole words after it are the overlap, and it
                    # is cut to the overlap budget only when it is the whole chunk.
                    overlap_words = overlap_words[1:] or [_tail_within(prev_words[0], self.overlap)]
                overlap_text = " ".join(overlap_words)
                # One unspaced "word" can be the whole previous chunk, and a slice
                # the chunk ends in can be priced as one word, so such a tail is cut
                # to the overlap budget instead of copying that chunk again.
                if ends_inside or _word_count(overlap_text) > max(
                    self.overlap, int(overlap_word_count * 1.3)
                ):
                    overlap_text = _tail_within(overlap_text, self.overlap)
                content = overlap_text + "\n" + content

            result.append(
                {
                    "content": content,
                    "section_title": None,
                    "chunk_index": i,
                    "line_start": line_start,
                    "line_end": line_end,
                }
            )
        if dropped:
            _mark_partial(result, dropped[0][3], dropped[-1][4])
        return result

    def _recursive_split(
        self, text: str, separators: list[str], cut: list[int] | None = None
    ) -> list[str]:
        """Recursively split text by separators until chunks fit target_size.

        ``cut[0]`` counts the slices ``_cut_run`` has cut from the document so far;
        a caller splitting one document in several calls passes the same list.
        """
        cut = [0] if cut is None else cut
        if _word_count(text) <= self.target_size:
            return [text.strip()] if text.strip() else []

        if not separators:
            # No more separators: group whole words, at most target/1.3 per piece.
            # A run priced by its characters that is too large for one piece on
            # its own is cut by character cost into slices of the source instead.
            target_words = max(1, int(self.target_size / 1.3))
            chunks = []
            group: list[str] = []
            words = 0
            extra = 0
            for run in text.split():
                run_words, run_extra = _cost(run)
                run_cost = _price(run_words, run_extra)
                if run_cost > self.target_size:
                    if group:
                        chunks.append(" ".join(group))
                        group, words, extra = [], 0, 0
                    chunks.extend(self._cut_run(run, cut))
                    continue
                plain = run_words == 1
                next_words = words + (1 if plain else 0)
                next_extra = extra + (0 if plain else run_cost)
                if group and (
                    next_words > target_words or next_words * 1.3 + next_extra > self.target_size
                ):
                    chunks.append(" ".join(group))
                    group, words, extra = [], 0, 0
                    next_words = 1 if plain else 0
                    next_extra = 0 if plain else run_cost
                group.append(run)
                words, extra = next_words, next_extra
            if group:
                chunks.append(" ".join(group))
            return chunks

        sep = separators[0]
        remaining_seps = separators[1:]
        pieces = text.split(sep)

        # Merge small pieces, split large ones. Every separator is whitespace,
        # so the merged text's cost is the running sum of its pieces' costs.
        # The merged text is a contiguous span of *text* from the first
        # non-empty piece it holds, so it is sliced out only when flushed: a run
        # of empty pieces adds no cost and stays linear in time and memory.
        chunks = []
        start, end = -1, 0
        cur_words, cur_extra = 0, 0.0

        def flush() -> None:
            current = text[start:end].strip() if start >= 0 else ""
            if current:
                chunks.append(current)

        pos = 0
        for piece in pieces:
            at, pos = pos, pos + len(piece) + len(sep)
            piece_words, piece_extra = _cost(piece)
            if _price(cur_words + piece_words, cur_extra + piece_extra) <= self.target_size:
                if start < 0 and piece:
                    start = at
                end = at + len(piece)
                cur_words, cur_extra = cur_words + piece_words, cur_extra + piece_extra
                continue
            flush()
            # If this single piece exceeds target, recurse with finer separator
            if _price(piece_words, piece_extra) > self.target_size:
                chunks.extend(self._recursive_split(piece, remaining_seps, cut))
                start, cur_words, cur_extra = -1, 0, 0.0
            else:
                start = at if piece else -1
                end = at + len(piece)
                cur_words, cur_extra = piece_words, piece_extra
        flush()
        return chunks

    def _cut_run(self, run: str, cut: list[int]) -> list[str]:
        """Cut one separator-free run into contiguous slices under target_size.

        Once ``cut[0]`` reaches MAX_CHUNKS_PER_FILE x MAX_MERGE_WIDTH slices of the
        document, the rest of a run is one last slice and a later run is not cut:
        no document keeps a piece past that count (``_merge_plan``), so a tiny chunk
        size does not cut every long run a few characters at a time.
        """
        pieces = []
        start = 0
        cost = 0.0
        for i, ch in enumerate(run):
            step = _char_tokens(ch)
            if cost + step > self.target_size and i > start:
                if cut[0] >= MAX_CHUNKS_PER_FILE * MAX_MERGE_WIDTH:
                    break
                pieces.append(run[start:i])
                cut[0] += 1
                start, cost = i, 0.0
            cost += step
        pieces.append(run[start:])
        return pieces

    def _cut_line(self, line: str, cut: list[int]) -> list[str]:
        """*line* cut before the run that would fill a chunk, priced as ``_word_count``
        prices it, and inside a run too large for one (``_cut_run``), in slices that
        keep every character.

        Each cut counts in ``cut``: once a document has the cuts it keeps, the rest of
        the line is one slice, past the pieces the per-file cap keeps.
        """
        cap = MAX_CHUNKS_PER_FILE * MAX_MERGE_WIDTH
        bounds, cost, filled = [0], 0.0, False
        for run in re.finditer(r"\S+", line):
            if cut[0] >= cap:
                break
            words, extra = _cost(run.group())
            step = words * 1.3 + extra
            if cost + step > self.target_size and filled:
                bounds.append(run.start())
                cut[0] += 1
                cost = 0.0
            if extra > self.target_size:
                *pieces, last = self._cut_run(run.group(), cut)
                at = run.start()
                for piece in pieces:
                    at += len(piece)
                    bounds.append(at)
                if pieces and cut[0] < cap:
                    # The run's last slice keeps its character price, however short.
                    cost, step = 0.0, sum(map(_char_tokens, last))
            cost += step
            filled = True
        bounds.append(len(line))
        return [line[a:b] for a, b in zip(bounds, bounds[1:])]

    def chunk_code(self, text: str, language: str | None = None) -> list[dict]:
        """Split code by function/class boundaries.

        The keyword set is language-generic, not per-``language``: one regex serves
        every extension in ``ingestion.CODE_EXTS``, so a keyword added for one
        language also becomes a boundary for the others that spell it the same way
        (``interface`` in Kotlin/C# is equally a boundary in ``.ts``/``.java``).
        Anything the regex misses is not dropped -- the block merely falls into the
        preceding block and is split on word count.
        """
        if not text.strip():
            return []
        lines = text.split("\n")
        boundaries = re.compile(
            r"^\s*(?:def |class |function |fn |fun |func |pub fn |object |interface |"
            r"internal |public |private |protected )"
        )
        blocks: list[tuple[int, list[str]]] = []
        current_start = 1
        current: list[str] = []
        for i, line in enumerate(lines):
            # Blank lines before the first boundary lead its block while they fit
            # one chunk's characters: alone they would be a chunk of their own when
            # that block is too large to join. More stay a block of their own, as on main.
            if (
                boundaries.match(line)
                and current
                and (
                    any(seen.strip() for seen in current)
                    or len("\n".join(current)) > 4 * self.target_size
                )
            ):
                blocks.append((current_start, current))
                current = [line]
                current_start = i + 1
            else:
                current.append(line)
        if current:
            blocks.append((current_start, current))

        # Merge small blocks, split oversized ones
        # Lines are joined with newlines, so a block's cost is the sum of its
        # lines' costs (see _cost); running totals keep a run of blank lines
        # linear instead of re-joining and re-counting the block per line.
        merged: list[tuple[int, list[str]]] = []
        cut = [0]  # slices cut from the document's runs (_cut_run)
        last_cost = (0, 0.0)
        for start, block in blocks:
            block_cost = _cost("\n".join(block))
            wc = _price(*block_cost)
            if merged and _price(*last_cost) + wc <= self.target_size:
                merged[-1][1].extend(block)
                last_cost = (last_cost[0] + block_cost[0], last_cost[1] + block_cost[1])
            elif wc <= self.target_size * 2:
                merged.append((start, block))
                last_cost = block_cost
            else:
                chunk_lines: list[str] = []
                chunk_start = start
                words, extra = 0, 0.0
                for line in block:
                    line_words, line_extra = _cost(line)
                    # Past the pieces a document keeps (_merge_plan) nothing is
                    # stored, so a line there is not cut a few characters at a time.
                    if (
                        line_extra > self.target_size
                        and len(merged) <= MAX_CHUNKS_PER_FILE * MAX_MERGE_WIDTH
                    ):
                        # A run too large for one chunk (minified code, a blob)
                        # is cut as plain text cuts it, each piece cited on that
                        # line: the lines before it join its first piece, the
                        # lines after it its last one.
                        line_no = chunk_start + len(chunk_lines)
                        *done, line = self._cut_line(line, cut)
                        for piece in done:
                            merged.append((chunk_start, [*chunk_lines, piece]))
                            chunk_start, chunk_lines, words, extra = line_no, [], 0, 0.0
                        line_words, line_extra = _cost(line)
                    chunk_lines.append(line)
                    words, extra = words + line_words, extra + line_extra
                    if _price(words, extra) >= self.target_size:
                        merged.append((chunk_start, chunk_lines))
                        chunk_start = chunk_start + len(chunk_lines)
                        chunk_lines = []
                        last_cost = (words, extra)
                        words, extra = 0, 0.0
                if any(line.strip() for line in chunk_lines) or (
                    len("\n".join(chunk_lines)) > 4 * self.target_size
                ):
                    # Blank lines too many for one chunk's characters stay a chunk
                    # of their own, as on main.
                    merged.append((chunk_start, chunk_lines))
                    last_cost = (words, extra)
                elif chunk_lines:
                    # Fewer join the block's last chunk instead of being a chunk.
                    merged[-1][1].extend(chunk_lines)

        results = [
            {
                "content": "\n".join(block),
                "section_title": None,
                "chunk_index": i,
                "line_start": start,
                "line_end": start + len(block) - 1,
            }
            for i, (start, block) in enumerate(merged)
        ]
        # Slices of one cut line keep every character, so they rejoin with nothing.
        joins = ["\n"] + [
            "" if cur["line_start"] == prev["line_end"] else "\n"
            for prev, cur in zip(results, results[1:])
        ]
        return _fit_cap(results, joins)

    def chunk_markdown(self, text: str) -> list[dict]:
        """Split markdown by headings (##, ###) as natural chunk boundaries.

        A ``#`` line inside a fenced code block is code (a shell comment, a
        Python comment), not a heading, so it never starts a section. Which
        offsets are fenced comes from the shared CommonMark fence machine.
        """
        # Imported here, as image_refs does: the messaging package __init__
        # pulls in the whole channel stack.
        from kiro_crew.messaging.split import iter_fence_spans

        # An empty heading ("#", "# ", or an empty Word Heading paragraph) still
        # starts a section, with no title. Plain string checks rather than a
        # pattern: a heading is 1-6 "#" then a space, a tab or the line end.
        spans = list(iter_fence_spans(text))
        splits: list[tuple[int, str | None, int]] = []
        k = 0
        offset = 0
        for lineno, line in enumerate(text.split("\n"), 1):
            start, offset = offset, offset + len(line) + 1
            heading = _heading_at(line)
            if heading is None:
                continue
            while k < len(spans) and spans[k][1] <= start:
                k += 1
            if k == len(spans) or start < spans[k][0]:
                splits.append((start, heading[1], lineno))

        if not splits:
            # No headings — fall back to generic chunking
            return self.chunk(text)

        sections: list[tuple[str | None, int, str, int]] = []
        for i, (start_pos, title, line_start) in enumerate(splits):
            end_pos = splits[i + 1][0] if i + 1 < len(splits) else len(text)
            body = text[start_pos:end_pos]
            sections.append((title, line_start, body, start_pos))

        # Include any text before the first heading
        if splits[0][0] > 0:
            lead = text[: splits[0][0]]
            preamble = lead.strip()
            if preamble:
                # The stored text starts at its first non-blank character, so
                # that is the line the citation names.
                blank = len(lead) - len(lead.lstrip())
                sections.insert(0, (None, 1 + text.count("\n", 0, blank), preamble, blank))

        # Merge small sections, split oversized ones
        results: list[dict] = []
        joins: list[str] = []
        cut = [0]  # slices cut from the document's runs (_cut_run)
        idx = 0
        current_title: str | None = None
        current_body = ""
        current_start = 1
        current_end = 1
        current_offset = 0

        def _section_end_line(line_start: int, body: str) -> int:
            """Last source line the section body's own text occupies.

            A section body is a slice of the source running up to the next
            heading, so it carries the newline separating it from that heading
            and any whitespace-only lines sitting before it. The emitted content
            is stripped, so none of that trailing whitespace is a content line:
            trimming all of it before counting keeps the reported end on the
            section's last line of real text.
            """
            return line_start + body.rstrip().count("\n")

        def _flush() -> None:
            """Emit the accumulated section, sub-splitting it if oversized."""
            nonlocal idx
            if _word_count(current_body) > self.target_size:
                # An oversized body is a single unmerged section, so each sub
                # piece is located in the source from the section's first line.
                cursor, line = current_offset, current_start
                for n, sub in enumerate(self._recursive_split(current_body, _SEPARATORS, cut)):
                    at, end = _span(text, sub, cursor)
                    sub_line_start = line + text.count("\n", cursor, at)
                    # A slice of a cut run starts where the one before it ends, so
                    # if the per-file cap merges the two they rejoin with nothing.
                    joins.append("" if n and at == cursor and end > at else "\n")
                    cursor, line = end, sub_line_start + text.count("\n", at, end)
                    results.append(
                        {
                            "content": sub,
                            "section_title": current_title,
                            "chunk_index": idx,
                            "line_start": sub_line_start,
                            "line_end": sub_line_start + sub.count("\n"),
                        }
                    )
                    idx += 1
            else:
                # line_end tracks the last SOURCE line of the merged sections,
                # not the newline count of the reconstructed body: merging joins
                # bodies with a synthetic "\n" that the source never had, so
                # counting newlines in current_body would inflate the end by one
                # line per merged section and cite past the section's real text.
                joins.append("\n")
                results.append(
                    {
                        "content": current_body.strip(),
                        "section_title": current_title,
                        "chunk_index": idx,
                        "line_start": current_start,
                        "line_end": current_end,
                    }
                )
                idx += 1

        for title, line_start, body, body_offset in sections:
            if not current_body:
                current_title = title
                current_body = body
                current_start = line_start
                current_offset = body_offset
                current_end = _section_end_line(line_start, body)
            elif _word_count(current_body + body) <= self.target_size:
                current_body += "\n" + body
                current_end = _section_end_line(line_start, body)
                if current_title is None and title is not None:
                    current_title = title
            else:
                _flush()
                current_title = title
                current_body = body
                current_start = line_start
                current_offset = body_offset
                current_end = _section_end_line(line_start, body)

        if current_body.strip():
            _flush()

        return _fit_cap(results, joins)

    def chunk_slides(self, text: str) -> list[dict]:
        """Split presentation text by slide markers."""
        if not text.strip():
            return []
        lines = text.split("\n")
        slides: list[tuple[str | None, int, list[str]]] = []
        current_title: str | None = None
        current_start = 1
        current: list[str] = []
        for i, line in enumerate(lines):
            if line.startswith("## Slide"):
                if current or current_title is not None:
                    slides.append((current_title, current_start, current))
                current_title = line.lstrip("#").lstrip()
                current_start = i + 1
                current = []
            else:
                current.append(line)
        if current or current_title is not None:
            slides.append((current_title, current_start, current))

        results = []
        for i, (title, start, body) in enumerate(slides):
            # A marker line is not part of its body, so a marked slide's text
            # starts on the line below it. The reported end is the last line
            # holding text, or the marker itself when the slide has none.
            line_end = start
            for lineno, line in enumerate(body, start if title is None else start + 1):
                if line.strip():
                    line_end = lineno
            results.append(
                {
                    "content": "\n".join(body).strip(),
                    "section_title": title,
                    "chunk_index": i,
                    "line_start": start,
                    "line_end": line_end,
                }
            )
        return _fit_cap(results)
