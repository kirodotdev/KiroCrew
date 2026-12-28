"""The built-in palettes a widget frame can receive, read from the web app's stylesheets.

``builtin_skills/widgets/scripts/palettes.json`` is a copy of this, so the lint
measures contrast against the palettes people really use. ``test_widgets_lint``
compares the two; when a palette changes, refresh the copy with::

    python3 test/widget_palettes.py
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "website" / "src"
USE_THEME = WEB / "hooks" / "useTheme.tsx"
WIDGET_SRCDOC = WEB / "lib" / "widgetSrcdoc.ts"
# In the order index.css imports them, which is the cascade order.
PALETTE_SHEETS = (WEB / "styles" / "design-tokens.css", WEB / "styles" / "theme-palettes.css")
COPY = ROOT / "src" / "kiro_crew" / "builtin_skills" / "widgets" / "scripts" / "palettes.json"


def theme_var_names() -> list[str]:
    source = WIDGET_SRCDOC.read_text(encoding="utf-8")
    block = re.search(r"export const THEME_VAR_NAMES = \[(.*?)\] as const", source, re.S)
    assert block, "THEME_VAR_NAMES not found in widgetSrcdoc.ts; update widget_palettes.py"
    return re.findall(r"'(--[a-z-]+)'", block.group(1))


def builtin_themes() -> tuple[str, list[str]]:
    """``(default slug, every built-in slug)`` from ``useTheme.tsx``."""
    hooks = USE_THEME.read_text(encoding="utf-8")
    default = re.search(r"export const DEFAULT_COLOR_THEME: ColorTheme = '([a-z0-9-]+)'", hooks)
    assert default, "DEFAULT_COLOR_THEME not found in useTheme.tsx; update widget_palettes.py"
    block = re.search(r"export const THEMES: ThemeEntry\[\] = \[(.*?)\n\]", hooks, re.S)
    assert block, "THEMES not found in useTheme.tsx; update widget_palettes.py"
    slugs = re.findall(r"\{ value: '([a-z0-9-]+)'", block.group(1))
    assert default.group(1) in slugs
    return default.group(1), slugs


def palette(slug: str, mode: str, names: list[str]) -> dict[str, str]:
    """What the frame receives for *slug* in *mode*: blocks naming ``:root`` or the
    palette's ``data-theme`` value, in source order, so a later one wins."""
    # themeDataAttribute spells the emerald palette as the bare mode.
    attribute = mode if slug == "emerald" else f"{slug}-{mode}"
    wanted = {":root", f'[data-theme="{attribute}"]'}
    declared: dict[str, str] = {}
    for sheet in PALETTE_SHEETS:
        css = re.sub(r"/\*.*?\*/", "", sheet.read_text(encoding="utf-8"), flags=re.S)
        for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
            if wanted & {s.strip() for s in selectors.split(",")}:
                for name, value in re.findall(r"(--[a-z0-9-]+)\s*:\s*([^;]+)", body):
                    declared[name] = value.strip()
    missing = [name for name in names if name not in declared]
    assert not missing, f"{attribute} sets no {missing}"
    return {name: declared[name] for name in names}


def expected() -> dict[str, object]:
    names = theme_var_names()
    default, slugs = builtin_themes()
    return {
        "default": default,
        "light": {default: palette(default, "light", names)},
        "dark": {slug: palette(slug, "dark", names) for slug in slugs},
    }


def render() -> str:
    """The copy's text: one palette per line, so a palette change is a one-line diff."""
    data = expected()
    lines = ["{", f' "default": {json.dumps(data["default"])},']
    for mode in ("light", "dark"):
        palettes: dict[str, dict[str, str]] = data[mode]  # type: ignore[assignment]
        rows = [f"  {json.dumps(slug)}: {json.dumps(vars_)}" for slug, vars_ in palettes.items()]
        tail = "," if mode == "light" else ""
        lines += [f' "{mode}": {{', ",\n".join(rows), f" }}{tail}"]
    lines.append("}")
    text = "\n".join(lines) + "\n"
    assert json.loads(text) == data
    return text


if __name__ == "__main__":
    COPY.write_text(render(), encoding="utf-8")
    print(f"wrote {COPY}")
