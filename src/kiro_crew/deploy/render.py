"""deploy-web render — turn an artifact into a standalone, web-ready index.html.

Artifacts aren't all web-ready:
  - widget   → the inner ``<mcwidget>`` HTML needs a self-contained shell with
               a FIXED light/default theme inlined (no dashboard to inherit from).
  - markdown → render to HTML with a minimal built-in stylesheet.
  - html     → already a full doc; pass through (wrap only if it has no <html>).

v1 ships a single fixed light theme — no picker/parity. Widgets that rely on
runtime dashboard APIs won't work standalone (documented limitation).
"""
from __future__ import annotations

import html as _html
import re

from kiro_crew.constants import md_link_destination
from kiro_crew.messaging.tables import (
    _is_markdown_block_starter,
    _is_row_candidate,
    _is_separator_row,
    _row_cells,
    _trim_outer,
)

# Fixed light theme — supplies the same theme CSS vars the dashboard iframe
# normally injects, so widgets that reference var(--bg)/var(--text)/etc. render.
_THEME_CSS = """
:root{--bg:#ffffff;--text:#1a1b26;--muted:#6b7280;--border:#e5e7eb;--card:#f9fafb;--accent:#7c3aed;}
*{box-sizing:border-box}
body{margin:0;padding:24px;background:var(--bg);color:var(--text);
font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;line-height:1.55;}
a{color:var(--accent)}
pre,code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
pre{background:var(--card);border:1px solid var(--border);border-radius:6px;padding:12px;overflow:auto}
code{background:var(--card);padding:1px 4px;border-radius:4px}
table{border-collapse:collapse}th,td{border:1px solid var(--border);padding:6px 10px}
img{max-width:100%}
""".strip()

_SHELL = (
    "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
    "<meta charset=\"utf-8\">\n"
    "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
    "<title>{title}</title>\n<style>\n{css}\n</style>\n</head>\n<body>\n{body}\n</body>\n</html>\n"
)

#: The empty cells a published page adds to short pipe-table rows before a table stops.
_MAX_PADDED_CELLS = 0x10000

_THEMATIC_BREAK_RE = re.compile(r"(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,}")

_HTML_DOC_RE = re.compile(r"<html[\s>]", re.IGNORECASE)

#: An ``http(s)`` Markdown link. Its URL holds no whitespace, and a parenthesis
#: only as a balanced pair; see :func:`kiro_crew.constants.md_link_destination`.
#: Its label stops at the next ``[``, so a run of ``[`` cannot rescan the line.
_LINK_DESTINATION_CHAR_CLASS = r"[^()\s]"
_LINK_RE = re.compile(
    rf"\[([^\[\]]+)\]\((https?://{md_link_destination(_LINK_DESTINATION_CHAR_CLASS)}+)\)"
)


def _wrap(body: str, title: str) -> str:
    return _SHELL.format(title=_html.escape(title or "Published with Kiro Crew"), css=_THEME_CSS, body=body)


def _render_markdown(md: str) -> str:
    """Minimal, dependency-free markdown → HTML (headings, code, bold/italic, bullet and
    numbered lists, pipe tables, paragraphs).

    Escapes HTML first (untrusted-by-default), then re-introduces a safe subset: every
    heading, list item, table cell and paragraph line goes through ``inline()``.
    """
    # inline() marks a code span as NUL<index>NUL; WORD JOINER (U+2060) stands in for NUL so
    # text cannot pose as one, and the scan still sees the text split where the NUL split it.
    md = md.replace("\x00", "\u2060")
    lines = md.splitlines()
    out: list[list[str]] = []  # the output lines, each a list of fragments
    in_code = False
    in_list = False
    list_tag = "ul"  # the open list's tag while in_list: ul for -/* items, ol for 1. items
    # True while out[-1] holds a paragraph, pipe table or numbered list of the current run
    # of non-blank lines. Those blocks share one output line because the content scan reads
    # a 40-character value's AWS context ("AWS secret key:") on the value's own line only.
    joined = False
    padded_cells = 0
    steps_bullets = False  # the open bullet list interrupted a numbered list
    para: list[str] = []

    def emit(s: str) -> None:
        nonlocal joined
        if joined and out:
            out[-1].append(s)
        else:
            out.append([s])
        joined = True

    def flush_para() -> None:
        if para:
            emit("<p>" + " ".join(para) + "</p>")
            para.clear()

    def close_list(glued: bool = False) -> None:
        # glued: a table or numbered list closes the list, so a bullet list's paragraph
        # line keeps its closing tag and the new block on it.
        nonlocal in_list, joined
        if in_list and (list_tag == "ol" or (glued and joined)):
            emit(f"</{list_tag}>")
        elif in_list:
            out.append(["</ul>"])
            joined = False
        in_list = False

    def inline(s: str) -> str:
        s = _html.escape(s)
        # Extract code spans into placeholders first so bold/italic/link
        # transforms below can't rewrite content inside <code> (e.g. `**x**`).
        placeholders: list[str] = []

        def _code_placeholder(m: "re.Match[str]") -> str:
            placeholders.append(f"<code>{m.group(1)}</code>")
            return f"\x00{len(placeholders) - 1}\x00"

        s = re.sub(r"`([^`]+)`", _code_placeholder, s)
        s = re.sub(r"\*\*(?!\s)([^*]+?)(?<!\s)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"(?<!\*)\*(?![\s*])([^*]+?)(?<!\s)\*(?!\*)", r"<em>\1</em>", s)
        s = _LINK_RE.sub(
            lambda m: f'<a href="{_html.escape(_html.unescape(m.group(2)))}">{m.group(1)}</a>', s
        )
        for i, ph in enumerate(placeholders):
            s = s.replace(f"\x00{i}\x00", ph)
        return s

    def cells(row: str) -> list[str]:
        # A pipe-table row's cells as GFM splits them: outer pipes optional, ``\\|`` (an odd
        # run of backslashes before the pipe) is a pipe inside a cell.
        split = _trim_outer(_row_cells(row.strip(), gfm_boundaries=True))
        return [c.strip().replace("\\|", "|") for c in split]

    def table_ends(line: str) -> bool:
        # A body row runs to a blank line or the start of another block (fence, heading,
        # list item, quote or thematic break), as GFM's does.
        content = line.strip()
        return (
            not content
            or content.startswith("```")
            or _is_markdown_block_starter(content)
            or _THEMATIC_BREAK_RE.fullmatch(content) is not None
        )

    def render_table(index: int) -> int:
        # A pipe line directly followed by a delimiter row of the same width (cells of
        # dashes, each with an optional alignment colon: accepted, not applied). A short
        # row is padded to the header's width and a long one keeps every cell, so no text
        # the content scan reads is dropped. A page pads at most _MAX_PADDED_CELLS empty
        # cells; a table stops at a row that would pass it, so the output stays linear.
        nonlocal padded_cells
        head = cells(lines[index])
        parts = ["<table><thead><tr>"]
        parts += [f"<th>{inline(c)}</th>" for c in head]
        parts.append("</tr></thead><tbody>")
        index += 2
        while index < len(lines) and not table_ends(lines[index]):
            row = cells(lines[index])
            padding = max(0, len(head) - len(row))
            if padded_cells + padding > _MAX_PADDED_CELLS:
                break
            padded_cells += padding
            row += [""] * padding
            parts.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in row) + "</tr>")
            index += 1
        parts.append("</tbody></table>")
        emit("".join(parts))
        return index

    def is_table_start(index: int) -> bool:
        if index + 1 >= len(lines) or not _is_row_candidate(lines[index]):
            return False
        delimiter = lines[index + 1]
        return _is_separator_row(delimiter) and len(cells(lines[index])) == len(cells(delimiter))

    index = 0
    while index < len(lines):
        raw = lines[index]
        if raw.strip().startswith("```"):
            index += 1
            flush_para()
            close_list()
            joined = False
            if not in_code:
                out.append(["<pre><code>"])
                in_code = True
            else:
                out.append(["</code></pre>"])
                in_code = False
            continue
        if in_code:
            index += 1
            out.append([_html.escape(raw)])
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", raw)
        if m:
            index += 1
            flush_para()
            close_list()
            joined = False
            level = len(m.group(1))
            out.append([f"<h{level}>{inline(m.group(2))}</h{level}>"])
            continue
        lm = re.match(r"^\s*[-*]\s+(.*)$", raw)
        om = None if lm else re.match(r"\s*([0-9]{1,9})[.)]\s+(.*)", raw)
        # As in CommonMark, a numbered item past 1 starts no list inside a paragraph or a
        # bullet item, so a wrapped line that begins "2024. " stays text. Bullets under a
        # numbered item are the exception: the next number goes back to the numbered list.
        in_bullets = in_list and list_tag == "ul" and not steps_bullets
        if om and int(om.group(1)) != 1 and (para or in_bullets):
            om = None
        if lm:
            index += 1
            flush_para()
            if not in_list:
                steps_bullets = False
            elif list_tag == "ol":
                close_list()
                steps_bullets = True
            joined = False
            if not in_list:
                out.append(["<ul>"])
                in_list, list_tag = True, "ul"
            out.append([f"<li>{inline(lm.group(1))}</li>"])
            continue
        if om:
            index += 1
            flush_para()
            if in_list and list_tag == "ul":
                close_list(glued=True)
            if not in_list:
                start = int(om.group(1))
                emit(f'<ol start="{start}">' if start != 1 else "<ol>")
                in_list, list_tag = True, "ol"
            emit("<li>")
            emit(inline(om.group(2)))
            emit("</li>")
            continue
        if is_table_start(index):
            flush_para()
            close_list(glued=True)
            index = render_table(index)
            continue
        index += 1
        if not raw.strip():
            flush_para()
            close_list()
            joined = False
            continue
        if in_list and list_tag == "ol":
            # A plain line inside a numbered list continues its last item.
            out[-1].insert(-1, " " + inline(raw))
            continue
        para.append(inline(raw))

    flush_para()
    close_list()
    if in_code:
        out.append(["</code></pre>"])
    return "\n".join("".join(parts) for parts in out)


def render_standalone(kind: str, content: str, *, title: str = "") -> str:
    """Return a standalone HTML document for the given artifact kind.

    kind ∈ {widget, markdown, html}. Always self-contained; intended to be
    written as ``index.html``.
    """
    k = (kind or "").lower()
    if k == "html":
        if _HTML_DOC_RE.search(content or ""):
            return content  # already a full document
        return _wrap(content or "", title)
    if k in ("markdown", "md"):
        return _wrap(_render_markdown(content or ""), title)
    # widget (default): inner mcwidget body → wrap in the themed shell
    return _wrap(content or "", title)
