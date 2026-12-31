"""``computer_use.drawing_items``: what an item may be, where it lands, what is cut.

Pure, so every platform runs it. An item that is not exactly one of ours is refused with a
sentence; a text can not hide or turn a part of itself, and is cut and redacted; a mark
stays on its display and in the rectangle it says it has.
"""

from __future__ import annotations

import math

import pytest

from kiro_crew.computer_use import drawing_items as di

DISPLAY = (0.0, 0.0, 1440.0, 900.0)
SECOND = (1440.0, -200.0, 1000.0, 800.0)
WINDOW = (200.0, 100.0, 600.0, 400.0)
BUTTON = (700.0, 440.0, 80.0, 24.0)


def _advances(text: str, size: float) -> list[float]:
    """A font whose letters are 0.6 of its size wide, its digits 0.9, and Chinese the size."""
    at = [0.0]
    for char in text:
        wide = 1.0 if char > "\u2e80" else 0.9 if char.isdigit() else 0.6
        at.append(at[-1] + (0.0 if char == "\u0301" else wide * size))
    return at


def _make(raw, place=None, scrub=str) -> di.Mark:
    return di.make(raw, place or di.Place(DISPLAY, DISPLAY), scrub, _advances)


def _all_points(mark: di.Mark):
    return [point for stroke in mark.strokes for point in stroke]


SHAPES = {
    "line": {"kind": "line", "points": [[0.1, 0.1], [0.5, 0.1]]},
    "arrow": {"kind": "arrow", "points": [[0.1, 0.1], [0.5, 0.6]]},
    "circle": {"kind": "circle", "points": [[0.1, 0.1], [0.3, 0.3]]},
    "box": {"kind": "box", "points": [[0.3, 0.3], [0.1, 0.1]]},
    "path": {"kind": "path", "points": [[0.1, 0.1], [0.2, 0.3], [0.3, 0.1]]},
}


@pytest.mark.parametrize("kind", sorted(SHAPES))
def test_a_shape_is_open_strokes_inside_its_own_rectangle(kind) -> None:
    mark = _make(SHAPES[kind])
    left, top, wide, high = mark.rect
    assert mark.strokes and not mark.lines and mark.color == "blue"
    for x, y in _all_points(mark):
        assert left <= x <= left + wide and top <= y <= top + high
    assert mark == _make(SHAPES[kind])


def test_fractions_count_from_the_window_or_the_display() -> None:
    raw = {"kind": "line", "points": [[0, 0], [1, 1]]}
    first, last = _make(raw).strokes[0][0], _make(raw).strokes[0][-1]
    assert first == (0.0, 0.0) and last == pytest.approx((1440.0, 900.0))
    second = _make(raw, di.Place(SECOND, SECOND)).strokes[0]
    assert second[0] == (1440.0, -200.0) and second[-1] == pytest.approx((2440.0, 600.0))
    window = _make(raw, di.Place(WINDOW, DISPLAY)).strokes[0]
    assert window[0] == (200.0, 100.0) and window[-1] == pytest.approx((800.0, 500.0))


def test_a_ring_goes_around_its_element_and_an_arrow_ends_at_its_edge() -> None:
    place = di.Place(WINDOW, DISPLAY, BUTTON)
    ring = _make({"kind": "ring", "element": 3}, place)
    assert all(not di.overlap((x, y, 0.01, 0.01), BUTTON) for x, y in _all_points(ring))
    arrow = _make({"kind": "arrow", "element": 3}, place)
    tip = arrow.strokes[0][-1]
    assert 0 < math.dist(tip, (740.0, 452.0)) < 60
    assert not di.overlap((*tip, 0.01, 0.01), BUTTON)
    named = _make({"kind": "arrow", "element": 3, "points": [[0.1, 0.1]]}, place)
    assert named.strokes[0][0] == pytest.approx((260.0, 140.0))
    with pytest.raises(di.ItemRefused, match="inside the element"):
        _make({"kind": "arrow", "element": 3, "points": [[0.9, 0.88]]}, place)


def test_a_circle_or_a_box_goes_around_an_element_and_a_line_under_it() -> None:
    place = di.Place(WINDOW, DISPLAY, BUTTON)
    for kind in ("circle", "box"):
        mark = _make({"kind": kind, "element": 3}, place)
        assert all(not di.overlap((x, y, 0.01, 0.01), BUTTON) for x, y in _all_points(mark))
        assert di.overlap(mark.rect, BUTTON) and mark.rect[2] < BUTTON[2] + 40
    line = _make({"kind": "line", "element": 3}, place).strokes[0]
    assert line[0][0] == 700.0 and line[-1][0] == pytest.approx(780.0)
    assert min(y for _x, y in line) > 464.0


def test_an_arrow_goes_from_one_element_to_another() -> None:
    menu = (220.0, 110.0, 40.0, 20.0)
    raw = {"kind": "arrow", "element": 3, "from": 1}
    assert di.start_of(raw, "arrow") == 1 and di.start_of({}, "text") is None
    shaft = _make(raw, di.Place(WINDOW, DISPLAY, BUTTON, menu)).strokes[0]
    assert math.dist(shaft[0], (240.0, 120.0)) < 40 and math.dist(shaft[-1], (740.0, 452.0)) < 60
    for bad in ({**raw, "points": [[0, 0]]}, {"from": 1}, {**raw, "from": "1"}):
        with pytest.raises(di.ItemRefused):
            di.start_of(bad, "arrow")
    with pytest.raises(di.ItemRefused):
        di.start_of(raw, "ring")


def test_a_path_keeps_its_sharp_corners_and_rounds_the_others() -> None:
    roof = _make({"kind": "path", "points": [[0.1, 0.5], [0.3, 0.1], [0.5, 0.5]]}).strokes[0]
    slope = (90 - 450) / (432 - 144)
    assert all(y == pytest.approx(450 + slope * (x - 144)) for x, y in roof[:5])
    assert min(y for _x, y in roof) == pytest.approx(90.0)
    wave = _make({"kind": "path", "points": [[0.1, 0.5], [0.3, 0.45], [0.5, 0.5]]}).strokes[0]
    assert wave[8][1] < 450 - (450 - 405) / 2


@pytest.mark.parametrize(
    "element, side",
    [
        ((100.0, 400.0, 80.0, 24.0), "right"),
        ((1340.0, 400.0, 80.0, 24.0), "left"),
        ((20.0, 400.0, 1400.0, 24.0), "under"),
        ((20.0, 840.0, 1400.0, 24.0), "over"),
    ],
)
def test_a_text_stands_beside_its_element_where_there_is_room(element, side) -> None:
    mark = _make(
        {"kind": "text", "text": "Press this", "element": 1}, di.Place(WINDOW, DISPLAY, element)
    )
    assert not di.overlap(mark.rect, element)
    x, y = mark.rect[:2]
    assert {
        "right": x > element[0] + element[2],
        "left": x + mark.rect[2] < element[0],
        "under": y > element[1],
        "over": y + mark.rect[3] < element[1] + 5,
    }[side]


BAD_ITEMS = [
    ("circle", "an object"),
    (None, "an object"),
    ({}, "kind is one of"),
    ({"kind": "image", "url": "x"}, "unknown key url"),
    ({"kind": "image"}, "kind is one of"),
    ({"kind": ["line"]}, "kind is one of"),
    ({"kind": "line", "points": [[0, 0], [1, 1]], "fill": True}, "unknown key fill"),
    ({"kind": "line", "points": [[0, 0], [1, 1]], "color": "#ff0000"}, "color is one of"),
    ({"kind": "line", "points": [[0, 0], [1, 1]], "color": ["red"]}, "color is one of"),
    ({"kind": "line", "points": [[0, 0], [1, 1]], "width": 40}, "width is one of"),
    ({"kind": "line", "points": [[0, 0]]}, "takes 2 points"),
    ({"kind": "line", "points": "0,0"}, "takes 2 points"),
    ({"kind": "line"}, "takes 2 points"),
    ({"kind": "line", "points": [[0, 0], [1.01, 1]]}, "a fraction from 0 to 1"),
    ({"kind": "line", "points": [[0, 0], [-0.1, 1]]}, "a fraction from 0 to 1"),
    ({"kind": "line", "points": [[0, 0], [float("nan"), 1]]}, "a fraction from 0 to 1"),
    ({"kind": "line", "points": [[0, 0], [True, 1]]}, "a fraction from 0 to 1"),
    ({"kind": "line", "points": [[0, 0], ["1", 1]]}, "a fraction from 0 to 1"),
    ({"kind": "line", "points": [[0, 0], [1, 1, 1]]}, "a fraction from 0 to 1"),
    ({"kind": "line", "points": [[0.5, 0.5], [0.5, 0.5]]}, "are the same"),
    ({"kind": "box", "points": [[0.5, 0.5], [0.5, 0.9]]}, "too close"),
    ({"kind": "path", "points": [[0.5, 0.5]] * 201}, "takes 2 to 200 points"),
    ({"kind": "line", "points": [[0, 0], [1, 1]], "text": "x"}, "only with it"),
    ({"kind": "text", "points": [[0, 0]]}, "text goes with kind text"),
    ({"kind": "text", "points": [[0, 0]], "text": 5}, "at most 3 lines"),
    ({"kind": "text", "points": [[0, 0]], "text": "x" * 1001}, "at most 3 lines"),
    ({"kind": "text", "points": [[0, 0]], "text": " \n\u200b\u202e "}, "empty"),
    ({"kind": "text", "points": [[0, 0], [1, 1]], "text": "x"}, "takes 1 points"),
]


@pytest.mark.parametrize("raw, why", BAD_ITEMS)
def test_an_item_that_is_not_ours_is_refused_with_a_sentence(raw, why) -> None:
    with pytest.raises(di.ItemRefused, match=why):
        _make(raw)


def test_a_path_takes_no_element_and_a_ring_needs_one() -> None:
    assert di.element_of({"element": 0}, "ring") == 0
    assert di.element_of({}, "line") is None
    for raw, kind in (({}, "ring"), ({"element": 1}, "path"), ({"element": True}, "ring")):
        with pytest.raises(di.ItemRefused):
            di.element_of(raw, kind)
    for bad in (-1, "3", 1.5):
        with pytest.raises(di.ItemRefused):
            di.element_of({"element": bad}, "ring")
    assert di.place_of({"element": 2, "in": "display"}, "window") == "display"
    assert di.place_of({}, "display") == "display"
    with pytest.raises(di.ItemRefused):
        di.place_of({"in": "nowhere"}, "display")


def test_a_text_loses_what_could_hide_or_turn_a_part_of_it() -> None:
    lines, cut = di.clean("a\u202eb\u200bc\x1b[31m\x00\r\nsecond\u2028third\ttab", str)
    assert lines == ("abc[31m", "second", "third tab") and not cut


def test_a_text_is_redacted_whole_before_it_is_cut() -> None:
    seen = []

    def redact(text: str) -> str:
        seen.append(text)
        return text.replace("key-123", "[REDACTED]")

    lines, cut = di.clean("my key\u200b-123\nb\nc\nd", redact)
    assert seen == ["my key-123\nb\nc\nd"]
    assert lines == ("my [REDACTED]", "b", "c") and cut
    assert di.clean("x" * 81, str) == (("x" * 80,), True)


def test_a_cut_text_says_so_and_a_long_line_wraps_to_its_display() -> None:
    long = _make({"kind": "text", "text": "word " * 15, "points": [[0.5, 0.5]], "size": "large"})
    assert 1 < len(long.lines) <= 3 and not long.cut
    more = _make(
        {"kind": "text", "text": "\n".join(["word " * 15] * 3), "points": [[0, 0]], "size": "large"}
    )
    assert len(more.lines) == 3 and "cut to 3 lines" in more.cut
    wide = _make({"kind": "text", "text": "字" * 80, "points": [[0, 0]], "size": "large"})
    assert len(wide.lines) == 3 and "".join(line.text for line in wide.lines) == "字" * 80
    unbroken = _make({"kind": "text", "text": "W" * 80, "points": [[0, 0]], "size": "large"})
    assert [len(line.text) for line in unbroken.lines] == [51, 29]


@pytest.mark.parametrize("display", [DISPLAY, SECOND])
@pytest.mark.parametrize("at", [[0, 0], [1, 1], [0.99, 0.01]])
@pytest.mark.parametrize(
    "text", ["Hi", "a longer note\nwith two lines", "你好，世界", "e\u0301" * 30]
)
def test_a_text_is_moved_to_stay_whole_on_its_display(display, at, text) -> None:
    mark = _make({"kind": "text", "text": text, "points": [at]}, di.Place(display, display))
    left, top, wide, high = mark.rect
    assert left >= display[0] and top >= display[1]
    assert left + wide <= display[0] + display[2] and top + high <= display[1] + display[3]
    for line in mark.lines:
        x, y, w, h = line.rect
        assert left <= x and x + w <= left + wide + 0.01 and top <= y and y + h <= top + high + 0.01


def test_every_text_carries_the_ghost_and_a_shape_gets_one_beside_it() -> None:
    text = _make({"kind": "text", "text": "Hi", "points": [[0.2, 0.2]]})
    assert len(text.strokes) == len(di.ghost(0, 0, 1))
    assert max(x for x, _y in _all_points(text)) < text.lines[0].rect[0]
    for at in ([0, 0], [1, 1], [0.5, 0.5]):
        shape = _make({"kind": "line", "points": [at, [0.4, 0.6]]})
        index, glyph = di.glyph_mark([shape], DISPLAY, ())
        assert index == 0
        assert not glyph.lines and glyph.color == shape.color
        assert all(0 <= x <= 1440 and 0 <= y <= 900 for x, y in _all_points(glyph))


@pytest.mark.parametrize("text, lines", [("one", 1), ("one\ntwo", 2), ("one\ntwo\nthree", 3)])
def test_a_text_of_more_lines_carries_the_ghost_on_the_last_one_too(text, lines) -> None:
    from kiro_crew.computer_use import annotation_proc

    mark = _make({"kind": "text", "text": text, "points": [[0.2, 0.2]]})
    parts = len(di.ghost(0, 0, 1))
    ghosts = [mark.strokes[i : i + parts] for i in range(0, len(mark.strokes), parts)]
    assert len(mark.lines) == lines and len(ghosts) == min(lines, 2)
    assert len(mark.strokes) <= annotation_proc.MAX_STROKES
    for ghost, line in zip(ghosts, (mark.lines[0], mark.lines[-1])):
        ys = [y for stroke in ghost for _x, y in stroke]
        assert line.rect[1] <= min(ys) and max(ys) <= line.rect[1] + line.rect[3]
    # The same size, one under the other.
    first, last = ghosts[0][0], ghosts[-1][0]
    down = last[0][1] - first[0][1]
    for (x, y), there in zip(first, last):
        assert (x, y + down) == pytest.approx(there)


def test_the_ghost_stands_where_no_stroke_of_the_call_crosses_it() -> None:
    wall = _make({"kind": "box", "points": [[0.38, 0.5], [0.62, 0.85]]})
    roof = _make({"kind": "path", "points": [[0.35, 0.51], [0.5, 0.24], [0.65, 0.51]]})
    index, glyph = di.glyph_mark([wall, roof], DISPLAY, ())
    assert not any(di.overlap(glyph.rect, (*p, 0.01, 0.01)) for p in _all_points(roof))
    assert not any(di.overlap(glyph.rect, (*p, 0.01, 0.01)) for p in _all_points(wall))
    assert index in (0, 1) and di.glyph_mark([wall], DISPLAY, ())[0] == 0


def test_the_ghost_keeps_off_the_window_buttons_and_the_named_elements() -> None:
    menu, buttons = (220.0, 148.0, 36.0, 28.0), (200.0, 100.0, *di.WINDOW_BUTTONS)
    search = (640.0, 148.0, 150.0, 28.0)
    arrow = _make(
        {"kind": "arrow", "element": 7, "from": 3}, di.Place(WINDOW, DISPLAY, search, menu)
    )
    assert di.overlap(di.glyph_mark([arrow], DISPLAY, ())[1].rect, buttons)
    _index, glyph = di.glyph_mark([arrow], DISPLAY, [buttons])
    assert not any(di.overlap(glyph.rect, rect) for rect in (menu, search, buttons))
    # Nowhere is free: it is still there.
    # No place at all is no ghost, and never one over what it must keep off.
    assert di.glyph_mark([arrow], DISPLAY, [DISPLAY]) == (0, None)


def test_the_ghost_of_a_ring_at_the_windows_corner_finds_a_place() -> None:
    """The first row of a sidebar: over it are the window's buttons."""
    row, buttons = (210.0, 146.0, 180.0, 28.0), (200.0, 100.0, *di.WINDOW_BUTTONS)
    ring = _make({"kind": "ring", "element": 1}, di.Place(WINDOW, DISPLAY, row))
    index, glyph = di.glyph_mark([ring], DISPLAY, [buttons])
    assert index == 0 and not any(di.overlap(glyph.rect, rect) for rect in (row, buttons))
    assert not di.covers(glyph.rect, ring)


def test_overlap_wants_a_shared_area() -> None:
    assert di.overlap((0, 0, 10, 10), (9, 9, 5, 5))
    assert not di.overlap((0, 0, 10, 10), (10, 0, 5, 5))


def test_the_tools_lists_and_limits_are_the_ones_that_are_judged() -> None:
    from kiro_crew.mcp_tools.catalog import desktop_screen as catalog
    from kiro_crew.validation_parts import input_bounds

    assert catalog.KINDS == di.KINDS and catalog.COLORS == tuple(di.COLORS)
    assert catalog.WIDTHS == tuple(di.WIDTHS) and catalog.SIZES == tuple(di.SIZES)
    assert input_bounds.MAX_SCREEN_DRAW_ITEMS == di.MAX_ITEMS
    assert input_bounds.MAX_SCREEN_DRAW_SECONDS == di.MAX_SECONDS
    properties = catalog.schemas()[0]["inputSchema"]["properties"]["items"]["items"]["properties"]
    assert set(properties) == di.ITEM_KEYS


def test_the_longest_path_is_within_what_the_child_takes() -> None:
    from kiro_crew.computer_use import annotation_proc

    path = _make({"kind": "path", "points": [[(i % 7) / 7, i / 200] for i in range(200)]})
    assert len(path.strokes[0]) <= annotation_proc.MAX_POINTS


@pytest.mark.parametrize("text", ["44444444", "2026/04/04", "WWWW", "你好", "\U0001f600 ok"])
def test_a_line_is_as_wide_as_the_font_says(text) -> None:
    mark = _make({"kind": "text", "text": text, "points": [[0.1, 0.1]]})
    assert [line.text for line in mark.lines] == [text] and not mark.cut
    assert mark.lines[0].rect[2] == pytest.approx(_advances(text, 28.0)[-1] + 28.0 * 0.3)


def test_a_line_wraps_where_the_measured_width_ends() -> None:
    narrow = (0.0, 0.0, 400.0, 900.0)
    raw = {"kind": "text", "text": "one two 44444444 three", "points": [[0, 0]], "size": "large"}
    rows = [line.text for line in _make(raw, di.Place(narrow, narrow)).lines]
    assert rows == ["one two", "4444444", "4 three"]
    room = 400.0 - 2 * di.MARGIN
    for line in _make(raw, di.Place(narrow, narrow)).lines:
        assert line.rect[2] <= room


def test_the_lines_to_measure_are_the_ones_that_are_drawn() -> None:
    text = {"kind": "text", "text": "a\u202eb\nsecret", "points": [[0, 0]]}
    items = [text, text, {**text, "size": "large"}, {"kind": "line"}, 3, {**text, "size": "huge"}]
    items += [{**text, "text": 4}, {**text, "size": ["x"]}, {**text, "text": "x" * 1001}]
    found = di.texts(items, lambda t: t.replace("secret", "[R]"))
    assert found == (("ab", 28.0), ("[R]", 28.0), ("ab", 44.0), ("[R]", 44.0))


def test_a_window_covers_a_stroke_only_where_the_stroke_is() -> None:
    arrow = _make({"kind": "arrow", "points": [[0.1, 0.1], [0.6, 0.8]]})
    corner = (600.0, 90.0, 260.0, 200.0)
    assert di.overlap(corner, arrow.rect) and not di.covers(corner, arrow)
    assert di.covers((400.0, 300.0, 200.0, 200.0), arrow)
    # The edge of a thick line counts, and what is just past it does not.
    line = _make({"kind": "line", "points": [[0.1, 0.5], [0.5, 0.5]], "width": "thick"})
    x, y = line.strokes[0][8]
    # Half its width of 8, and an edge of 1.5.
    assert di.covers((x - 1, y - 105.0, 2.0, 100.0), line)
    assert not di.covers((x - 1, y - 106.0, 2.0, 100.0), line)
    # A text is covered anywhere in its rectangle.
    text = _make({"kind": "text", "text": "i i i", "points": [[0.1, 0.1]]})
    assert di.covers((text.rect[0] + 40, text.rect[1] + 5, 3.0, 3.0), text)
    assert not di.covers((0.0, 0.0, 5.0, 5.0), text)


@pytest.mark.parametrize(
    "a, b, meets",
    [
        ((0, 5), (20, 5), True),
        ((5, 0), (5, 20), True),
        ((0, 0), (4, 4), False),
        ((0, 21), (21, 0), False),
        ((6, 6), (7, 7), True),
        ((0, 4), (20, 4), False),
        ((4, 0), (4, 20), False),
        ((12, 0), (12, 3), False),
    ],
)
def test_a_straight_piece_meets_a_rectangle_or_not(a, b, meets) -> None:
    rect = (4.5, 4.5, 5.0, 5.0)
    assert di._meets(a, b, rect) is di._meets(b, a, rect) is meets
