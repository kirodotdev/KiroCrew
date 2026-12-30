"""What a Bot may draw on a decision card, checked as the card opens.

``body_html`` is one of two kinds of page (:func:`check_page`):

* a *plain* page holds only :data:`PAGE_ELEMENTS`; the dashboard draws it itself
  (``website/src/decisionCards/CardPageText.tsx``);
* a *drawn* page also holds a style, inline SVG, a table or an image. The dashboard shows it
  in a locked frame (``website/src/decisionCards/CardFrame.tsx``): no script of the page
  runs, nothing is loaded and nothing in it can be pressed.

The frame is what keeps a drawn page harmless. The check here is the second lock, and it
tells the Bot at once what would silently not draw: a script, a link, a form, an address, an
event attribute, an animation. It lists what is allowed and refuses the rest.

A picture (an answer's ``picture``, a look's ``art``) is an SVG or a small raster image
(:func:`check_picture`, :func:`check_svg`), drawn as an ``<img>``.

*redact* is the caller's redactor of a Bot's words. A secret it can cut out of the source is
cut; one that shows only once the page is decoded, or that a picture holds, refuses the open.
"""

from __future__ import annotations

import base64
import binascii
import html as html_lib
import re
import struct
from collections.abc import Callable, Iterable
from html.parser import HTMLParser
from urllib.parse import unquote

from kiro_crew.dashboard.decision_card_shapes import (
    SHAPE_ELEMENTS,
    Node,
    instead_of,
    page_drawings,
    shapes_fault,
)

#: The elements of a plain page. Off this list is where a browser and the stdlib parser the
#: credential check uses read a page apart, so text split for the check could be joined on
#: screen; a drawn page allows no comment, declaration or element that moves text either.
PAGE_ELEMENTS = frozenset(
    {"p", "br", "b", "strong", "i", "em", "ul", "ol", "li", "code", "pre", "a"}
    | {f"h{n}" for n in range(1, 7)}
)
_CELLS = frozenset({"td", "th", "caption"})
_TABLE_PARTS = _CELLS | {"table", "thead", "tbody", "tfoot", "tr", "colgroup", "col"}
#: What a drawn page may hold beside :data:`PAGE_ELEMENTS`. No link: nothing in the frame
#: can be pressed. Lower case, as the parser reports a name.
_HTML_DRAWN = (
    frozenset(
        "div span small hr sup sub s u del ins mark blockquote dl dt dd section figure "
        "figcaption img style".split()
    )
    | _TABLE_PARTS
)
#: A backdrop stands behind the dashboard's own words and has none.
ART_ELEMENTS = SHAPE_ELEMENTS - {"text", "tspan"}
#: The most characters of text in one SVG picture.
_PICTURE_TEXT_MAX = 500
DRAWN_ELEMENTS = (PAGE_ELEMENTS - {"a"}) | _HTML_DRAWN | SHAPE_ELEMENTS
#: Attributes that load, send or take the keyboard, whatever the element.
_REFUSED_ATTRIBUTES = frozenset(
    "srcset srcdoc action formaction background poster ping data codebase archive manifest "
    "contenteditable tabindex autofocus accesskey popover popovertarget".split()
)
_LINKS = frozenset({"href", "xlink:href"})

#: The largest ``art`` and the largest single picture, in UTF-8 bytes as stored. Proposals.
ART_MAX_BYTES = 16 * 1024
PICTURE_MAX_BYTES = 48 * 1024
#: The most pixels of a raster image: a few KiB can unpack to a billion. A proposal.
RASTER_PIXELS_MAX = 2_000_000
#: A progressive JPEG is drawn once for each scan; encoders write about ten.
_JPEG_SCANS_MAX = 20

_SVG_NS = "http://www.w3.org/2000/svg"
_XLINK_NS = "http://www.w3.org/1999/xlink"
_RASTER = re.compile(r"(data:image/(png|jpe?g|webp);base64,)([A-Za-z0-9+/]+={0,2})", re.I)
_SVG_URL = re.compile(r"data:image/svg\+xml(?:;charset=[\w-]+|;utf8)?(;base64)?,", re.I)
_CSS_COMMENT = re.compile(r"/\*.*?(?:\*/|\Z)", re.S)
_CSS_ESCAPE = re.compile(r"\\(?:([0-9a-fA-F]{1,6})(?:\r\n|[ \t\r\n\f])?|\r?\n|(.))", re.S)
_CSS_URL = re.compile(r"url\(\s*([\"']?)\s*", re.I)
#: Comments, url() and strings, in turn; group 1 holds a string that is no url()'s own.
_CSS_STRING = re.compile(
    r"/\*.*?(?:\*/|\Z)|url\(\s*+(?:\"[^\"]*+\"|'[^']*+'|[^\"')]*+)\s*+\)"
    r"|(\"(?:\\.|[^\"\\])*+(?:\"|\\?\Z)|'(?:\\.|[^'\\])*+(?:'|\\?\Z))",
    re.I | re.S,
)
_CSS_URLS_MAX = 100
_CSS_REFUSED = re.compile(r"@import|@keyframes|@-webkit-keyframes|image-set\(|attr\(", re.I)
_CSS_DASHES = re.compile(r"stroke-dasharray", re.I)
#: A rule may name any number of elements, one inside another, and each blur is drawn over all
#: of it: two hundred of them stop a tab.
_CSS_BLURS = re.compile(r"(?:blur|drop-shadow)\(", re.I)
_XML_HEAD = re.compile(r"\A\s*+<\?xml\s[^<>?]*+\?>")
_SVG_OPEN = re.compile(r"<svg\b[^>]*", re.I)

Redact = Callable[[str], str]


class PageFault(ValueError):
    """What is wrong with a page or a picture, and what to do instead."""


# ── reading a page ──


def _control_character(text: str) -> bool:
    return any(ord(ch) == 0x7F or (ord(ch) < 0x20 and ch not in "\n\r\t") for ch in text)


class _Markup(HTMLParser):
    """The page's elements in order, its style text, and any markup that is no element."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[tuple[str, list[tuple[str, str | None]]]] = []
        self.other: str | None = None
        self.styles: list[str] = []
        self.raw_markup = False
        self.picture_in_text = False
        self._raw = ""
        #: Inside a table and outside its cells, where a browser moves what it finds before
        #: the table.
        self._between_cells = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._add(tag, attrs)
        self._raw = tag if tag in ("style", "title") else ""
        if tag in _TABLE_PARTS:
            self._between_cells = tag not in _CELLS

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._add(tag, attrs)
        if tag in ("style", "title"):
            # HTML has no such form: a browser reads what follows as the style's own text.
            self._found(f"a <{tag}/>")

    def _add(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.append((tag, attrs))
        if self._between_cells and tag not in _TABLE_PARTS and tag != "style":
            self._found(f"<{tag}> between a table's cells")

    def handle_endtag(self, tag: str) -> None:
        self.elements.append((f"/{tag}", []))
        self._raw = ""
        if tag in _TABLE_PARTS:
            self._between_cells = tag != "table"

    def handle_data(self, data: str) -> None:
        if self._between_cells and self._raw != "style" and data.strip():
            self._found("text between a table's cells")
        if self._raw == "style":
            self.styles.append(data)
        elif _RASTER.search(data):
            self.picture_in_text = True
        if self._raw and "<" in data:
            # An HTML style or title holds text and an SVG one holds markup: a browser and
            # this parser would not read the same page.
            self.raw_markup = True

    def _found(self, what: str) -> None:
        self.other = self.other or what

    def handle_comment(self, data: str) -> None:
        self._found("an HTML comment")

    def handle_decl(self, decl: str) -> None:
        self._found("a <!...> declaration")

    def unknown_decl(self, data: str) -> None:
        self._found("a <!...> declaration")

    def handle_pi(self, data: str) -> None:
        self._found("a <?...> instruction")


def _read(html: str) -> _Markup:
    reader = _Markup()
    reader.feed(html)
    reader.close()
    return reader


def _unreadable(html: str) -> str | None:
    """What no page may hold and a parser could read its own way, named, or None."""
    if _control_character(html):
        return "a control character"
    if "<![" in html:  # a marked section: some CPython 3.12 parsers raise on one, not report it
        return "a declaration"
    return None


def markup_outside(html: str, allowed: frozenset[str] = PAGE_ELEMENTS) -> str | None:
    """The first markup in *html* off *allowed*, named, or None."""
    if (found := _unreadable(html)) is not None:
        return found
    page = _read(html)
    if page.other:
        return page.other
    for tag, _ in page.elements:
        if tag.lstrip("/") not in allowed:
            return f"<{tag}>"
    # The stdlib parser reads `<!` and `</x y` text its own way; whatever starts like
    # markup it did not report is refused too.
    if re.search(r"<\s*[!?]", html):
        return "markup the page does not draw"
    known = {tag.lstrip("/") for tag, _ in page.elements}
    if not known & {"svg", "math"} and re.search(r"<\s*(?:/\s*)?(?:svg|math)\b", html, re.I):
        return "markup the page does not draw"
    return None


def decoded_parts(html: str) -> list[str]:
    """What the dashboard shows of *html* once it decodes it: every text node run together
    (an inline tag does not split what is read), and each attribute value on its own.

    A browser decodes character references, so a credential written as ``&#65;KIA...`` reads
    in full there while the stored source passes the redactor.
    """
    text: list[str] = []
    attrs: list[str] = []

    class _Reader(HTMLParser):
        def handle_starttag(self, tag: str, pairs: list[tuple[str, str | None]]) -> None:
            attrs.extend(value for _name, value in pairs if value)

        def handle_startendtag(self, tag: str, pairs: list[tuple[str, str | None]]) -> None:
            self.handle_starttag(tag, pairs)

        def handle_data(self, data: str) -> None:
            text.append(data)

    reader = _Reader(convert_charrefs=True)
    reader.feed(html)
    reader.close()
    # The whole source, decoded, is read as well: what a raw-text element holds reaches
    # the parser undecoded.
    return ["".join(text), *attrs, html_lib.unescape(html)]


# ── what a drawing may hold ──


def _css_plain(css: str) -> str:
    """*css* with its escapes (``\\75 rl``) written out."""

    def plain(match: re.Match[str]) -> str:
        if match[1] is None:
            return match[2] or ""
        code = int(match[1], 16)
        return chr(code) if 0 < code < 0xD800 or 0xDFFF < code < 0x110000 else "\ufffd"

    return _CSS_ESCAPE.sub(plain, css)


def _css_readings(css: str) -> list[str]:
    """Every way a browser may read *css*: a ``/*`` inside a string opens no comment, and only
    an SVG style decodes character references. What one reading hides another shows."""
    sources = dict.fromkeys((css, html_lib.unescape(css)))
    return [
        _css_plain(text) for s in sources for text in dict.fromkeys((_CSS_COMMENT.sub("", s), s))
    ]


def _css_urls(text: str) -> list[str]:
    urls = []
    for found in _CSS_URL.finditer(text):
        end = text.find(found[1] or ")", found.end())
        urls.append(text[found.end() : end if end >= 0 else len(text)].strip())
    return urls


def _css_ids(css: str) -> list[str]:
    """The ids that *css* names with ``url(#id)``."""
    urls = [url for text in _css_readings(css) for url in _css_urls(text)]
    return list(dict.fromkeys(url[1:] for url in urls if url.startswith("#")))


def _css_fault(css: str, redact: Redact) -> str | None:
    readings = _css_readings(css)
    # Counted first: what follows reads on from each one.
    if any(len(_CSS_URL.findall(text)) > _CSS_URLS_MAX for text in (css, *readings)):
        return f"more than {_CSS_URLS_MAX} url() in its CSS"
    strings = [found[1] for found in _CSS_STRING.finditer(css) if found[1]]
    if any("data:image" in string.lower() for string in strings):
        return "a picture's address in a CSS string"
    # Strings beside each other are shown as one.
    shown = "".join(_css_plain(string.strip("\"'")) for string in strings)
    for text in readings:
        if "<" in text:
            return "a < in its CSS"
        if (refused := _CSS_REFUSED.search(text)) is not None:
            return f"{refused[0].lower().rstrip('(')} in its CSS (the page is a still picture)"
        if (blur := _CSS_BLURS.search(text)) is not None:
            return f"{blur[0].lower()}) in its CSS (draw a soft edge with a gradient or box-shadow)"
        if _CSS_DASHES.search(text) is not None:
            return "stroke-dasharray in its CSS (write it as an attribute of the shape)"
        for address in _css_urls(text):
            if address.startswith("#"):
                continue
            if (fault := _address_fault(address, redact)) is not None:
                return f"a url() in its CSS with {fault}"
        if redact(text) != text:
            return "a credential or a private link in its CSS"
    if redact(shown) != shown:
        return "a credential or a private link in its CSS"
    return None


def _address_fault(address: str, redact: Redact) -> str | None:
    """Why *address* is no picture the page carries itself, or None."""
    if _RASTER.fullmatch(address):
        return None
    found = _SVG_URL.match(address)
    if found is None:
        return "an address (a picture is a data: URL of a PNG, JPEG, WebP or SVG)"
    data = address[found.end() :]
    if not found[1] and "#" in data:
        return "a # in its data: URL (write it as %23, or the browser cuts the picture there)"
    try:
        check_svg(_svg_of(data, bool(found[1])), redact)
    except PageFault as exc:
        return f"an SVG that {exc}"
    return None


def _element_fault(
    tag: str, attrs: Iterable[tuple[str, str | None]], allowed: frozenset[str], redact: Redact
) -> str | None:
    """Why the drawing cannot hold this element, or None. What a shape may say besides is
    :func:`shapes_fault`'s."""
    if tag not in allowed:
        return f"<{tag}>{instead_of(tag)}"
    for raw_name, raw_value in attrs:
        name, value = raw_name.lower(), (raw_value or "").strip()
        if name.startswith("on") or name in _REFUSED_ATTRIBUTES or name in _LINKS:
            return f"the attribute {name}"
        if name == "src":
            fault = _address_fault(value, redact) if tag == "img" else "an address"
            if fault is not None:
                return f"{name} with {fault}"
        elif name != "style" and _RASTER.search(value):
            return f"a picture's address in {name}"
        elif name in ("aria-label", "alt", "title"):
            continue
        elif allowed is not DRAWN_ELEMENTS:
            if name == "style":
                return "a style attribute (write fill, stroke and the like on the shape itself)"
        elif name in ("style", "filter") or any(
            "url(" in text.lower() for text in _css_readings(value)
        ):
            if (fault := _css_fault(value, redact)) is not None:
                return fault
    return None


# ── pictures ──


#: The parts of a JPEG that may stand before its size: tables, a comment, what a program adds.
_JPEG_BEFORE_SIZE = frozenset({0xC4, 0xDB, 0xDD, 0xFE, *range(0xE0, 0xF0)})


def _jpeg_size(raw: bytes) -> tuple[int, int]:
    """Read part by part. Anything a decoder might skip in its own way (a filling byte, a part
    without a length, a stray byte) is a fault, so its size is the one a browser finds."""
    at = 2
    while raw[at] == 0xFF:
        mark, length = raw[at + 1], struct.unpack(">H", raw[at + 2 : at + 4])[0]
        if mark in (0xC0, 0xC1, 0xC2):
            height, width = struct.unpack(">HH", raw[at + 5 : at + 9])
            return width, height
        if mark not in _JPEG_BEFORE_SIZE or length < 2:
            break
        at += 2 + length
    raise ValueError


def _webp_size(raw: bytes) -> tuple[int, int]:
    kind = raw[12:16]
    if kind == b"VP8X":
        sides = (int.from_bytes(raw[at : at + 3], "little") + 1 for at in (24, 27))
        return next(sides), next(sides)
    if kind == b"VP8L":
        bits = int.from_bytes(raw[21:25], "little")
        return (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1
    width, height = struct.unpack("<HH", raw[26:30])
    return width & 0x3FFF, height & 0x3FFF


def _size_fault(raw: bytes) -> str | None:
    """Why a browser would unpack too much of *raw*, a PNG, a WebP or a JPEG, or None. Its head
    says how large it is; nothing is unpacked here."""
    try:
        if raw[:1] == b"\x89":
            moves = b"acTL" in raw
            width, height = struct.unpack(">II", raw[16:24])
        elif raw[:1] == b"R":
            moves = raw[12:16] == b"VP8X" and bool(raw[20] & 2)
            width, height = _webp_size(raw)
        else:
            moves = raw.count(b"\xff\xda") > _JPEG_SCANS_MAX
            width, height = _jpeg_size(raw)
    except (struct.error, IndexError, ValueError):
        return "an image whose size cannot be read"
    if moves:
        return "an image of more than one frame (the card is a still picture)"
    if not 0 < width * height <= RASTER_PIXELS_MAX:
        return f"an image of {width} x {height} pixels; the limit is {RASTER_PIXELS_MAX} in all"
    return None


def _raster_fault(kind: str, data: str) -> str | None:
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return "base64 that cannot be read"
    head = {
        "png": raw[:8] == b"\x89PNG\r\n\x1a\n",
        "webp": raw[:4] == b"RIFF" and raw[8:12] == b"WEBP",
    }.get(kind.lower(), raw[:3] == b"\xff\xd8\xff")
    return _size_fault(raw) if head else f"data that is no {kind.lower()} image"


def _svg_of(data: str, is_base64: bool) -> str:
    try:
        if is_base64:
            return base64.b64decode(data, validate=True).decode("utf-8")
        return unquote(data, errors="strict")
    except (binascii.Error, ValueError):
        raise PageFault("cannot be read as text") from None


def check_svg(svg: str, redact: Redact, allowed: frozenset[str] = SHAPE_ELEMENTS) -> str:
    """*svg* as it is stored (its namespace written in when it was left out), or
    :class:`PageFault` whose message goes after the picture's name.

    A browser draws a picture's SVG as XML, so it is read as XML here: one that is not
    well-formed would show nothing.
    """
    from defusedxml import DefusedXmlException, ElementTree  # a core dependency

    svg = _XML_HEAD.sub("", svg).strip()
    if not svg.lower().startswith("<svg") or _unreadable(svg):
        raise PageFault("must start with <svg and be plain text")
    if re.search(r"<\s*[!?]", svg):
        raise PageFault("holds a comment, a declaration or an instruction; leave it out")
    head = _SVG_OPEN.match(svg)
    if head is not None and not re.search(r"\sxmlns\s*=", head[0]):
        svg = f'{svg[:4]} xmlns="{_SVG_NS}"{svg[4:]}'
    try:
        root = ElementTree.fromstring(svg)
    except (ElementTree.ParseError, DefusedXmlException, ValueError):
        raise PageFault(
            "is not well-formed XML (close every element, quote every attribute, write & as "
            "&amp; and a space that does not break as &#160;)"
        ) from None
    drawn = Node("", [])
    todo = [(root, drawn)]
    while todo:
        node, parent = todo.pop()
        space, _, name = str(node.tag).rpartition("}")
        if space != "{" + _SVG_NS:
            raise PageFault(f"holds <{name}>, which is no SVG element")
        attrs = [(k.replace("{" + _XLINK_NS + "}", "xlink:").lower(), v) for k, v in node.items()]
        shape = Node(name.lower(), attrs)
        parent.children.append(shape)
        todo += [(child, shape) for child in reversed(node)]
        if (fault := _element_fault(shape.tag, attrs, allowed, redact)) is not None:
            raise PageFault(f"holds {fault}; take it out")
        if any(redact(value) != value for _, value in attrs):
            raise PageFault("holds a credential or a private link; take it out")
    if (fault := shapes_fault(drawn.children)) is not None:
        raise PageFault(f"holds {fault}")
    words = "".join(root.itertext())
    if (length := len(" ".join(words.split()))) > _PICTURE_TEXT_MAX:
        raise PageFault(f"holds {length} characters of text; the limit is {_PICTURE_TEXT_MAX}")
    if redact(svg) != svg or redact(words) != words:
        raise PageFault("holds a credential or a private link; take it out")
    return svg


def check_picture(value: object, redact: Redact) -> str:
    """An answer's picture as a ``data:`` URL. Takes one, or an SVG as text."""
    if not isinstance(value, str) or not value.strip():
        raise PageFault("must be a data: URL of a PNG, JPEG, WebP or SVG, or an <svg>")
    value = value.strip()
    # Before it is read: percent signs write at most three characters for a byte.
    if len(value) > 3 * PICTURE_MAX_BYTES:
        raise PageFault(f"is {len(value)} bytes; the limit is {PICTURE_MAX_BYTES}. Make it smaller")
    value = _XML_HEAD.sub("", value).strip()
    raster = _RASTER.fullmatch(value)
    if raster is not None:
        if (fault := _raster_fault(raster[2], raster[3])) is not None:
            raise PageFault(f"holds {fault}")
    else:
        found = _SVG_URL.match(value)
        if found is None and not value.lower().startswith("<svg"):
            raise PageFault("must be a data: URL of a PNG, JPEG, WebP or SVG, or an <svg>")
        svg = check_svg(_svg_of(value[found.end() :], bool(found[1])) if found else value, redact)
        value = "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode()
    if len(value) > PICTURE_MAX_BYTES:
        raise PageFault(f"is {len(value)} bytes; the limit is {PICTURE_MAX_BYTES}. Make it smaller")
    return value


# ── the page ──


def _is_plain(page: _Markup) -> bool:
    return all(
        tag.lstrip("/") in PAGE_ELEMENTS
        and not any(name in ("style", "class") for name, _ in attrs)
        for tag, attrs in page.elements
    )


def check_page(html: str, redact: Redact) -> tuple[str, bool]:
    """*html* as it is stored, and whether it is a drawn page. Raises :class:`PageFault`."""
    try:
        fault = _unreadable(html)
        page = _read(html) if fault is None else None
        if page is not None and not _is_plain(page) and page.other is None:
            return _check_drawn(html, redact), True
        if (outside := fault or markup_outside(html)) is not None:
            raise PageFault(
                f"body_html holds {outside}; a page may hold no comment, declaration, "
                "instruction or control character. Take it out"
            )
        stored = redact(html)
        shown = decoded_parts(stored)
    except PageFault:
        raise
    except ValueError:
        # A character reference past the interpreter's digit limit: no page to read back.
        raise PageFault("body_html holds a character reference that cannot be read") from None
    _no_secret_shown(shown, redact)
    return stored, False


def _no_secret_shown(parts: list[str], redact: Redact) -> None:
    # Redaction reads the source; the person reads the decoded page. A secret that only
    # appears once the page is decoded cannot be cut out of the source, so the open is
    # refused rather than shown.
    if any(redact(part) != part for part in parts):
        raise PageFault(
            "body_html holds a credential or a private link once its HTML is read. Take it out "
            "of the page, and write characters as plain text, not as character references."
        )


def _check_drawn(html: str, redact: Redact) -> str:
    # A picture's base64 is no text: it is checked as an image, and set aside so that the
    # redactor never reads a run of it as a secret and breaks it.
    pictures: list[str] = []

    def aside(match: re.Match[str]) -> str:
        if (fault := _raster_fault(match[2], match[3])) is not None:
            raise PageFault(f"body_html has a picture with {fault}")
        pictures.append(match[3])
        return f"{match[1]}AAAA"

    # The marker is itself base64, so each address still reads as a picture's.
    source = _RASTER.sub(aside, html)
    page = _read(source)
    fault = page.other or ("a < in its CSS or in a title" if page.raw_markup else None)
    if fault is None and re.search(r"<\s*[!?]", source):
        fault = "markup that no browser draws"
    for tag, attrs in page.elements:
        fault = fault or _element_fault(tag.lstrip("/"), attrs, DRAWN_ELEMENTS, redact)
    for css in page.styles:
        fault = fault or _css_fault(css, redact)
    if fault is None and page.picture_in_text:
        fault = "a picture's address in its text"
    if fault is None:
        drawings, fault = page_drawings(source)
        sheets = [
            value or "" for _, attrs in page.elements for name, value in attrs if name == "style"
        ]
        named = dict.fromkeys(name for css in (*page.styles, *sheets) for name in _css_ids(css))
        fault = fault or shapes_fault(drawings, tuple(named), frozenset({"style"}))
    if fault is not None:
        raise PageFault(
            f"body_html holds {fault}. The page is a still picture that runs, loads and links "
            "to nothing: HTML with a <style>, inline SVG and data: images. Take it out"
        )
    stored = redact(source)
    _no_secret_shown(decoded_parts(stored), redact)
    marks = len(_RASTER.findall(stored))
    if marks != len(pictures):
        raise PageFault("body_html holds a credential or a private link beside a picture")
    rest = iter(pictures)
    return _RASTER.sub(lambda match: match[1] + next(rest), stored)
