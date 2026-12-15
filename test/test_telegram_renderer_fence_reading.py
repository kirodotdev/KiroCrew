"""Telegram's HTML reads ``~~~`` and four-backtick fences as its splitter does.

``` blocks and one-line spans keep the display-safety screen's shared pattern.
"""

from __future__ import annotations

import html
import re

import pytest

from kiro_crew.messaging.display_safety import TELEGRAM_FALLBACK_FENCE
from kiro_crew.telegram import renderer as telegram_renderer
from kiro_crew.telegram import renderer_display
from kiro_crew.telegram.renderer import (
    _default_redactor,
    _md_to_telegram_html,
    _rendered_len,
    _split_markdown,
)
from kiro_crew.telegram.renderer_display import _display_safe, _may_exceed_rendered, _strip_hr
from kiro_crew.testing.synthetic_credentials import github_classic

_YAML = "# comment\n- a: 1\n- b: x_y_z"
_README = "Install:\n```sh\npip install x\n```\n**Note** keep it"

# (id, source, the HTML it renders as)
_SPLITTER_READINGS = [
    ("tilde", f"Run:\n\n~~~yaml\n{_YAML}\n~~~\n\ndone", f"Run:\n\n<pre>{_YAML}</pre>\n\ndone"),
    ("four-backticks", f"See:\n\n````md\n{_README}\n````", f"See:\n\n<pre>{_README}</pre>"),
    ("five-backticks", "`````\na\n````\nb\n`````", "<pre>a\n````\nb</pre>"),
    ("four-tildes", "~~~~\n~~~\nx\n~~~\n~~~~", "<pre>~~~\nx\n~~~</pre>"),
    ("longer-closer", "~~~\nx\n~~~~~", "<pre>x</pre>"),
    ("ticks-in-tildes", "~~~\n```py\nx = 1\n```\n~~~", "<pre>```py\nx = 1\n```</pre>"),
    ("three-space-indent", "   ~~~\n# x\n   ~~~", "<pre># x</pre>"),
    ("info-string", "~~~ python {.x}\ncode\n~~~", "<pre>code</pre>"),
    ("escaped", "~~~\n<a> & b\n~~~", "<pre>&lt;a&gt; &amp; b</pre>"),
    ("two-blocks", "~~~\nx\n~~~\n\n~~~\ny\n~~~", "<pre>x</pre>\n\n<pre>y</pre>"),
    ("unclosed-tilde", "intro\n~~~\n# x\n- y", "intro\n<pre># x\n- y</pre>"),
    ("unclosed-four", "intro\n````\n# x\n```", "intro\n<pre># x\n```</pre>"),
    ("in-a-list-item", "- a\n  ~~~\n  # x\n  ~~~", "• a\n<pre>  # x</pre>"),
    ("ticks-around-tildes", "Run: ```bash\n~~~\nls\n```", "Run: ```bash\n<pre>ls\n```</pre>"),
]

_READINGS_AS_BEFORE = [
    ("ticks", f"Run:\n\n```yaml\n{_YAML}\n```\n\ndone", f"Run:\n\n<pre>{_YAML}</pre>\n\ndone"),
    ("tildes-in-ticks", "```\n~~~\nx\n~~~\n```", "<pre>~~~\nx\n~~~</pre>"),
    ("one-line-span", "run ```ls -la``` now", "run <code>ls -la</code> now"),
    ("mid-line-opener", "Run: ```bash\nls\n```\ndone", "Run: <pre>ls</pre>\ndone"),
    ("unclosed-three", "intro\n```\n# x", "intro\n```\n<b>x</b>"),
    ("four-space-indent", "    ~~~\n# x\n    ~~~", "    ~~~\n<b>x</b>\n    ~~~"),
]


@pytest.mark.parametrize(
    ("source", "expected"),
    [pytest.param(source, expected, id=name) for name, source, expected in _SPLITTER_READINGS],
)
def test_a_block_reads_as_the_splitter_reads_it(source: str, expected: str) -> None:
    assert _md_to_telegram_html(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [pytest.param(source, expected, id=name) for name, source, expected in _READINGS_AS_BEFORE],
)
def test_three_backtick_blocks_and_spans_read_as_before(source: str, expected: str) -> None:
    assert _md_to_telegram_html(source) == expected


def test_an_unclosed_opener_hands_the_shared_pattern_no_text_twice(monkeypatch) -> None:
    read: list[int] = []

    class _Counting:
        def sub(self, repl, text):
            read.append(len(text))
            return TELEGRAM_FALLBACK_FENCE.sub(repl, text)

    monkeypatch.setattr(telegram_renderer, "TELEGRAM_FALLBACK_FENCE", counting := _Counting())
    assert renderer_display.TELEGRAM_FALLBACK_FENCE is counting  # via kiro_crew._facade_mirror
    tail = "x ``` y ~~~ z\n" * 8_000
    for opener in ("~~~", "````"):
        read.clear()
        source = f"intro\n{opener}\n{tail}"
        assert _md_to_telegram_html(source) == f"intro\n<pre>{html.escape(tail[:-1])}</pre>"
        assert 0 < sum(read) <= len("intro")


def test_every_chunk_of_a_long_tilde_block_is_one_pre_block() -> None:
    source = "~~~yaml\n" + "".join(f"# c{i}\n- k{i}: v_{i}_w\n" for i in range(300)) + "~~~"
    chunks = _split_markdown(source, 1_000)
    assert len(chunks) > 1
    for chunk in chunks:
        shown = _md_to_telegram_html(chunk)
        assert shown.startswith("<pre>") and shown.endswith("</pre>"), shown[:80]
        assert shown.count("<pre>") == 1
        assert "~~~" not in shown and "<b>" not in shown and "•" not in shown


def test_a_rule_inside_a_tilde_fence_is_kept() -> None:
    source = "a\n---\n~~~yaml\nx: 1\n---\ny: 2\n~~~"
    assert _strip_hr(source) == "a\n\n~~~yaml\nx: 1\n---\ny: 2\n~~~"


@pytest.mark.parametrize("source", ["~~~\nx\n~~~", "  ~~~\nx", "~~~\nab\ncd", "a\n~~~~\nb"])
def test_the_fits_gate_never_passes_a_tilde_block_that_renders_past_the_cap(source: str) -> None:
    rendered = _rendered_len(source)
    for cap in range(1, rendered + 2):
        if rendered > cap:
            assert _may_exceed_rendered(source, cap), (source, cap)


def test_a_key_split_where_the_two_readings_part_is_redacted() -> None:
    # The shared pattern alone pairs the first ``` with the last; the tilde block
    # between them parts them, so the key's line is prose and its ``**`` renders away.
    secret = github_classic()
    source = f"x ```\n{secret[:12]}**{secret[12:]}**\n~~~\nY\n~~~\n```"
    assert _default_redactor(source) == source, "fixture must hide the key from the literal scan"
    shown = html.unescape(re.sub(r"<[^>]+>", "", _md_to_telegram_html(_display_safe(source))))
    assert secret not in shown
    assert _default_redactor(shown) == shown
