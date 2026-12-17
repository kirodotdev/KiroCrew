"""A bot's text as Slack Block Kit ``markdown`` blocks.

A ``markdown`` block renders standard Markdown, tables included, where a plain
``text`` field is Slack's own mrkdwn (no tables, no headings, ``*bold*``). Slack caps
all ``markdown`` blocks of one payload at 12,000 characters together, so a longer
text is cut into several posts between paragraphs, code fences and tables (see
:func:`split`), each carrying the same part as its ``text`` fallback, which
notifications, search and clients without blocks read.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

#: Slack's cap on the summed ``text`` of every ``markdown`` block in one payload.
MARKDOWN_MAX = 12_000
FORMAT_MARKDOWN = "markdown"
FORMAT_MRKDWN = "mrkdwn"
FORMATS = (FORMAT_MARKDOWN, FORMAT_MRKDWN)
#: Errors Slack gives a block it will not take; the post is then sent as text.
BLOCK_REFUSALS = frozenset({"invalid_blocks", "invalid_blocks_format"})

# A Slack ``<...>`` token: a ``<url|label>`` link, an autolink, a mention or a
# channel. The block renders each as Slack does, so the text goes in unchanged.
_SLACK_TOKEN = re.compile(r"<[^<>\s][^<>\n]*>")
# A Markdown ``[label](url)`` link and a heading line, for the mrkdwn fallback.
# A bare destination may hold one level of balanced parentheses, as in
# ``Draft_(2026).pdf``.
_MD_LINK = re.compile(
    r"\[((?:\\.|[^\]\\\n])+)\]"
    r"\((?:<((?:https?|mailto):[^<>\s]+)>|((?:https?|mailto):(?:[^()\s]|\([^()\s]*\))+))\)"
)
_HEADING = re.compile(r"#{1,6}[ \t]+(.+)")
# A bare URL, held out of the fallback's emphasis rewrite like a link.
# It stops before a ``**`` or ``~~`` that ends a word (the close of emphasis around
# it); one inside the URL, as in ``src/**/x``, stays part of it.
_BARE_URL = re.compile(r"(?:https?|mailto):(?:(?!(?:\*\*|~~)(?:[\s.,;:!?)]|$))[^\s<>])+")
# What the fallback keeps whole: a Markdown link (converted), a Slack token, a URL.
_TOKEN = re.compile(f"(?P<md>{_MD_LINK.pattern})|{_SLACK_TOKEN.pattern}|{_BARE_URL.pattern}")


def check_format(fmt: str) -> str:
    if fmt not in FORMATS:
        raise ValueError(f"format must be one of {', '.join(FORMATS)}")
    return fmt


def _run(text: str, i: int, char: str) -> int:
    """The length of the run of *char* starting at *i*."""
    j = i
    while j < len(text) and text[j] == char:
        j += 1
    return j - i


def _closes(line: str, marker: str) -> bool:
    """Whether *line* closes a fence opened by *marker*: a run of at least as many of
    the same character, then only spaces or tabs."""
    t = line.lstrip(" ")
    if len(line) - len(t) > 3:
        return False  # four spaces of indent make it code, not a fence line
    width = _run(t, 0, marker[0])
    return width >= len(marker) and not t[width:].strip(" \t\r\n")


def _code_spans(text: str) -> list[tuple[int, int]]:
    """``(start, end)`` of every fenced block and inline code span in *text*.

    A fence opens on a line that starts (after spaces or tabs) with three or more
    backticks or tildes and closes on the first later line that starts with at least
    as many of the same character, or at the end; ``_units`` reads fences the same
    way. An inline span opens on a run of backticks and closes on the next run of
    exactly that length; a run with no such closer is literal.
    """
    spans: list[tuple[int, int]] = []
    i, n = 0, len(text)
    while i < n:
        if i == 0 or text[i - 1] == "\n":
            j = i
            while j < n and text[j] == " " and j - i < 3:
                j += 1
            if j < n and text[j] in "`~" and _run(text, j, text[j]) >= 3:
                marker = text[j] * _run(text, j, text[j])
                end = text.find("\n", j)
                while end != -1:
                    line_end = text.find("\n", end + 1)
                    line = text[end + 1 : n if line_end == -1 else line_end + 1]
                    if _closes(line, marker):
                        end = n if line_end == -1 else line_end + 1
                        break
                    end = line_end
                spans.append((i, n if end == -1 else end))
                i = spans[-1][1]
                continue
        if text[i] == "`":
            width = _run(text, i, "`")
            k = text.find("`", i + width)
            while k != -1 and _run(text, k, "`") != width:
                k = text.find("`", k + _run(text, k, "`"))
            if k != -1:
                spans.append((i, k + width))
                i = k + width
                continue
            i += width
            continue
        i += 1
    return spans


def _outside_code(text: str, prose: Callable[[str], str]) -> str:
    """*text* with *prose* applied to every span outside code."""
    out: list[str] = []
    last = 0
    for start, end in _code_spans(text):
        out.append(prose(text[last:start]))
        out.append(text[start:end])
        last = end
    out.append(prose(text[last:]))
    return "".join(out)


#: A ``**`` or ``~~`` pair that is emphasis: it opens before a non-space and not after
#: a word, and closes after a non-space and not before a word, so ``2**10`` stays.
_PAIRS = {
    marker: re.compile(
        rf"(?<![\w{re.escape(marker[0])}]){re.escape(marker)}(?=\S)"
        rf".+?(?<=\S){re.escape(marker)}(?![\w{re.escape(marker[0])}])"
    )
    for marker in ("**", "~~")
}


def _slack_escape(text: str) -> str:
    """*text* as it must appear inside a Slack ``<url|label>``: ``&``, ``<``, ``>``."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _mrkdwn_line(line: str) -> str:
    """One line of prose as mrkdwn: emphasis pairs rewritten, tokens kept whole."""
    heading = _HEADING.fullmatch(line)
    start = heading.start(1) if heading else 0
    body = line[start:]
    tokens = list(_TOKEN.finditer(body))
    # Pairs are found on a copy where each token reads as one word, so a pair may
    # wrap a link (``**[a](u)**``) but never starts or ends inside one.
    shadow = _TOKEN.sub(lambda m: "x" * len(m.group(0)), body)
    swap: dict[int, str] = {}
    for marker, pair in _PAIRS.items():
        for m in pair.finditer(shadow):
            # A heading is one bold line: its own bold markers go.
            new = "" if heading and marker == "**" else marker[0]
            swap[m.start()] = swap[m.end() - 2] = new
    out: list[str] = []
    i, k = 0, 0
    while i < len(body):
        if k < len(tokens) and tokens[k].start() == i:
            link = _MD_LINK.fullmatch(tokens[k].group("md") or "")
            if link:
                label = re.sub(r"\\([\[\]])", r"\1", link.group(1))
                out.append("<{}|{}>".format(link.group(2) or link.group(3), _slack_escape(label)))
            else:
                out.append(tokens[k].group(0))
            i = tokens[k].end()
            k += 1
        elif i in swap:
            out.append(swap[i])
            i += 2
        else:
            out.append(body[i])
            i += 1
    joined = "".join(out)
    return f"*{joined}*" if heading else joined


def _mrkdwn_prose(span: str) -> str:
    # Each line on its own: tokens and headings never cross a line.
    return "\n".join(_mrkdwn_line(line) for line in span.split("\n"))


def to_mrkdwn(md: str) -> str:
    """The mrkdwn reading of Markdown *md*, for the ``text`` fallback.

    Notifications and clients without blocks show ``text`` as mrkdwn, so Markdown
    links become ``<url|label>`` (Slack's own ``<...>`` tokens stay as they are), ``**bold**`` and ``~~strike~~`` to ``*bold*`` and
    ``~strike~``, and a heading to a bold line. Table rows stay one per line.
    """
    return _outside_code(md, _mrkdwn_prose)


#: A fence's opening line: three or more backticks or tildes, then an info string.
_FENCE = re.compile(r"^ {0,3}(```+|~~~+)")


def _is_row(line: str) -> bool:
    return line.lstrip().startswith("|")


def _units(text: str) -> list[tuple[str, str]]:
    """*text* as ``(kind, chunk)`` units a cut may fall between, in order.

    A kind is ``fence`` (a fenced code block, open to its closing fence or the end),
    ``table`` (consecutive lines that start with ``|``) or ``text`` (a paragraph).
    The blank lines after a unit belong to it, so the units join back to *text*.
    """
    lines = text.splitlines(keepends=True)
    units: list[tuple[str, str]] = []
    i = 0
    while i < len(lines):
        fence = _FENCE.match(lines[i])
        j = i + 1
        if fence:
            kind = "fence"
            while j < len(lines) and not _closes(lines[j], fence.group(1)):
                j += 1
            j = min(j + 1, len(lines))
        elif _is_row(lines[i]):
            kind = "table"
            while j < len(lines) and _is_row(lines[j]):
                j += 1
        else:
            kind = "text"
            while (
                j < len(lines)
                and lines[j].strip()
                and lines[i].strip()
                and not _FENCE.match(lines[j])
                and not _is_row(lines[j])
            ):
                j += 1
        while j < len(lines) and not lines[j].strip():
            j += 1
        units.append((kind, "".join(lines[i:j])))
        i = j
    return units


def _cut(text: str, limit: int) -> list[str]:
    """*text* cut into parts of at most *limit* characters, at a line break when one fits."""
    parts: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        cut = cut + 1 if cut >= 0 else limit
        parts.append(text[:cut])
        text = text[cut:]
    if text:
        parts.append(text)
    return parts


def _last_line(lines: list[str]) -> int:
    """The index of the last line of *lines* that is not blank, or -1."""
    k = len(lines) - 1
    while k >= 0 and not lines[k].strip():
        k -= 1
    return k


def _closed(fence: str) -> bool:
    """Whether fence unit *fence* ends with its closing line (blank lines after it aside)."""
    lines = fence.splitlines(keepends=True)
    last = _last_line(lines)
    marker = _FENCE.match(lines[0]).group(1)  # type: ignore[union-attr]
    return last > 0 and _closes(lines[last], marker)


def _refence(fence: str, limit: int) -> list[str]:
    """A fenced block too long for one part, as several blocks each closed and reopened.

    ``[]`` when it cannot be re-fenced: a code line longer than a part, an opening
    line that eats half the cap, or no body. ``split`` then sends it as cut text.
    """
    opener, _, body = fence.partition("\n")
    marker = _FENCE.match(opener).group(1)  # type: ignore[union-attr]
    opener += "\n"
    closer = marker + "\n"
    lines = body.splitlines(keepends=True)
    last = _last_line(lines)
    if last >= 0 and _closes(lines[last], marker):
        lines = lines[:last]  # the closing line and the blank lines after it
    budget = limit - len(opener) - len(closer) - 1
    if budget < limit // 2:
        # An opener that eats half the cap would be repeated into a flood of posts.
        return []
    inner = "".join(lines)
    if any(len(line) > budget for line in lines):
        # A code line longer than a part would be cut, and re-fencing the cut adds a
        # newline the code does not have; the fence goes out as plain cut text.
        return []
    pieces = [
        opener + piece + ("" if piece.endswith("\n") else "\n") + closer
        for piece in _cut(inner, budget)
    ]
    # A fence with no body (its opening line alone past the cap) is cut as plain text.
    return pieces


def split(text: str, limit: int = MARKDOWN_MAX) -> list[tuple[str, bool]]:
    """*text* as ``(part, as_block)`` posts of at most *limit* characters each.

    A cut falls between paragraphs, code fences and tables, never inside one. A
    single unit past *limit* is cut on its own: a fence into several fences, a
    paragraph at line breaks, and a table at row breaks into posts sent as text
    (``as_block`` false), since a table cut in two has no header in its second half.
    """
    parts: list[tuple[str, bool]] = []
    current = ""
    for kind, unit in _units(text):
        if len(current) + len(unit) <= limit:
            current += unit
            continue
        if current.strip():
            parts.append((current, True))
        current = ""
        if len(unit) <= limit:
            current = unit
            continue
        # From here the unit is a post or posts of its own: no blank lines after it,
        # except in a fence left open, where they are code.
        if kind != "fence" or _closed(unit):
            unit = unit.rstrip("\n") + ("\n" if unit.endswith("\n") else "")
        if len(unit) <= limit:
            parts.append((unit, True))
        elif kind == "fence":
            fenced = _refence(unit, limit)
            # [] means it cannot be re-fenced: plain text, cut, nothing added.
            parts.extend((p, True) for p in fenced)
            parts.extend((p, False) for p in ([] if fenced else _cut(unit, limit)))
        else:
            # A tail of only line breaks would post an empty message; in a fence
            # (above) such a tail is code and stays.
            parts.extend((piece, kind != "table") for piece in _cut(unit, limit) if piece.strip())
    if current.strip() or not parts:
        parts.append((current, True))
    return parts


def bodies(text: str, fmt: str) -> list[dict[str, Any]]:
    """The ``chat.postMessage`` bodies, in order, that post *text* in *fmt*."""
    if check_format(fmt) == FORMAT_MRKDWN:
        return [{"text": text}]
    return [
        (
            {"text": to_mrkdwn(part), "blocks": [{"type": "markdown", "text": part}]}
            if as_block
            # A text-only part is a cut table or fence: sent exactly as cut, since
            # the prose rewrite would change code it can no longer see as code.
            else {"text": part}
        )
        for part, as_block in split(text)
    ]


def update_body(text: str, fmt: str) -> dict[str, Any]:
    """The ``chat.update`` body that rewrites a message as *text* in *fmt*.

    An edit is one message, so a text over the block cap is sent as mrkdwn text.
    A text-only edit sends ``blocks: []``, so the message's old blocks go; Slack drops
    them for a ``text`` with no ``blocks`` too, but the empty list says so.
    """
    if check_format(fmt) == FORMAT_MRKDWN:
        return {"text": text, "blocks": []}
    if len(text) > MARKDOWN_MAX:
        return {"text": to_mrkdwn(text), "blocks": []}
    return {"text": to_mrkdwn(text), "blocks": [{"type": "markdown", "text": text}]}
