"""Tests for the look a ``dashboard_snapshot`` draws the page in.

:mod:`kiro_crew.dashboard_snapshot_look` gives the page the Dashboard's own default light or
dark tokens, the built Tailwind runtime and, for the dark look, the body's dark mark. These
tests pin each to the tab's own source, so the picture keeps matching what the tab draws.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import dashboard_frame, dashboard_snapshot_look


def _read() -> dict[str, Any]:
    return dashboard_frame.read_payload({"open_prs": 7}, agentic=[], seq=1)


def test_the_look_inlines_the_built_runtime_and_the_light_tokens(monkeypatch, tmp_path):
    """The runtime is publish_sync's, escaped in any casing, as a published widget is."""
    from kiro_crew import publish_sync

    runtime = tmp_path / "tailwindcss-browser.js"
    runtime.write_text('var s="</script>",t="</SCRIPT>";tw()')
    monkeypatch.setattr(publish_sync, "_TAILWIND_RUNTIME_FILE", runtime)

    markup, reason = dashboard_snapshot_look.look_prefix()

    assert reason == ""
    assert '<script>var s="<\\/script>",t="<\\/SCRIPT>";tw()</script>' in markup
    assert "--card:#ffffff" in markup and "color-scheme:light" in markup
    assert "--surface:var(--card)" in markup
    # The frame's host stylesheet sets the body's padding and font, as on the tab; the
    # prefix comes after it, so it must not set them again.
    assert "padding" not in markup and "font-family" not in markup


def test_the_look_without_a_built_runtime_names_the_missing_file(monkeypatch, tmp_path):
    from kiro_crew import publish_sync

    monkeypatch.setattr(publish_sync, "_TAILWIND_RUNTIME_FILE", tmp_path / "absent.js")

    assert dashboard_snapshot_look.look_prefix() == ("", dashboard_snapshot_look.NO_RUNTIME)


_WEBSITE = Path(__file__).resolve().parents[1] / "website" / "src"


def _light_block() -> dict[str, str]:
    return _theme_block('[data-theme="light"],[data-theme="amber-light"]{')


def _theme_block(selector: str) -> dict[str, str]:
    css = (_WEBSITE / "styles" / "design-tokens.css").read_text(encoding="utf-8")
    start = css.index(selector)
    body = css[css.index("{", start) + 1 : css.index("}", start)]
    pairs = (d.split(":", 1) for d in body.replace("\n", "").split(";") if ":" in d)
    return {name.strip(): value.strip() for name, value in pairs}


def test_the_light_tokens_are_the_dashboards_own_light_theme():
    """One source of truth: a palette change in design-tokens.css reddens this."""
    light = _light_block()
    assert {name: light[name] for name in dashboard_snapshot_look.LIGHT_TOKENS} == (
        dashboard_snapshot_look.LIGHT_TOKENS
    )


def test_the_dark_tokens_are_the_dashboards_own_dark_theme():
    """The same pin for the dark look, against the default dark block."""
    dark = _theme_block(':root,[data-theme="dark"],[data-theme="amber-dark"]{')
    assert list(dashboard_snapshot_look.DARK_TOKENS) == list(dashboard_snapshot_look.LIGHT_TOKENS)
    assert {name: dark[name] for name in dashboard_snapshot_look.DARK_TOKENS} == (
        dashboard_snapshot_look.DARK_TOKENS
    )


def _runtime(monkeypatch, tmp_path) -> None:
    from kiro_crew import publish_sync

    runtime = tmp_path / "tailwindcss-browser.js"
    runtime.write_text("tw()")
    monkeypatch.setattr(publish_sync, "_TAILWIND_RUNTIME_FILE", runtime)


def test_the_dark_look_marks_the_body_first_and_the_light_look_leaves_it(monkeypatch, tmp_path):
    """The composed body opens marked light; a dark look marks it again before any script
    of the runtime or the page reads it."""
    _runtime(monkeypatch, tmp_path)

    dark, reason = dashboard_snapshot_look.look_prefix("dark")
    light, _ = dashboard_snapshot_look.look_prefix("light")

    assert reason == ""
    assert dark.startswith('<script>document.body.setAttribute("data-mode","dark")</script>\n')
    assert "--card:#181b22" in dark and "color-scheme:dark" in dark
    assert "setAttribute" not in light and "color-scheme:light" in light
    assert light == dashboard_snapshot_look.look_prefix()[0]
    with pytest.raises(ValueError):
        dashboard_snapshot_look.look_prefix("sepia")


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_framed_look_lands_inside_the_composed_body(scheme, monkeypatch, tmp_path):
    """Through the real composer: the marker runs inside the body, after it opens light."""
    _runtime(monkeypatch, tmp_path)
    markup, _ = dashboard_snapshot_look.look_prefix(scheme)

    html = dashboard_frame.compose(markup + "<p>x</p>", _read(), "t")

    body = html.index('<body data-mode="light">')
    marker = html.find('setAttribute("data-mode","dark")')
    assert (marker > body) is (scheme == "dark")
    assert html.index(f"color-scheme:{scheme}") > body


def test_a_dark_snapshot_matches_the_tab_because_a_dashboard_page_never_falls_back_light():
    """The tab draws a light-canvas widget light on a dark dashboard, but never a
    Dashboard page: the composed body opens with the host's own style block, whose
    ``var(--`` reference is the first gate the tab's heuristic refuses on. So a dark
    snapshot of a page written all ``bg-white`` is still what the tab shows."""
    tab = (_WEBSITE / "lib" / "widgetSrcdoc.ts").read_text(encoding="utf-8")
    assert r"if (/var\(\s*--/.test(styled)) return false" in tab

    body = dashboard_frame.compose_body('<div class="bg-white text-black">x</div>', _read())

    style = body[body.index("<style>") + len("<style>") : body.index("</style>")]
    assert re.search(r"var\(\s*--", style)


def test_the_look_names_what_the_tabs_frame_builder_names():
    """The token names, aliases and Tailwind block the tab's frame uses."""
    import re

    ts = (_WEBSITE / "lib" / "widgetSrcdoc.ts").read_text(encoding="utf-8")
    names = re.search(r"THEME_VAR_NAMES = \[(.*?)\] as const", ts, re.S).group(1)
    assert re.findall(r"'(--[\w-]+)'", names) == list(dashboard_snapshot_look.LIGHT_TOKENS)
    aliases = re.search(r"THEME_VAR_ALIASES[^{]*= \{(.*?)\}", ts, re.S).group(1)
    assert dict(re.findall(r"'(--[\w-]+)': '(--[\w-]+)'", aliases)) == (
        dashboard_snapshot_look.ALIASES
    )
    directives = re.search(r"const TAILWIND_V4_DIRECTIVES =\s*'([^']*)'", ts).group(1)
    assert directives == dashboard_snapshot_look.TAILWIND_DIRECTIVES
