"""The look a dashboard snapshot is drawn in: the tab's default theme and Tailwind.

The Dashboard tab does not show a crewmate's page as the gateway composes it. It wraps
the page in its own sandbox document (``website/src/lib/widgetSrcdoc.ts``
``buildSrcdoc``), which adds the person's live theme tokens (``--bg``, ``--card`` and the
rest of ``THEME_VAR_NAMES``) and the same-origin Tailwind v4 runtime. A page that uses
``var(--card)`` or utility classes therefore looks different without them.

A snapshot has no browser to read the person's theme from, so it is drawn in the
dashboard's DEFAULT LIGHT theme: :data:`LIGHT_TOKENS`, copied from the
``[data-theme="light"]`` block of ``website/src/styles/design-tokens.css`` and pinned to
it by a test that fails on drift. A Bot that asks for the dark scheme gets the DEFAULT
DARK theme instead: :data:`DARK_TOKENS`, from the ``[data-theme="dark"]`` block and
pinned the same way, with the body marked ``data-mode="dark"`` as the tab's frame marks
it. A person on another theme pack sees other colours, and the snapshot tool says so.

The Tailwind runtime and its ``</script`` escape are :mod:`kiro_crew.publish_sync`'s,
which inlines the same file for a published widget: one reader, one escape. The body's
padding and font are the frame's own host stylesheet's, as on the tab. The runtime is read from the built package at the moment of the
snapshot and inlined, because the offline run fetches nothing. A source checkout that
has never built the website has no such file, and :func:`look_prefix` says so instead
of drawing a page without it.
"""

from __future__ import annotations

from typing import Final

#: The dashboard's default light theme, for every name the tab hands its frames
#: (``THEME_VAR_NAMES``). Pinned to ``design-tokens.css`` by
#: ``test_dashboard_snapshot.py``.
LIGHT_TOKENS: Final[dict[str, str]] = {
    "--bg": "#fafafa",
    "--bg-elevated": "#ffffff",
    "--bg-hover": "#f0f0f0",
    "--card": "#ffffff",
    "--card-fg": "#18181b",
    "--text": "#3f3f46",
    "--text-strong": "#18181b",
    "--muted": "#6d6d75",
    "--muted-strong": "#52525b",
    "--border": "#e4e4e7",
    "--border-strong": "#d4d4d8",
    "--accent": "#047558",
    "--accent-fg": "#fff",
    "--accent-hover": "#059669",
    "--accent-subtle": "rgba(4,117,88,.12)",
    "--ok": "#16a34a",
    "--ok-subtle": "rgba(22,163,74,.1)",
    "--warn": "#a16207",
    "--warn-subtle": "rgba(161,98,7,.1)",
    "--danger": "#dc2626",
    "--danger-subtle": "rgba(220,38,38,.1)",
    "--info": "#0891b2",
}

#: The dashboard's default dark theme, for the same names. Pinned to the
#: ``[data-theme="dark"]`` block of ``design-tokens.css`` by ``test_dashboard_snapshot.py``.
DARK_TOKENS: Final[dict[str, str]] = {
    "--bg": "#12141a",
    "--bg-elevated": "#1a1d25",
    "--bg-hover": "#262a35",
    "--card": "#181b22",
    "--card-fg": "#f4f4f5",
    "--text": "#e4e4e7",
    "--text-strong": "#fafafa",
    "--muted": "#909098",
    "--muted-strong": "#52525b",
    "--border": "#27272a",
    "--border-strong": "#3f3f46",
    "--accent": "#00d492",
    "--accent-fg": "#000",
    "--accent-hover": "#34d399",
    "--accent-subtle": "rgba(4,117,88,.2)",
    "--ok": "#22c55e",
    "--ok-subtle": "rgba(34,197,94,.12)",
    "--warn": "#eab308",
    "--warn-subtle": "rgba(234,179,8,.12)",
    "--danger": "#ef4444",
    "--danger-subtle": "rgba(239,68,68,.12)",
    "--info": "#0891b2",
}

#: The schemes a snapshot can be drawn in, the default first.
SCHEMES: Final[tuple[str, ...]] = ("light", "dark")

_TOKENS: Final[dict[str, dict[str, str]]] = {"light": LIGHT_TOKENS, "dark": DARK_TOKENS}

#: The tab's aliases for names some pages use (``THEME_VAR_ALIASES``).
ALIASES: Final[dict[str, str]] = {
    "--surface": "--card",
    "--surface-secondary": "--bg-elevated",
}

#: The tab's Tailwind v4 directive block (``TAILWIND_V4_DIRECTIVES``): the ``dark:`` variant
#: reads the body's ``data-mode`` marker (``dashboard_frame.MODE_ATTRIBUTE``).
TAILWIND_DIRECTIVES: Final[str] = (
    "@custom-variant dark (&:where([data-mode=dark], [data-mode=dark] *));"
)

NO_RUNTIME: Final[str] = (
    "this installation has no built Tailwind runtime (static/dist/vendor/"
    "tailwindcss-browser.js), so the page cannot be drawn the way the Dashboard tab draws it"
)


def theme_css(scheme: str = "light") -> str:
    """The tab's theme stylesheet (``buildThemeCss``) over *scheme*'s tokens.

    Without the tab's base body style: the tab puts that ahead of the frame's own
    host stylesheet, which then sets the body's padding and font, and this prefix sits
    after it, so carrying it here would override the frame instead."""
    declarations = [f"{name}:{value}" for name, value in _TOKENS[scheme].items()]
    declarations += [f"{alias}:var({target})" for alias, target in ALIASES.items()]
    return (
        f":root{{{';'.join(declarations)};color-scheme:{scheme}}}"
        "html{background:var(--bg)}body{background:var(--bg);color:var(--text)}"
    )


def _mode_marker(scheme: str) -> str:
    """A script that marks the body with *scheme* the way the tab's frame does, or ``""``.

    The composed document opens its body marked light (``dashboard_frame.OFFLINE_MODE``);
    the marker runs before the Tailwind runtime and the page, so both read the dark mark
    from their first line."""
    from kiro_crew.dashboard_frame import MODE_ATTRIBUTE, OFFLINE_MODE

    if scheme == OFFLINE_MODE:
        return ""
    return f'<script>document.body.setAttribute("{MODE_ATTRIBUTE}","{scheme}")</script>\n'


def look_prefix(scheme: str = "light") -> tuple[str, str]:
    """``(markup, "")`` to put in front of the page, drawn in *scheme* (one of
    :data:`SCHEMES`), or ``("", reason)`` when there is no built runtime to draw it with."""
    from kiro_crew.publish_sync import _SCRIPT_CLOSE_RE, _tailwind_runtime_js

    if scheme not in _TOKENS:
        raise ValueError(f"unknown scheme {scheme!r}")
    runtime = _tailwind_runtime_js()
    if not runtime:
        return "", NO_RUNTIME
    escaped = _SCRIPT_CLOSE_RE.sub(lambda m: "<\\/" + m.group(1), runtime)
    return (
        _mode_marker(scheme) + f'<style type="text/tailwindcss">{TAILWIND_DIRECTIVES}</style>\n'
        f"<style>{theme_css(scheme)}</style>\n"
        f"<script>{escaped}</script>\n",
        "",
    )
