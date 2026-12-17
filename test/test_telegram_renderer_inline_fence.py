"""A triple-backtick span on one line is a code span; its text must reach the reader."""

from __future__ import annotations

import html
import re

import pytest

from kiro_crew.telegram.renderer import _default_redactor, _md_to_telegram_html, _strip_md
from kiro_crew.telegram.renderer_display import _display_safe
from kiro_crew.testing.synthetic_credentials import github_classic


def test_one_line_triple_backtick_span_keeps_its_text() -> None:
    assert _md_to_telegram_html("run ```ls -la``` now") == "run <code>ls -la</code> now"


def test_one_line_span_is_escaped() -> None:
    assert _md_to_telegram_html("```a<b>&```") == "<code>a&lt;b&gt;&amp;</code>"


def test_empty_one_line_span_renders_nothing() -> None:
    assert _md_to_telegram_html("a ``````b") == "a b"


def test_multi_line_fence_is_still_a_pre_block() -> None:
    assert _md_to_telegram_html("```py\nx = 1\n```") == "<pre>x = 1</pre>"


def _on_screen(source: str) -> str:
    """What Telegram shows for *source* after display redaction and the HTML pass."""
    shown = _md_to_telegram_html(_display_safe(source))
    return html.unescape(re.sub(r"<[^>]+>", "", shown))


@pytest.mark.parametrize("pad", ["", " ", "  ", "\t"])
def test_credential_split_by_a_padded_one_line_span_is_redacted(pad: str) -> None:
    secret = github_classic()
    source = f"key {secret[:12]}```{pad}{secret[12:]}{pad}``` end"
    assert _default_redactor(source) == source, "fixture must hide the key from the literal scan"
    assert secret not in _on_screen(source)
    assert _default_redactor(_on_screen(source)) == _on_screen(source)


def test_one_line_span_reads_the_same_in_the_plain_fallback() -> None:
    assert _strip_md("run ```  ls -la  ``` now") == "run ls -la now"


def test_plain_fallback_reads_a_nested_one_line_span_as_the_screen_does() -> None:
    assert _strip_md("Wrap it in ` ```js``` ` blocks") == "Wrap it in  js  blocks"


def test_a_key_split_by_nul_is_redacted_before_the_fallback_joins_it() -> None:
    from kiro_crew.telegram.renderer import TelegramRenderer

    secret = github_classic()
    renderer = object.__new__(TelegramRenderer)
    renderer._sent_tail = ""
    safe = renderer._seam_safe(f"key {secret[:12]}\x00{secret[12:]} end")
    assert secret not in _strip_md(safe)
    assert secret not in _md_to_telegram_html(safe)


def _plain_after_the_screen(payload: str) -> str:
    from kiro_crew.telegram.renderer import TelegramRenderer

    renderer = object.__new__(TelegramRenderer)
    renderer._sent_tail = ""
    return _strip_md(renderer._seam_safe(payload))


def test_a_span_before_bold_does_not_let_the_fallback_join_a_split_key() -> None:
    secret = github_classic()
    payload = f"`a```*```*b` **c {secret[:12]}[{secret[12:]}]**(https://u)"
    assert secret not in _plain_after_the_screen(payload)


def test_a_backtick_inside_a_span_does_not_let_the_fallback_join_a_split_key() -> None:
    secret = github_classic()
    payload = f"```a`b``` `{secret[:12]}[{secret[12:]}]`(https://x.y)"
    assert secret not in _plain_after_the_screen(payload)


def test_a_nested_span_shows_no_backtick_the_screen_readings_drop() -> None:
    assert "`" not in _on_screen("a ` ```js``` ` b")
    secret = github_classic()
    assert secret not in _on_screen(f"` ```{secret[:12]}``` {secret[12:]}`")
