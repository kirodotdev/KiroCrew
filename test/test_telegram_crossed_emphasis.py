"""A Telegram reply whose emphasis markers close together keeps its formatting.

The agent's markdown is translated to Telegram's HTML subset one pass at a time:
``**`` and ``__`` first, then ``*`` and ``_``, and quotes after them. When two
markers close at one spot, as in ``***bold italic***`` or ``**a *b***``, or an
emphasis run ends inside a link label or a quote, the passes pair them across
each other (``<b><i>x</b></i>``), and the translation's last step nests those
tags. Telegram nests entities only when one of two overlapping entities is fully
inside the other and refuses a message whose tags cross; the seal then falls
back to plain text, and the whole part loses every bold span, code block and
link.
"""

from __future__ import annotations

import html
import re
from typing import Any

import pytest
from telegram_wire_helpers import TelegramWire, telegram_wire

from kiro_crew.telegram import renderer_live
from kiro_crew.telegram.renderer import TelegramRenderer, md_to_telegram_html_safe
from kiro_crew.telegram.transport import TELEGRAM_CAPABILITIES
from kiro_crew.testing.clock import ManualClock

#: A tag as Telegram's parser reads it: a quoted attribute value runs to its closing
#: quote, so a url's code span (``<code>`` inside an ``href``) stays inside the tag.
_TAG = re.compile(r'<(/?)([a-z]+)(?:"[^"]*"|[^">])*>')


def _telegram_refusal(text: str) -> str | None:
    """Why Telegram's HTML parser refuses *text*, or None when it parses.

    Telegram nests entities only when one of two overlapping entities is fully
    contained in the other (Bot API, "Formatting options"), so its parser wants
    every end tag to close the innermost open tag.
    """
    stack: list[str] = []
    for match in _TAG.finditer(text):
        closing, name = match.groups()
        offset = len(text[: match.start()].encode())
        if not closing:
            stack.append(name)
        elif not stack:
            return f"Bad Request: can't parse entities: Unexpected end tag at byte offset {offset}"
        elif stack[-1] != name:
            return (
                "Bad Request: can't parse entities: Unmatched end tag at byte offset "
                f'{offset}, expected "</{stack[-1]}>", found "</{name}>"'
            )
        else:
            stack.pop()
    if stack:
        return f"Bad Request: can't parse entities: Can't find end tag for \"{stack[-1]}\""
    return None


def _shown(rendered: str) -> str:
    """The text a person reads once Telegram has applied the tags."""
    return html.unescape(_TAG.sub("", rendered))


#: Markdown whose markers close together: the HTML it renders to, and the words a
#: person reads. A link or a quote stays one element; the emphasis around it splits.
CLOSING_TOGETHER = {
    "bold italic": ("***both***", "<i><b>both</b></i>", "both"),
    "bold italic, underscores": ("___both___", "<i><b>both</b></i>", "both"),
    "italic closing a bold": ("**a *b***", "<b>a </b><i><b>b</b></i>", "a b"),
    "italic over a bold close": (
        "**bold *it** more*",
        "<b>bold </b><i><b>it</b> more</i>",
        "bold it more",
    ),
    "bold closing inside an italic": ("***a** b*", "<i><b>a</b> b</i>", "a b"),
    "italic closing inside a link": (
        "*a [b*](https://docs.example/u)",
        '<i>a </i><a href="https://docs.example/u"><i>b</i></a>',
        "a b",
    ),
    "italic closing inside a link, text after": (
        "*a [b* c](https://docs.example/u)",
        '<i>a </i><a href="https://docs.example/u"><i>b</i> c</a>',
        "a b c",
    ),
    "italic closing inside a link whose url holds code": (
        "*a [b* c](https://docs.example/`v`)",
        '<i>a </i><a href="https://docs.example/<code>v</code>"><i>b</i> c</a>',
        "a b c",
    ),
    "bold closing inside a link, under an italic that ends later": (
        "**a [q *r](https://docs.example/1) x [y** z](https://docs.example/2) w*",
        '<b>a <a href="https://docs.example/1">q <i>r</i></a><i> x </i></b>'
        '<i><a href="https://docs.example/2"><b>y</b> z</a> w</i>',
        "a q r x y z w",
    ),
    "italic opening inside a link": (
        "[a *b](https://docs.example/u) c*",
        '<a href="https://docs.example/u">a <i>b</i></a><i> c</i>',
        "a b c",
    ),
    "bold running into a quote": (
        "**start\n> quoted** end",
        "<b>start\n</b><blockquote><b>quoted</b> end</blockquote>",
        "start\nquoted end",
    ),
}

#: Emphasis that already nests, with the HTML it renders to today. It must not change.
ALREADY_NESTED = {
    "*a **b***": "<i>a <b>b</b></i>",
    "**_x_**": "<b><i>x</i></b>",
    "_**x**_": "<i><b>x</b></i>",
    "**bold** and *it*": "<b>bold</b> and <i>it</i>",
    "*see **this** now*": "<i>see <b>this</b> now</i>",
    "2*3*4 and snake_case_name": "2*3*4 and snake_case_name",
    "__init__.py": "<b>init</b>.py",
    "a *** b": "a *** b",
    "**see `x < y`** and [docs](https://docs.example/a_b)": (
        '<b>see <code>x &lt; y</code></b> and <a href="https://docs.example/a_b">docs</a>'
    ),
    "> **quoted** line\n> *two*": "<blockquote><b>quoted</b> line\n<i>two</i></blockquote>",
    "**[x](https://docs.example/`v`)** and *it*": (
        '<b><a href="https://docs.example/<code>v</code>">x</a></b> and <i>it</i>'
    ),
    "# **ab**": "<b><b>ab</b></b>",
    "```\n```": "<pre></pre>",
    ">": "<blockquote></blockquote>",
}


@pytest.mark.parametrize(
    "source,expected,words", CLOSING_TOGETHER.values(), ids=list(CLOSING_TOGETHER)
)
def test_emphasis_closing_together_renders_html_telegram_accepts(
    source: str, expected: str, words: str
) -> None:
    rendered = md_to_telegram_html_safe(source)
    assert _telegram_refusal(rendered) is None, rendered
    assert _shown(rendered) == words, rendered
    assert rendered == expected


@pytest.mark.parametrize("source,expected", ALREADY_NESTED.items(), ids=list(ALREADY_NESTED))
def test_emphasis_that_already_nests_is_unchanged(source: str, expected: str) -> None:
    assert md_to_telegram_html_safe(source) == expected


REPLY = (
    "***Heads up:*** run the **migration** before you `deploy`:\n\n"
    "```bash\nkirocrew migrate --dry-run\n```\n\n"
    "See [the notes](https://docs.example/migrate)."
)


def _apply_telegram_parser(
    wire: TelegramWire, monkeypatch: pytest.MonkeyPatch
) -> list[dict[str, Any]]:
    """Make *wire* refuse HTML that Telegram's parser refuses; return what landed."""
    landed: list[dict[str, Any]] = []
    answer = wire._answer

    def _answer(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if params.get("parse_mode") == "HTML":
            refusal = _telegram_refusal(str(params.get("text", "")))
            if refusal:
                return {"ok": False, "error_code": 400, "description": refusal}
        reply = answer(method, params)
        if reply.get("ok") and "text" in params:
            landed.append({"method": method, **params})
        return reply

    monkeypatch.setattr(wire, "_answer", _answer)
    return landed


def _assert_formatted(final: dict[str, Any]) -> None:
    text = str(final.get("text", ""))
    assert final.get("parse_mode") == "HTML", f"arrived as plain text: {text!r}"
    assert "<i><b>Heads up:</b></i>" in text, text
    assert "<b>migration</b>" in text and "<code>deploy</code>" in text, text
    assert "<pre>kirocrew migrate --dry-run</pre>" in text, text
    assert '<a href="https://docs.example/migrate">the notes</a>' in text, text


@pytest.mark.asyncio
async def test_a_reply_sent_whole_keeps_its_formatting(monkeypatch: pytest.MonkeyPatch) -> None:
    async with telegram_wire(monkeypatch) as wire:
        landed = _apply_telegram_parser(wire, monkeypatch)
        renderer = TelegramRenderer(
            wire.client, 42, TELEGRAM_CAPABILITIES, session_key="telegram:1"
        )
        renderer._buf = [REPLY]
        await renderer.on_done()
    assert landed, "nothing reached the chat"
    _assert_formatted(landed[-1])


@pytest.mark.asyncio
async def test_a_streamed_reply_keeps_its_formatting(monkeypatch: pytest.MonkeyPatch) -> None:
    ManualClock().install(monkeypatch, renderer_live)
    async with telegram_wire(monkeypatch) as wire:
        landed = _apply_telegram_parser(wire, monkeypatch)
        renderer = TelegramRenderer(
            wire.client, 42, TELEGRAM_CAPABILITIES, session_key="telegram:1"
        )
        await renderer.on_text_chunk(REPLY)
        assert [call["method"] for call in landed] == ["sendMessage"], "no live bubble"
        await renderer.on_done()
    final = landed[-1]
    assert final["method"] == "editMessageText", final
    _assert_formatted(final)
