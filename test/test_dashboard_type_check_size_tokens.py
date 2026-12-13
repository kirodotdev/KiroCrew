"""The type check in the ``dashboard_save`` reply counts a theme token as a font family
only when it holds one.

``font_warnings`` read every theme token whose name holds ``font`` as a
``font-family``, so a page that builds its type hierarchy with size and weight tokens,
as the dashboard skill tells it to, was told ``14px names a typeface`` and that it sets
three font families when it sets one.
"""

from __future__ import annotations

from conftest import assert_rejected_without_backtracking
from kiro_crew.dashboard.handlers import dashboard_page_checks as checks


def _type_lines(tokens: dict[str, str], css: str = "") -> list[str]:
    package = {"theme": {"tokens": tokens, "css": css}, "view": {"html": "<h1>Week</h1><p>x</p>"}}
    return [w for w in checks.theme_warnings(package) if w.startswith("Type check")]


def test_size_and_weight_tokens_are_not_typefaces() -> None:
    body = "body { font-family: var(--font-sans); } h1 { font-size: var(--font-size-lg); }"
    assert _type_lines({"--font-size": "14px"}, body) == []
    assert _type_lines({"--font-weight": "600"}, body) == []
    assert _type_lines({"--font-weight-strong": "bold", "--font-style-note": "italic"}, body) == []
    assert _type_lines({"--font-scale": "1.2"}, body) == []


def test_a_size_scale_beside_one_family_is_not_three_families() -> None:
    tokens = {
        "--font-size-sm": "0.875rem",
        "--font-size-lg": "1.25rem",
        "--font-weight-bold": "700",
        "--font-mono": "ui-monospace, monospace",
    }
    css = "body { font-family: var(--font-sans); } code { font-family: var(--font-mono); }"
    assert _type_lines(tokens, css) == []


def test_a_family_token_still_counts() -> None:
    (line,) = _type_lines({"--font-display": "Futura", "--font-size": "14px"})
    assert "futura names a typeface" in line
    assert "14px" not in line
    css = (
        "body { font-family: var(--font-sans); } h1 { font-family: var(--font-serif); }"
        " code { font-family: var(--font-mono); }"
    )
    (pairing,) = _type_lines({"--font-size": "14px"}, css)
    assert pairing.startswith("Type check: this page sets 3 font families (sans, serif, mono)")


def test_a_property_word_inside_a_longer_word_does_not_hide_a_family() -> None:
    (line,) = _type_lines({"--font-family-featured": "Futura"})
    assert "futura names a typeface" in line


def test_a_numeric_function_is_not_a_typeface() -> None:
    assert _type_lines({"--font-body": "clamp(0.875rem, 1vw, 1rem)"}) == []
    assert _type_lines({"--font-body": "calc(1rem + 2px)"}) == []


def test_a_typeface_after_a_numeric_function_size_still_counts() -> None:
    (line,) = _type_lines({"--font-body": "clamp(0.875rem, 1vw, 1rem) Inter, sans-serif"})
    assert "inter names a typeface" in line and "clamp" not in line
    (line,) = _type_lines({"--font-hero": "600 calc(1rem + max(2px, 1vw))/1.2 Futura, serif"})
    assert "futura names a typeface" in line and "calc" not in line
    (line,) = _type_lines({"--font-body": "CLAMP(1rem,2vw,3rem) Inter, sans-serif"})
    assert "inter names a typeface" in line

    def no_family(text: str) -> None:
        assert checks._font_families(text, True) == []

    assert_rejected_without_backtracking(no_family, lambda n: " calc(" * n)
    assert_rejected_without_backtracking(no_family, lambda n: " clamp(" + "(1)" * n)


def test_a_shorthand_token_still_names_its_typeface() -> None:
    (line,) = _type_lines({"--font-body": "600 1rem/1.4 Inter, sans-serif"})
    assert "inter names a typeface" in line
    (line,) = _type_lines({"--font-note": "italic 600 1rem Inter, serif"})
    assert "inter names a typeface" in line and "italic" not in line


def test_a_camel_case_property_name_is_not_a_family() -> None:
    assert _type_lines({"fontWeight": "bold", "fontStyle": "italic", "fontSize": "14px"}) == []
