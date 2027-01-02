"""Find the wide-encoded text in a step of raw bytes, for the credential pass to read.

A side's bytes can hold text written in UTF-16 or UTF-32. Read as UTF-8 or as
Latin-1 its characters sit apart, the credential pass matches nothing, and the
view would serve a credential the pass masks once the text is decoded.
:func:`readings` gives each such decoding of a step, so the caller can put it
through the pass.

Which decodings to give is decided by what the pass itself reads, never by a
list of spellings:

* a run of four characters the pass reads as ASCII (:func:`read_as_ascii`), any
  of them after characters the pass drops one by one (:func:`read_past`), found
  by one byte search per codec; or
* a control code whose payload the pass drops whole (an escape or a C1 control
  starts every such code), where the step is decoded and the pass's own control
  readers (``security.redaction._CONTROL_READERS``) are asked whether what they
  leave holds such a run.

A step with neither gives no reading, so ordinary text and ordinary media pay
only the searches.
"""

from __future__ import annotations

import functools
import re
import unicodedata
from collections.abc import Iterable, Iterator

#: The wide codecs a side can be written in, with the bytes one code unit takes.
CODECS: tuple[tuple[str, int], ...] = (
    ("utf-16-le", 2),
    ("utf-16-be", 2),
    ("utf-32-le", 4),
    ("utf-32-be", 4),
)

#: The planes whose code points NFKC can fold onto ASCII (the BMP's full-width and
#: compatibility forms, plane 1's mathematical and enclosed letters).
_FOLDING_PLANES = range(0x20000)
#: The characters that start a control code of more than one character: the
#: escape and the C1 controls (``terminal_safe.TERMINAL_CODE_RE``).
_CODE_STARTS = (0x1B, *range(0x80, 0xA0))


@functools.lru_cache(maxsize=1)
def read_as_ascii() -> tuple[int, ...]:
    """The code points the credential pass can read as printable ASCII.

    Tab, line feed and carriage return; every code point whose NFKC form is
    printable ASCII (ASCII itself, the full-width forms, the no-break and
    ideographic spaces, the mathematical letters); and the letters the pass's
    own case fold maps onto ASCII (``charsets._ASCII_FOLDS``). A credential
    written in any of them is one the pass masks once decoded, so each starts
    or continues a run.
    """
    from kiro_crew.security.redaction_structured.charsets import _ASCII_FOLDS

    folded = {ord(c) for c in _ASCII_FOLDS}
    return tuple(
        cp
        for cp in _FOLDING_PLANES
        if not 0xD800 <= cp <= 0xDFFF
        and (cp in (9, 10, 13) or cp in folded or _folds_to_printable_ascii(chr(cp)))
    )


def _folds_to_printable_ascii(char: str) -> bool:
    folded = unicodedata.normalize("NFKC", char)
    return bool(folded) and all(0x20 <= ord(c) < 0x7F for c in folded)


@functools.lru_cache(maxsize=1)
def read_past() -> tuple[int, ...]:
    """The code points the credential pass can drop from between two characters.

    Every control (``Cc``: C0, DEL, C1) and format character (``Cf``) and every
    default-ignorable code point (``default_ignorable``), less the three
    whitespace controls :func:`read_as_ascii` holds.
    """
    from kiro_crew.default_ignorable import DEFAULT_IGNORABLE

    dropped = {
        cp
        for cp in range(0x110000)
        if not 0xD800 <= cp <= 0xDFFF and unicodedata.category(chr(cp)) in ("Cc", "Cf")
    }
    dropped.update(cp for cp in DEFAULT_IGNORABLE if cp <= 0x10FFFF)
    return tuple(sorted(dropped - {9, 10, 13}))


def _encoded_class(codec: str, code_points: Iterable[int]) -> bytes:
    """A byte pattern matching any of *code_points* written in *codec*.

    Encoded forms that differ only in the byte holding the code point's low
    eight bits share one alternative, with that byte as a class, so the pattern
    stays a few dozen alternatives for thousands of code points.
    """
    groups: dict[tuple[int, bytes, bytes], set[int]] = {}
    for cp in code_points:
        form = chr(cp).encode(codec)
        twin = chr(cp ^ 1).encode(codec) if len(chr(cp ^ 1).encode(codec)) == len(form) else form
        at = next((i for i, (a, b) in enumerate(zip(form, twin)) if a != b), len(form) - 1)
        groups.setdefault((at, form[:at], form[at + 1 :]), set()).add(form[at])
    parts = []
    for (_, head, tail), lows in sorted(groups.items()):
        cls = b"".join(re.escape(bytes([b])) for b in sorted(lows))
        parts.append(re.escape(head) + b"[" + cls + b"]" + re.escape(tail))
    return b"(?:" + b"|".join(parts) + b")"


def _first_unit_guard(codec: str, width: int, code_points: Iterable[int]) -> bytes:
    """A lookahead for the bytes the first code unit of any of *code_points* can hold.

    One class per byte of the unit: a position whose unit fails it cannot start
    a run, and the class test is far cheaper than the alternatives after it.
    """
    seen: list[set[int]] = [set() for _ in range(width)]
    for cp in code_points:
        for i, b in enumerate(chr(cp).encode(codec)[:width]):
            seen[i].add(b)
    classes = (b"[" + b"".join(re.escape(bytes([b])) for b in sorted(s)) + b"]" for s in seen)
    return b"(?=" + b"".join(classes) + b")"


def _char_class(code_points: Iterable[int]) -> str:
    """A regular-expression class of *code_points*, written as ranges."""
    ranges: list[list[int]] = []
    for cp in sorted(code_points):
        if ranges and cp == ranges[-1][1] + 1:
            ranges[-1][1] = cp
        else:
            ranges.append([cp, cp])
    return "[" + "".join(f"\\U{a:08x}-\\U{b:08x}" for a, b in ranges) + "]"


@functools.lru_cache(maxsize=1)
def _patterns() -> tuple[tuple[re.Pattern[bytes], re.Pattern[bytes], str, int], ...]:
    """Per codec: the run search and the code-start search, built on first use."""
    shown, past = read_as_ascii(), read_past()
    found = []
    for codec, width in CODECS:
        visible = _encoded_class(codec, shown)
        unseen = _encoded_class(codec, past)
        guard = _first_unit_guard(codec, width, shown)
        # Four characters fix an alignment: the match stops there, so a run as long as
        # the file costs no matching state per character.
        run = re.compile(guard + visible + b"(?:" + unseen + b"*+" + visible + b"){3}")
        # A lookahead, so a code start at every byte offset is seen.
        code = re.compile(b"(?=" + _encoded_class(codec, _CODE_STARTS) + b")")
        found.append((run, code, codec, width))
    return tuple(found)


@functools.lru_cache(maxsize=1)
def _text_run() -> re.Pattern[str]:
    """The run of :func:`_patterns`, for text already decoded."""
    visible, unseen = _char_class(read_as_ascii()), _char_class(read_past())
    return re.compile(visible + "(?:" + unseen + "*+" + visible + "){3}")


def left_by_a_control_reader(text: str) -> bool:
    """Whether what one of the pass's control readers leaves of *text* holds a run.

    The readers are the pass's own (a terminal, a renderer of the marked codes,
    a page): each drops whole control codes, payload included, so the text it
    leaves is the text the pass matches a credential in.
    """
    from kiro_crew.security.redaction import _CONTROL_READERS

    run = _text_run()
    return any(run.search(reader.sub("", text)) for reader in _CONTROL_READERS)


def _alignments(window: bytes) -> Iterator[tuple[str, int, int]]:
    """Each ``(codec, width, start)`` *window* is to be read at, *start* inside one code unit.

    An alignment is read when a run starts at it, or when a control code starts
    at it and a control reader leaves a run (:func:`left_by_a_control_reader`).
    """
    for run, code, codec, width in _patterns():
        seen: set[int] = set()
        for match in run.finditer(window):
            start = match.start() % width
            if start in seen:
                continue
            seen.add(start)
            yield codec, width, start
            if len(seen) == width:
                break
        for match in code.finditer(window):
            if len(seen) == width:
                break
            start = match.start() % width
            if start in seen:
                continue
            seen.add(start)
            if left_by_a_control_reader(window[start:].decode(codec, errors="replace")):
                yield codec, width, start


def readings(window: bytes) -> Iterator[str]:
    """*window* as the text of each wide encoding it may hold a credential in.

    One reading per codec and per alignment (:func:`_alignments`), read whole, so
    what sits between two runs (an invisible character inside a key's name) is
    read with them.
    """
    for codec, _width, start in _alignments(window):
        yield window[start:].decode(codec, errors="replace")


class Scan:
    """The wide readings of a side taken step by step, whole across a step edge.

    Each step is searched and read joined to the step before it, so wide text
    that lies across an edge is found and read whole wherever its characters
    fall, a discovery run the edge splits included, up to one step in length:
    the bound a scan step's carry gives characters. A byte carry cannot do this
    for wide text, where the bytes of an invisible character (``0b 20`` for
    U+200B in UTF-16) are bytes that end a run of characters.
    """

    def __init__(self) -> None:
        self._held = b""

    def step(self, block: bytes) -> Iterator[str]:
        """The readings of *block*, the next bytes of the side, joined to the step before it."""
        both = self._held + block
        self._held = block
        return readings(both)
