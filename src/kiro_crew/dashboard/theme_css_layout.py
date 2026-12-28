"""overrides.css layout denylist (§4.2/§5.1) and the CSS escape decoder it uses.

Split out of ``theme_validate`` (which imports from here, never the reverse) so
the layout check can read values the way a browser does without growing that
module past the file-line cap. Pure functions, no I/O.
"""

from __future__ import annotations

import re

_THEME_OVERLAY_MAX_ZINDEX = 9999
# Only CSS whitespace (space, tab, LF, CR, FF) ends a hex escape; Python `\s`
# also takes \v, \x1c-\x1f and other Unicode spaces. Mirrors `themeCss.ts`.
_CSS_ESCAPE_RE = re.compile(r"\\(?:([0-9a-fA-F]{1,6})[ \t\n\r\f]?|(.))", re.DOTALL)


def _decode_css_escapes(s: str) -> str:
    """Decode CSS escape sequences (``\\75`` → ``u``, ``\\.`` → the char) as a
    browser tokenizer would, so the denylist sees the real tokens."""

    def _repl(m: "re.Match[str]") -> str:
        if m.group(1) is not None:
            try:
                return chr(int(m.group(1), 16))
            except (ValueError, OverflowError):
                return ""
        return m.group(2) or ""

    return _CSS_ESCAPE_RE.sub(_repl, s)


_CSS_IMAGE_SET_RE = re.compile(r"image-set\s*\(", re.IGNORECASE)
_CSS_EXTERNAL_STRING_RE = re.compile(r"['\"][\s\x00-\x20]*(?:https?:)?//", re.IGNORECASE)
# The URL parser drops every ASCII tab, LF and CR in a URL and leading C0
# controls and spaces, so `"ht\9tps://…"` (a decoded tab) is `https://…`.
_URL_IGNORED_CHARS = str.maketrans("", "", "\t\n\r")


def _css_skip_quoted(text: str, i: int) -> int:
    """Index just past the quoted string starting at ``text[i]``. An unescaped
    newline ends it, as a CSS tokenizer ends a bad string there, so text after it
    is read as CSS again rather than hidden inside a string."""
    quote, n = text[i], len(text)
    i += 1
    while i < n and text[i] != quote:
        if text[i] in "\n\r\f":
            return i
        i += 2 if text[i] == "\\" else 1
    return i + 1


def _css_comment_spans(text: str) -> list[tuple[int, int]]:
    """``(start, end)`` of each closed ``/* ... */`` comment outside a string.

    A ``/*`` inside a quoted value (``content:"src/*.ts"``) is text, not a
    comment, as a CSS tokenizer reads it; strings end as ``_css_skip_quoted``
    ends them, and a backslash outside a string escapes the next char. An
    unclosed ``/*`` is left as text. Mirrors the frontend ``_stripComments`` in
    ``website/src/hooks/themeCss.ts``."""
    spans: list[tuple[int, int]] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2  # an escaped char (`owner\'s`) is text: no quote, no comment
        elif c in "\"'":
            i = _css_skip_quoted(text, i)
        elif c == "/" and text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end == -1:
                break
            spans.append((i, end + 2))
            i = end + 2
        else:
            i += 1
    return spans


def _css_strip_comments(text: str, repl: str = " ") -> str:
    """``text`` with each comment of ``_css_comment_spans`` replaced by ``repl``."""
    out: list[str] = []
    at = 0
    for start, end in _css_comment_spans(text):
        out.append(text[at:start])
        out.append(repl)
        at = end
    out.append(text[at:])
    return "".join(out)


# One identifier run, escapes included, consumed whole so the scan stays linear.
_CSS_IDENT_RUN_RE = re.compile(r"(?:[\w-]|\\[0-9a-fA-F]{1,6}[ \t\n\r\f]?|\\[^\n\r\f0-9a-fA-F])+")


def _css_bad_token(text: str) -> str | None:
    """A token the browser reads differently from these checks, or None.

    An unescaped newline inside a string makes a bad string, and a ``(``, a quote
    or inner whitespace inside an unquoted ``url(`` makes a bad url; the browser
    recovers at a different point than a quote- or paren-counting scan, so text
    these checks read as hidden is applied. Neither occurs in working CSS, so a
    sheet holding one is refused whole, as is one holding an unclosed comment. So is a function name spelled with escapes
    that decodes to ``image-set`` or ``url`` (the walkers match the literal name
    only), and an escape outside a string that decodes to a quote or a brace.
    Expects comment-stripped text.
    """
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in "\"'":
            j = i + 1
            while j < n and text[j] != c:
                if text[j] in "\n\r\f":
                    return "an unterminated string"
                j += 2 if text[j] == "\\" else 1
            if j >= n:
                return "an unterminated string"
            i = j + 1
            continue
        if c == "/" and text.startswith("/*", i):
            # Closed comments are already stripped, so this one runs to the end
            # of the sheet; the browser drops that text, these checks would read it.
            return "an unclosed comment"
        if c in "uU" and text[i : i + 4].lower() == "url(":
            j = i + 4
            while j < n and text[j] in " \t\n\r\f":
                j += 1
            if j < n and text[j] in "\"'":
                i = j
                continue
            while j < n and text[j] != ")":
                ch = text[j]
                if ch == "\\":
                    # A whole escape: up to six hex digits and the one whitespace
                    # that may end them (`lo\67 o.svg` is `logo.svg`), or one char.
                    esc = _CSS_ESCAPE_RE.match(text, j)
                    j = esc.end() if esc else j + 2
                    continue
                if ch in " \t\n\r\f":
                    k = j
                    while k < n and text[k] in " \t\n\r\f":
                        k += 1
                    if k < n and text[k] != ")":
                        return "a malformed url()"
                    j = k
                    continue
                if ch in "(\"'" or ord(ch) < 0x20:
                    return "a malformed url()"
                j += 1
            i = j + 1
            continue
        m = _CSS_IDENT_RUN_RE.match(text, i)
        if m:
            raw = m.group(0)
            if "\\" in raw:
                name = _decode_css_escapes(raw)
                calls = m.end() < n and text[m.end()] == "("
                if calls and name.lower().endswith("image-set"):
                    return "image-set() written with CSS escapes"
                # The browser decodes the name first, so `\75rl(` is a url token;
                # and an escaped quote or brace is plain text to it, while the
                # block scanners read it as a string or rule boundary.
                if calls and name.lower() == "url":
                    return "url() written with CSS escapes"
                if any(ch in name for ch in "\"'{}"):
                    return "a quote or brace written with CSS escapes"
            i = m.end()
            continue
        i += 1
    return None


def _css_external_image_set(text: str) -> str | None:
    """The first http(s) or protocol-relative string, or ``var()``, inside an
    ``image-set()`` / ``-webkit-image-set()``, or None. Expects comment-stripped text.

    Those functions take a bare string as an image URL, with no ``url(`` in
    front, so the ``url(`` deny never sees it. Only a function token counts (one
    inside a quoted string is text). Its argument is walked with parentheses
    balanced at any depth (``linear-gradient(rgba(…))`` before the string),
    strings skipped whole, and a backslash outside a string escaping the next
    char, as the browser reads it. ``data:`` and pack-relative strings stay
    allowed, as they are in ``url()``. A ``var()`` inside is refused: the browser substitutes
    a custom property's string there, set where this check cannot read it.
    """
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2  # an escaped char (`a\"`) is text, not a string opener
            continue
        if c in "\"'":
            i = _css_skip_quoted(text, i)
            continue
        m = _CSS_IMAGE_SET_RE.match(text, i) if c in "iI" else None
        if m is None:
            i += 1
            continue
        start, i, depth = i, m.end(), 1
        while i < n and depth > 0:
            c = text[i]
            if c == "\\":
                i += 2
                continue
            if c in "\"'":
                end = _css_skip_quoted(text, i)
                # The string's own escapes are decoded (`"\68ttps://…"`), its
                # boundaries are not: they were found on the raw text.
                url = _decode_css_escapes(text[i:end]).translate(_URL_IGNORED_CHARS)
                if _CSS_EXTERNAL_STRING_RE.match(url):
                    return text[start : i + 60]
                i = end
                continue
            if c in "vV" and text[i : i + 4].lower() == "var(":
                return text[start : i + 60]
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
            i += 1
    return None


# Decorative full-bleed pseudo-elements are exempt from the interaction/viewport-
# cover rejections — this is the decorative-scanline idiom
# (``body::before,body::after{position:fixed;inset:0;pointer-events:none}``),
# inert decoration that MUST still validate.
_THEME_DECORATIVE_PSEUDO = frozenset({"body::before", "body::after", "body:before", "body:after"})
_CSS_ZERO_VALUES = frozenset({"0", "0px", "0rem", "0em", "0%", "0vh", "0vw", "0vmin", "0vmax"})
# Every unit a browser resolves against the viewport (or, for a fixed box, the
# viewport-sized containing block: `%`). A cover check that knows only vw/vh lets
# `100dvw`, `100lvh` or `100%` through while the browser draws the same layer.
_CSS_COVER_W_UNITS = frozenset(
    {"vw", "dvw", "svw", "lvw", "vi", "dvi", "svi", "lvi", "vmin", "vmax", "%"}
)
_CSS_COVER_H_UNITS = frozenset(
    {"vh", "dvh", "svh", "lvh", "vb", "dvb", "svb", "lvb", "vmin", "vmax", "%"}
)
_CSS_LEN_TOKEN_RE = re.compile(r"(?<![\w.-])\+?([0-9]*\.?[0-9]+)(%|[a-z]+)")
_CSS_ZINDEX_KEYWORDS = frozenset({"auto", "inherit", "initial", "unset", "revert", "revert-layer"})
# (property, index of the side in its expanded value list) for each side of a box.
# Logical insets name the same sides in another writing mode; a cover check must
# count them or `inset-inline: 0; inset-block: 0` draws a full-viewport layer the
# physical check never sees. Which physical side a logical one maps to does not
# matter here: cover needs all four, and each axis keeps its pair.
_CSS_SIDE_PROPS = {
    "top": (("top", 0), ("inset-block-start", 0), ("inset-block", 0), ("inset", 0)),
    "right": (("right", 0), ("inset-inline-end", 0), ("inset-inline", 1), ("inset", 1)),
    "bottom": (("bottom", 0), ("inset-block-end", 0), ("inset-block", 1), ("inset", 2)),
    "left": (("left", 0), ("inset-inline-start", 0), ("inset-inline", 0), ("inset", 3)),
}


def _css_split_ws(value: str) -> list[str]:
    """``value`` split on whitespace outside parentheses, so a function such as
    ``env(safe-area-inset-bottom)`` or ``calc(1px + 2px)`` stays one component."""
    toks: list[str] = []
    depth, start = 0, None
    for i, c in enumerate(value):
        if c == "(":
            depth += 1
        elif c == ")" and depth > 0:
            depth -= 1
        if c.isspace() and depth == 0:
            if start is not None:
                toks.append(value[start:i])
                start = None
        elif start is None:
            start = i
    if start is not None:
        toks.append(value[start:])
    return toks


def _css_expand_sides(prop: str, value: str) -> list[str]:
    """``value`` expanded to one entry per side the way the shorthand fills in
    missing values (``inset: 0 auto`` → top 0, right auto, bottom 0, left auto)."""
    toks = _css_split_ws(value)
    if not toks:
        return [value]
    if prop == "inset":
        while len(toks) < 4:
            toks.append(toks[{1: 0, 2: 0, 3: 1}[len(toks)]])
    elif prop in ("inset-block", "inset-inline") and len(toks) == 1:
        toks.append(toks[0])
    return toks


_CSS_WIDTH_PROPS = ("width", "min-width", "inline-size", "min-inline-size")
_CSS_HEIGHT_PROPS = ("height", "min-height", "block-size", "min-block-size")


_CSS_CALC_TOKEN_RE = re.compile(r"\s*(?:([0-9]*\.?[0-9]+)(%|[a-z]+)?|([-+*/()]))")


def _css_calc_coefficient(expr: str, units: frozenset[str]) -> float | None:
    """The viewport share a ``calc()`` body adds up to, or None when it is not a
    plain linear expression this check can evaluate.

    Lengths in ``units`` count by their number (all of them scale with the
    viewport), other lengths count 0, and ``*`` / ``/`` take a plain number. So
    ``(100% - 32px) / 4`` is 25 and ``30% + 30%`` is 60.
    """
    toks: list[tuple[str, float, str]] = []
    pos = 0
    while pos < len(expr):
        m = _CSS_CALC_TOKEN_RE.match(expr, pos)
        if m is None or m.end() == pos:
            if expr[pos:].strip():
                return None
            break
        pos = m.end()
        if m.group(3):
            toks.append(("op", 0.0, m.group(3)))
        else:
            unit = m.group(2) or ""
            toks.append(("num", float(m.group(1)), unit))
    i = 0
    depth = 0

    # Each value is (viewport share, is_plain_number).
    def factor() -> tuple[float, bool] | None:
        nonlocal i, depth
        if i >= len(toks):
            return None
        kind, num, unit = toks[i]
        i += 1
        if kind == "op" and unit == "(":
            # Past 16 nested parentheses give up (None): the caller then reads
            # the value fail-closed instead of recursing until the stack runs out.
            if depth >= 16:
                return None
            depth += 1
            inner = expr_()
            depth -= 1
            if inner is None or i >= len(toks) or toks[i][2] != ")":
                return None
            i += 1
            return inner
        if kind == "op" and unit == "-":
            if depth >= 16:
                return None
            depth += 1
            inner = factor()
            depth -= 1
            return None if inner is None else (-inner[0], inner[1])
        if kind != "num":
            return None
        if not unit:
            return (num, True)
        return (num if unit in units else 0.0, False)

    def term() -> tuple[float, bool] | None:
        nonlocal i
        left = factor()
        while left is not None and i < len(toks) and toks[i][2] in "*/":
            op = toks[i][2]
            i += 1
            right = factor()
            if right is None:
                return None
            if op == "*" and (left[1] or right[1]):
                left = (left[0] * right[0], left[1] and right[1])
            elif op == "/" and right[1] and right[0]:
                left = (left[0] / right[0], left[1])
            else:
                return None
        return left

    def expr_() -> tuple[float, bool] | None:
        nonlocal i
        left = term()
        while left is not None and i < len(toks) and toks[i][2] in "+-":
            op = toks[i][2]
            i += 1
            right = term()
            if right is None:
                return None
            total = left[0] + right[0] if op == "+" else left[0] - right[0]
            # Two plain numbers add up to a plain number (`2 + 2` divides).
            left = (total, left[1] and right[1])
        return left

    result = expr_()
    if result is None or i != len(toks):
        return None
    return result[0]


def _css_len_ge(val: str, units: frozenset[str], threshold: float, depth: int = 0) -> bool:
    """True if ``val`` can reach ``threshold`` in one of ``units`` (``50vw``,
    ``calc(100% - 4px)``).

    A value that is one ``min()`` is at most each argument, so it counts only when
    every argument is large; one ``clamp(low, preferred, high)`` is
    ``max(low, min(preferred, high))``, so it counts when ``low`` is large or both
    ``preferred`` and ``high`` are (``min(40px, 100%)`` and
    ``clamp(16px, 32px, 100%)`` are badges). A value that is one ``calc()`` of
    plain arithmetic is evaluated (``calc((100% - 32px) / 4)`` is 25,
    ``calc(30% + 30%)`` is 60). Anything else counts when any length in it is
    large. Past 16 nested ``min()``/``clamp()`` levels the value counts as large
    (fail closed, no recursion past that).
    """
    v = val.strip()
    if depth > 16:
        return True
    for name in ("min(", "clamp("):
        if v.startswith(name) and v.endswith(")"):
            args = _css_split_args(v[len(name) : -1])
            if name == "min(" and args:
                return all(_css_len_ge(a, units, threshold, depth + 1) for a in args)
            if len(args) == 3:
                low, preferred, high = (_css_len_ge(a, units, threshold, depth + 1) for a in args)
                return low or (preferred and high)
    if v.startswith("calc(") and v.endswith(")"):
        share = _css_calc_coefficient(v[len("calc(") : -1], units)
        if share is not None:
            return share >= threshold
    return any(
        m.group(2) in units and float(m.group(1)) >= threshold
        for m in _CSS_LEN_TOKEN_RE.finditer(v)
    )


def _css_split_args(inner: str) -> list[str]:
    """Function arguments split on commas outside nested parentheses."""
    args: list[str] = []
    depth, start = 0, 0
    for i, c in enumerate(inner):
        if c == "(":
            depth += 1
        elif c == ")" and depth > 0:
            depth -= 1
        elif c == "," and depth == 0:
            args.append(inner[start:i].strip())
            start = i + 1
    args.append(inner[start:].strip())
    return [a for a in args if a]


def _css_side_pinned(d: dict[str, list[str]], side: str) -> bool:
    """True if any declaration pins ``side`` at 0. A ``var()`` counts as pinned:
    its value is set elsewhere, so it can resolve to 0 where this check cannot see;
    so does ``calc()`` and every other function, which this check does not evaluate.
    That only refuses a rule that pins all four sides this way."""
    for prop, idx in _CSS_SIDE_PROPS[side]:
        for v in d.get(prop, ()):
            toks = _css_expand_sides(prop, v)
            tok = toks[idx] if idx < len(toks) else toks[0]
            if "(" in tok or tok in _CSS_ZERO_VALUES:
                return True
    return False


def _overrides_layout_violation(selectors: list[str], decls: list[tuple[str, str]]) -> str | None:
    """Return an error if a single overrides.css rule breaks the layout denylist.

    Names and values are escape-decoded first, as the browser decodes them, and
    EVERY declaration is read (not last-wins): a browser drops an invalid later
    duplicate and applies the earlier one, so `z-index:99999; z-index:x` stacks.

    A rule whose selector group is ENTIRELY decorative pseudo-elements
    (``body::before`` / ``body::after``) is exempt from the pointer-events:none
    and viewport-covering position:fixed rejections.
    """
    decorative = all(s in _THEME_DECORATIVE_PSEUDO for s in selectors)
    d: dict[str, list[str]] = {}
    for prop, val in decls:
        name = _decode_css_escapes(prop).strip().lower()
        # `! important` (whitespace between the tokens) is valid priority too.
        value = re.sub(r"!\s*important\s*$", "", _decode_css_escapes(val).strip().lower()).strip()
        d.setdefault(name, []).append(value)
    for z in d.get("z-index", ()):
        if z in _CSS_ZINDEX_KEYWORDS:
            continue
        if "(" in z:
            # var()/calc()/env() resolve elsewhere, so the ceiling cannot be read
            # here. Negative literals (`z-index:-1`, both official packs) stay fine.
            return "overrides.css sets z-index through var() or a function; use a number"
        m = re.fullmatch(r"[+-]?[0-9]+", z)
        if not m:
            # Not one integer (`99999 9`, from `99999/**/9`): read it as unsafe
            # rather than guess how a later reader joins the parts.
            return "overrides.css sets z-index to something other than a whole number"
        if int(z) > _THEME_OVERLAY_MAX_ZINDEX:
            return f"overrides.css sets z-index above {_THEME_OVERLAY_MAX_ZINDEX}"
    for prop in ("display", "pointer-events", "position"):
        if any("(" in v for v in d.get(prop, ())):
            # var()/env()/attr() resolve elsewhere, so `none` or `fixed` cannot
            # be read here; neither official pack sets these through a function.
            return f"overrides.css sets {prop} through var() or a function; use a keyword"
    if "none" in d.get("display", ()):
        return "overrides.css uses display:none (hides functional elements)"
    pe = d.get("pointer-events", [])
    if "none" in pe and not decorative:
        return "overrides.css uses pointer-events:none on a non-decorative selector"
    # Inert only when every pointer-events value is none: a later `auto` wins.
    inert = bool(pe) and all(v == "none" for v in pe)
    if "fixed" in d.get("position", ()):
        widths = [v for p in _CSS_WIDTH_PROPS for v in d.get(p, ())]
        heights = [v for p in _CSS_HEIGHT_PROPS for v in d.get(p, ())]
        covers = (
            all(_css_side_pinned(d, side) for side in _CSS_SIDE_PROPS)
            # var() in a size of a FIXED rule only: absolute decorations in both
            # official packs use calc(100% - var(...)) and must keep working.
            or any("var(" in v or _css_len_ge(v, _CSS_COVER_W_UNITS, 50) for v in widths)
            or any("var(" in v or _css_len_ge(v, _CSS_COVER_H_UNITS, 50) for v in heights)
        )
        # A viewport-covering fixed layer is only permitted as an INERT decorative
        # pseudo-element — i.e. decorative AND pointer-events:none (the scanline
        # idiom). A decorative body::before/::after WITHOUT pointer-events:none
        # would be a full-viewport CLICK-INTERCEPTOR in the main (non-sandboxed,
        # non-consent-gated) document — the UI-redress vector the exemption must
        # not open. Non-decorative viewport-covering fixed stays rejected too.
        if covers and not (decorative and inert):
            return "overrides.css uses a viewport-covering position:fixed rule"
    return None
