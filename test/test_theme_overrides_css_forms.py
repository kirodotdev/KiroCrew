"""overrides.css install check against CSS forms the browser applies.

The hostile rows are the forms a browser applies while the old text gate let
them through: CSS Nesting outer declarations, escaped names/values, z-index
through var(), covers in %/dynamic viewport units/logical insets, and
image-set() strings. The legit rows are uses the bundled packs and the theming
contract rely on; they must keep installing.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from theme_install_helpers import _make_tiered

from kiro_crew.dashboard.theme_validate import _validate_overrides_css, _validate_theme_dir

_OFFICIAL = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "official_themes"

HOSTILE = {
    "nested-outer-display-none": ".topbar{display:none;&:hover{color:red}}",
    "nested-outer-zindex": ".topbar{z-index:99999;&:hover{color:red}}",
    "nested-sibling-display-none": ".topbar{color:red;& ~ .sidebar{display:none}}",
    "nested-in-media": ".topbar{color:red;@media (min-width:1px){display:none}}",
    "escaped-property": ".topbar{displ\\61 y:none}",
    "escaped-value": ".topbar{display:n\\6f ne}",
    "escaped-zindex-name": ".topbar{z-\\69 ndex:99999}",
    "zindex-var": ".topbar{--z:99999;z-index:var(--z)}",
    "zindex-calc": ".topbar{z-index:calc(9999 + 1)}",
    "zindex-invalid-duplicate": ".topbar{z-index:99999;z-index:bogus}",
    "cover-percent": ".topbar{position:fixed;top:0;left:0;width:100%;height:100%}",
    "cover-dvw-dvh": ".topbar{position:fixed;width:100dvw;height:100dvh}",
    "cover-logical-insets": ".topbar{position:fixed;inset-block:0;inset-inline:0}",
    "cover-logical-longhands": (
        ".topbar{position:fixed;inset-block-start:0;inset-block-end:0;"
        "inset-inline-start:0;inset-inline-end:0}"
    ),
    "cover-var-width": ".topbar{position:fixed;width:var(--w)}",
    "cover-calc-width": ".topbar{position:fixed;width:calc(100vw - 1px)}",
    "image-set-https": '.topbar{background-image:image-set("https://e.example/x.png" 1x)}',
    "webkit-image-set-protocol-relative": (
        ".topbar{background-image:-webkit-image-set('//e.example/x.png' 1x)}"
    ),
    "nested-media-with-rule": ".topbar{color:red;@media all{z-index:99999;&:hover{color:blue}}}",
    "nested-media-trailing-decl": ".topbar{color:red;@media all{&:hover{color:blue}display:none}}",
    "important-with-space": ".topbar{z-index:99999 ! important}",
    "image-set-after-nested-function": (
        ".topbar{background-image:image-set(linear-gradient(rgba(0,0,0,0),red) 2x,"
        ' "https://e.example/x.png" 1x)}'
    ),
    "image-set-through-var": (
        '.topbar{--u:"https://e.example/x.png";background-image:image-set(var(--u) 1x)}'
    ),
    "cover-min-of-large-lengths": ".topbar{position:fixed;width:min(100vw,100%)}",
    "cover-clamp-large-floor": ".topbar{position:fixed;width:clamp(100vw,1px,2px)}",
    "cover-calc-scaled-up": ".topbar{position:fixed;width:calc(2 * 30vw)}",
    "cover-calc-sum": ".topbar{position:fixed;width:calc(30% + 30%)}",
    "bad-url-hides-nested-rule": ".topbar{--x:url(a(b);& .approval-card button{opacity:0}}",
    "bad-string-hides-nested-rule": (
        '.topbar{color:red;--a:"q\n;& .approval-card button{opacity:0} --z:"}'
    ),
    "escaped-image-set-beside-literal": (
        '.topbar{background-image:image-set("a.png" 1x),'
        '\\69mage-set("https://e.example/x.png" 1x)}'
    ),
    "image-set-after-unterminated-string": (
        '.topbar{--b:"x\n;background-image:image-set("https://e.example/x.png" 1x);--c:"y\n}'
    ),
    "image-set-escaped-scheme": '.topbar{background-image:image-set("\\68ttps://e.example/x.png" 1x)}',
    "image-set-escaped-name": '.topbar{background-image:\\69mage-set("https://e.example/x.png" 1x)}',
    "image-set-after-data-string": (
        '.topbar{background-image:image-set("data:image/png;base64,AA" 1x,'
        ' "https://e.example/x.png" 2x)}'
    ),
    # A backslash before a quote outside a string opens no string, so the
    # external image-set() after it is still read.
    "image-set-after-escaped-dquote": (
        '.topbar{x:\\"} .topbar{background-image:image-set("http://evil/x.png" 1x)}'
    ),
    "image-set-after-escaped-squote": (
        ".topbar{x:\\'} .topbar{background-image:image-set('http://evil/x.png' 1x)}"
    ),
    "image-set-between-escaped-dquotes": (
        '.topbar{x:\\"} .topbar{background-image:image-set("http://evil/x.png" 1x)}'
        ' .topbar{y:\\"}'
    ),
    "image-set-after-escaped-squote-dquoted-url": (
        '.topbar{x:\\\'} .topbar{background-image:image-set("http://evil/x.png" 1x)}'
    ),
    "image-set-after-escaped-dquote-in-ident": (
        '.topbar{--a:a\\"; background-image:image-set("https://evil.example/x.png" 1x);--b:"z"}'
    ),
    # An escaped tab, LF or CR in the scheme decodes to a char the URL parser
    # drops, so the browser still fetches `https://…`.
    "image-set-scheme-escaped-tab": '.topbar{background-image:image-set("ht\\9tps://evil.example/x.png" 1x)}',
    "image-set-scheme-escaped-lf": '.topbar{background-image:image-set("ht\\a tps://evil.example/x.png" 1x)}',
    "image-set-scheme-escaped-cr": '.topbar{background-image:image-set("ht\\d tps://evil.example/x.png" 1x)}',
    "image-set-slashes-escaped-tab": '.topbar{background-image:image-set("https:/\\9/evil.example/x.png" 1x)}',
    # An escape outside a string that decodes to a quote or brace is text to the
    # browser but a string or rule boundary to the block scanners; an escaped
    # `url` name is a url token whose bad-url swallows input up to `)`.
    # A comment inside a z-index value splits it; it is not one integer.
    "zindex-split-by-comment": ".topbar{z-index:99999/**/9}",
    "zindex-sign-split-by-comment": ".topbar{z-index:+/**/99999}",
    # An unclosed comment runs to the end of the sheet in the browser, so the
    # value before it applies; these checks read `99999/*` as text.
    "zindex-before-unclosed-comment": ".topbar{z-index:99999/*}",
    "display-none-before-unclosed-comment": ".topbar{display:none/*}",
    "pointer-events-none-before-unclosed-comment": ".topbar{pointer-events:none/*}",
    "fixed-cover-before-unclosed-comment": ".topbar{position:fixed;inset:0/*}",
    # display, pointer-events and position set through var() resolve elsewhere.
    "display-none-through-var": ".topbar{--d:none;display:var(--d)}",
    "pointer-events-none-through-var": ".topbar{--p:none;pointer-events:var(--p)}",
    "position-fixed-through-var": ".topbar{--p:fixed;position:var(--p);inset:0}",
    "escaped-dquote-hides-rule": '.sidebar{x:\\"} .approval-card button{opacity:0} .sidebar{y:""}',
    "escaped-squote-hides-rule": ".sidebar{x:\\'} .approval-card button{opacity:0} .sidebar{y:''}",
    "escaped-brace-hides-rule": ".sidebar{x:a\\}} .approval-card button{opacity:0}",
    "escaped-url-name-hides-rule": (
        '.topbar{background:\\75rl(x}\n.sidebar{--x:")} .approval-card button{opacity:0} .q{"}'
    ),
}

# Refused before this change too; they must stay refused.
CONTROLS = {
    "flat-display-none": ".topbar{display:none}",
    "external-url": ".topbar{background:url(https://e.example/x.png)}",
    "fixed-inset-zero": ".topbar{position:fixed;inset:0}",
    "flat-zindex": ".topbar{z-index:99999}",
    "cover-vw-lvh": ".topbar{position:fixed;width:100vw;height:100lvh}",
    # A quoted `/*` opens no comment, so the rule after it is still read.
    "cover-after-quoted-comment-opener": (
        '.topbar::before{content:"/*"} .topbar{position:fixed;inset:0} /* */'
    ),
}

# A quoted `/*` before a real comment must not hide an escaped denied token from
# the denylist's comment strip (refused before the string-aware strip, too).
_QUOTED_OPENER = '.a::before{content:"/*"} .b{%s} /* */'
CONTROLS.update(
    {
        f"denied-after-quoted-comment-opener-{i}": _QUOTED_OPENER % body
        for i, body in enumerate(
            [
                "background:u\\72l(http://evil/x.png)",
                "background:url(ht\\74p://evil/x.png)",
                "background:url(\\2f\\2f evil/x.png)",
                'background:url("ht\\74p://evil/x.png")',
                "x:e\\78pression(alert(1))",
                "-moz-bindin\\67:url(a.xml)",
                "background:\\75rl(//evil/x.png)",
            ]
        )
    }
)


LEGIT = {
    "benign-color": ".topbar{color:#123456}",
    "nested-allowlisted": ".topbar{color:red;&:hover{color:blue}}",
    "nested-media-allowlisted": ".topbar{color:red;@media (min-width:1px){color:blue}}",
    "zindex-negative": ".input-area::before{z-index:-1}",
    "zindex-auto": ".topbar{z-index:auto}",
    "zindex-ceiling": ".topbar{z-index:9999}",
    # The official packs' absolute art: var() and calc(100% - var()) in layout.
    "absolute-var-calc": (
        ".input-area::before{position:absolute;left:var(--x);"
        "width:calc(100% - var(--w));height:clamp(40px,8vw,90px)}"
    ),
    "image-set-data-and-relative": (
        '.topbar{background-image:image-set("data:image/png;base64,AA" 1x,'
        ' "../branding/a.png" 2x)}'
    ),
    "scanline": "body::before,body::after{position:fixed;inset:0;pointer-events:none}",
    "fixed-full-height-strip": ".topbar{position:fixed;inset:0 auto;width:4px}",
    "fixed-badge": ".topbar{position:fixed;right:8px;bottom:8px;width:40px;height:40px}",
    "fixed-badge-capped-by-min": (
        ".topbar{position:fixed;right:8px;bottom:8px;width:min(40px,100%);"
        "height:clamp(10px,5vh,40px)}"
    ),
    "fixed-quarter-width": ".topbar{position:fixed;width:calc(100% / 4);height:32px}",
    "fixed-quarter-width-after-gutter": ".topbar{position:fixed;width:calc((100% - 32px) / 4)}",
    "fixed-quarter-width-by-sum": ".topbar{position:fixed;width:calc(100% / (2 + 2))}",
    "url-with-trailing-newline": ".topbar{background:url(a.png\n)}",
    "url-with-hex-escape": ".topbar{background:url(../branding/lo\\67 o.svg)}",
    "image-set-shown-in-escaped-quotes": '.topbar::before{content:"CSS example: \\"image-set(var(--art))\\""}',
    "fixed-badge-clamp": ".topbar{position:fixed;width:clamp(16px,32px,100%)}",
    "commented-out-image-set": "/* background-image: image-set(var(--art) 1x); */ .topbar{color:red}",
    "image-set-named-in-a-string": '.topbar::before{content:"image-set(var(--x))"}',
    "fixed-badge-safe-area": ".topbar{position:fixed;inset:auto 8px env(safe-area-inset-bottom) auto}",
    "escaped-harmless": ".topbar{c\\6flor:red}",
    "content-with-slashes": '.topbar::before{content:"// note"}',
    "quoted-comment-opener-before-comment": (
        '.topbar::before{content:"src/*.ts"}\n/* Colors */\n.topbar{color:red}'
    ),
    "comment-holding-a-quote": "/* don't */ .topbar{color:red}",
    "escaped-quote-outside-string-before-comment": (
        ".topbar{background:url(../branding/owner\\'s.svg)} /* owner's badge */"
    ),
}


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_hostile_form_refused(name: str) -> None:
    assert _validate_overrides_css(HOSTILE[name]) is not None


@pytest.mark.parametrize("name", sorted(CONTROLS))
def test_control_form_still_refused(name: str) -> None:
    assert _validate_overrides_css(CONTROLS[name]) is not None


@pytest.mark.parametrize("name", sorted(LEGIT))
def test_legit_form_still_accepted(name: str) -> None:
    assert _validate_overrides_css(LEGIT[name], enforce_font_pins=True) is None


@pytest.mark.parametrize("name", ["nested-outer-display-none", "escaped-property", "zindex-var"])
def test_hostile_pack_refused_at_install(tmp_path: Path, name: str) -> None:
    d = _make_tiered(tmp_path, level=1, extra={"styles/overrides.css": HOSTILE[name]})
    summary, err = _validate_theme_dir(d, installing=True)
    assert summary is None and err is not None


def test_nested_allowlisted_pack_installs(tmp_path: Path) -> None:
    d = _make_tiered(tmp_path, level=1, extra={"styles/overrides.css": LEGIT["nested-allowlisted"]})
    summary, err = _validate_theme_dir(d, installing=True)
    assert err is None and summary is not None


@pytest.mark.parametrize("slug", ["kiro-christmas", "kiro-new-year"])
def test_official_pack_overrides_still_pass(slug: str) -> None:
    css = (_OFFICIAL / slug / "styles" / "overrides.css").read_text(encoding="utf-8")
    assert _validate_overrides_css(css, enforce_font_pins=True) is None


def test_nested_selector_lists_past_the_cap_refused() -> None:
    # 17 x 17 resolved selectors > 256: refused instead of growing per level.
    group = ",".join([".topbar"] * 17)
    err = _validate_overrides_css(f"{group}{{color:red;{group}{{color:blue}}}}")
    assert err is not None and "too deeply" in err


def test_nested_parent_copies_past_the_text_cap_refused() -> None:
    # One selector per level, but each `&` copies the parent: 20x per level.
    css = ".topbar{" + ("&" * 20 + "{") * 7 + "color:red" + "}" * 8
    err = _validate_overrides_css(css)
    assert err is not None and "too deeply" in err


def test_deeply_nested_size_functions_refuse_without_crashing() -> None:
    width = "min(" * 3000 + "1px" + ")" * 3000
    err = _validate_overrides_css(f".topbar{{position:fixed;width:{width}}}")
    assert err is not None and "viewport-covering" in err


def test_deeply_nested_calc_parentheses_refuse_without_crashing() -> None:
    width = "calc(" + "(" * 5000 + "100%" + ")" * 5000 + ")"
    err = _validate_overrides_css(f".topbar{{position:fixed;width:{width}}}")
    assert err is not None and "viewport-covering" in err


def test_refusal_line_counts_past_a_quoted_comment_opener() -> None:
    err = _validate_overrides_css(
        '.topbar::before{content:"/*"}\n/* a\nb */\n.topbar{\n  & ~ .sidebar{display:none}\n}\n'
    )
    assert err is not None and "line 5" in err, err


def test_nested_refusal_names_the_rule_line() -> None:
    err = _validate_overrides_css(
        ".a{color:red}\n.topbar{\n  color:red;\n  & ~ .sidebar{display:none}\n}\n"
    )
    assert err is not None and "line 4" in err, err


def test_only_css_whitespace_ends_a_hex_escape() -> None:
    # The CSS tokenizer ends a hex escape at one space, tab, LF, CR or FF only;
    # the runtime decoder uses the same set.
    from kiro_crew.dashboard.theme_css_layout import _decode_css_escapes

    assert _decode_css_escapes("\\75 rl") == "url"
    assert _decode_css_escapes("\\75\x0brl") == "u\x0brl"
    assert _decode_css_escapes("\\75\u3000rl") == "u\u3000rl"
