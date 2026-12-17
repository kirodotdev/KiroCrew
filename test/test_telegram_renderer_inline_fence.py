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


def test_inline_code_holding_a_one_line_fence_keeps_it_in_the_plain_fallback() -> None:
    assert _strip_md("Wrap it in ` ```js``` ` blocks") == "Wrap it in  ```js```  blocks"
    assert "\x00" not in _strip_md("a\x00b ```x``` ` ```y``` `")


def test_a_key_split_by_nul_is_redacted_before_the_fallback_joins_it() -> None:
    from kiro_crew.telegram.renderer import TelegramRenderer

    secret = github_classic()
    renderer = object.__new__(TelegramRenderer)
    renderer._sent_tail = ""
    safe = renderer._seam_safe(f"key {secret[:12]}\x00{secret[12:]} end")
    assert secret not in _strip_md(safe)
    assert secret not in _md_to_telegram_html(safe)


def test_nested_fence_source_is_shown_in_the_plain_fallback() -> None:
    # The source's markup pairs like the screen's reading, so ``**`` inside it is stripped.
    assert _strip_md("a ` ```**x**``` ` b") == "a  ```x```  b"


def test_plain_fallback_pairs_markup_like_the_screen_around_a_nested_span() -> None:
    from kiro_crew.telegram.renderer import TelegramRenderer

    secret = github_classic()
    renderer = object.__new__(TelegramRenderer)
    renderer._sent_tail = ""
    text = f"** ` ```**``` ` {secret[:10]}**{secret[10:]}"
    safe = renderer._seam_safe(text)
    assert secret not in _strip_md(safe)
