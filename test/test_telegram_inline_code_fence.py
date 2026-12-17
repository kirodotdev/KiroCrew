"""An inline code span that holds a one-line fence must keep its text, with no placeholder."""

from __future__ import annotations

from kiro_crew.telegram.renderer import _md_to_telegram_html


def test_inline_code_holding_a_fence_shows_the_fence_source() -> None:
    out = _md_to_telegram_html("Wrap it in ` ```js``` ` blocks")
    assert "\x00" not in out
    assert out == "Wrap it in <code> ```js``` </code> blocks"


def test_inline_code_holding_a_fence_escapes_its_markup() -> None:
    out = _md_to_telegram_html("`a ```<b>``` c`")
    assert out == "<code>a ```&lt;b&gt;``` c</code>"
