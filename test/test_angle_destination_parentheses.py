"""A ``<...>`` image destination keeps its parentheses as characters, as CommonMark reads it.

The composer wraps a path that holds a space, ``(`` or ``)`` in angle brackets
(``chat_attachments._encode_destination``, and ``mdImageDest`` on the website), so
a picture under a folder named ``p(aren`` is written ``![image](</t/p(aren/x.png>)``.
The readers counted that ``(`` and never found the destination's end: the picture
was not uploaded, copied or replayed, and the history scrubber mangled the row.
"""

from __future__ import annotations

import pytest

from kiro_crew.chat_attachments import _encode_destination
from kiro_crew.dashboard.chat_title import _strip_markdown_images
from kiro_crew.image_refs import STRIPPED_IMAGE_MARKER, strip_image_refs
from kiro_crew.messaging import outbound_files

#: Paths the composer wraps: an unbalanced parenthesis either way, one beside a
#: space, and the balanced pair and the space that read on main too.
_WRAPPED_PATHS = [
    "/t/p(aren/x.png",
    "/t/p)aren/x.png",
    "/t/p(a b/x.png",
    "/t/a(1)/x.png",
    "/t/a b/x.png",
]


def _composed(path: str) -> str:
    return f"![image]({_encode_destination(path, angle_wrapped=False)})"


def _local_ref_destinations(text: str) -> list[str]:
    return [ref.dest for ref in outbound_files.iter_local_refs(text)]


@pytest.mark.parametrize("path", _WRAPPED_PATHS)
def test_every_reader_reads_the_composers_wrapped_destination(path: str) -> None:
    markup = _composed(path)
    assert markup.startswith("![image](<"), markup
    assert outbound_files.md_destination(markup[len("![image](") :]) == path
    assert [dest for _opener, dest, _n in outbound_files.iter_image_destinations(markup)] == [path]
    [ref] = outbound_files.iter_local_refs(markup)
    assert (ref.start, ref.end, ref.dest) == (0, len(markup), path)
    assert outbound_files.open_ref_start(markup) is None
    assert outbound_files.open_ref_start(markup[:-1]) == 0, "still arriving"
    assert strip_image_refs(markup) == STRIPPED_IMAGE_MARKER
    assert _strip_markdown_images(markup) == " "


def test_the_commonmark_example_reads_its_angle_destination() -> None:
    """CommonMark's own example: ``[link](<foo(and(bar)>)`` links to ``foo(and(bar)``."""
    assert outbound_files.md_destination("<foo(and(bar)>)") == "foo(and(bar)"


@pytest.mark.parametrize(
    ("markup", "dest"),
    [
        ("![x](  </t/p(x.png>)", "/t/p(x.png"),
        ('![x](</t/p(x.png> "a title")', "/t/p(x.png"),
        ("![x](</t/a\\>(b.png>)", "/t/a>(b.png"),
    ],
    ids=["blanks-before-the-wrap", "a-title-after-it", "an-escaped-angle-inside"],
)
def test_an_angle_destination_reads_whole_around_blanks_a_title_and_escapes(
    markup: str, dest: str
) -> None:
    assert _local_ref_destinations(markup) == [dest]


@pytest.mark.parametrize(
    "markup",
    ["![x](</t/a<b(c.png>)", "![x](</t/p(x\n.png>)", "![x](/t/p(x.png)"],
    ids=["an-unescaped-angle-inside", "a-line-break-inside", "a-bare-unbalanced-paren"],
)
def test_what_is_no_angle_destination_keeps_the_parenthesis_walk(markup: str) -> None:
    """CommonMark refuses each of these as a destination, and so does every reader."""
    assert [d for _o, d, _n in outbound_files.iter_image_destinations(markup)] == [None]
    assert _local_ref_destinations(markup) == []


def test_a_picture_after_a_wrapped_one_still_reads() -> None:
    text = f"{_composed('/t/p(x.png')} and ![b](/t/y.png)"
    assert _local_ref_destinations(text) == ["/t/p(x.png", "/t/y.png"]


@pytest.mark.parametrize(
    ("text", "dest"),
    [
        ("Open with `](<`, see ![demo](/tmp/demo.png), close with `>)`.", "/tmp/demo.png"),
        ("See [docs](<https://x/a b) and ![img](/tmp/i.png) -> done", "/tmp/i.png"),
        ("\\[l](<![a](/t/x.png)>)", "/t/x.png"),
        ("[l](<![a](/t/x.png)> no close paren", "/t/x.png"),
    ],
    ids=["in-inline-code", "an-unclosed-link", "an-escaped-label", "a-wrap-no-paren-closes"],
)
def test_a_wrap_that_opens_no_image_destination_hides_no_picture(text: str, dest: str) -> None:
    """Only an image destination's own leading wrap is one token; any other ``](<`` reads as before."""
    assert _local_ref_destinations(text) == [dest]
    assert outbound_files.open_ref_start(text) is None
