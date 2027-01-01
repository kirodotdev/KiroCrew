"""Which parts of a long AT-SPI text a walk reads, and how they stand together.

A text can be a whole document, so a walk asks for ranges of it. The start is what a reply
shows. The rest is read for one thing, and lies past every ``text_limit``: a credential is
known by what stands around it, so the end is read for a private key that goes on in the
next element, and the lines before a selection for the label of what is selected.
"""

from __future__ import annotations

from kiro_crew.computer_use.types import MAX_TEXT_LIMIT

#: How far past the text limit a text is read, so that a credential lying across the limit
#: is known before the text is cut there.
READ_PAST_LIMIT = 4_096
#: The longest name kept: as far past the largest text limit as a text is read.
NAME_LIMIT = MAX_TEXT_LIMIT + READ_PAST_LIMIT
#: How much of the end of a longer text is read, and of what stands on each side of a
#: selection: more than the longest private key.
READ_END = 20_000
#: Stands where a part of a text was not read.
GAP = "\n…\n"
#: Characters blanked in names and text: controls, U+FFFC (the object placeholder
#: Chromium and WebKit put in a container's text for each child) and private-use code
#: points (icon fonts). Tab and newline are kept; the renderer collapses them.
_BLANKED = {
    point: " "
    for point in (*range(0x00, 0x09), *range(0x0B, 0x20), 0x7F, 0xFFFC, *range(0xE000, 0xF900))
}


def clean_text(text: str) -> str:
    """Blank control, placeholder and private-use characters in app-supplied text."""
    return text.translate(_BLANKED)


def both_ends(text: str, most: int) -> str:
    """The first *most* characters of *text*, and of a longer one its end as well."""
    return text if len(text) <= most + READ_END else f"{text[:most]}{GAP}{text[-READ_END:]}"


def name(answered: str | None) -> str:
    """What is kept of the name an app gave, ``None`` when it did not answer."""
    return both_ends(clean_text(answered or ""), NAME_LIMIT)


def ranges(count: int, text_limit: int) -> list[tuple[int, int]]:
    """The parts to read of a text of *count* characters, none of them past its length:
    LibreOffice answers an end past the text with an empty string, and an end of -1 would
    pull a whole document."""
    most = text_limit + READ_PAST_LIMIT
    if count <= most:
        return [(0, count)] if count else []
    return [(0, most), (max(most, count - READ_END), count)]


def joined(before: str, start: int, text: str, text_limit: int) -> str:
    """*before*, the text read so far, and *text*, which was read from *start*.

    Nothing without a start: the end of a text would pass for its beginning.
    """
    if not start or not before:
        return "" if start else text
    return f"{before}{'' if start == text_limit + READ_PAST_LIMIT else GAP}{text}"
