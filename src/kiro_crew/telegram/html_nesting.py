"""Nest the tags of Telegram HTML whose elements cross.

Telegram's HTML parser accepts overlapping formatting only when one element sits
wholly inside the other, and it refuses the whole message when two tags cross. The
renderer's markdown translation can write crossed tags, so :func:`nest_tags` is its
last step.
"""

from __future__ import annotations

import re

#: A tag the translation writes; every other ``<`` in its output is escaped. A quoted
#: attribute is read whole, because a url's code span leaves ``<code>`` in an ``href``.
_TAG_RE = re.compile(r'<(/?)([a-z]+)(?:"[^"]*"|[^">])*>')

#: The tags an element may be split at where it crosses another. A link, quote or code
#: element stays whole: split, it would show as two links or two quote bars, and every
#: copy of a link's start tag repeats its url.
_SPLITTABLE = frozenset({"b", "i"})


def nest_tags(html_text: str) -> str:
    """*html_text* with its tags nested, the only overlap Telegram's parser accepts.

    Where two elements cross, the link, quote or code element stays whole, else the
    one that ends later; the other closes where the crossing starts and opens again
    inside it. A start tag is written just before the text it formats, so a split
    never makes an empty element. Every character keeps the formatting it had, and
    input whose tags already nest comes back unchanged.
    """
    tokens: list[str | re.Match[str]] = []
    pos = 0
    for match in _TAG_RE.finditer(html_text):
        tokens += [html_text[pos : match.start()], match]
        pos = match.end()
    tokens.append(html_text[pos:])

    # Where each element ends: its end tag, paired by name innermost first, as the
    # parser pairs them.
    ends: dict[int, int] = {}
    unclosed: dict[str, list[int]] = {}
    for i, token in enumerate(tokens):
        if isinstance(token, str):
            continue
        closing, name = token.group(1), token.group(2)
        if not closing:
            unclosed.setdefault(name, []).append(i)
        elif unclosed.get(name):
            ends[unclosed[name].pop()] = i

    out: list[str] = []
    shown: list[tuple[int, str, str]] = []  # open in the output, outermost first
    waiting: list[tuple[int, str, str]] = []  # open in the input, written before more text
    written: set[int] = set()  # the elements written at least once, by where they end

    def write_waiting() -> None:
        for element in sorted(waiting, reverse=True):  # the one ending later goes outside
            out.append(element[2])
            shown.append(element)
            written.add(element[0])
        waiting.clear()

    def close_from(depth: int) -> None:
        out.extend(f"</{name}>" for _, name, _ in reversed(shown[depth:]))
        waiting.extend(shown[depth:])
        del shown[depth:]

    for i, token in enumerate(tokens):
        if isinstance(token, str):
            if token:
                write_waiting()
                out.append(token)
            continue
        if not token.group(1):
            end = ends.get(i, len(tokens) + i)  # a start tag never closed ends after the text
            # Every bold or italic open on top that ends inside the new element closes
            # first, with all above it, even below one that ends later: left open, its
            # end tag would close the new element early and split it.
            depth = run = len(shown)
            while run and shown[run - 1][1] in _SPLITTABLE:
                run -= 1
                if shown[run][0] < end:
                    depth = run
            close_from(depth)
            waiting.append((end, token.group(2), token.group(0)))
            continue
        element = next((e for e in waiting if e[0] == i), None)
        if element is not None:
            waiting.remove(element)
            if element[0] not in written:  # an empty element is written where it stood
                write_waiting()
                out += [element[2], token.group(0)]
            continue
        at = next((d for d, e in enumerate(shown) if e[0] == i), None)
        if at is None:
            out.append(token.group(0))  # an end tag with no start tag is left as it is
            continue
        close_from(at + 1)
        shown.pop()
        out.append(token.group(0))
    return "".join(out)
