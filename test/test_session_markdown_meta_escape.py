"""Markdown export: metadata lines are literal text, message bodies verbatim.

A bundle title such as ``![t](https://host.example/t.png)`` rendered as an image
(fetched when the file is viewed) because the title, role label, timestamp and
provenance cells were only html-escaped. They now backslash-escape the inline
openers too.
"""

from __future__ import annotations

from markdown_it import MarkdownIt

from kiro_crew.dashboard.session_markdown import iter_session_markdown


def _doc(bundle: dict) -> str:
    return "".join(iter_session_markdown(bundle))


def _inline_types(text: str) -> set[str]:
    out: set[str] = set()
    for tok in MarkdownIt("commonmark", {"html": True}).parse(text):
        for child in tok.children or []:
            out.add(child.type)
    return out


def _first_line(doc: str) -> str:
    return doc.split("\n", 1)[0]


def test_image_title_renders_as_text():
    doc = _doc({"title": "![t](https://host.example/t.png)", "messages": []})
    title = _first_line(doc)
    assert "image" not in _inline_types(title)
    assert "link_open" not in _inline_types(title)


def test_link_and_emphasis_in_timestamp_and_cells_render_as_text():
    doc = _doc(
        {
            "title": "t",
            "agent": "[x](https://e.example) *bold*",
            "messages": [{"role": "user", "ts": "[x](https://e.example)", "content": "hi"}],
        }
    )
    types = _inline_types(doc.split("\n## ", 1)[0]) | _inline_types(
        "## " + doc.split("\n## ", 1)[1].split("\n", 1)[0]
    )
    assert not types & {"link_open", "em_open", "strong_open", "image"}


def test_escaped_title_shows_its_original_text():
    title = "![t](https://host.example/t.png) a_b *c*"
    md = MarkdownIt("commonmark", {"html": True})
    rendered = md.render(_first_line(_doc({"title": title, "messages": []})))
    assert "<h1>" + title.replace("&", "&amp;") + "</h1>" in rendered


# Legit uses: unchanged.


def test_plain_title_exports_unchanged():
    assert _first_line(_doc({"title": "Fix the build - part 2.", "messages": []})) == (
        "# Fix the build - part 2."
    )


def test_message_bodies_are_still_verbatim():
    body = "```py\nx = 1\n```\n\n| a | b |\n|---|---|\n\n- *item* [link](https://e.example)"
    doc = _doc({"title": "t", "messages": [{"role": "assistant", "content": body}]})
    assert body in doc


def test_cells_still_escape_pipe_and_newline():
    doc = _doc({"title": "t", "agent": "a|b\nc", "messages": []})
    assert "a\\|b c" in doc


def test_html_is_still_escaped():
    assert _first_line(_doc({"title": "<b>x</b> & y", "messages": []})) == (
        "# &lt;b&gt;x&lt;/b&gt; &amp; y"
    )
