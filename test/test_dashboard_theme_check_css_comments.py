"""A CSS comment in a page's styles is white space to the browser, and the colour checks
that ride the ``dashboard_save`` reply must read it the same way.

``theme_warnings`` splits the CSS on braces, so a comment written between two rules
(``/* Board */``) became part of the next rule's selector. The ancestor match then failed:
a paired chalkboard got the one-scheme warning, and a painted surface whose text keeps the
tab's colours lost its warning. A comment that only mentions a scheme marker turned the
whole colour check off.
"""

from __future__ import annotations

from conftest import assert_rejected_without_backtracking
from kiro_crew.dashboard.handlers import dashboard_page_checks as checks


def _package(css: str) -> dict:
    return {
        "theme": {"css": css},
        "view": {"html": '<div class="board"><h1>Week</h1><p>notes</p></div>'},
    }


def _with_and_without_comments(plain: str, commented: str) -> tuple[list[str], list[str]]:
    return checks.theme_warnings(_package(plain)), checks.theme_warnings(_package(commented))


def test_a_comment_before_a_rule_does_not_flag_a_paired_chalkboard() -> None:
    plain = ".board { background: #111; }\n.board h1 { color: #fff; }"
    commented = (
        "/* The board */\n.board { background: #111; }\n"
        "/* Heading on the board */\n.board h1 { color: #fff; }"
    )
    without, with_ = _with_and_without_comments(plain, commented)
    assert without == []
    assert with_ == without


def test_a_comment_before_a_surface_keeps_its_painted_surface_warning() -> None:
    plain = ".card { background: #fafafa; }\n.card p { color: var(--text); }"
    for commented in (
        "/* card */ .card { background: #fafafa; }\n.card p { color: var(--text); }",
        ".card { background: #fafafa; }\n/* body text */ .card p { color: var(--text); }",
    ):
        without, with_ = _with_and_without_comments(plain, commented)
        assert len(without) == 1 and without[0].startswith("Colour check on .card:")
        assert with_ == without


def test_a_commented_out_declaration_is_not_read() -> None:
    plain = ".board { background: #111; }\n.board h1 { color: #fff; }"
    commented = ".board { background: #111; }\n.board h1 { /* color: #333; */ color: #fff; }"
    without, with_ = _with_and_without_comments(plain, commented)
    assert with_ == without
    gone = ".note { /* color: #e8e8e8; */ color: var(--text); }"
    assert checks.theme_warnings(_package(gone)) == []


def test_a_comment_naming_a_scheme_marker_does_not_turn_the_check_off() -> None:
    plain = ".note { color: #e8e8e8; }"
    commented = "/* TODO: a prefers-color-scheme block */\n.note { color: #e8e8e8; }"
    without, with_ = _with_and_without_comments(plain, commented)
    assert without == [checks.THEME_ONE_SCHEME]
    assert with_ == without


def test_an_unclosed_comment_runs_to_the_end_of_its_sheet_and_is_read_in_linear_time() -> None:
    css = ".board { background: #111; }\n.board h1 { color: #fff; }\n/* trailing"
    assert checks.theme_warnings(_package(css)) == []
    # theme.css and each <style> are separate sheets: an unclosed comment in one
    # leaves the next sheet's rules live.
    package = {"theme": {"css": css}, "view": {"html": "<style>.note{color:#e8e8e8}</style>"}}
    assert checks.theme_warnings(package) == [checks.THEME_ONE_SCHEME]

    def stripped(text: str) -> None:
        assert "/*" not in checks._strip_comments(text)

    assert_rejected_without_backtracking(stripped, lambda n: "/*" * n)
    assert_rejected_without_backtracking(stripped, lambda n: "/* " + "*" * n)


def test_comments_inside_a_style_element_are_skipped_by_every_check() -> None:
    def page(style: str) -> dict:
        return {"theme": {}, "view": {"html": f"<style>{style}</style><p>x</p>"}}

    commented_font = "body { /* font-family: Futura; */ font-family: var(--font-sans); }"
    assert checks.theme_warnings(page(commented_font)) == []
    commented_var = ".a { /* color: var(--old, #e8e8e8); */ color: var(--text); }"
    assert checks.theme_warnings(page(commented_var)) == []
    # A style that is commented out whole defines nothing and uses nothing.
    gone = "/* :root { --x: #fff; } .a { color: var(--x, #eee); } */"
    assert checks.theme_warnings(page(gone)) == []


def test_a_comment_opener_inside_a_string_is_text() -> None:
    """``content: "/*"`` is a string, so the rule after it is still read."""
    plain = ".note { color: #e8e8e8; }"
    quoted = ".a::before { content: \"/*\"; }\n.b::after { content: '/*'; }\n" + plain
    without, with_ = _with_and_without_comments(plain, quoted)
    assert without == [checks.THEME_ONE_SCHEME]
    assert with_ == without
    # A comment that holds a quote is still a comment, and an unclosed string ends at
    # its line, as CSS reads it.
    assert checks._strip_comments("/* it's */.a{}") == " .a{}"
    assert checks._strip_comments('.a{content:"x\n/* c */.b{}') == '.a{content:"x\n .b{}'
    # An unquoted url() is one token, so a ``/*`` in it is part of the address.
    assert checks._strip_comments(".a{background:url(x/*y.png)} /* c */") == (
        ".a{background:url(x/*y.png)}  "
    )

    def kept(text: str) -> None:
        assert checks._strip_comments(text) == text

    assert_rejected_without_backtracking(kept, lambda n: '"' * n + "'\\" * n)
    assert_rejected_without_backtracking(kept, lambda n: "url(" * n)
