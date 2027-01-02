"""A computer-use reply reaches the model whole, with the window's content in it.

KAS gives its model a tool result only while the text is under 30,000 UTF-16 units.
From there on the model gets the first and last 500 and the name of a file. Six
windows with the shape of real desktop programs (a mail client, a notes program, a
note editor on a web view, a chat, a meeting program, a settings window) are modeled
here with invented text, each with its sidebar first and its content last, as a walk
lists them. Every reply that carries a tree is measured as a whole, the way that engine
measures it, and must still hold the open message, note or panel.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Iterator

import pytest
from computer_use_token_fixtures import _PRESS, _RAISE, ModeledWindowBackend, WindowModel, _Rows

from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import policy, render, screencast
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    OMITTED_BLANK_FRAME,
    OMITTED_NO_CAPTURE_ROUTE,
    STATE_FILE_NAME,
    TOOL_CLICK,
    TOOL_GET_STATE,
    TOOL_LIST_APPS,
    TRAIT_EDITABLE,
    TRAIT_SELECTED,
    AppRef,
    ElementRec,
    Snapshot,
)
from kiro_crew.testing.fake_computer_use import FakeComputerUseBackend
from kiro_crew.testing.synthetic_credentials import B64, github_classic, synth
from kiro_crew.validation_parts.wire_envelopes import build_tool_response

_SESSION = "dashboard:main"
_BOUNDS = (0.0, 25.0, 1400.0, 900.0)
_SENTENCE = "The river path is open again after the repair and the sign has been moved."


def _reaches_the_model(reply: str) -> str:
    """What the model reads of *reply*: all of it, or its two ends once it is too long."""
    text = build_tool_response(reply)["content"][0]["text"]
    units = text.encode("utf-16-le", "surrogatepass")
    if len(units) // 2 < 30_000:
        return text
    return (units[:1000] + units[-1000:]).decode("utf-16-le", "replace")


def _list(rows: _Rows, depth: int, x: int, count: int, texts: tuple[str, ...], wrap: int) -> None:
    """A long list: each row holds *wrap* unnamed groups around one line per text."""
    rows.add(depth, "AXOutline", frame=(x, 60, 300, 840))
    for i in range(count):
        y = 60 + 40 * i
        traits = (TRAIT_SELECTED,) if i == 3 else ()
        rows.add(depth + 1, "AXRow", frame=(x, y, 300, 40), traits=traits)
        for level in range(wrap):
            rows.add(depth + 2 + level, "AXGroup", frame=(x, y, 300, 40))
        for text in texts:
            rows.add(depth + 2 + wrap, "AXStaticText", value=f"{text} {i}", frame=(x, y, 280, 18))


def _content(rows: _Rows, depth: int, lines: int, wrap: int, edited: bool) -> None:
    """The open message: *lines* of text, the last one named so a test can look for it."""
    rows.add(depth, "AXHeading", "Open item", frame=(640, 60, 700, 30))
    for i in range(lines):
        for level in range(wrap):
            rows.add(depth + level, "AXGroup", frame=(640, 100 + 18 * i, 700, 18))
        text = f"Content line {i}. {_SENTENCE}"
        rows.add(depth + wrap, "AXStaticText", value=text, frame=(640, 100 + 18 * i, 700, 18))
    if edited:
        rows.add(
            depth,
            "AXTextArea",
            "Editor",
            (640, 820, 700, 60),
            value="A draft",
            traits=(TRAIT_EDITABLE,),
            focused=True,
        )


#: ``(sidebar rows, middle rows, texts per row, wrapper groups, content lines, editor)``.
_SHAPES = {
    "mail": (45, 80, ("Sender name", f"Subject. {_SENTENCE} {_SENTENCE}", "Monday"), 0, 30, False),
    "notes": (30, 115, ("Note title", f"First line. {_SENTENCE}"), 0, 12, True),
    "note-editor": (200, 0, ("Folder or note name",), 3, 40, True),
    "chat": (120, 0, ("channel name",), 2, 40, True),
    "meetings": (25, 150, ("Meeting title", "10:00 to 10:30"), 1, 20, False),
    "settings": (180, 0, ("Pane name",), 1, 25, False),
}


def _elements(shape: str) -> tuple[ElementRec, ...]:
    side, middle, texts, wrap, lines, edited = _SHAPES[shape]
    rows = _Rows()
    rows.add(0, "AXWindow", "Example window", (0, 0, 1400, 900), actions=(_RAISE,))
    rows.add(1, "AXButton", "Search", (12, 9, 14, 16), actions=_PRESS)
    rows.add(1, "AXSplitGroup", frame=(0, 60, 1400, 840))
    _list(rows, 2, 0, side, texts[:1], wrap)
    rows.add(2, "AXSplitter", frame=(300, 60, 1, 840))
    if middle:
        _list(rows, 2, 310, middle, texts, wrap)
        rows.add(2, "AXSplitter", frame=(620, 60, 1, 840))
    rows.add(2, "AXScrollArea", frame=(640, 60, 760, 840))
    _content(rows, 3, lines, wrap, edited)
    return rows.done()


def _model(shape: str, **app: str) -> WindowModel:
    elements = _elements(shape)
    ref = AppRef(name="Example", pid=77, bundle_id="dev.example.app", window_id=9)
    return WindowModel(
        name=shape,
        app=replace(ref, window_title="Example window", **app),
        bounds=_BOUNDS,
        density=2.0,
        before=elements,
        after=elements,
        tool=TOOL_CLICK,
        args={"element_index": 1},
        detail="pressed element 1",
    )


@pytest.fixture(name="served")
def served_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[ModeledWindowBackend]:
    """The dispatcher on a scratch data home, serving the modeled windows."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / STATE_FILE_NAME).write_text(json.dumps({"enabled": True}), encoding="utf-8")
    monkeypatch.setattr(cu_tools, "POST_ACTION_SETTLE_SECS", 0.0)
    monkeypatch.setattr(screencast, "emit_snapshot_frame", lambda snap: False)
    backend = ModeledWindowBackend()
    cu_backend.register_computer_use_backend(lambda: backend)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()
    try:
        yield backend
    finally:
        cu_backend.register_computer_use_backend(FakeComputerUseBackend)
        cu_backend.reset_shared_backend()
        cu_service.reset_shared_service()
        cu_index.reset_shared_index()


def _call(tool: str, **args: object) -> str:
    return cu_tools.dispatch_tool(tool, args, session_key=_SESSION)


@pytest.mark.parametrize("shape", sorted(_SHAPES))
class TestSixWindows:
    def test_the_content_reaches_the_model(self, served: ModeledWindowBackend, shape: str):
        model = _model(shape)
        served.serve(model)
        for reply in (
            _call(TOOL_GET_STATE, app="Example"),
            _call(TOOL_CLICK, app="Example", **model.args),
        ):
            assert not reply.startswith(ERROR_PREFIX), reply[:300]
            read = _reaches_the_model(reply)
            assert read == reply.strip()
            lines = _SHAPES[shape][4]
            missing = [i for i in range(lines) if f"Content line {i}." not in read]
            assert missing == []
            assert "Window origin" in read
            assert ('"Editor"' in read) is _SHAPES[shape][5]

    def test_every_index_shown_acts_and_every_other_is_refused(
        self, served: ModeledWindowBackend, shape: str
    ):
        served.serve(_model(shape))
        text = _call(TOOL_GET_STATE, app="Example")
        listed = {int(line.split()[0]) for line in text.splitlines() if line.strip()[:1].isdigit()}
        snap = cu_index.get_shared_index().held(_model(shape).app.window_key, session_key=_SESSION)
        assert snap is not None
        assert {rec.index for rec in snap.elements} == listed
        left_out = sorted(set(range(len(_elements(shape)))) - listed)
        assert left_out, "each of these windows is longer than one reply"
        refused = _call(TOOL_CLICK, app="Example", element_index=left_out[0])
        assert "is not in the last state" in refused


def _whole_tree(elements: tuple[ElementRec, ...], **changes: object) -> Snapshot:
    app = AppRef(name="Example", pid=77, bundle_id="dev.example.app", window_id=9)
    snap = Snapshot(app=app, elements=elements, window_bounds=_BOUNDS)
    return replace(snap, **changes)


def _button(index: int, title: str = "", **changes: object) -> ElementRec:
    rec = ElementRec(index=index, role="AXButton", title=title, depth=1, frame=(0, 0, 9, 9))
    return replace(rec, **changes)


class TestWhatIsLeftOutFirst:
    """*budget* leaves room for some of the rows, so each case shows what goes first."""

    def _shown(self, monkeypatch: pytest.MonkeyPatch, snap: Snapshot, room: int) -> frozenset[int]:
        empty = len(render.render_tree(replace(snap, elements=()), text_limit=200))
        monkeypatch.setattr(render, "TREE_RESPONSE_BUDGET", empty + room)
        tree = render.render_tree(snap, text_limit=200)
        assert tree.shown is not None
        return tree.shown

    def test_a_row_that_says_nothing_goes_before_one_with_text(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        groups = tuple(_button(i, role="AXGroup") for i in range(60))
        snap = _whole_tree((*groups, *(_button(60 + i, f"Named {i}") for i in range(8))))
        shown = self._shown(monkeypatch, snap, 900)
        assert set(range(60, 68)) <= shown

    def test_a_row_outside_the_window_goes_before_one_in_view(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        away = tuple(_button(i, f"Away {i}", frame=(0, 5000 + i, 9, 9)) for i in range(60))
        snap = _whole_tree((*away, *(_button(60 + i, f"Here {i}") for i in range(8))))
        shown = self._shown(monkeypatch, snap, 900)
        assert set(range(60, 68)) <= shown

    def test_the_focused_and_selected_rows_stay_wherever_they_are(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        rows = [_button(i, f"Row {i}") for i in range(200)]
        rows[150] = replace(rows[150], traits=(TRAIT_SELECTED,), frame=(0, 6000, 9, 9))
        rows[180] = replace(rows[180], focused=True, frame=None)
        shown = self._shown(monkeypatch, _whole_tree(tuple(rows)), 1200)
        assert {0, 1, 150, 180} <= shown

    def test_a_password_field_keeps_its_row(self, monkeypatch: pytest.MonkeyPatch):
        rows = [_button(i, f"Row {i}") for i in range(200)]
        rows[170] = replace(rows[170], title="", secure=True)
        assert 170 in self._shown(monkeypatch, _whole_tree(tuple(rows)), 1200)

    def test_one_line_counts_the_rest_of_a_list(self, monkeypatch: pytest.MonkeyPatch):
        rows = tuple(_button(i, f"Row {i}") for i in range(200))
        snap = _whole_tree(rows)
        shown = self._shown(monkeypatch, snap, 1200)
        assert shown == frozenset(range(len(shown)))
        text = render.render_tree(snap, text_limit=200)
        assert f"\n  … {200 - len(shown)} more elements\n" in text
        assert render.RESPONSE_CUT_NOTE.format(shown=len(shown), total=200) in text


def _read(snap: Snapshot, text_limit: int = 20_000) -> render.RenderedTree:
    tree = render.render_tree(snap, text_limit=text_limit)
    assert render.reply_length(tree) <= render.TREE_RESPONSE_BUDGET
    return tree


_PROSE = "The river path is open again. "


class TestLongTexts:
    """A long title, selection or value takes its share, and the rest is still shown."""

    def test_a_selection_longer_than_a_reply_leaves_room_for_the_rows(self):
        rows = tuple(_button(i, f"Row {i}") for i in range(20))
        tree = _read(_whole_tree(rows, selected_text="\U0001f642" * 16_000))
        assert tree.shown is None
        assert "Selected text: [\U0001f642" in tree

    def test_a_title_named_three_times_leaves_room_for_the_rows(self):
        title = _PROSE * 330
        app = AppRef(name=title, pid=7, bundle_id=title, window_id=9)
        rows = tuple(_button(i, f"Row {i}") for i in range(20))
        tree = _read(_whole_tree(rows, app=app, window_title=title))
        assert tree.shown is None and '"Row 19"' in tree

    def test_a_long_focused_text_keeps_its_index_and_the_buttons_after_it(self):
        text = _PROSE * 500
        editor = ElementRec(
            index=0, role="AXTextArea", value=text, frame=(0, 0, 9, 9), focused=True
        )
        buttons = tuple(_button(i, f"Tool {i}") for i in range(1, 30))
        tree = _read(_whole_tree((editor, *buttons), selected_text=text))
        assert tree.shown is None
        assert '0 textarea "The river path' in tree and '"Tool 29"' in tree
        assert "Focus: element 0" in tree

    def test_a_row_that_does_not_fit_is_passed_over(self, monkeypatch: pytest.MonkeyPatch):
        rows = (
            _button(0, "Row 0"),
            _button(1, _PROSE * 60),
            *(_button(i, "Go") for i in range(2, 9)),
        )
        whole = render.render_tree(_whole_tree(rows), text_limit=5_000)
        monkeypatch.setattr(render, "TREE_RESPONSE_BUDGET", len(whole) - 900)
        assert _read(_whole_tree(rows), 5_000).shown == frozenset({0, *range(2, 9)})

    def test_text_that_redaction_lengthens_still_fits_with_the_focus_in_it(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(policy, "redact_result", lambda text: text.replace("oo", "0" * 18))
        rows = [_button(i, "oo oo " * 40) for i in range(300)]
        rows[250] = replace(rows[250], focused=True)
        snap = _whole_tree(tuple(rows), selected_text="o" * 9_000, window_title="o" * 900)
        shown = _read(snap).shown
        assert shown is not None and 250 in shown


class TestNoPartOfACredentialComesBack:
    """A text is redacted whole before any of it is cut, and stays so in what is kept."""

    _KEY = github_classic()

    def _clean(self, tree: str) -> None:
        parts = {self._KEY[at : at + 8] for at in range(4, len(self._KEY) - 8)}
        assert [part for part in parts if part in tree] == []
        for mark in ("[REDACTED",):
            assert tree.count(mark) == sum(
                1 for piece in tree.split(mark)[1:] if "]" in piece.split("\n")[0]
            ), "a redaction mark was cut"

    @pytest.mark.parametrize("text_limit", [500, 20_000])
    @pytest.mark.parametrize("field", ["value", "title", "selection", "window", "app"])
    def test_a_key_across_the_cut(self, field: str, text_limit: int):
        share = {"selection": render.SELECTION_SHARE, "window": render.TITLE_SHARE}
        share["app"] = render.TITLE_SHARE
        cut = min(text_limit, share.get(field, render.ROW_SHARE))
        rows = tuple(_button(i, f"Row {i} {_PROSE * 8}") for i in range(200))
        for before in range(cut - 44, cut + 4, 3):
            text = ("word " * 4_000)[:before] + " " + self._KEY + " " + _PROSE * 400
            changes: dict = {}
            elements = rows
            if field in ("value", "title"):
                changed = {"title": "", "value": ""} | {field: text}
                elements = (replace(rows[0], focused=True, **changed), *rows[1:])
            elif field == "selection":
                changes["selected_text"] = text
            elif field == "window":
                changes["window_title"] = text
            else:
                changes["app"] = AppRef(name=text, pid=7, bundle_id=text, window_id=9)
            self._clean(_read(_whole_tree(elements, **changes), text_limit))

    def test_a_key_whose_lines_are_the_texts_of_several_rows(self):
        dashes, kind = "-" * 5, "RSA PRIVATE" + " KEY"
        body = [synth(64, B64, seed) for seed in range(12)]
        lines = [f"{dashes}BEGIN {kind}{dashes}", *body, f"{dashes}END {kind}{dashes}"]
        filler = [f"Row {i} {_PROSE * 8}" for i in range(200)]
        texts = [*filler[:20], *lines, *filler[20:]]
        rows = [_button(i, text) for i, text in enumerate(texts)]
        # The line that opens the key is far out of view, so the cut would leave it out.
        for at in range(20, 34):
            rows[at] = replace(rows[at], focused=at == 26)
        rows[20] = replace(rows[20], frame=(0, 9_000, 9, 9))
        tree = _read(_whole_tree(tuple(rows)), 500)
        assert [line for line in body if line[:12] in tree] == []
        # The row in the middle of the key keeps its index, and says why it has no text.
        assert '26 button "[REDACTED: credential]"' in tree and "Focus: element 26" in tree

    def test_the_focus_line_does_not_repeat_a_row_of_a_key(self):
        """Also in a tree that needs no cut."""
        dashes, kind = "-" * 5, "RSA PRIVATE" + " KEY"
        body = [synth(64, B64, seed) for seed in range(4)]
        lines = [f"{dashes}BEGIN {kind}{dashes}", *body, f"{dashes}END {kind}{dashes}"]
        rows = [_button(i, text, focused=i == 2) for i, text in enumerate(lines)]
        tree = _read(_whole_tree(tuple(rows)), 500)
        assert [line for line in body if line[:12] in tree] == []
        assert 'Focus: element 2 (AXButton "[REDACTED: credential]")' in tree


class TestTheRowsTakeTheRoom:
    @pytest.mark.parametrize("room", range(20_000, 20_020, 4))
    def test_a_tree_one_character_over_drops_a_row_and_shortens_none(
        self, monkeypatch: pytest.MonkeyPatch, room: int
    ):
        monkeypatch.setattr(render, "TREE_RESPONSE_BUDGET", room)
        text = "Row " + _PROSE * 4
        # Two rows of three are out of view, so what is left out leaves many gap lines.
        rows = tuple(
            _button(i, text, frame=(0, 9_000 * (i % 3 > 0), 9, 9), depth=1 + i % 2)
            for i in range(300)
        )
        tree = _read(_whole_tree(rows))
        assert tree.shown is not None and tree.count(f'"{text.strip()}"') == len(tree.shown)
        assert render.reply_length(tree) > room - 1_000


class TestATreeThatNothingFits:
    def test_a_role_of_an_apps_own_is_short(self):
        long = "AX" + "Custom" * 5_000
        rows = [_button(i, f"Row {i}") for i in range(20)]
        rows[3] = replace(rows[3], role=long, subrole=long, focused=True)
        tree = _read(_whole_tree(tuple(rows)))
        assert tree.shown is None and '"Row 19"' in tree

    def test_it_is_cut_hard_and_says_so(self, monkeypatch: pytest.MonkeyPatch):
        """Whatever the final pass does to the text, what goes out fits."""
        monkeypatch.setattr(policy, "redact_result", lambda text: text.replace("R", "R" * 900))
        tree = _read(_whole_tree(tuple(_button(i, f"Row {i}") for i in range(300))))
        assert tree.endswith(render.HARD_CUT_NOTE)
        assert tree.shown is not None
        listed = {int(ln.split()[0]) for ln in tree.splitlines() if ln.strip()[:1].isdigit()}
        assert tree.shown == listed


class TestWhatIsSaidOfTheTree:
    def test_a_missing_screenshot_does_not_call_a_cut_tree_complete(self):
        rows = tuple(_button(i, f"Row {i} {_PROSE * 8}") for i in range(200))
        whole = _whole_tree(rows[:5], image_omitted=OMITTED_NO_CAPTURE_ROUTE)
        assert "the tree above is complete" in _read(whole)
        for reason in (OMITTED_NO_CAPTURE_ROUTE, OMITTED_BLANK_FRAME):
            tree = _read(_whole_tree(rows, image_omitted=reason))
            assert tree.shown is not None
            assert "Screenshot unavailable" in tree and "complete" not in tree

    def test_every_row_stays_when_shorter_texts_are_enough(self):
        """No room is kept for a note that is not needed."""
        selection = "s" * render.TREE_RESPONSE_BUDGET
        note = render.reply_length(render.RESPONSE_CUT_NOTE)
        tight = []
        for grown in range(0, 4_000, 60):
            rows = [_button(i, f"Row {i} {_PROSE * 6}") for i in range(80)]
            rows[0] = replace(rows[0], title="y" * (grown % 2_000), value="z" * (grown // 2))
            tree = _read(_whole_tree(tuple(rows), selected_text=selection))
            spare = render.TREE_RESPONSE_BUDGET - render.reply_length(tree)
            if tree.shown is None and spare < note:
                tight.append(grown)
        assert tight, "no tree came close enough to the budget to need the note's room"

    def test_a_row_with_nothing_to_read_goes_after_text_out_of_view(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """It is what a click selects, so it is no empty layout."""
        row = ElementRec(index=0, role="AXRow", depth=1, frame=(0, 0, 90, 20))
        away = tuple(_button(i, f"Away {i}", frame=(0, 5_000, 9, 9)) for i in range(1, 60))
        snap = _whole_tree((row, *away))
        whole = render.render_tree(snap, text_limit=500)
        monkeypatch.setattr(render, "TREE_RESPONSE_BUDGET", len(whole) - 400)
        shown = _read(snap, 500).shown
        assert shown is not None and 0 in shown


class TestEveryListHasItsTurn:
    def _panes(self, *panes: tuple[ElementRec, ...]) -> Snapshot:
        recs = [ElementRec(index=0, role="AXWindow", title="Example", frame=(0, 0, 1400, 900))]
        for pane in panes:
            recs.extend(pane)
        return _whole_tree(tuple(replace(rec, index=i) for i, rec in enumerate(recs)))

    def _table(
        self, rows: int, cells: int, name: str, seen_from: int = 0
    ) -> tuple[ElementRec, ...]:
        recs = [ElementRec(index=0, role="AXTable", title=name, depth=1, frame=(0, 0, 300, 800))]
        for i in range(rows):
            y = 40 * i if i >= seen_from else -4_000
            y -= 40 * seen_from if i >= seen_from else 0
            recs.append(ElementRec(index=0, role="AXRow", depth=2, frame=(0, y, 300, 40)))
            text = f"{name} {i} {_PROSE * 15}"
            cell = ElementRec(index=0, role="AXStaticText", value=text, depth=3)
            recs.extend(replace(cell, frame=(0, y, 90, 40)) for _ in range(cells))
        return tuple(recs)

    def test_the_cells_of_a_table_do_not_take_the_room_of_the_document(self):
        lines = tuple(
            ElementRec(
                index=0, role="AXStaticText", value=f"Line {i}.", depth=2, frame=(400, 9, 9, 9)
            )
            for i in range(8)
        )
        area = ElementRec(index=0, role="AXScrollArea", depth=1, frame=(400, 0, 900, 900))
        tree = _read(self._panes(self._table(10, 6, "Side"), (area, *lines)), 500)
        assert tree.shown is not None
        assert [i for i in range(8) if f"Line {i}." not in tree] == []

    def test_a_few_long_rows_do_not_take_the_room_of_the_document(self):
        """A turn ends by the length of its rows too, not only by their number."""
        long = tuple(
            ElementRec(
                index=0, role="AXStaticText", value=_PROSE * 150, depth=2, frame=(0, 9, 9, 9)
            )
            for _ in range(9)
        )
        side = ElementRec(index=0, role="AXList", depth=1, frame=(0, 0, 300, 900))
        area = ElementRec(index=0, role="AXScrollArea", depth=1, frame=(400, 0, 900, 900))
        line = ElementRec(
            index=0, role="AXStaticText", value="Line. " * 300, depth=2, frame=(400, 9, 9, 9)
        )
        tree = _read(self._panes((side, *long), (area, line)), 5_000)
        assert tree.shown is not None and '"Line. Line. ' in tree

    def test_rows_outside_a_scroll_area_go_after_those_in_it(self):
        """Also where the window's own place is not known, as on Wayland."""
        side = ElementRec(index=0, role="AXList", depth=1, frame=(0, 300, 300, 300))
        rows = tuple(
            ElementRec(
                index=0,
                role="AXStaticText",
                value=f"Row {i} {_PROSE * 15}",
                depth=2,
                frame=(0, 300 + 20 * (i - 200), 300, 20),
            )
            for i in range(230)
        )
        for bounds in (_BOUNDS, None):
            tree = _read(replace(self._panes((side, *rows)), window_bounds=bounds), 500)
            assert '"Row 200 ' in tree and '"Row 214 ' in tree

    def test_a_scrolled_list_starts_at_its_first_visible_row(self):
        first = self._table(20, 3, "First")
        scrolled = self._table(220, 1, "Second", seen_from=200)
        tree = _read(self._panes(first, scrolled), 500)
        assert '"Second 200 ' in tree and '"First 0 ' in tree


class TestTheMeasure:
    def test_a_character_outside_the_basic_plane_counts_twice(self):
        assert render.reply_length("a\U0001f642") == 3

    def test_a_window_full_of_such_characters_still_fits(self, served: ModeledWindowBackend):
        model = _model("mail", name="\U0001f642" * 5000)
        titled = tuple(
            replace(rec, value="\U0001f642" * 60) if rec.value else rec for rec in model.before
        )
        served.serve(replace(model, before=titled, after=titled))
        reply = _call(TOOL_GET_STATE, app="dev.example.app")
        assert not reply.startswith(ERROR_PREFIX), reply[:300]
        assert _reaches_the_model(reply) == reply.strip()
        assert render.reply_length(render.fit_ahead("\U0001f642" * 9000)) <= render.AHEAD_LIMIT

    def test_the_limit_is_under_what_the_engine_passes_on(self):
        assert render.REPLY_LIMIT < 30_000
        assert 0 < render.TREE_RESPONSE_BUDGET < render.REPLY_LIMIT


class TestOtherReplies:
    def test_a_long_app_list_fits_and_counts_the_rest(self, served: ModeledWindowBackend):
        served.apps = tuple(
            AppRef(name=f"App {i} {'name ' * 40}", pid=100 + i, window_title="title " * 40)
            for i in range(200)
        )
        reply = _call(TOOL_LIST_APPS)
        assert _reaches_the_model(reply) == reply.strip()
        listed = reply.count("pid ")
        assert 0 < listed < 200
        assert render.APPS_CUT_NOTE.format(count=200 - listed) in reply
        assert "title" not in render.APPS_CUT_NOTE
        assert render.reply_length(reply) > render.TREE_RESPONSE_BUDGET - 1_000
        assert reply.startswith("200 application(s)")

    def test_a_long_app_list_is_redacted_a_few_times(self, monkeypatch: pytest.MonkeyPatch):
        sizes: list[int] = []
        real = policy.redact_result
        monkeypatch.setattr(
            policy, "redact_result", lambda text: sizes.append(len(text)) or real(text)
        )
        apps = tuple(AppRef(name=f"App {i}", pid=i, window_title="t " * 99) for i in range(400))
        render.render_apps(apps)
        # Each name goes through it alone, and the list as a whole a few times.
        assert len([size for size in sizes if size > 1_000]) <= 6

    def test_a_refusal_quoting_a_very_long_name_fits(self, served: ModeledWindowBackend):
        served.serve(_model("mail"))
        reply = _call(TOOL_GET_STATE, app="no such program " * 3000)
        assert reply.startswith(ERROR_PREFIX)
        assert _reaches_the_model(reply) == reply.strip()
