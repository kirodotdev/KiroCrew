"""A card its Bot designed: the drawn page, the look, the pictures, and what each refuses."""

from __future__ import annotations

import base64
import json
import struct

import pytest
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401 - ``env``, ``bot_session`` are fixtures
    _answer,
    _bot,
    _fields,
    _open,
    _store,
    _user_rows,
    bot_session,
    env,
)

from kiro_crew.dashboard import decision_card_look, decision_card_page, decision_cards
from kiro_crew.dashboard.chat_utils_injected_rows import DECISION_CARD_FACE_META_KEY as FACE
from kiro_crew.dashboard.decision_card_face import PAGE_HELD_KEY, without_held_page
from kiro_crew.testing.synthetic_credentials import aws_secret, github_classic

BOARD = {
    "surface": "#121417",
    "ink": "#F4EFE2",
    "muted": "#b3ac9b",
    "accent": "#f6c343",
    "radius": 8,
    "title": "serif",
}
ART = '<svg viewBox="0 0 4 4"><rect width="4" height="1" fill="var(--accent)"/></svg>'
DRAWN = (
    "<style>.n{font:700 30px var(--font-serif);background:url(#g)}</style>"
    '<div class="n">184 GB</div><svg viewBox="0 0 9 9" role="img" aria-label="67 of 100">'
    '<defs><linearGradient id="g"><stop offset="0"/></linearGradient></defs>'
    '<rect width="6" height="9" fill="url(#g)"/><text x="1">67%</text></svg>'
)


def _image(kind: str, raw: bytes) -> str:
    return f"data:image/{kind};base64," + base64.b64encode(raw).decode()


def _png(width: int, height: int, more: bytes = b"") -> bytes:
    head = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" + struct.pack(">II", width, height)
    return head + more + b"\x00" * 24


PNG = _image("png", _png(4, 3))
ANSWERS = [{"id": "a", "label": "Keep"}, {"id": "b", "label": "Drop", "recommended": True}]


def _card(**over):
    return _fields(**{"big": None, "answers": ANSWERS, **over})


def _refused(**over) -> str:
    with pytest.raises(decision_cards.CardError) as refused:
        _card(**over)
    assert (refused.value.status, refused.value.code) == (400, "invalid_card")
    return refused.value.message


def test_a_drawing_is_kept_as_written_and_is_evidence():
    card = _card(body_html=DRAWN, look={**BOARD, "art": ART})
    assert card["body_html"] == DRAWN and card["drawn"] is True
    assert card["look"] == {**BOARD, "ink": "#f4efe2"}
    # An image knows none of the card's variables, and shows nothing without its namespace.
    assert 'fill="#f6c343"' in card["media"]["art"]
    assert 'xmlns="http://www.w3.org/2000/svg"' in card["media"]["art"]


def test_a_drawing_may_strike_out_and_mark_words():
    page = "<p>The cap: <s>80</s> <mark>100</mark></p><dl><dt>Used</dt><dd>76</dd></dl>"
    assert _card(body_html=DRAWN + page)["body_html"] == DRAWN + page


def test_a_plain_page_is_not_drawn():
    card = _card(body_html="<h4>1.8 GB</h4><p>taken</p>")
    assert not {"drawn", "look", "media"} & set(card)


@pytest.mark.parametrize(
    ("page", "names"),
    [
        ("<style>p{}</style><script>alert(1)</script>", "<script>"),
        ("<style>p{}</style><a href='https://a.example'>x</a>", "<a>"),
        ("<div><button>Yes</button></div>", "<button>"),
        ("<div><form><input></form></div>", "<form>"),
        ("<iframe src='//a.example'></iframe>", "<iframe>"),
        ("<svg><foreignObject><p>x</p></foreignObject></svg>", "<foreignobject>"),
        ("<svg><animate attributeName='x'/></svg>", "<animate>"),
        ("<svg><image href='https://a.example/x.png'/></svg>", "<image>"),
        ("<svg><rect href='https://a.example/#x'/></svg>", "the attribute href"),
        ("<div onclick='x()'>x</div>", "the attribute onclick"),
        ("<svg/onload=alert(1)>", "the attribute onload"),
        ("<div tabindex=0>x</div>", "the attribute tabindex"),
        ("<img src='https://a.example/x.png' alt='x'>", "src with an address"),
        ("<img srcset='https://a.example/x.png 2x' alt='x'>", "the attribute srcset"),
        ("<style>@import 'https://a.example/x.css';</style><p>x</p>", "@import"),
        ("<style>p{background:url(https://a.example)}</style><p>x</p>", "url()"),
        ("<style>p{background:u\\72l(//a.example)}</style><p>x</p>", "url()"),
        ("<style>p{background:u/**/\\72 l( '//a.example')}</style><p>x</p>", "url()"),
        ("<p style='background:url(//a.example)'>x</p>", "url()"),
        ("<svg><rect fill='url(//a.example)'/></svg>", "url()"),
        ("<svg><style>p{background:&#117;rl(//a.example)}</style></svg>", "url()"),
        ("<style>p{background:image-set('//a.example' 1x)}</style><p>x</p>", "image-set"),
        ("<style>@keyframes a{to{left:0}}</style><p>x</p>", "@keyframes"),
        ("<svg><style><img src=x onerror=alert(1)></style></svg>", "<"),
        ("<svg><title><img src=x onerror=alert(1)></title></svg>", "<"),
        ("<table>x<tr><td>1</td></tr></table>", "text between a table's cells"),
        ("<table><tr><b>x</b><td>1</td></tr></table>", "<b> between a table's cells"),
        ("<div>x</div><!-- note -->", "an HTML comment"),
        ("<div>x</div><![CDATA[x]]>", "a declaration"),
        ("<div>x\x00</div>", "a control character"),
        ("<style>p{background:url('data:text/html,x')}</style><p>x</p>", "url()"),
        ("<img src='data:image/svg+xml,<svg><script/></svg>' alt='x'>", "<script>"),
        ("<img src='data:image/svg+xml,<svg fill=\"#fff\"/>' alt='x'>", "%23"),
        ("<img src='data:image/png;base64,AAAA' alt='x'>", "no png image"),
    ],
)
def test_a_page_that_runs_loads_or_links_is_refused_and_told_where(page, names):
    said = _refused(body_html=page)
    assert names in said and "body_html" in said


@pytest.mark.parametrize(
    ("page", "names"),
    [
        # A string is no comment, and what stands between two such strings is live.
        (
            "<style>a{content:'/*'}b{background:url(https://a.example)}c{content:'*/'}</style>",
            "url()",
        ),
        ("<style/>b{background:url(https://a.example)}</style>", "<style/>"),
        # An HTML style decodes no character reference.
        ("<style>b{background:url(&#35;x)}</style><p>x</p>", "url()"),
        ("<style>b::after{content:'%s'}</style><p>x</p>" % PNG, "in a CSS string"),
        ("<style>b::after{content:'url(%s)'}</style><p>x</p>" % PNG, "in a CSS string"),
        ("<div style=\"list-style-type:'%s'\">x</div>" % PNG, "in a CSS string"),
        ("<div>%s</div>" % PNG, "address in its text"),
        ("<img src='%s' alt='%s'>" % (PNG, PNG), "address in alt"),
        ("<style>div{filter:bl\\75r(9px)}</style><p>x</p>", "blur() in its CSS"),
        ("<svg><rect filter='drop-shadow(1px 1px red)'/></svg>", "drop-shadow() in its CSS"),
        ("<style>p{background:u\\72\r\nl(//a.example)}</style><p>x</p>", "url()"),
        ("<svg><p>x</p></svg>", "<p> inside an <svg>"),
        ("<svg><g><rect/></svg></g>", "do not close in order"),
        ("<svg><g>", "not closed"),
        ("<svg><desc><g/></desc></svg>", "inside a <desc>"),
        ("<svg>" + "<g>" * 101 + "</g>" * 101 + "</svg>", "inside one another"),
    ],
)
def test_a_page_two_parsers_would_read_apart_is_refused(page, names):
    assert names in _refused(body_html=DRAWN + page)


def test_a_secret_beside_a_pictures_address_or_a_string_is_no_shield():
    secret = aws_secret()
    head = PNG[: PNG.index(",") + 1] + "iVBORw0KGgoAAAA/"
    _refused(body_html=f"{DRAWN}<div>aws_secret_access_key={head}{secret}</div>")
    coded = "".join(f"\\{ord(ch):06x}" for ch in github_classic())
    page = f"{DRAWN}<style>p:after{{content:'/*{coded}*/'}}</style>"
    assert "credential" in _refused(body_html=page)


_TILE = '<pattern id="p" width="8" height="8" patternUnits="userSpaceOnUse">%s</pattern>'
_STRIPE = _TILE % '<rect width="8" height="1"/>'


@pytest.mark.parametrize(
    ("shapes", "says"),
    [
        ('<g id="a"><rect/></g><use href="#a"/>', "<use> (write the shape again"),
        ('<g id="a"><use xlink:href="#a"/></g>', "<use> (write the shape again"),
        ('<symbol id="a"/>', "<symbol> (write the shape again"),
        ('<marker id="m"/>', "<marker> (draw the arrowhead as a small path"),
        ('<mask id="m"/>', "<mask> (use a gradient"),
        ('<clipPath id="c"/>', "<clippath> (draw the shape as it looks"),
        ('<rect clip-path="url(#c)"/>', "clip-path on a <rect>"),
        ("<g><svg/></g>", "an <svg> inside another"),
        ('<path d="M0 0h9" pathLength="2000000"/>', "pathlength on a <path>"),
        ('<path d="M0 0h9" vector-effect="non-scaling-stroke"/>', "vector-effect on a <path>"),
        ('<path d="M0 0H9" stroke-dasharray=".0002"/>', "too many dashes"),
        ('<path d="M9 9Q0 0 9 9V0H0ZL0 0" stroke-dasharray=".001"/>', "too many dashes"),
        ('<circle r="300" stroke-dasharray=".0071"/>', "too many dashes"),
        ('<polygon points="0,0 9e9,0" stroke-dasharray="1"/>', "too many dashes"),
        ('<line x2="1e999" stroke-dasharray="1"/>', "too many dashes"),
        ('<polyline points="0,0 9e9,0 x" stroke-dasharray="1"/>', "no plain numbers"),
        # A small `t` goes on from a point that no number of the path tells.
        ('<path d="M0 0q9 9 9 0t9 0" stroke-dasharray="1"/>', "write those capitals"),
        ('<path d="M0 0H9" stroke-dasharray="1%"/>', "write plain numbers"),
        ('<rect width="9e9%" stroke-dasharray="1"/>', "write a plain number"),
        ('<g stroke-dasharray="1"><path/></g>', "put it on the shape"),
        (_STRIPE + '<g fill="url(#p)"><rect/></g>', "a pattern as the fill of a <g>"),
        (_STRIPE + '<rect fill="url(#p)"/>' * 2, "2 uses of a pattern; the limit is 1"),
        (_STRIPE + '<rect fill="url(#p)" stroke="url(#p)"/>', "2 uses of a pattern"),
        (_TILE % ("<rect/>" * 2), "write all lines as one <path>"),
        (_TILE % '<path d="M0 0H8"/>', "write all lines as one <path>"),
        (_TILE % "<g><rect/></g>", "write all lines as one <path>"),
        (_TILE % '<rect fill="url(#p)"/>', "give it a plain colour"),
        (_STRIPE.replace('"8" height="8"', '"7.9" height="8"'), "width '7.9' (write 8 or more)"),
        (_STRIPE.replace('height="8" p', 'height="1%" p'), "height '1%' (write 8 or more)"),
        (_STRIPE.replace("userSpaceOnUse", "objectBoundingBox"), "without patternUnits"),
        (_STRIPE.replace('"p"', '"p" viewBox="0 0 9e9 9"'), "viewbox on a <pattern>"),
        (_STRIPE.replace('"p"', '"p" patternTransform="scale(.01)"'), "patterntransform on a"),
        ('<rect opacity=".9"/>' * 61, "61 uses of opacity"),
        ('<filter id="f"/>', "<filter> (for a shadow, lay a few pale shapes"),
        ("<feGaussianBlur/>", "<fegaussianblur> (for a shadow"),
        ('<rect filter="url(#f)"/>', "filter on a <rect>"),
    ],
)
def test_what_a_browser_may_draw_for_ever_is_refused_wherever_it_stands(shapes, says):
    svg = f'<svg xmlns:xlink="http://www.w3.org/1999/xlink" aria-label="x">{shapes}</svg>'
    data = "data:image/svg+xml;base64," + base64.b64encode(
        svg.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"', 1).encode()
    ).decode("ascii")
    for card in (
        {"body_html": DRAWN + svg},
        {"body_html": f'<img src="{data}" alt="x">'},
        {"body_html": DRAWN, "look": {**BOARD, "art": svg}},
        {"answers": [{**a, "picture": svg} for a in ANSWERS]},
    ):
        assert says in _refused(**card)


def test_a_dashed_chart_of_many_points_is_taken():
    points = "".join(f"L{at * 2} {at * 37 % 400}" for at in range(300))
    line = f'<path d="M0 0{points}" stroke-dasharray="4 3" stroke-dashoffset="2"/>'
    ring = '<circle r="40" stroke-dasharray="67 100"/>'
    svg = f'<svg viewBox="0 0 600 400" aria-label="x">{line}{ring}</svg>'
    assert _card(body_html=svg)["body_html"] == svg


def test_an_everyday_drawing_is_taken_wherever_it_stands():
    svg = (
        '<svg viewBox="0 0 90 60" aria-label="Ten cups"><title>Ten cups</title><defs>'
        '<linearGradient id="g"><stop offset="0" stop-color="red"/></linearGradient>'
        f"{_STRIPE}</defs>"
        '<path d="M0 30H90" stroke-dasharray="4 3" stroke="url(#g) red"/>'
        '<rect fill="url(#p)" width="9" height="9" opacity=".5"/>'
        '<g transform="translate(4 4)"><rect width="9" height="9"/></g></svg>'
    )
    assert _card(body_html=svg)["body_html"] == svg
    assert _card(body_html=DRAWN, look={**BOARD, "art": svg})
    assert _card(answers=[{**a, "picture": svg} for a in ANSWERS])


def test_a_style_rule_names_gradients_and_draws_no_dashes():
    page = "<style>.e{fill:url(#p)}</style><svg aria-label='x'>%s<rect class='e'/></svg>"
    assert _card(body_html=page % '<radialGradient id="p"/>')
    assert "a style names gradients" in _refused(body_html=page % (_TILE % "<rect/>"))
    assert "not in the drawing" in _refused(body_html=page % "")
    dashed = page.replace("fill:url(#p)", "stroke-dash\\61rray:1")
    assert "write it as an attribute" in _refused(body_html=dashed % "")


@pytest.mark.parametrize(
    ("shape", "says"),
    [
        ('<pattern id="ÿ0"/><rect fill="url(#ÿ0)"/>', "write url(#id)"),
        ('<pattern id="a"/><rect fill="url(#%61)"/>', "write url(#id)"),
        ('<pattern id="a"/><rect fill="url(#a\\)0)"/>', "fill 'url(#a"),
        ('<pattern id="a"/><rect fill="url(&#39;#a\\&#39;0&#39;)"/>', "write url(#id)"),
        ('<pattern id="a"/><rect fill="u\\72&#13;&#10;l(#a)"/>', "no backslash"),
        ('<rect fill="url(#b)"/>', "names #b, which is not in the drawing"),
        ('<g id="b"/><rect fill="url(#b)"/>', "names #b, which is a <g>"),
        # Two of one id: a browser takes one of them, and either must be fit.
        (_TILE % "" + '<g id="p"/><rect fill="url(#p)"/>', "names #p, which is a <g>"),
    ],
)
def test_a_reference_a_browser_could_read_otherwise_is_refused(shape, says):
    svg = f'<svg aria-label="x">{shape}</svg>'
    assert says in _refused(body_html=DRAWN + svg)
    assert says in _refused(body_html=DRAWN, look={**BOARD, "art": svg})


@pytest.mark.parametrize(
    ("shape", "says"),
    [
        ("<style>text{text-shadow:0 0 99px red}</style>", "holds <style>"),
        ('<rect style="mask:linear-gradient(red,blue)"/>', "holds a style attribute"),
    ],
)
def test_a_picture_holds_no_style(shape, says):
    svg = f"<svg>{shape}</svg>"
    assert says in _refused(answers=[{**a, "picture": svg} for a in ANSWERS])
    assert says in _refused(body_html=DRAWN, look={**BOARD, "art": svg})


def test_a_word_with_url_in_it_and_an_id_nothing_names_are_no_reference():
    page = '<svg aria-label="x"><rect id="柱" class="hourly" width="9"/></svg>'
    assert _card(body_html=page)["body_html"] == page


_VP8X = b"RIFF\x00\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00%b\x00\x00\x00%b"
_JPEG = b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x11\x08%b" + b"\x00" * 12


@pytest.mark.parametrize(
    ("picture", "says"),
    [
        (_image("png", _png(1000, 2000)), None),
        (_image("png", _png(30000, 9000)), "an image of 30000 x 9000 pixels"),
        (_image("png", _png(9, 9, b"acTL")), "more than one frame"),
        (_image("png", _png(0, 9)), "0 x 9 pixels"),
        (_image("webp", _VP8X % (b"\x00", b"\x63\x00\x00\x63\x00\x00")), None),
        (_image("webp", _VP8X % (b"\x00", b"\xff\xff\x00\xff\xff\x00")), "65536 x 65536 pixels"),
        (_image("webp", _VP8X % (b"\x02", b"\x63\x00\x00\x63\x00\x00")), "more than one frame"),
        (_image("jpeg", _JPEG % struct.pack(">HH", 30, 40)), None),
        (_image("jpeg", _JPEG % struct.pack(">HH", 60000, 60000)), "60000 x 60000 pixels"),
        (
            _image("jpeg", _JPEG % struct.pack(">HH", 9, 9) + b"\xff\xda" * 21),
            "more than one frame",
        ),
        (_image("jpeg", b"\xff\xd8\xff\xe0\x00"), "size cannot be read"),
        # A filling byte: a browser finds the size after it, 60000 x 60000.
        (
            _image("jpeg", b"\xff\xd8\xff" + (_JPEG % struct.pack(">HH", 60000, 60000))[2:]),
            "size cannot be read",
        ),
        (
            _image("jpeg", b"\xff\xd8\xff\x01" + (_JPEG % struct.pack(">HH", 9, 9))[2:]),
            "size cannot be read",
        ),
        ("data:image/gif;base64,R0lGODlhAQABAAAAACw=", "must be a data: URL"),
    ],
    ids=lambda value: None if value is None else value[:22],
)
def test_a_raster_picture_unpacks_to_one_still_of_a_known_size(picture, says):
    answers = [{**a, "picture": picture} for a in ANSWERS]
    page = f'<p>x</p><img src="{picture}" alt="x">'
    if says is None:
        assert _card(answers=answers) and _card(body_html=page)
        return
    assert says in _refused(answers=answers)
    _refused(body_html=page)


def test_a_picture_may_have_an_xml_head_and_a_few_words_and_a_backdrop_no_words():
    svg = "<svg><text>%s</text></svg>"
    head = '<?xml version="1.0" encoding="UTF-8"?>\n'
    assert _card(answers=[{**a, "picture": head + svg % "A"} for a in ANSWERS])
    long = [{**a, "picture": svg % ("A" * 501)} for a in ANSWERS]
    assert "501 characters of text" in _refused(answers=long)
    assert "holds <text>" in _refused(body_html=DRAWN, look={**BOARD, "art": svg % "A"})


@pytest.mark.parametrize(
    ("head", "again", "tail", "says"),
    [
        ("p{a:url(", " ", "'", "a url() in its CSS with an address"),
        ("p{a:", "url(#", "", "more than 100 url() in its CSS"),
        ("p{a:", "url('", "", "more than 100 url() in its CSS"),
        ("p{a:", "'\\", "", None),
        ("", "/*", "", None),
        ("", "a:'", "", None),
    ],
    ids=["spaces", "references", "quotes", "strings", "comments", "contents"],
)
def test_a_style_built_to_be_slow_to_read_is_read_in_one_pass(head, again, tail, says):
    """The gateway reads a card's CSS with the one lock held that every request waits for."""
    from conftest_redos import REDOS_LARGE_PUMPS, assert_rejected_without_backtracking

    def page(times: int) -> str:
        return f"{DRAWN}<style>{head}{again * times}{tail}</style>"

    def read(html: str) -> None:
        try:
            _card(body_html=html)
        except decision_cards.CardError:
            pass

    # The longest page is refused for its CSS or taken, so its size alone never ends the read.
    longest = page(REDOS_LARGE_PUMPS[-1])
    if says is None:
        assert _card(body_html=longest)
    else:
        assert says in _refused(body_html=longest)
    assert_rejected_without_backtracking(read, page)


def test_a_number_past_the_parsers_limit_in_a_picture_is_a_refusal_not_a_crash():
    svg = f'<svg><rect fill="&amp;#{"9" * 5000};"/></svg>'
    try:
        _card(body_html=DRAWN, look={**BOARD, "art": svg})
    except decision_cards.CardError as exc:
        assert "look.art" in exc.message


def test_a_secret_cut_into_pieces_that_show_as_one_refuses():
    whole = github_classic()
    a, b, c = whole[:9], whole[9:20], whole[20:]
    nested = f"<text>{a[:2]}<tspan>{a[2:]}<tspan>{b}</tspan>{c[:9]}</tspan>{c[9:]}</text>"
    svg = f"<svg>{nested}</svg>"
    assert "credential" in _refused(answers=[{**x, "picture": svg} for x in ANSWERS])
    for content in (f"'{a}' '{b}' '{c}'", f"'{a}\\\n{b}{c}'"):
        page = f"{DRAWN}<style>p:after{{content:{content}}}</style>"
        assert "credential" in _refused(body_html=page)
    assert "attr" in _refused(body_html=DRAWN + "<style>p:after{content:attr(title)}</style>")


def test_a_backdrop_must_leave_the_words_readable_whatever_it_draws():
    near = {**BOARD, "ink": "#a8a8a8", "muted": "#8a8a8a"}
    assert _card(body_html=DRAWN, look=near)
    said = _refused(body_html=DRAWN, look={**near, "art": ART})
    assert "look.muted #8a8a8a" in said and "over look.art" in said
    assert _card(body_html=DRAWN, look={**BOARD, "art": ART})


@pytest.mark.parametrize(
    "page",
    [
        "<style>i{content:'%s'}</style><p>x</p>",
        '<svg aria-label="%s"><rect/></svg>',
        "<svg><text>%s</text></svg>",
    ],
)
def test_a_secret_in_a_drawing_is_cut_and_a_hidden_one_refuses(page):
    secret = github_classic()
    coded = "".join(f"&#{ord(ch)};" for ch in secret)
    assert "credential" in _refused(body_html=page % coded)
    try:
        assert secret not in json.dumps(_card(body_html=page % secret))
    except decision_cards.CardError as exc:
        assert "credential" in exc.message


def test_a_secret_spelled_in_css_escapes_refuses():
    escaped = "".join(f"\\{ord(ch):x} " for ch in github_classic())
    page = f"<style>i::after{{content:'{escaped}'}}</style><p>x</p>"
    assert "credential" in _refused(body_html=page)


def test_a_photo_in_a_page_comes_through_byte_for_byte():
    page = f'<img src="{PNG}" alt="A red door"><p>Two of them</p><img src="{PNG}" alt="b">'
    assert _card(body_html=page)["body_html"] == page


def test_a_drawing_counts_only_what_is_read():
    quiet = "<style>" + ".a{color:red}" * 200 + "</style><svg><title>" + "字" * 200
    assert _card(body_html=quiet + "</title><text>字</text></svg>")
    assert "it counts 101" in _refused(body_html=f"<svg><text>{'字' * 101}</text></svg>")
    # Two labels beside each other are two words.
    assert "it counts 102" in _refused(body_html="<svg>" + "<text>a</text>" * 68 + "</svg>")


def test_a_picture_nobody_can_hear_is_refused_and_text_alone_is_no_drawing():
    assert "aria-label" in _refused(body_html="<svg><rect width='3'/></svg>")
    assert "shows no evidence" in _refused(body_html="<div>Two reviews are red</div>")


@pytest.mark.parametrize(
    ("over", "says"),
    [
        ({"ink": "#777777"}, "look.ink #777777 on look.surface #121417 has contrast 4.1:1"),
        ({"muted": "#5a5a5a"}, "it needs 4.5:1"),
        ({"accent": "#222222"}, "it needs 3:1"),
        ({"surface": "black"}, "look.surface must be a colour written #rrggbb"),
        ({"radius": 40}, "look.radius is 40; use 2 to 20"),
        ({"title": "Comic Sans"}, 'look.title must be "sans" or "serif"'),
        ({"font": "x"}, "look.font is not a field"),
        ({"art": "<svg><path></svg>"}, "look.art is not well-formed XML"),
        ({"art": "<svg><script/></svg>"}, "look.art holds <script>"),
        ({"art": "<svg><g onload='x'/></svg>"}, "look.art holds the attribute onload"),
        ({"art": "<!DOCTYPE svg><svg/>"}, "look.art must start with <svg"),
        ({"art": "<svg><!-- x --></svg>"}, "look.art holds a comment"),
        ({"art": f"<svg><desc>{'x' * 16384}</desc></svg>"}, "look.art is over 16384 bytes"),
    ],
    ids=lambda value: "" if isinstance(value, dict) else value[:40],
)
def test_a_look_that_would_not_read_or_draw_is_refused_with_its_number(over, says):
    assert says in _refused(body_html=DRAWN, look={**BOARD, **over})


def test_a_page_theme_gives_its_colours_only_when_it_names_them_and_they_read():
    tokens = {"--bg": "#fff", "--text": "#111111", "--muted": "#555", "--accent": "#0d6b78"}
    look = decision_card_look.panel_look({"theme": {"tokens": tokens}})
    assert look == {
        "surface": "#ffffff",
        "ink": "#111111",
        "muted": "#555555",
        "accent": "#0d6b78",
    }
    no_small = {k: v for k, v in tokens.items() if k != "--muted"}
    small = decision_card_look.panel_look({"theme": {"tokens": no_small}})
    assert small is not None and small["muted"] == "#111111"
    for wrong in (
        {**tokens, "--accent": "var(--brand)"},
        {**tokens, "--text": "#999999"},
        {k: v for k, v in tokens.items() if k != "--accent"},
        {"--panel-bg": "#ffffff"},
    ):
        assert decision_card_look.panel_look({"theme": {"tokens": wrong}}) is None
    assert decision_card_look.panel_look(None) is None
    assert decision_card_look.panel_look({"theme": {}}) is None


@pytest.mark.asyncio
async def test_a_card_without_a_look_wears_its_bots_page(
    env, bot_session, monkeypatch  # noqa: F811
):
    _, _, _, _, _, app = env
    app.middlewares.append(bot_session)
    tokens = {"--bg": "#121417", "--text": "#f4efe2", "--accent": "#f6c343"}
    asked: list[tuple[str, str]] = []

    async def page(slug, member):
        asked.append((slug, member))
        return {"theme": {"tokens": tokens}}, 1

    monkeypatch.setattr("kiro_crew.dashboard.widget_snapshot.package_in_force", page)
    card = {"kind": "choose", "title": "Keep it?", "answers": ANSWERS, "body_html": DRAWN}
    async with TestClient(TestServer(app)) as http:
        for look in (None, {**BOARD, "surface": "#000000"}):
            body = {**card, **({"look": look} if look else {})}
            opened = await http.post("/api/agent-decision/open", json=body, headers=_bot())
            assert opened.status == 200, await opened.text()
        listed = (await (await http.get("/api/decision-cards")).json())["cards"]
    assert [c["look"]["surface"] for c in listed] == ["#121417", "#000000"]
    assert [member for _, member in asked] == ["ada"]


def test_pictures_and_hints_are_evidence_on_every_answer_or_none():
    pictured = [{**a, "picture": PNG} for a in ANSWERS]
    assert _card(answers=pictured)["media"]["pictures"] == {"a": PNG, "b": PNG}
    # The one recommended may say why.
    assert _card(answers=[pictured[0], {**pictured[1], "hint": "Seen first"}])
    assert "some answers have a picture" in _refused(answers=[pictured[0], ANSWERS[1]])
    assert _card(answers=[{**a, "hint": "9 GB"} for a in ANSWERS])
    assert "some answers have a hint" in _refused(answers=[{**ANSWERS[0], "hint": "9"}, ANSWERS[1]])
    assert "limit is 16" in _refused(answers=[{**a, "hint": "x" * 17} for a in ANSWERS])
    both = [{**a, "hint": "9 GB", "effect": "Slower."} for a in ANSWERS]
    assert "both an effect and a hint" in _refused(answers=both)


@pytest.mark.parametrize(
    ("picture", "says"),
    [
        ("https://a.example/x.png", "must be a data: URL"),
        ("data:text/html,x", "must be a data: URL"),
        ("data:image/png;base64,QUJD", "no png image"),
        ("<svg><script/></svg>", "holds <script>"),
        (PNG[:-4] + "A" * 49152, "the limit is 49152"),
        ("<svg><text>%s</text></svg>", "a credential"),
        (7, "must be a data: URL"),
    ],
    ids=["address", "page", "not-png", "script", "big", "secret", "number"],
)
def test_a_picture_that_loads_runs_or_is_too_big_is_refused(picture, says):
    if isinstance(picture, str):
        picture = picture.replace("%s", github_classic())
    said = _refused(answers=[{**a, "picture": picture} for a in ANSWERS])
    assert "answers[0].picture" in said and says in said


def test_an_svg_picture_is_stored_as_an_image():
    url = _card(answers=[{**a, "picture": ART.replace("var(--accent)", "red")} for a in ANSWERS])[
        "media"
    ]["pictures"]["a"]
    head, _, data = url.partition(",")
    assert head == "data:image/svg+xml;base64"
    assert decision_card_page.check_svg(base64.b64decode(data).decode(), lambda text: text)


def test_a_final_answer_is_kept_and_nothing_is_recommended_beside_it():
    card = _card(body_html=DRAWN, answers=[{**ANSWERS[0], "final": True}, ANSWERS[1]])
    assert [a.get("final") for a in card["answers"]] == [True, None]
    assert not any(a["recommended"] for a in card["answers"])
    assert "final must be a boolean" in _refused(answers=[{**ANSWERS[0], "final": "yes"}])


@pytest.mark.asyncio
async def test_the_list_names_a_cards_pictures_and_its_page_route_carries_them(env):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = await _open(
        state,
        slot,
        big=None,
        look={**BOARD, "art": ART},
        body_html=DRAWN,
        answers=[{**a, "picture": PNG} for a in ANSWERS],
    )
    async with TestClient(TestServer(app)) as http:
        (listed,) = (await (await http.get("/api/decision-cards")).json())["cards"]
        page = await http.get(f"/api/decision-cards/{rec['card_id']}/frame?open={rec['open_id']}")
        got = await page.json()
    assert listed["drawn"] and listed["has_art"] and listed["look"]["radius"] == 8
    assert [a["has_picture"] for a in listed["answers"]] == [True, True]
    assert not {"media", "body_html"} & set(listed)
    assert set(got) == {"html", "art", "pictures"} and got["pictures"]["b"] == PNG


@pytest.mark.asyncio
async def test_an_answered_drawing_stays_whole_in_the_chat_and_a_heavy_one_is_held(
    env,  # noqa: F811
):
    state, slot, _, _, _, app = env
    heavy = PNG[:-4] + "A" * 20000
    rec = dict(
        await _open(
            state,
            slot,
            big=None,
            look=BOARD,
            body_html=DRAWN,
            answers=[{**a, "picture": heavy} for a in ANSWERS],
        )
    )
    async with TestClient(TestServer(app)) as http:
        assert (await http.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    meta = _user_rows(slot)[-1]["meta"]
    assert meta[FACE]["media"]["pictures"]["a"] == heavy and meta[FACE]["drawn"] is True
    sent = without_held_page(meta)[FACE]
    assert sent[PAGE_HELD_KEY] is True and not {"media", "body_html"} & set(sent)
    light = {**meta, FACE: {**meta[FACE], "media": {"art": ART}}}
    assert without_held_page(light) is light


SCALE = {"type": "scale", "unit": "MB", "limit": 10, "to": 12, "values": [8, 11]}
TIMELINE = {"type": "timeline", "rows": [{"name": "Backup", "from": "23:00", "to": "01:00"}]}
BIG = {"name": "Page opens in", "now": "410 ms", "to": "180 ms"}


_COPIED = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9" aria-label="x">'
    '<g id="a"><rect width="1" height="1"/></g><use href="#a" x="3"/></svg>'
)
OLD_DRAWN = {
    "body_html": DRAWN + _COPIED,
    "drawn": True,
    "media": {"art": _COPIED, "pictures": {}},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("part", [{"chart": SCALE}, {"chart": TIMELINE}, {"big": BIG}, OLD_DRAWN])
async def test_a_stored_card_with_a_part_no_tool_sends_now_still_shows_and_answers(
    env, tmp_path, part  # noqa: F811
):
    state, slot, _, _, _, app = env
    (tmp_path / "s").mkdir()
    store = state._decision_card_store = _store(tmp_path / "s")
    rec, _ = await store.open_saved(
        slot_key=slot.key,
        owner_kind="bot",
        owner_name=slot.agent,
        session_key=f"dashboard:{slot.key}",
        # As the store holds it: a drawing the check refuses today was taken before.
        fields=(
            {**_card(look=BOARD, body_html=DRAWN), **part} if part is OLD_DRAWN else _card(**part)
        ),
    )
    state._decision_card_store = again = _store(tmp_path / "s")
    await again.warm()
    (shown,) = again.list_open()
    if part is not OLD_DRAWN:
        assert {k: shown[k] for k in part} == part
    async with TestClient(TestServer(app)) as http:
        if part is OLD_DRAWN:
            at = f"/api/decision-cards/{rec['card_id']}/frame?open={rec['open_id']}"
            frame = await http.get(at)
            assert (frame.status, "<use" in await frame.text()) == (200, True)
        assert (await http.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    assert {k: _user_rows(slot)[-1]["meta"][FACE][k] for k in part} == part
