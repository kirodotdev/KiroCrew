"""Tests for the Markdown export's per-message parse bound.

A CommonMark parse costs many times the text it reads, so a message longer than
``session_markdown._MAX_PARSE_CHARS`` is written as plain text without one. These
pin what has to stay true. A pasted mebibyte draws no parse at all, the fence it is
written in cannot be ended from inside it, and the bound is exactly where the
parse stops: a message at it is rendered the way every shorter one is, and one
character more is fenced.
"""

from __future__ import annotations

import pytest
from markdown_it import MarkdownIt

from kiro_crew.dashboard import session_markdown as sm

_LINE = "lorem ipsum dolor sit amet\n"

#: A pasted file of the size the issue measured. A literal rather than the bound
#: plus one, because a pasted mebibyte must never be parsed, so a bound raised
#: past it fails here.
_PASTED_MEBIBYTE = 1024 * 1024


def _message_of(length: int, head: str = "", tail: str = "") -> str:
    """*head*, whole lines of plain text, then *tail*: exactly *length* characters."""
    room = length - len(head) - len(tail)
    lines, pad = divmod(room, len(_LINE))
    return head + ("x" * (pad - 1) + "\n" if pad else "") + _LINE * lines + tail


def _render_pasted(pasted: str) -> str:
    bundle = {
        "title": "Pasted log",
        "messages": [
            {"role": "user", "content": pasted, "ts": "t1"},
            {"role": "assistant", "content": "thanks", "ts": "t2"},
        ],
    }
    return "".join(sm.iter_session_markdown(bundle))


def test_a_pasted_mebibyte_is_written_without_a_parse(monkeypatch):
    # Counted, never timed. The parse is the cost, so the bound holds when the long
    # message never reaches it and the short one after it still does.
    parsed: list[int] = []
    probe = sm._probe

    def counting_probe(content, closers, boundary):
        parsed.append(len(content))
        return probe(content, closers, boundary)

    monkeypatch.setattr(sm, "_probe", counting_probe)

    _render_pasted(_message_of(_PASTED_MEBIBYTE))

    assert parsed == [len("thanks")]


@pytest.mark.parametrize("newline", ["", "\n"], ids=["no-final-newline", "final-newline"])
def test_an_unparsed_message_cannot_end_its_fence_or_hide_the_next_turn(newline):
    # Everything a parsed message could leave open, a closer-length backtick line,
    # and a line posing as the next turn's heading. The fence is one longer than
    # the longest backtick run, so the parse below finds one block holding the
    # whole message and the real headings around it.
    head = (
        "pasted log\n``````````\nkeeps ````` mid-line\n~~~\n<!-- an open comment\n"
        "<pre>\n## Assistant — t2\n"
    )
    pasted = _message_of(_PASTED_MEBIBYTE, head, "```python\nunterminated = True" + newline)

    out = _render_pasted(pasted)

    fence = "`" * 11
    body = pasted if pasted.endswith("\n") else pasted + "\n"
    assert f"\n{fence}\n{body}{fence}\n\n---\n\n## Assistant — t2\n" in out
    markdown = MarkdownIt("commonmark", {"html": True})
    tokens = markdown.parse(out)
    assert [(t.markup, t.content) for t in tokens if t.type == "fence"] == [(fence, body)]
    headings = [
        tokens[index + 1].content
        for index, token in enumerate(tokens[:-1])
        if token.type == "heading_open" and token.tag == "h2" and token.level == 0
    ]
    assert headings == ["User — t1", "Assistant — t2"]
    assert "<!--" not in markdown.render(out)


def test_a_message_at_the_bound_is_parsed_and_closed_like_any_other():
    # The longest message the bound lets through must come out as every shorter
    # one does: verbatim, with the closer the parse names for the fence it leaves
    # open, and no plain-text wrapper.
    pasted = _message_of(sm._MAX_PARSE_CHARS, "notes\n```python\n", "unterminated = True")

    out = _render_pasted(pasted)

    assert f"\n{pasted}\n```\n\n---\n\n## Assistant — t2\n" in out
    assert "````" not in out


def test_one_character_over_the_bound_is_fenced_instead():
    pasted = _message_of(sm._MAX_PARSE_CHARS + 1, "notes\n```python\n", "unterminated = True")

    out = _render_pasted(pasted)

    assert f"\n````\n{pasted}\n````\n\n---\n\n## Assistant — t2\n" in out
