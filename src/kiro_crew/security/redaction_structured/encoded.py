"""Detector E: an encoded run whose decoded text holds a credential another row reads.

Three encodings are read: base64, hex (``6768705f...``, two digits a byte, either case)
and percent-encoding (``%67%68%70%5F...``, the form a URL query carries). The text is written one byte per character (Latin-1, every
other character as ``?``), mapped through a byte table that blanks each byte outside
the encoding's alphabet, and split at the blanks with ``bytes.split``, so the scan
runs at C speed and only a run long enough to decode costs a Python step; for
base64 a ``=`` ends a run (``key=value`` splits there) and padding is restored on
decode. A run of at least the row's ``min_length`` is decoded (a percent run needs
at least one escape); a decode that fails, or whose first bytes are not text, is
skipped at once. The decoded text is read by the whole table again (one level
deeper, so a credential encoded twice is found), and the run is ONE Secret hit when
that read finds a Secret. A random digest, an image payload, a certificate body or
an encoded path decodes to no credential and stays. A run is cut at every non-ASCII
character too, and its head is decoded first: only a run whose head reads as text
is decoded whole, while :data:`DECODE_BUDGET` lasts; past it such a run is withheld
(one hit) rather than passed unread. A stream window that ends inside a run holds it
while the whole text may still mask it, and withholds it past :data:`TEXT_HOLD_MAX`,
so no part of a run the whole text masks is committed as written.

A base64 or hex encoding wrapped over lines (``base64``, ``openssl base64``, ``xxd -p``,
MIME) is also read joined (:func:`_blocks`): two or more runs, one
line break (LF or CRLF) apart, all of one width that is a whole number of quanta, and
a last line that may be shorter. A block whose first line decodes as text, and whose
joined decode holds a Secret, is one hit over its lines (:func:`_read_blocks`). A
stream holds a block that may still grow (one that reaches the window's end, or a line
break there) from its first line, as it holds a run, and
withholds it past :data:`TEXT_HOLD_MAX`; once a block's head is withheld, the rest
of the block after the stream's commit point is withheld too.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable, Iterator
from itertools import compress, repeat
from operator import ge

from .charsets import ALNUM, run_end
from .model import TAIL_ENCRUN, Hit
from .table import EncodedRow

#: Deepest decode: a credential encoded twice is still read.
MAX_DEPTH = 2
#: Decoded bytes one scan may spend, so a page of long runs costs a bounded amount.
DECODE_BUDGET = 256 * 1024
#: The longest run a stream holds while it may still grow, whatever it reads as so far.
#: A longer run is held only while the whole text may still mask it (:func:`_hold`); one
#: it cannot (an image, a digest, a run with a malformed escape) streams on without
#: waiting.
HOLD_MAX = 448
#: The longest run a stream holds while the whole text may still mask it: its head is
#: text, so its decode may still end in a credential. Past it the run is withheld to its
#: end (one hit), as a run read past :data:`DECODE_BUDGET` is.
TEXT_HOLD_MAX = 4096
#: How many leading decoded bytes the text check reads, and how many must be text.
_HEAD = 64
#: The encoded characters that hold those bytes: a run is decoded whole only when
#: its head reads as text.
_HEAD_CHARS = 88
_TEXT_SHARE = 0.9
_ALPHABET = ALNUM + "+/-_"
_TEXT_BYTES = frozenset(range(0x20, 0x7F)) | {0x09, 0x0A, 0x0D}
#: Every byte that is not text: deleting them from a head leaves its text bytes.
_NON_TEXT = bytes(b for b in range(256) if b not in _TEXT_BYTES)
#: A percent-encoded value: the URL unreserved characters, ``+`` and the escapes.
_PERCENT_ALPHABET = ALNUM + "%-._~+"
#: Every character either kind of run is read in: a stream withholding a run drops these.
RUN_CHARS = "".join(dict.fromkeys(_ALPHABET + _PERCENT_ALPHABET))


def _split_table(alphabet: str) -> bytes:
    """A byte table keeping each (ASCII) byte of *alphabet* and blanking every other.

    Every non-ASCII character is blanked too: no encoding here holds one. The blank is
    a space, which no alphabet holds, so ``bytes.split()`` drops the empty pieces
    between blanks in C."""
    return bytes(b if chr(b) in alphabet else _BLANK for b in range(256))


_BLANK = 0x20


_SPLIT = _split_table(_ALPHABET)
_PERCENT_SPLIT = _split_table(_PERCENT_ALPHABET)
_HEX_SPLIT = _split_table("0123456789abcdefABCDEF")
#: Escapes a run needs before it is read as percent-encoded text: one is enough, since
#: an encoded ``=`` alone hides a label's value (``aws_secret_access_key%3D...``).
_PERCENT_MIN_ESCAPES = 1
_HEX = frozenset("0123456789abcdefABCDEF")
#: The shortest line a wrapped block is read in: a shorter line is a word, not a wrap.
_WRAP_MIN = 16
#: The widest line a wrapped block is read in: the common wraps are 60 (``xxd -p``), 64
#: (PEM, ``openssl base64``) and 76 (``base64``, MIME).
# shortcut: a wider wrap (``base64 -w 200``) is read line by line; raise this if one shows up.
_WRAP_MAX = 128
_LINE_BREAKS = ("\n", "\r\n")
#: How far a stream keeps a decided block with a text head from its window's end. It is
#: more than the stream's fixed tail hold (``stream.TAIL``), so no commit ends inside the
#: block: the rest of a block is withheld only after its head was (:func:`_read_blocks`).
_SETTLE = 64
#: How much of a block's end is read again without its shorter last line.
_RETRY_MAX = 16 * 1024
#: The production stream's discard mode for a hex-only overflow, with no padding.
TAIL_HEXRUN = "hexrun"


def overflow_tail(tail: str, text: str, start: int, end: int) -> str:
    """Keep the encoding kind when the production stream arms an encoded-run drop."""
    if tail == TAIL_ENCRUN:
        head = text[start : min(end, start + 2 * _HEAD)]
        # Hex digits also belong to base64. Keep the wider drop when its head is text.
        if (
            _hex_text_head(head)
            and not _text_head(head)
            and all(c in _HEX for c in text[start:end])
        ):
            return TAIL_HEXRUN
    return tail


def discard_hex(text: str) -> tuple[int, int, bool]:
    """Drop only hex digits; the first other character, including ``=``, stays."""
    end = len(text) - len(text.lstrip("0123456789abcdefABCDEF"))
    return end, 0, end < len(text)


Reader = Callable[[str, int], bool]


def _decoded(run: str, limit: int | None = None) -> str | None:
    """*run* decoded as base64 (url-safe when it holds ``-`` or ``_``), when it is text.

    With *limit*, only its first *limit* characters (rounded down to whole quanta)
    are decoded: enough to tell text from an image or a digest without paying for
    the whole run."""
    body = run if limit is None or len(run) <= limit else run[: limit - limit % 4]
    padded = body + "=" * (-len(body) % 4)
    try:
        if "-" in run or "_" in run:
            raw = base64.urlsafe_b64decode(padded)
        else:
            raw = base64.b64decode(padded, validate=True)
    except (binascii.Error, ValueError):
        return None
    return _text(raw)


def _text(raw: bytes | bytearray) -> str | None:
    head = raw[:_HEAD]
    if not head or len(head.translate(None, _NON_TEXT)) < _TEXT_SHARE * len(head):
        return None
    return bytes(raw).decode("utf-8", "replace")


def _percent_decoded(run: str) -> str | None:
    """*run* with its ``%XX`` escapes decoded, when it holds enough of them and is text."""
    parts = run.split("%")
    if len(parts) - 1 < _PERCENT_MIN_ESCAPES:
        return None
    # ``surrogatepass``: a run may hold a lone surrogate (text decoded from bytes
    # that are not UTF-8); the decoded text is only scanned.
    raw = bytearray(parts[0].encode("utf-8", "surrogatepass"))
    for part in parts[1:]:
        if len(part) < 2 or part[0] not in _HEX or part[1] not in _HEX:
            return None
        raw.append(int(part[:2], 16))
        raw += part[2:].encode("utf-8", "surrogatepass")
    return _text(raw)


def _hex_decoded(run: str, limit: int | None = None) -> str | None:
    """*run* decoded as hex (a last odd digit dropped), when it is text.

    With *limit*, only its first *limit* characters, as :func:`_decoded` does."""
    body = run if limit is None else run[:limit]
    try:
        return _text(bytes.fromhex(body[: len(body) - len(body) % 2]))
    except ValueError:
        return None


def _hex_text_head(run: str) -> bool:
    """Whether *run*'s head decodes as hex text: only then can its decode hold a credential."""
    return _hex_decoded(run, 2 * _HEAD) is not None


def _text_head(run: str) -> bool:
    """Whether *run*'s head decodes as base64 text: only then can its decode hold a credential."""
    return _decoded(run, _HEAD_CHARS) is not None


def _percent_may_decode(run: str) -> bool:
    """Whether a percent run a window ends inside may still decode as text once it ends.

    An escape the window's end cuts off may still complete; one malformed escape, or a
    head that is not text, settles it.
    """
    cut = run.find("%", len(run) - 2)
    body = run if cut == -1 else run[:cut]
    return "%" not in body or _percent_decoded(body) is not None


def _hold(
    start: int,
    run: str,
    may_mask: Callable[[str], bool],
    row: EncodedRow,
    hits: list[Hit],
    opens: list[int],
) -> None:
    """Hold a run a stream window ends inside while the whole text may still mask it.

    Past :data:`TEXT_HOLD_MAX` the run is withheld instead: one hit to the window's end,
    which the stream replaces and then drops the rest of the run.
    """
    if len(run) <= HOLD_MAX:
        opens.append(start)
    elif may_mask(run):
        if len(run) <= TEXT_HOLD_MAX:
            opens.append(start)
        else:
            end = start + len(run)
            hits.append(
                Hit(start, end, row.id, row.tier, "encoded", "fixed_format", tail=TAIL_ENCRUN)
            )


def _runs(text: str, split: bytes, min_length: int) -> Iterator[tuple[int, str]]:
    """Every run of at least *min_length* characters *split* keeps, with its start.

    One byte per character, so a byte offset is a character offset; a non-Latin-1
    character is written as ``?``, which no alphabet here holds. Text outside ASCII
    blanks almost every other byte, so a Python step per piece between blanks costs
    more than the scan: ``bytes.split()`` drops the empty pieces and C
    iterators the short ones, and only a long run is placed, with ``find``."""
    kept = text.encode("latin-1", "replace").translate(split)
    pieces = kept.split()
    pos = 0
    for run in compress(pieces, map(ge, map(len, pieces), repeat(min_length))):
        # Every piece between ``pos`` and this run is shorter than it, and a match holds
        # no blank, so its first match from ``pos`` is where it starts.
        pos = kept.find(run, pos)
        yield pos, text[pos : pos + len(run)]
        pos += len(run)


#: ``(starts, end, lines, open)``: where each line of a wrapped block starts, where the
#: block ends, its lines, and whether a stream window ends inside it.
Block = tuple[list[int], int, list[str], bool]


def _ends_line(text: str, at: int, quantum: int) -> bool:
    """Whether a line ends at *at*: nothing but its padding (base64 alone, at most two
    ``=``) stands before a line break or the text's end. ``step=compile`` ends none."""
    stop = at
    while quantum == 4 and stop - at < 2 and text.startswith("=", stop):
        stop += 1
    return stop == len(text) or text[stop] in "\r\n"


def _joins(text: str, chain: list[tuple[int, str]], start: int, run: str, quantum: int) -> bool:
    """Whether *run*, at *start*, is the next line of *chain*: one line break after a
    full-width line, and no wider than it; a narrower one is a whole line (not ``Word:``)."""
    last_start, last = chain[-1]
    end = last_start + len(last)
    return (
        len(last) == len(chain[0][1]) >= len(run)
        and start - end <= 2
        and text[end:start] in _LINE_BREAKS
        and (len(run) == len(last) or _ends_line(text, start + len(run), quantum))
    )


def _blocks(text: str, split: bytes, alphabet: str, quantum: int, final: bool) -> Iterator[Block]:
    """Each block of wrapped lines in *text*, in text order.

    A block is two or more runs (:func:`_runs`, :data:`_WRAP_MIN` to :data:`_WRAP_MAX`
    long), one line break apart, all of one width, a whole number of *quantum*
    characters, and at most one shorter last line, which may be shorter than
    :data:`_WRAP_MIN`. A shorter last line also starts a block of its own when the
    next line joins it: it may be the first line of an encoding printed under a wider
    line (a divider, a path), so two blocks can share one line. ``open`` (never with
    *final*) when the block ends at the text's end or at a line break there, so the
    next line may still join it; an open block may be one line.
    """
    chain: list[tuple[int, str]] = []
    for start, run in _runs(text, split, _WRAP_MIN):
        if len(run) > _WRAP_MAX:
            # Wider than any wrap: a run of its own, read by the run pass.
            if chain:
                yield from _block(text, chain, alphabet, quantum, final)
            chain = []
            continue
        if chain and not _joins(text, chain, start, run, quantum):
            yield from _block(text, chain, alphabet, quantum, final)
            short = len(chain) > 1 and len(chain[-1][1]) < len(chain[0][1])
            if short and not _joins(text, chain[-1:], start, run, quantum):
                # It may still start a block with a last line too short to be a run.
                yield from _block(text, chain[-1:], alphabet, quantum, final)
                short = False
            chain = chain[-1:] if short else []
        chain.append((start, run))
    if chain:
        yield from _block(text, chain, alphabet, quantum, final)
        if len(chain) > 1 and len(chain[-1][1]) < len(chain[0][1]):
            yield from _block(text, chain[-1:], alphabet, quantum, final)


def _block(
    text: str, chain: list[tuple[int, str]], alphabet: str, quantum: int, final: bool
) -> Iterator[Block]:
    """The block *chain* (:func:`_blocks`) makes, once a last line too short to be a run
    is added to it, if it makes one."""
    n = len(text)
    width = len(chain[0][1])
    if width % quantum:
        return
    starts = [start for start, _ in chain]
    lines = [run for _, run in chain]
    end = starts[-1] + len(lines[-1])
    if len(lines[-1]) == width:
        brk = 2 if text.startswith("\r\n", end) else 1 if text.startswith("\n", end) else 0
        stop = run_end(text, end + brk, alphabet, _WRAP_MIN) if brk else end
        # The last line is a whole line: what follows it pads it and ends the line.
        if end + brk < stop < end + brk + _WRAP_MIN and _ends_line(text, stop, quantum):
            starts.append(end + brk)
            lines.append(text[end + brk : stop])
            end = stop
    is_open = not final and n - end <= 2 and text[end:] in ("", "\r", *_LINE_BREAKS)
    if len(lines) > 1 or is_open:
        yield starts, end, lines, is_open


def _own_last_line(last: str, pad: bool) -> bool:
    """Whether a block's shorter last line can end its encoding. An encoder writes whole
    bytes and leaves the unused bits of a last partial quantum zero; a word under the
    block (``OK``, an exit status) mostly does not. Only its shape is read, never what it
    decodes to: a line that can end the encoding is the block's own, so a hit leaves out
    no part of an encoding, and a four-character word under a block is masked with it."""
    spare = len(last) % (4 if pad else 2)
    if spare < 2:
        return spare == 0
    at = _ALPHABET.index(last[-1])
    return not (at - 2 * (at > 63)) & (15 if spare == 2 else 3)


def _read_blocks(
    text: str,
    blocks: list[Block],
    may_mask: Callable[[str], bool],
    decode: Callable[[str], str | None],
    pad: bool,
    reads: tuple[EncodedRow, bool, int, Reader, int],
    hits: list[Hit],
    opens: list[int],
    budget: int,
) -> int:
    """Read each wrapped block as one run; returns the decode budget left.

    *may_mask* tells a text head, *decode* decodes joined lines, and *pad* takes up to
    two ``=`` after a block. *reads* is ``(row, final, depth, holds_secret, origin)``.

    A block whose first line is not text is skipped, as a run is. It is decoded with its
    shorter last line and, when that holds no Secret, read again without it (its last
    :data:`_RETRY_MAX` characters, or all of it when the line broke the decode): the line
    may be a word under the block (an exit status). Blocks are read in text order. A stream holds the block from that first line while it
    may grow, and then until it lies :data:`_SETTLE` characters back, so its own cut
    commits the block whole or not at all; past :data:`TEXT_HOLD_MAX` the block is
    withheld, and so is the rest of it in each later window (*origin* is the commit point).
    """
    # shortcut: once a withheld block runs on through a line that is not text and that line
    # is in the window's look-behind, the rest of the block streams as written; give the
    # stream a block drop mode if text encoded with binary lines in it shows up.
    row, final, depth, holds_secret, origin = reads
    n = len(text)
    # Where the hold of the block that ends in a line starts, by that line's start.
    held_from: dict[int, int] = {}

    def hit(start: int, stop: int, tail: str = "") -> None:
        hits.append(Hit(start, stop, row.id, row.tier, "encoded", "fixed_format", tail=tail))

    def block_end() -> int:
        """Where a hit on the block ends: before a shorter last line that is a word
        printed under the block, not the end of its encoding (:func:`_own_last_line`)."""
        if len(lines) < 2 or len(lines[-1]) == width or _own_last_line(lines[-1], pad):
            return stop
        return starts[-2] + width

    def withhold(first: int) -> None:
        """Withhold the block from its line *first* on. A block that may still grow is
        withheld to the end of its last full line that ends :data:`_SETTLE` characters
        back, and held from there: the stream commits that much, drops nothing it has not
        read, and decides the line under the block (a word, a prompt) once it ends."""
        at = starts[first]
        if not is_open:
            if block_end() > at:
                hit(at, block_end())
            return
        line_ends = (s + len(x) for s, x in zip(starts[first:], lines[first:]) if len(x) == width)
        done = max((e for e in line_ends if e <= n - _SETTLE), default=-1)
        if done > at:
            hit(at, done)
            # Held from past the line break: a cut right at a hit's end is not taken.
            done += 2 if text.startswith("\r\n", done) else 1
        opens.append(max(at, done))

    for starts, end, lines, is_open in blocks:
        width = len(lines[0])
        if len(lines) > 1 and not may_mask(lines[0]):
            # Lines above a block that are not text (a divider, digests) are no part of it:
            # it is read from its first text line that the next full line, if any, follows
            # as text. One text line alone in binary (a URL in a certificate) starts none.
            full = len(lines) - (len(lines[-1]) < width)
            texts = [may_mask(x) for x in lines[:full]]
            k = next((k for k in range(1, full) if texts[k] and texts[k + 1 : k + 2] != [False]), 0)
            starts, lines = starts[k:], lines[k:]
        stop = end
        while pad and stop < n and stop - end < 2 and text[stop] == "=":
            stop += 1
        if stop < origin or (stop == origin and not is_open):
            continue
        if starts[0] < origin:
            # Lines of the block are committed. A stream that withheld the block dropped
            # its text to the end of a line, so the commit point is where a full text line
            # ends, and the rest is withheld. Any other block a commit point lies in was
            # committed as written (not text, so not held), as the whole text keeps it.
            k = sum(1 for at in starts if at < origin)
            # The production stream's drop also takes a CR, a control code to its readers.
            # The commit point may also be past the line break, where the next line starts.
            line_end = starts[k - 1] + len(lines[k - 1])
            gap = text[line_end:origin] if 0 <= origin - line_end <= 2 else None
            at_end = gap in ("", "\r", *_LINE_BREAKS)
            # Every line the window still shows is text, as a withheld block's lines are.
            texty = all(len(x) == width and may_mask(x) for x in lines[:k])
            if at_end and texty:
                # From the next line: the line break at the commit point stays as written.
                if k < len(starts):
                    withhold(k)
                elif is_open:
                    opens.append(origin)

            continue
        if len(lines[0]) < width or not may_mask(lines[0]):
            continue  # not text (a certificate, an image): as for a run
        start = starts[0]
        if is_open and n - start > TEXT_HOLD_MAX:
            withhold(0)  # as a run past its hold bound is
            continue
        # A decided block is held from its start while that stays within what a stream
        # holds. A longer one is not held: a stream that commits it in part may then read
        # its rest as a withheld block's and mask it, which only masks more. A block
        # whose first line is the last line of the block above is held from that one's
        # hold, so no commit ends at a line of a block read clean.
        hold = held_from.get(start, start)
        if n - hold > TEXT_HOLD_MAX:
            hold = start if n - start <= TEXT_HOLD_MAX else -1
        held_from[starts[-1]] = hold
        if is_open:
            opens.append(hold)
            continue
        if len(lines) < 2:
            continue
        full = len(lines) - (len(lines[-1]) < width)
        if sum(map(len, lines)) > budget:
            hit(start, stop)  # text the decodes left cannot read: withheld, as a run is
            continue
        joined = "".join(lines)
        budget -= len(joined)
        decoded = decode(joined) if len(joined) >= row.min_length else None
        if decoded is not None and holds_secret(decoded, depth + 1):
            hit(start, block_end())
            continue
        if 2 <= full < len(lines):
            # Without the shorter last line: whole when that line broke the decode, else
            # only the end of the block, which is all a word under it can change.
            first = 0 if decoded is None else max(0, full - _RETRY_MAX // width)
            joined = "".join(lines[first:full])
            if len(joined) > budget:
                hit(start, stop)
                continue
            budget -= len(joined)
            decoded = decode(joined) if len(joined) >= row.min_length else None
            if decoded is not None and holds_secret(decoded, depth + 1):
                hit(start, starts[full - 1] + width)
                continue
        if not final and n - stop < _SETTLE and hold >= 0:
            opens.append(hold)
    return budget


def detect_encoded(
    text: str,
    rows: tuple[EncodedRow, ...],
    final: bool,
    depth: int,
    holds_secret: Reader,
    origin: int = 0,
) -> tuple[list[Hit], list[int]]:
    """``(hits, opens)``; *holds_secret(decoded, depth)* reads a decode with the table.

    *origin* is where a stream window's text not committed yet starts (0 for a whole text).
    """
    if not rows or depth >= MAX_DEPTH:
        return [], []
    row = rows[0]
    hits: list[Hit] = []
    opens: list[int] = []
    budget = DECODE_BUDGET
    n = len(text)
    for start, run in _runs(text, _SPLIT, row.min_length):
        end = start + len(run)
        if end == n and not final:
            _hold(start, run, _text_head, row, hits, opens)
            continue
        if not _text_head(run):
            continue  # not text (an image, a digest): nothing a credential could be in
        # The run's ``=`` padding goes with a hit on it (at most two).
        stop = end
        while stop < n and stop - end < 2 and text[stop] == "=":
            stop += 1
        if budget <= 0:
            # Text no decode is left to read: withheld, never passed as clean.
            hits.append(Hit(start, stop, row.id, row.tier, "encoded", "fixed_format"))
            continue
        budget -= len(run)
        decoded = _decoded(run)
        if decoded is not None and holds_secret(decoded, depth + 1):
            hits.append(Hit(start, stop, row.id, row.tier, "encoded", "fixed_format"))
    # Wrapped blocks spend budgets of their own, one for each encoding, so a run is read
    # as far as it was and a block of one encoding takes no decode from the other's.
    wrapped = "\n" in text or (not final and text.endswith("\r"))
    reads = (row, final, depth, holds_secret, origin)
    if wrapped:
        blocks = list(_blocks(text, _SPLIT, _ALPHABET, 4, final))
        _read_blocks(text, blocks, _text_head, _decoded, True, reads, hits, opens, DECODE_BUDGET)
    # Hex digits are base64 characters too, but a hex run reads as base64 noise: its own read.
    for start, run in _runs(text, _HEX_SPLIT, row.min_length):
        end = start + len(run)
        if end == n and not final:
            _hold(start, run, _hex_text_head, row, hits, opens)
            continue
        if not _hex_text_head(run):
            continue
        if budget <= 0:
            hits.append(Hit(start, end, row.id, row.tier, "encoded", "fixed_format"))
            continue
        budget -= len(run)
        decoded = _hex_decoded(run)
        if decoded is not None and holds_secret(decoded, depth + 1):
            hits.append(Hit(start, end, row.id, row.tier, "encoded", "fixed_format"))
    if wrapped:
        blocks = list(_blocks(text, _HEX_SPLIT, "0123456789abcdefABCDEF", 2, final))
        _read_blocks(
            text, blocks, _hex_text_head, _hex_decoded, False, reads, hits, opens, DECODE_BUDGET
        )
    if "%" not in text:
        return hits, opens
    for start, run in _runs(text, _PERCENT_SPLIT, row.min_length):
        if "%" not in run:
            continue
        end = start + len(run)
        if start < origin < end:
            # A stream committed the head of this run while it held no escape (a run
            # with one is held). The whole text decodes that head with the escapes
            # after it, so the rest of the run is withheld rather than committed.
            if "%" in text[origin:end] and _percent_may_decode(run):
                tail = TAIL_ENCRUN if end == n and not final else ""
                hits.append(
                    Hit(origin, end, row.id, row.tier, "encoded", "fixed_format", tail=tail)
                )
            continue
        if end == n and not final:
            _hold(start, run, _percent_may_decode, row, hits, opens)
            continue
        decoded = _percent_decoded(run)
        if decoded is None:
            continue
        if budget <= 0:
            hits.append(Hit(start, end, row.id, row.tier, "encoded", "fixed_format"))
            continue
        budget -= len(run)
        if holds_secret(decoded, depth + 1):
            hits.append(Hit(start, end, row.id, row.tier, "encoded", "fixed_format"))
    return hits, opens
