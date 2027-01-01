"""The channel card renderer: redaction, mention defuse, caps and no media.

Every assertion runs through ``render`` itself. The Slack side is checked against
the Slack modules it must agree with (``escape_mrkdwn``, the client seam's
``blocks_request_remote_media``), which this test may import even though the
neutral renderer may not.
"""

from __future__ import annotations

import importlib
import itertools
import logging
import re
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.messaging.cards import (
    SLACK_LIMITS,
    Actions,
    Button,
    Card,
    CardError,
    Confirm,
    Context,
    Fit,
    Link,
    Platform,
    Section,
    Text,
    gateway_link,
    render,
)
from kiro_crew.messaging.renderer import display_safe_for
from kiro_crew.messaging.transport import TransportCapabilities
from kiro_crew.platform.context import redact_via_context
from kiro_crew.testing import synthetic_credentials

#: The module, not the ``render`` function the package exports under its name.
render_mod = importlib.import_module("kiro_crew.messaging.cards.render")
LIVE_MENTION = re.compile(r"<[!@#][A-Za-z]")
#: A Google API key by its published format (``AIza`` and 35 letters and digits),
#: so no piece of it is markup; a bare 40-character run is no credential by itself.
KEY = "AIza" + synthetic_credentials.synth(35, seed=17)
HOSTILE = (
    f"key {KEY} here",
    "<!channel> and <!here> and <@U012ABC>",
    "@everyone look",
    "&amp;#65;&#x4B;&lt;b&gt;",
    "```closing fence``` and `` pairs",
    f"**{KEY[:4]}**{KEY[4:]}",
    "plain & simple <tag>",
)
NO_MENTIONS = TransportCapabilities(mention_grammars=False)


def _strings(node: Any) -> list[str]:
    """Every text-object string in a Block Kit tree."""
    if isinstance(node, dict):
        out = [node["text"]] if isinstance(node.get("text"), str) else []
        return out + [s for k, v in node.items() if not isinstance(v, str) for s in _strings(v)]
    if isinstance(node, list):
        return [s for v in node for s in _strings(v)]
    return []


def _shown(text: str) -> str:
    """What Slack shows for a mrkdwn string: its three entities decoded."""
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def _card(*runs: str) -> Card:
    return Card(
        body=(
            Section(text=Text(runs)),
            Context(items=(Text(runs),)),
            Actions(buttons=(Button("".join(runs)[:70] or "b", "a1", "v"),)),
        )
    )


def _over(code: str, path: str, card: Card) -> None:
    with pytest.raises(CardError) as err:
        render(card, Platform.SLACK)
    assert (path, code) in [(i.path, i.code) for i in err.value.issues], err.value.issues


class TestRedactionProperty:
    """Every display string is settled: the redaction half of ``display_safe_for``
    finds nothing left to change in what Slack shows, and the mention half has
    already run.

    ``display_safe_for`` itself is not idempotent (it adds a zero-width space
    after every ``@`` each time it runs), so the fixed point is read in two
    parts: ``display_safe_for`` with no mention grammar leaves the shown string
    as it is, and no live mention remains."""

    @pytest.mark.parametrize("text", HOSTILE)
    def test_every_display_string_is_settled(self, text: str) -> None:
        strings = _strings(render(_card(text), Platform.SLACK).blocks)
        assert len(strings) == 3
        for s in strings:
            shown = _shown(s)
            assert display_safe_for(shown, NO_MENTIONS, redactor=redact_via_context) == shown
            assert KEY not in shown
            assert not LIVE_MENTION.search(s), s
            assert all(shown[i + 1 : i + 2] == "\u200b" for i, c in enumerate(shown) if c == "@")

    def test_a_key_split_across_runs_is_redacted(self) -> None:
        for s in _strings(render(_card(KEY[:8], KEY[8:]), Platform.SLACK).blocks):
            assert KEY not in s

    def test_a_broadcast_split_across_runs_is_defused(self) -> None:
        for s in _strings(render(_card("<", "!channel>"), Platform.SLACK).blocks):
            assert not LIVE_MENTION.search(s), s

    def test_markdown_bold_becomes_slack_bold(self) -> None:
        card = Card(body=(Section(text=Text(("a **b** _c_",))),))
        assert render(card, Platform.SLACK).blocks[0]["text"]["text"] == "a *b* _c_"

    @pytest.mark.parametrize(
        "text,want",
        [
            ("⏹  **Stopping…**\nnext", "⏹  *Stopping…*\nnext"),
            ("**a** and **b**", "*a* and *b*"),
            ("****", "****"),
            ("**a\nb**", "**a\nb**"),
            ("**a*b**", "**a*b**"),
            ("**open", "**open"),
            ("***a**", "**a*"),
            ("x ** y", "x ** y"),
        ],
    )
    def test_slack_bold_translates_only_closed_single_line_pairs(self, text, want) -> None:
        assert render_mod._slack_bold(text) == want

    def test_render_holds_no_regex(self) -> None:
        import ast

        tree = ast.parse(Path(render_mod.__file__).read_text(encoding="utf-8"))
        imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        imported |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        assert "re" not in imported

    def test_emit_refuses_a_string_that_shows_a_key(self) -> None:
        p = render_mod._Pass(Platform.SLACK, SLACK_LIMITS)
        p.emit(f"*{KEY[:8]}*{KEY[8:]}", "body[0].text", markup=True)
        assert [(i.path, i.code) for i in p.issues] == [("body[0].text", "unredacted")]


_CONFIRM_PARTS = {"title": "Sure?", "text": "It does more.", "confirm": "Yes", "deny": "No"}

#: ``(name, cap, build(n) -> Card, path)``: each cap, at the limit and one over.
_CAPS = [
    (
        "section",
        SLACK_LIMITS.section_text,
        lambda n: Card(body=(Section(text=Text(("a" * n,))),)),
        "body[0].text",
    ),
    (
        "context",
        SLACK_LIMITS.section_text,
        lambda n: Card(body=(Context(items=(Text(("a" * n,)),)),)),
        "body[0].items[0]",
    ),
    (
        "label",
        SLACK_LIMITS.button_label,
        lambda n: Card(body=(Actions(buttons=(Button("a" * n, "x"),)),)),
        "body[0].buttons[0].label",
    ),
    (
        "value",
        SLACK_LIMITS.button_value,
        lambda n: Card(body=(Actions(buttons=(Button("b", "x", "a" * n),)),)),
        "body[0].buttons[0].value",
    ),
    (
        "action_id",
        SLACK_LIMITS.action_id,
        lambda n: Card(body=(Actions(buttons=(Button("b", "a" * n),)),)),
        "body[0].buttons[0].action_id",
    ),
    (
        "block_id",
        SLACK_LIMITS.block_id,
        lambda n: Card(body=(Actions(buttons=(Button("b", "x"),), id="a" * n),)),
        "body[0].id",
    ),
    *(
        (
            f"confirm_{part}",
            cap,
            lambda n, part=part: Card(
                body=(
                    Actions(
                        buttons=(
                            Button(
                                "b",
                                "x",
                                confirm=Confirm(**{**_CONFIRM_PARTS, part: "a" * n}),
                            ),
                        )
                    ),
                )
            ),
            f"body[0].buttons[0].confirm.{part}",
        )
        for part, cap in (
            ("title", SLACK_LIMITS.confirm_title),
            ("text", SLACK_LIMITS.confirm_text),
            ("confirm", SLACK_LIMITS.confirm_button),
            ("deny", SLACK_LIMITS.confirm_button),
        )
    ),
]

_SECTION = Section(text=Text(("v",)))
_COUNTS = [
    ("blocks", SLACK_LIMITS.blocks, lambda n: Card(body=(_SECTION,) * n), "body"),
    (
        "context",
        SLACK_LIMITS.context_items,
        lambda n: Card(body=(Context(items=(Text(("v",)),) * n),)),
        "body[0].items",
    ),
    (
        "buttons",
        SLACK_LIMITS.buttons,
        lambda n: Card(body=(Actions(buttons=(Button("b", "x"),) * n),)),
        "body[0].buttons",
    ),
]


class TestLimits:
    @pytest.mark.parametrize("name,cap,build,path", _CAPS, ids=[c[0] for c in _CAPS])
    def test_refuse_renders_at_the_cap_and_refuses_one_over(self, name, cap, build, path) -> None:
        out = render(build(cap), Platform.SLACK)
        # At the cap the field is sent whole, not cut short.
        assert "a" * cap in str(out.blocks), name
        _over("too_long", path, build(cap + 1))

    @pytest.mark.parametrize("name,cap,build,path", _COUNTS, ids=[c[0] for c in _COUNTS])
    def test_counts_render_at_the_cap_and_refuse_one_over(self, name, cap, build, path) -> None:
        out = render(build(cap), Platform.SLACK)
        sent = out.blocks if path == "body" else out.blocks[0]["elements"]
        assert len(sent) == cap, name
        _over("too_many", path, build(cap + 1))

    @pytest.mark.parametrize("name,cap,build,path", _COUNTS, ids=[c[0] for c in _COUNTS])
    def test_counts_refuse_none(self, name, cap, build, path) -> None:
        _over("empty", path, build(0))

    def test_refusal_names_the_limit_and_the_length(self) -> None:
        with pytest.raises(CardError) as err:
            render(_CAPS[0][2](SLACK_LIMITS.section_text + 1), Platform.SLACK)
        (issue,) = err.value.issues
        assert (issue.limit, issue.actual) == (3000, 3001)

    @pytest.mark.parametrize("field", ["action_id", "value", "block_id"])
    def test_keep_sends_an_over_cap_id_unchanged_and_logs(self, field, caplog) -> None:
        big = "a" * 3000
        button = Button("b", big if field == "action_id" else "x", big, fit=Fit.KEEP)
        actions = Actions(buttons=(button,), id=big if field == "block_id" else "", fit=Fit.KEEP)
        with caplog.at_level(logging.INFO, logger=render_mod.__name__):
            out = render(Card(body=(actions,)), Platform.SLACK).blocks[0]
        sent = out["block_id"] if field == "block_id" else out["elements"][0][field]
        assert sent == big
        assert f"{field if field != 'block_id' else 'id'} too_long" in caplog.text

    def test_redaction_can_push_text_over_the_cap(self) -> None:
        # A credential shorter than the placeholder, so redacting it grows the text.
        short_key = "xoxb-" + "1234567890-0987"
        secret = f"x {short_key} y"
        grown = display_safe_for(secret, TransportCapabilities(), redactor=redact_via_context)
        assert len(grown) > len(secret), "the placeholder must be longer than the key it replaces"
        text = "a" * (SLACK_LIMITS.section_text - len(secret)) + secret
        assert len(text) == SLACK_LIMITS.section_text
        _over("too_long", "body[0].text", Card(body=(Section(text=Text((text,))),)))

    def test_escaping_counts_toward_the_cap(self) -> None:
        _over("too_long", "body[0].text", Card(body=(Section(text=Text(("&" * 1000,))),)))


class TestStructure:
    @pytest.mark.parametrize(
        "card,path,code",
        [
            (Card(body=(Section(text=Text(())),)), "body[0].text", "empty"),
            (Card(body=(Section(text=Text(("  ",))),)), "body[0].text", "empty"),
            (Card(body=(Section(text=Text(("\x1b[0m",))),)), "body[0].text", "empty"),
            (Card(body=(Section(text=Text(("<!-- keep-visible -->",))),)), "body[0].text", "empty"),
            (
                Card(body=(Actions(buttons=(Button("", "x"),)),)),
                "body[0].buttons[0].label",
                "empty",
            ),
            (
                Card(body=(Actions(buttons=(Button("b", ""),)),)),
                "body[0].buttons[0].action_id",
                "empty",
            ),
            (Card(body=("not a block",)), "body[0]", "bad_type"),  # type: ignore[arg-type]
            (Card(body=(Section(text=Text((3,))),)), "body[0].text", "bad_type"),  # type: ignore[arg-type]
            (
                Card(body=(Actions(buttons=(Button("b", "x", style="primary"),)),)),  # type: ignore[arg-type]
                "body[0].buttons[0].style",
                "bad_type",
            ),
            (
                Card(body=(Actions(buttons=(Button("b", "x", {"image_url": "u"}),)),)),  # type: ignore[arg-type]
                "body[0].buttons[0].value",
                "bad_type",
            ),
            (
                Card(body=(Actions(buttons=(Button("b", "x", confirm="sure?"),)),)),  # type: ignore[arg-type]
                "body[0].buttons[0].confirm",
                "bad_type",
            ),
            (
                Card(
                    body=(
                        Actions(
                            buttons=(
                                Button(
                                    "b", "x", confirm=Confirm(**{**_CONFIRM_PARTS, "deny": " "})
                                ),
                            )
                        ),
                    )
                ),
                "body[0].buttons[0].confirm.deny",
                "empty",
            ),
        ],
    )
    def test_a_malformed_spec_is_refused_with_its_path(self, card, path, code) -> None:
        _over(code, path, card)

    @pytest.mark.parametrize("style", ["default", "danger"])
    def test_a_confirm_is_slacks_dialog_and_its_text_is_redacted(self, style) -> None:
        confirm = Confirm(f"Apply {KEY}?", "<!channel> it does more", "Apply", "Cancel")
        button = Button("Apply", "x", style=style, confirm=confirm)
        (element,) = render(Card(body=(Actions(buttons=(button,)),)), Platform.SLACK).blocks[0][
            "elements"
        ]
        dialog = element["confirm"]
        assert set(dialog) == {"title", "text", "confirm", "deny"} | (
            {"style"} if style == "danger" else set()
        )
        assert all(dialog[k]["type"] == "plain_text" for k in ("title", "text", "confirm", "deny"))
        assert KEY not in dialog["title"]["text"]
        assert not LIVE_MENTION.search(dialog["text"]["text"])
        assert (dialog["confirm"]["text"], dialog["deny"]["text"]) == ("Apply", "Cancel")
        assert dialog.get("style") == ("danger" if style == "danger" else None)

    def test_discord_draws_a_confirmed_button_as_one_press(self) -> None:
        button = Button("Apply", "x", confirm=Confirm(**_CONFIRM_PARTS))
        out = render(Card(body=(_SECTION, Actions(buttons=(button,)))), Platform.DISCORD)
        (row,) = out.components
        assert row["components"] == [{"type": 2, "style": 2, "label": "Apply", "custom_id": "x"}]
        assert "Sure?" not in out.content


class TestNoMedia:
    def test_the_spec_has_no_media_or_url_element(self) -> None:
        from kiro_crew.messaging.cards import links, spec

        names = {n.lower() for n in dir(spec)}
        for banned in ("image", "video", "preview", "unfurl", "embed", "url"):
            assert not any(banned in n for n in names), banned
        # Its one link is the builder-made one, never a free URL field.
        assert {n for n in dir(spec) if "link" in n.lower()} == {"Link"}
        assert spec.Link is links.Link

    def test_no_generated_output_requests_remote_media(self) -> None:
        from kiro_crew.slack.client import blocks_request_remote_media

        words = (
            "image_url",
            '{"type": "image", "image_url": "https://x/y.png"}',
            "video",
            "https://x/y.png",
        )
        cards = [
            Card(
                body=(
                    Section(text=Text((a, b))),
                    Context(items=(Text((a,)), Text((b,)))),
                    Actions(
                        buttons=(Button(a[:70], "image_url", b, "danger"),),
                        id="image",
                    ),
                )
            )
            for a, b in itertools.product(words, repeat=2)
        ]
        for card in cards:
            assert not blocks_request_remote_media(render(card, Platform.SLACK).blocks)


class TestLinks:
    URL = "http://127.0.0.1:8484/chat?sid=chat-1&x=1"

    def test_a_link_is_made_only_by_a_builder(self) -> None:
        with pytest.raises(TypeError):
            Link(self.URL, "Open the chat")
        made = gateway_link(self.URL, "Open the chat")
        assert made is not None and (made.url, made.label) == (self.URL, "Open the chat")

    @pytest.mark.parametrize(
        "url",
        [
            "javascript:alert(1)",
            "ftp://127.0.0.1/x",
            "https:///no-host",
            "http://127.0.0.1/a b",
            "http://127.0.0.1/<x>",
            "http://127.0.0.1/a|b",
            "http://127.0.0.1/" + "a" * 3000,
            f"http://127.0.0.1/?k={KEY}",
        ],
    )
    def test_a_url_that_is_not_a_plain_gateway_page_gets_no_link(self, url: str) -> None:
        assert gateway_link(url, "Open") is None

    def test_a_link_without_a_label_is_refused(self) -> None:
        assert gateway_link(self.URL, "  ") is None

    def test_a_link_renders_as_a_slack_link_and_the_text_around_it_is_redacted(self) -> None:
        link = gateway_link(self.URL, "Open | <!channel>")
        assert link is not None
        card = Card(body=(Section(text=Text((f"key {KEY} ", link, " then **press**"))),))
        (block,) = render(card, Platform.SLACK).blocks
        text = block["text"]["text"]
        assert KEY not in text
        assert "<http://127.0.0.1:8484/chat?sid=chat-1&amp;x=1|Open \u2223 " in text
        assert "<!channel>" not in text and not LIVE_MENTION.search(text.split("|", 1)[1])
        assert text.endswith(" then *press*")

    def test_a_text_with_a_link_requests_no_remote_media(self) -> None:
        from kiro_crew.slack.client import blocks_request_remote_media

        link = gateway_link(self.URL, "Open")
        blocks = render(Card(body=(Section(text=Text(("see ", link))),)), Platform.SLACK).blocks
        assert not blocks_request_remote_media(blocks)


class TestDiscord:
    """Discord draws a card as markdown ``content`` and rows of buttons.

    Every markdown character a shown string carries is escaped, so only the
    builder's ``**bold**`` and a gateway link are markup; what Discord shows is
    redacted and defused like Slack's."""

    URL = "http://127.0.0.1:8484/cards/cc_abcdefgh1234/secret"

    @pytest.mark.parametrize("text", HOSTILE)
    def test_every_display_string_is_settled(self, text: str) -> None:
        out = render(_card(text), Platform.DISCORD)
        labels = [b["label"] for row in out.components for b in row["components"]]
        for s in [render_mod._discord_unescape(out.content), *labels]:
            assert display_safe_for(s, NO_MENTIONS, redactor=redact_via_context) == s
            assert KEY not in s
            assert all(s[i + 1 : i + 2] == "\u200b" for i, c in enumerate(s) if c == "@")
        # Every ``<`` (a mention, a channel, an emoji) is escaped in the content.
        assert all(out.content[i - 1] == "\\" for i, c in enumerate(out.content) if c == "<")

    def test_markdown_is_escaped_but_the_builders_bold(self) -> None:
        text = "a **b** _c_ `d` ~~e~~ ||f|| [g](h) \\x\n# head\n> quote\n  - item\n-# sub"
        content = render(Card(body=(Section(text=Text((text,))),)), Platform.DISCORD).content
        assert content == (
            "a **b** \\_c\\_ \\`d\\` \\~\\~e\\~\\~ \\|\\|f\\|\\| \\[g\\]\\(h\\) \\\\x\n"
            "\\# head\n\\> quote\n  \\- item\n\\-# sub"
        )
        assert render_mod._discord_unescape(content) == text

    def test_a_link_is_a_masked_link_and_its_label_is_escaped(self) -> None:
        link = gateway_link(self.URL, "Enter [the] value")
        card = Card(body=(Section(text=Text((f"key {KEY} ", link, " then **press**"))),))
        content = render(card, Platform.DISCORD).content
        assert KEY not in content
        assert f"[Enter \\[the\\] value]({self.URL})" in content
        assert content.endswith(" then **press**")

    def test_a_link_whose_url_would_split_a_masked_link_is_refused(self) -> None:
        link = gateway_link("http://127.0.0.1:8484/a(b)", "Open")
        assert link is not None  # a Slack link may hold it; a Discord link may not
        with pytest.raises(CardError) as err:
            render(Card(body=(Section(text=Text(("see ", link))),)), Platform.DISCORD)
        assert ("body[0].text", "bad_link") in [(i.path, i.code) for i in err.value.issues]

    def test_context_is_subtext_and_buttons_fill_rows_of_five(self) -> None:
        buttons = tuple(
            Button(f"b{n}", f"kc_{n}", style="danger" if n == 6 else "default") for n in range(7)
        )
        card = Card(
            body=(
                Section(text=Text(("Title",))),
                Context(items=(Text(("one",)), Text(("two\nlines",)))),
                Actions(buttons=buttons),
            )
        )
        out = render(card, Platform.DISCORD)
        assert out.blocks == []
        assert out.content == "Title\n\n-# one \u00b7 two\n-# lines"
        assert [len(row["components"]) for row in out.components] == [5, 2]
        assert {row["type"] for row in out.components} == {1}
        last = out.components[1]["components"][1]
        assert last == {"type": 2, "style": 4, "label": "b6", "custom_id": "kc_6"}

    def test_a_card_over_the_content_cap_is_refused(self) -> None:
        half = Section(text=Text(("a" * 1000,)))
        render(Card(body=(Section(text=Text(("a" * 998,))), half)), Platform.DISCORD)
        with pytest.raises(CardError) as err:
            render(Card(body=(half, half)), Platform.DISCORD)
        assert ("content", "too_long") in [(i.path, i.code) for i in err.value.issues]

    def test_more_rows_than_discord_holds_are_refused(self) -> None:
        rows = tuple(Actions(buttons=(Button("b", f"kc_{n}"),)) for n in range(6))
        with pytest.raises(CardError) as err:
            render(Card(body=(Section(text=Text(("t",))), *rows)), Platform.DISCORD)
        assert ("body", "too_many") in [(i.path, i.code) for i in err.value.issues]
