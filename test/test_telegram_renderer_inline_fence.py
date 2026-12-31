"""A triple-backtick span on one line is a code span; its text must reach the reader."""

from __future__ import annotations

import html
import re

import pytest

from kiro_crew.telegram.renderer import (
    _default_redactor,
    _md_to_telegram_html,
    _strip_md,
    md_to_telegram_html_safe,
)
from kiro_crew.telegram.renderer_display import _display_safe
from kiro_crew.testing.synthetic_credentials import github_classic, synth


def test_one_line_triple_backtick_span_keeps_its_text() -> None:
    assert _md_to_telegram_html("run ```ls -la``` now") == "run <code>ls -la</code> now"


def test_one_line_span_is_escaped() -> None:
    assert _md_to_telegram_html("```a<b>&```") == "<code>a&lt;b&gt;&amp;</code>"


def test_empty_one_line_span_renders_nothing() -> None:
    assert _md_to_telegram_html("a ``````b") == "a b"


def test_multi_line_fence_is_still_a_pre_block() -> None:
    assert _md_to_telegram_html("```py\nx = 1\n```") == "<pre>x = 1</pre>"


def _on_screen(source: str) -> str:
    """What Telegram shows for *source* on the real seal path (screen, settle, HTML)."""
    shown = md_to_telegram_html_safe(source)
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
    return _display_safe(_strip_md(renderer._seam_safe(payload)))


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


def test_a_body_backtick_in_a_nested_span_cannot_guard_a_split_key() -> None:
    """The screen's readings drop every backtick, so none of them sees one before the key.

    A Discord-shaped key split by the fence closer reads whole on screen, behind the
    letter that precedes the body backtick. A backtick left in the HTML would be the
    non-token character that a guarded rule needs, in a form no reading scans.
    """
    key = f"M{synth(24)}.{synth(6)}.{synth(27)}"
    source = f"` ```a`{key[:10]}```{key[10:]}`"
    shown = _on_screen(source)
    assert "\x00" not in shown
    assert key not in shown


def test_a_padded_body_backtick_in_a_nested_span_keeps_a_three_part_key_apart() -> None:
    secret = github_classic()
    source = f"` ``` `{secret[:12]} ```{secret[12:14]}`{secret[14:]}"
    assert _default_redactor(source) == source
    assert secret not in _on_screen(source)


def test_an_underscore_before_a_nested_span_keeps_a_key_apart() -> None:
    s = github_classic()
    source = f"`{s[:12]}```{s[12:16]}`{s[16:20]}```{s[20:24]}`{s[24:]}"
    assert _default_redactor(source) == source
    assert s not in _on_screen(source)


def test_a_nested_span_with_a_body_backtick_sends_its_source_not_a_placeholder() -> None:
    out = _md_to_telegram_html("a ` ```a`b``` ` c")
    assert "\x00" not in out
    assert out == "a ` ```a`b``` ` c"


def test_a_fence_body_backtick_before_a_nested_span_keeps_a_key_apart() -> None:
    s = github_classic()
    source = f"```\nx`y``` `{s[:12]}```{s[12:16]}```{s[16:20]}`{s[20:]}"
    assert _default_redactor(source) == source
    assert s not in _on_screen(source)


def test_an_as_typed_nested_span_escapes_html_in_its_fence_body() -> None:
    assert _md_to_telegram_html("a ` ```<b>&`x``` ` c") == "a ` ```&lt;b&gt;&amp;`x``` ` c"


def test_a_redacted_shown_form_is_not_joined_by_the_second_render() -> None:
    s = github_classic()
    first = f"[x](https://example.com/**) ** {s[:12]}`**`{s[12:]}"
    second = f"```\nx`y``` `{s[:12]}```{s[12:16]}```{s[16:20]}`{s[20:]}"
    source = f"{first}\n{second}"
    assert _default_redactor(source) == source
    assert s not in _on_screen(source)


def test_both_seal_paths_redact_a_key_the_html_would_show_whole() -> None:
    from kiro_crew.telegram.renderer import TelegramRenderer, md_to_telegram_html_safe

    s = github_classic()
    source = f"```\nx`y``` `{s[:12]}```{s[12:16]}```{s[16:20]}`{s[20:]}"
    out = md_to_telegram_html_safe(source)
    assert s not in html.unescape(re.sub(r"<[^>]+>", "", out))
    assert "[REDACTED" in out
    renderer = object.__new__(TelegramRenderer)
    renderer._sent_tail = ""
    sealed = renderer._seam_safe(source)
    assert s not in sealed
    assert "[REDACTED" in sealed


def test_the_settling_bound_redacts_again_after_it_strips_markup(monkeypatch) -> None:
    from kiro_crew.messaging import display_safety

    monkeypatch.setattr(display_safety, "DISPLAY_SETTLING_PASSES", 1)
    a = github_classic()
    key = f"M{synth(24)}.{synth(6)}.{synth(27)}"
    fires = f"```\nx`y``` `{a[:12]}```{a[12:16]}```{a[16:20]}`{a[20:]}"
    source = f"{fires}\nother {key[:10]}[{key[10:]}"
    assert _default_redactor(source) == source
    assert key not in _on_screen(source)


def test_a_span_that_holds_a_multi_line_fence_shows_its_source_not_a_placeholder() -> None:
    source = "`x ```a\nb``` y`"
    out = _md_to_telegram_html(source)
    assert "\x00" not in out
    assert html.unescape(out) == source


def test_a_backtick_free_redacted_shown_form_is_not_joined_by_the_second_render() -> None:
    s = github_classic()
    first = f"[x](https://example.com/**) ** {s[:12]}`**`{s[12:]}"
    second = f"``````\nx\n``````\n`{s[:12]}```{s[12:16]}```{s[16:20]}`{s[20:]}"
    source = f"{first}\n{second}"
    assert _default_redactor(source) == source
    assert s not in _on_screen(source)


def test_both_seal_paths_settle_the_two_line_source() -> None:
    from kiro_crew.telegram.renderer import TelegramRenderer

    s = github_classic()
    first = f"[x](https://example.com/**) ** {s[:12]}`**`{s[12:]}"
    second = f"```\nx`y``` `{s[:12]}```{s[12:16]}```{s[16:20]}`{s[20:]}"
    source = f"{first}\n{second}"
    renderer = object.__new__(TelegramRenderer)
    renderer._sent_tail = ""
    sealed = renderer._seam_safe(source)
    assert s not in html.unescape(re.sub(r"<[^>]+>", "", _md_to_telegram_html(sealed)))


def test_the_plain_fallback_does_not_join_a_key_after_the_settle_swaps_the_text() -> None:
    s = github_classic()
    first = f"[y](https://example.com/**) `[x](https://example.com/**)` {s[:12]}**{s[12:]}"
    second = f"```\nx`y``` `{s[:12]}```{s[12:16]}```{s[16:20]}`{s[20:]}"
    source = f"{first}\n{second}"
    assert _default_redactor(source) == source
    assert s not in _plain_after_the_screen(source)
