"""A coordinate ``auto`` click on macOS presses the control that the app has at the point.

An event posted to an app's process often does nothing there, while a press of the control
arrives (measured with Chrome and TextEdit). So the driver asks the app which control is at
the point and presses that one, and posts the click only where there is none. Pinned here on
the real driver over the fake frameworks:

* the hit test is asked of the app itself, and an element of another window is no answer;
* the climb goes from a label to its control, and ends at a role where the point itself is
  the input, at a password field and after a bounded number of levels;
* the control is answered in the snapshot's terms, so it matches the record of a walk;
* right before the press the app is asked again, and another control there stops it;
* where the app says that nothing is to press, and not where that is unknown, the driver names the
  windows over the point, so the click can go on to ``sky_click``;
* a click that was posted after all says so and names ``sky_click``.

What the dispatcher does with the answer is pinned in ``test_computer_use_point_click.py``.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, NamedTuple
from unittest.mock import Mock

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _frame,
    _req,
    _stage_window,
    fakes_fixture,
)
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _dispatch, _enable
from test_computer_use_ffi import _H_ELEMENT, _Fakes
from test_computer_use_macos_release import _FakeSkyLight

from kiro_crew.computer_use import (
    apps_macos,
)
from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import (
    commit_rule,
)
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import (
    macos_driver,
    macos_driver_texts,
    macos_ffi,
    macos_skylight,
    other_space_macos,
    point_click,
    point_hit_macos,
    pointer_toolkit_macos,
)
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import (
    snapshot_macos,
)
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.types import (
    AX_PRESS_LADDER,
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_AUTO,
    CLICK_METHOD_SKY_CLICK,
    ERROR_PREFIX,
    OFF_MINIMIZED,
    TOOL_CLICK,
    TOOL_GET_STATE,
    ClickRequest,
    ComputerUseError,
    DriverResult,
    Snapshot,
)

# The ``fakes`` fixture replaces ctypes.CDLL and find_library for a test, so the shared
# macOS handle caches are put back after each one (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_WINDOW = (100.0, 200.0, 300.0, 300.0)
_POINT = (150.0, 250.0)
_SAVE_AT = (120.0, 230.0, 80.0, 40.0)
#: The window as the on-screen window list has it.
_SHOWN = macos_ffi.WindowInfo(
    window_id=_APP.window_id,
    pid=_APP.pid,
    owner_name=_APP.name,
    title="Doc",
    layer=0,
    bounds=_WINDOW,
)


class _Page(NamedTuple):
    """A window with the buttons Save and Close, and a label inside Save."""

    fakes: _Fakes
    window: int
    save: int
    close: int
    label: int

    def put(self, element: int, *, window: "int | None" = None) -> None:
        """The app's hit test answers *element* at :data:`_POINT`."""
        self.fakes.hit.elements[_POINT] = element
        self.fakes.ax.attrs[(element, "AXWindow")] = self.window if window is None else window

    def inside(self, child: int, parent: int) -> None:
        self.fakes.ax.attrs[(child, "AXParent")] = parent

    def element(self, role: str, subrole: str = "") -> int:
        handle = self.fakes.new_element()
        self.fakes.ax.attrs[(handle, "AXRole")] = self.fakes.new_string(role)
        if subrole:
            self.fakes.ax.attrs[(handle, "AXSubrole")] = self.fakes.new_string(subrole)
        return handle

    def twin_of(self, element: int) -> int:
        """Another element that answers whatever *element* answers."""
        twin, attrs = self.fakes.new_element(), self.fakes.ax.attrs
        attrs.update({(twin, name): v for (e, name), v in list(attrs.items()) if e == element})
        return twin

    def pressed(self) -> "list[tuple[Any, ...]]":
        return self.fakes.calls_named(self.fakes.ax, "AXUIElementPerformAction")


@pytest.fixture(name="page")
def page_fixture(fakes: _Fakes) -> _Page:
    save, close = fakes.new_element(), fakes.new_element()
    button: dict[str, Any] = {"role": "AXButton", "actions": ["AXPress"]}
    window = _stage_window(
        fakes,
        bounds=_WINDOW,
        children=[
            {**button, "handle": save, "title": "Save", "frame": _SAVE_AT},
            {**button, "handle": close, "title": "Close", "frame": (220.0, 230.0, 80.0, 40.0)},
        ],
    )
    page = _Page(fakes, window, save, close, label=0)
    page = page._replace(label=page.element("AXStaticText"))
    page.inside(page.label, save)
    page.inside(save, window)
    page.put(page.label)
    return page


def _hit() -> "point_click.PointHit | None":
    return point_hit_macos.hit(_APP, _POINT, origin=_WINDOW)


@pytest.mark.parametrize("row", ["", "no name", "title", "description"])
@pytest.mark.parametrize(
    ("says", "goes"),
    [
        ("Can you send me the file?", True),
        ("Anna Lee 2h I will send you the slides after the meeting", True),
        ("How to delete your account", True),
        ("Your order has shipped", True),
        ("Send", False),
        ("Delete project", False),
        ("Delete all messages of this chat", False),
    ],
)
def test_a_text_of_a_page_is_an_act_by_what_stands_first_in_it(
    fakes: _Fakes, row: str, says: str, goes: bool
) -> None:
    """The page lists its presses already, and a sentence in it can speak of an act. So can the
    name of a row that takes a press, by its number too."""
    web, around, text, reply = (fakes.new_element() for _ in range(4))
    window = _stage_window(
        fakes,
        bounds=_WINDOW,
        children=[
            {
                "handle": web,
                "role": "AXWebArea",
                "frame": _WINDOW,
                "children": [
                    {
                        "handle": reply,
                        "role": "AXButton",
                        "title": "Reply",
                        "actions": ["AXPress"],
                        "frame": (220.0, 230.0, 80.0, 40.0),
                    },
                    {
                        "handle": around,
                        "actions": ["AXPress"] if row else [],
                        "frame": _SAVE_AT,
                        "children": [
                            {
                                "handle": text,
                                "role": "AXStaticText",
                                "value": says,
                                "frame": _SAVE_AT,
                            }
                        ],
                    },
                ],
            }
        ],
    )
    page = _Page(fakes, window, reply, reply, text)
    for child, parent in ((text, around), (around, web), (web, window)):
        page.inside(child, parent)
    page.put(text)
    if row in ("title", "description"):
        fakes.ax.attrs[(around, f"AX{row.title()}")] = fakes.new_string(says)
    found = _hit()
    assert found is not None and (found.role, set(found.texts)) == (
        "AXGroup" if row else "AXStaticText",
        {says},
    )
    service: Any = SimpleNamespace(
        point_target=lambda app, point, *, origin: point_hit_macos.hit(app, point, origin=origin),
        point_click_roles=lambda: point_hit_macos.POINT_CLICK_ROLES,
    )
    snap = snapshot_macos.build_snapshot(_APP, _req())
    assert commit_rule.may_go_to(service, _APP, _POINT, snap) is goes
    if row in ("title", "description"):
        cu_index.reset_shared_index()
        cu_index.get_shared_index().put(snap, session_key="s")
        for rec in snap.elements[-2:]:  # the row and the text in it
            call = {"app": _APP.name, "element_index": rec.index}
            assert commit_rule.commits("s", "computer_click", call) is not goes, rec


@pytest.mark.parametrize("written_in", [True, False], ids=["being written", "only shown"])
def test_whether_a_name_is_being_written_is_for_the_reading_to_tell(
    fakes: _Fakes, written_in: bool
) -> None:
    """The app names the text at the point and not whether somebody writes in it. Then a drag marks
    the text, and from a name that is only shown it takes the file to the Trash."""
    row, name, text = (fakes.new_element() for _ in range(3))
    says: dict[str, Any] = {"value": "Notes.txt", "frame": _SAVE_AT}
    label = {**says, "handle": text, "role": "AXStaticText", "actions": ["AXPress"]}
    field = {**says, "handle": name, "role": "AXTextField", "children": [label]}
    window = _stage_window(
        fakes,
        bounds=_WINDOW,
        children=[
            {"handle": row, "role": "AXRow", "frame": _SAVE_AT, "children": [field]},
            {"role": "AXRow", "title": "Trash", "frame": (220.0, 230.0, 80.0, 40.0)},
        ],
    )
    page = _Page(fakes, window, row, row, text)
    for child, parent in ((text, name), (name, row), (row, window)):
        page.inside(child, parent)
    page.put(text)
    if written_in:
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedUIElement")] = name
    found = _hit()
    assert found is not None and found.role == "AXStaticText"
    service: Any = SimpleNamespace(
        point_target=macos_driver.MacOSBackend().point_target,
        point_click_roles=lambda: point_hit_macos.POINT_CLICK_ROLES,
    )
    snap = snapshot_macos.build_snapshot(_APP, _req())
    on_trash = (260.0, 250.0)
    assert commit_rule.may_go_to(service, _APP, _POINT, snap, on_trash) is written_in


@pytest.mark.parametrize(
    ("title", "had", "says", "asks"),
    [
        ("", "Archive", "Trash", True),
        ("", "Trash", "Archive", False),
        ("", "Trash", "", True),
        ("3 items", "Trash", "Trash", True),
        ("Trash", "3 items", "3 items", True),
        ("3 items", "Trash", "", False),
    ],
    ids=[
        "the Trash now",
        "the Trash before",
        "beside the text",
        "by its description",
        "by its title",
        "by its description before",
    ],
)
def test_a_link_is_the_trash_by_all_that_it_says_now(
    fakes: _Fakes, title: str, had: str, says: str, asks: bool
) -> None:
    """A page can show another folder in the same place, and the link still matches. One without a
    title *says* it in a text, one with a title in a description, which the reading has too."""
    link, text = fakes.new_element(), fakes.new_element()
    told = (link, "AXDescription") if title else (text, "AXValue")
    fakes.ax.attrs[told] = fakes.new_string(had)
    label = {"handle": text, "role": "AXStaticText", "frame": _SAVE_AT}
    entry: dict[str, Any] = {"role": "AXLink", "actions": ["AXPress"], "title": title}
    window = _stage_window(
        fakes,
        bounds=_WINDOW,
        children=[
            {**entry, "handle": link, "frame": _SAVE_AT, "children": [] if title else [label]},
            {**entry, "title": "Invoice", "frame": (220.0, 230.0, 80.0, 40.0)},
        ],
    )
    snap = snapshot_macos.build_snapshot(_APP, _req())
    assert had in {rec.value for rec in snap.elements}
    page = _Page(fakes, window, link, link, text)
    page.inside(text, link)
    page.inside(link, window)
    page.put(text if says and not title else link)
    fakes.ax.attrs[told] = fakes.new_string(says)
    found = _hit()
    assert found is not None and point_click.matches(snap.elements, found)
    assert found.texts == tuple(filter(None, (title, says)))
    service: Any = SimpleNamespace(
        point_target=macos_driver.MacOSBackend().point_target,
        point_click_roles=lambda: point_hit_macos.POINT_CLICK_ROLES,
    )
    assert commit_rule.may_go_to(service, _APP, (260.0, 250.0), snap, _POINT) is not asks


class TestTheControlAtThePoint:
    def test_a_label_leads_to_its_button_in_the_words_of_the_walk(self, page: _Page) -> None:
        found = _hit()
        assert found is not None
        assert (found.role, found.title, found.enabled) == ("AXButton", "Save", True)
        snap = snapshot_macos.build_snapshot(_APP, _req())
        assert [rec.title for rec in point_click.matches(snap.elements, found)] == ["Save"]

    def test_the_app_itself_is_asked(self, page: _Page) -> None:
        _hit()
        ((root, point),) = [
            args
            for name, args in page.fakes.hit.calls
            if name == "AXUIElementCopyElementAtPosition"
        ]
        assert (root, point) == (_H_ELEMENT, _POINT)

    def test_it_is_told_from_another_one_just_like_it(self, page: _Page) -> None:
        first, again = _hit(), _hit()
        page.put(page.twin_of(page.save))
        other = _hit()
        assert first is not None and other is not None
        assert first == again and first != other
        assert replace(other, itself=first.itself) == first

    def test_a_disabled_control_is_answered_as_one(self, page: _Page) -> None:
        page.fakes.ax.attrs[(page.save, "AXEnabled")] = page.fakes.new_bool(False)
        found = _hit()
        assert found is not None and not found.enabled

    def test_an_element_of_another_window_is_no_answer(self, page: _Page) -> None:
        page.put(page.label, window=page.fakes.new_element())
        assert _hit() is None

    @pytest.mark.parametrize("own", ["", "More"])
    def test_a_part_of_a_page_that_lists_a_press_is_answered_by_what_is_written_in_it(
        self, page: _Page, own: str
    ) -> None:
        """No page control is around it, so no press by element and no posted click is sure."""
        ax, new_string = page.fakes.ax, page.fakes.new_string
        group, inner = page.element("AXGroup"), page.element("AXGroup")
        ax.attrs[(page.label, "AXValue")] = new_string("Send")
        ax.attrs[(group, "AXTitle")] = new_string(own)
        for child, parent in ((page.label, inner), (inner, group)):
            page.inside(child, parent)
        page.inside(group, page.element("AXWindow"))
        assert _hit() is None
        ax.actions[group] = page.fakes.new_array([new_string("AXPress")])
        found = _hit()
        assert found is not None and (found.role, found.title) == ("AXGroup", own)
        assert found.texts == tuple(filter(None, ("Send", own)))
        assert found.role not in point_hit_macos.POINT_CLICK_ROLES

    @pytest.mark.parametrize("says", [{}, {"AXValue": "\u27a4"}], ids=["alone", "beside a sign"])
    def test_an_icon_button_is_answered_with_what_it_says_of_itself(
        self, page: _Page, says: "dict[str, str]"
    ) -> None:
        """It has no title, and its picture can have a name of its own."""
        ax, new_string = page.fakes.ax, page.fakes.new_string
        picture, icon = page.element("AXImage"), page.element("AXButton")
        ax.attrs[(picture, "AXDescription")] = new_string("plane")
        for name, text in {**says, "AXDescription": "Send"}.items():
            ax.attrs[(icon, name)] = new_string(text)
        page.inside(picture, icon)
        page.put(picture)
        found = _hit()
        assert found is not None and (found.role, found.title) == ("AXButton", "")
        assert found.texts == ("plane", *says.values(), "Send")

    def test_what_is_written_in_a_page_that_lists_no_press_yet_is_told(self, page: _Page) -> None:
        """A browser can list none before the first press in the page."""
        group = page.element("AXGroup")
        page.inside(page.label, group)
        page.inside(group, page.element("AXWebArea"))
        assert _hit() is None, "a drawing"
        page.fakes.ax.attrs[(page.label, "AXValue")] = page.fakes.new_string("Send")
        found = _hit()
        assert found is not None
        assert (found.role, found.title, found.texts) == ("AXStaticText", "", ("Send",))

    @pytest.mark.parametrize(
        ("subrole", "name", "told"),
        [
            ("", "Send", ("plane", "Send")),
            ("AXEmptyGroup", "Send", ("plane", "Send")),
            ("AXApplicationDialog", "Delete project", ("plane",)),
            ("AXLandmarkForm", "Checkout", ("plane",)),
            ("AXDocumentArticle", "How to delete your account", ("plane",)),
        ],
        ids=["a button", "one with nothing in it", "a dialog", "a region", "an article"],
    )
    def test_the_name_of_each_part_that_can_be_the_button_is_told(
        self, page: _Page, subrole: str, name: str, told: "tuple[str, ...]"
    ) -> None:
        """While the page lists no press, the one around the picture can take it. A dialog, a region
        and an article say what they are, so their names are titles."""
        ax, new_string = page.fakes.ax, page.fakes.new_string
        picture, around = page.element("AXImage"), page.element("AXGroup", subrole)
        ax.attrs[(picture, "AXDescription")] = new_string("plane")
        ax.attrs[(around, "AXDescription")] = new_string(name)
        page.inside(picture, around)
        page.inside(around, page.element("AXWebArea"))
        page.put(picture)
        found = _hit()
        assert found is not None and (found.role, found.texts) == ("AXImage", told)
        page.put(around)
        alone = _hit()
        assert (None if alone is None else alone.texts) == (told[1:] or None), "nothing in it there"

    @pytest.mark.parametrize("role", ["AXSlider", "AXRow", "AXCell", "AXTextArea", "AXWebArea"])
    def test_the_climb_ends_where_the_point_is_the_input(self, page: _Page, role: str) -> None:
        between = page.element(role)
        page.inside(page.label, between)
        page.inside(between, page.save)
        assert _hit() is None

    @pytest.mark.parametrize(
        ("subrole", "pressable"), [("AXSecureTextField", False), ("", True)], ids=["secure", "text"]
    )
    def test_what_is_written_in_a_field_is_never_read(
        self, page: _Page, monkeypatch: pytest.MonkeyPatch, subrole: str, pressable: bool
    ) -> None:
        """Around a part that lists a press and has no name."""
        group, field = page.element("AXGroup"), page.element("AXTextField", subrole)
        page.fakes.ax.actions[group] = page.fakes.new_array([page.fakes.new_string("AXPress")])
        page.fakes.ax.attrs[(field, "AXValue")] = page.fakes.new_string("hunter2")
        page.inside(group, field)
        page.put(group)
        read: "list[tuple[int, str]]" = []
        ask = macos_ffi.ax_str
        monkeypatch.setattr(
            macos_ffi,
            "ax_str",
            lambda one, name: read.append((page.fakes.ax._id(one), name)) or ask(one, name),
        )
        found = _hit()
        assert (found is not None and found.title == "") is pressable
        assert found is None or found.role == "AXGroup"
        assert read and (field, "AXValue") not in read and (field, "AXTitle") not in read

    def test_a_password_field_is_no_control_to_press(self, page: _Page) -> None:
        field = page.element("AXButton", "AXSecureTextField")
        page.put(field)
        assert _hit() is None

    def test_the_climb_is_bounded(self, page: _Page) -> None:
        inner = page.label
        for _ in range(point_hit_macos.MAX_LEVELS - 2):
            group = page.element("AXGroup")
            page.inside(inner, group)
            inner = group
        page.inside(inner, page.save)
        assert _hit() is not None
        group = page.element("AXGroup")
        page.inside(inner, group)
        page.inside(group, page.save)
        assert _hit() is None

    def test_a_climb_that_stops_in_the_middle_is_no_answer(self, page: _Page) -> None:
        """What it did not reach can be a control, and so can one that does not say what it is."""
        page.put(page.fakes.new_element())
        assert _hit() is None
        page.put(page.label)
        group = page.element("AXGroup")
        page.inside(page.label, group)
        assert _hit() is None
        page.fakes.ax.actions[group] = page.fakes.new_array([page.fakes.new_string("AXPress")])
        found = _hit()
        assert found is not None and found.role == "AXGroup"

    def test_nothing_that_was_read_is_kept(self, page: _Page) -> None:
        elsewhere, text = page.fakes.new_element(), page.element("AXTextArea")
        assert _hit() is not None  # What is read once and kept for good, is by now.
        before = page.fakes.heap.live
        assert _hit() is not None
        page.put(page.label, window=elsewhere)
        assert _hit() is None
        page.put(text)
        assert _hit() is None
        assert page.fakes.heap.live == before

    def test_the_driver_says_it_when_there_is_none(self, page: _Page) -> None:
        del page.fakes.hit.elements[_POINT]
        answer = macos_driver.MacOSBackend().point_target(_APP, _POINT, origin=_WINDOW)
        assert answer == point_click.ERR_NO_CONTROL_AT_POINT.format(
            app=_APP.bundle_id, x=int(_POINT[0]), y=int(_POINT[1])
        )


class TestWhereNothingIsToPress:
    """``nothing_at``: the app says that no control is there, apart from a point nothing is known of."""

    @staticmethod
    def _nothing() -> bool:
        return point_hit_macos.nothing_at(_APP, _POINT)

    @pytest.mark.parametrize("role", ["AXSlider", "AXRow", "AXCell", "AXTextArea", "AXWebArea"])
    def test_a_point_that_is_the_input_itself(self, page: _Page, role: str) -> None:
        between = page.element(role)
        page.inside(page.label, between)
        page.inside(between, page.save)
        assert self._nothing()

    def test_not_where_a_control_is(self, page: _Page) -> None:
        assert not self._nothing()

    @pytest.mark.parametrize("around", ["AXWebArea", "", "AXButton"])
    def test_a_part_of_a_page_that_lists_a_press_is_no_control(
        self, page: _Page, around: str
    ) -> None:
        group = page.element("AXGroup")
        page.inside(page.label, group)
        page.fakes.ax.actions[group] = page.fakes.new_array([page.fakes.new_string("AXPress")])
        if around:
            page.inside(group, page.element(around))
        assert self._nothing() is (around == "AXWebArea"), "a control can be around it"

    @pytest.mark.parametrize(
        "there",
        [
            "another window",
            "no element",
            "no role",
            "a password field",
            "a cut climb",
            "a cut climb from a press",
        ],
    )
    def test_not_where_it_is_not_known(self, page: _Page, there: str) -> None:
        if there == "another window":
            page.put(page.element("AXTextArea"), window=page.fakes.new_element())
        elif there == "no element":
            del page.fakes.hit.elements[_POINT]
        elif there == "no role":
            page.put(page.fakes.new_element())
        elif there == "a password field":
            page.put(page.element("AXTextField", "AXSecureTextField"))
        else:
            inner = page.label
            for _ in range(point_hit_macos.MAX_LEVELS):
                group = page.element("AXGroup")
                page.inside(inner, group)
                inner = group
            page.inside(inner, page.element("AXWebArea"))
            if there == "a cut climb from a press":
                press = page.fakes.new_array([page.fakes.new_string("AXPress")])
                page.fakes.ax.actions[page.label] = press
        assert not self._nothing()

    def test_not_when_the_app_stopped_answering(
        self, page: _Page, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """It stops after its role, before it says that the field is one for a password."""
        page.put(page.element("AXTextArea"))
        assert self._nothing()
        read, asked = macos_ffi.ax_str, []

        def answer(element: object, name: str) -> str:
            asked.append(name)
            return read(element, name)

        monkeypatch.setattr(macos_ffi, "ax_str", answer)
        monkeypatch.setattr(macos_ffi, "ax_read_timed_out", lambda: "AXSubrole" in asked)
        assert not self._nothing()


class TestThePressAtThePoint:
    @staticmethod
    def _press(page: _Page, itself: object = None) -> DriverResult:
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(rec for rec in snap.elements if rec.title == "Save")
        req = ClickRequest(
            method=CLICK_METHOD_ACCESSIBILITY,
            requested_method=CLICK_METHOD_AUTO,
            resolved_from=_POINT,
            resolved_to=itself,
        )
        return macos_driver.MacOSBackend().click(_APP, rec, req)

    def test_the_result_names_the_control_and_the_point(self, page: _Page) -> None:
        result = self._press(page)
        assert result.ok, result.text
        assert [args for args in page.pressed()] == [(page.save, "AXPress")]
        assert "(AXButton 'Save')" in result.text
        assert result.text.endswith("the control under (150, 250)")

    @pytest.mark.parametrize("there", ["close", ""], ids=["another control", "none"])
    def test_another_control_there_by_now_stops_it(self, page: _Page, there: str) -> None:
        page.put(page.close if there else page.element("AXTextArea"))
        result = self._press(page)
        assert not result.ok
        assert page.pressed() == []
        now = "AXButton" if there else point_hit_macos.NO_CONTROL
        assert f"is now {now}, not element" in result.text

    def test_one_just_like_it_in_its_place_and_with_its_number_is_not_pressed(
        self, page: _Page
    ) -> None:
        """The row above went away after the point was matched, and the lookup finds the next."""
        first, twin = macos_ffi.element_number(page.save), page.twin_of(page.save)
        page.fakes.ax.attrs[(page.window, "AXChildren")] = page.fakes.new_array([twin, page.close])
        page.put(twin)
        result = self._press(page, first)
        assert not result.ok and page.pressed() == []
        assert "is now AXButton, not element" in result.text
        assert self._press(page, macos_ffi.element_number(twin)).ok
        assert page.pressed() == [(twin, "AXPress")]

    def test_one_that_the_driver_does_not_know_any_more_is_not_pressed(self, page: _Page) -> None:
        """It keeps the last ones only. One that fell out counts as another one."""
        first = macos_ffi.element_number(page.save)
        assert self._press(page, first).ok
        released = page.fakes.heap.released.count(page.save)
        for _ in range(macos_ffi.MAX_NUMBERED):
            macos_ffi.element_number(page.fakes.new_element())
        assert page.fakes.heap.released.count(page.save) == released + 1
        assert not self._press(page, first).ok
        assert len(page.pressed()) == 1
        assert len(macos_ffi.frameworks().numbered) == macos_ffi.MAX_NUMBERED
        again = macos_ffi.element_number(page.save)
        assert again != first and macos_ffi.element_number(page.save) == again


class _FixtureMac(macos_driver.MacOSBackend):
    """The real driver; app resolution reads running processes, which the fakes do not have."""

    def resolve_app(self, query: str) -> DriverResult:
        return DriverResult(ok=True, app=_APP)


class TestTheCardOfAClick:
    """Through the gate and the dispatcher: what a card names, and what its yes presses."""

    _ARGS = {"app": _APP.name, "x": _POINT[0], "y": _POINT[1]}

    @pytest.fixture(autouse=True)
    def _mac(
        self,
        page: _Page,
        keystone: Path,  # noqa: F811
        fake_backend: Any,  # noqa: F811 -- drops the registration after the test
        _floor_monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _enable(keystone)
        cu_backend.register_computer_use_backend(_FixtureMac)
        cu_backend.reset_shared_backend()
        cu_service.reset_shared_service()
        _floor_monkeypatch.setattr(cu_tools, "POST_ACTION_SETTLE_SECS", 0)
        _floor_monkeypatch.setattr(apps_macos, "window_bounds", lambda *_: _WINDOW)
        shown = _dispatch(TOOL_GET_STATE, app=_APP.name, screenshot=False)
        assert not shown.startswith(ERROR_PREFIX), shown

    @pytest.mark.parametrize("there", ["Save", "Close", "just like it", "none"])
    def test_it_names_the_control_and_the_yes_is_for_that_one(
        self, page: _Page, there: str
    ) -> None:
        named = cu_tools.control_at_point(self._ARGS, session_key=_SESSION)
        assert named is not None and named.at is not None
        assert (named.name, named.app) == ("Save", _APP.name)
        assert page.pressed() == []
        if there == "Close":
            page.put(page.close)
        elif there == "just like it":
            page.put(page.twin_of(page.save))
        elif there == "none":
            page.put(page.element("AXTextArea"))
        posted = len(page.fakes.cg.calls)
        out = cu_tools.dispatch_tool(TOOL_CLICK, self._ARGS, session_key=_SESSION, allowed=named)
        assert page.pressed() == ([(page.save, "AXPress")] if there == "Save" else [])
        assert ("is not at that point of" in out) is (there in ("Close", "none"))
        assert ("by its element_index" in out) is (there == "just like it")
        if there != "Save":
            assert "CGEventPostToPid" not in [n for n, _ in page.fakes.cg.calls[posted:]]

    @pytest.mark.parametrize("card", [True, False], ids=["on a card", "without one"])
    def test_what_is_around_it_is_pressed_in_its_place_only_when_no_card_named_it(
        self, page: _Page, card: bool
    ) -> None:
        around = page.element("AXGroup")
        page.inside(page.save, around)
        page.inside(around, page.window)
        _frame(page.fakes, around, *_SAVE_AT)
        for verb in AX_PRESS_LADDER:
            page.fakes.ax.perform_results[(page.save, verb)] = macos_ffi.AX_ERR_ACTION_UNSUPPORTED
        named = cu_tools.control_at_point(self._ARGS, session_key=_SESSION)
        out = cu_tools.dispatch_tool(
            TOOL_CLICK, self._ARGS, session_key=_SESSION, allowed=named if card else None
        )
        assert out.startswith(ERROR_PREFIX) is card
        pressed = {element for element, _verb in page.pressed()}
        assert pressed == ({page.save} if card else {page.save, around})

    @pytest.mark.parametrize(
        ("role", "shows"), [("AXButton", "AXDescription"), ("AXMenuItem", "AXValue")]
    )
    def test_one_without_a_title_has_the_name_that_it_shows_now(
        self, page: _Page, role: str, shows: str
    ) -> None:
        """Another item takes the place of the one that was read, and has no title either."""
        attrs, text = page.fakes.ax.attrs, page.fakes.new_string
        attrs[(page.save, "AXRole")] = text(role)
        del attrs[(page.save, "AXTitle")]
        attrs[(page.save, shows)] = text("Reply")
        assert "Reply" in _dispatch(TOOL_GET_STATE, app=_APP.name, screenshot=False)
        named = cu_tools.control_at_point(self._ARGS, session_key=_SESSION)
        assert named is not None and named.name == "Reply"
        other = page.twin_of(page.save)
        attrs[(other, shows)] = text("Delete")
        page.put(other)
        now = cu_tools.control_at_point(self._ARGS, session_key=_SESSION)
        assert now == replace(named, name="", itself=macos_ffi.element_number(other))

    def test_a_double_click_and_a_point_with_none_name_none(self, page: _Page) -> None:
        look = cu_tools.control_at_point
        page_only = look({**self._ARGS, "click_count": 2}, session_key=_SESSION)
        assert page_only is not None and (page_only.name, page_only.at) == ("", None)
        page.put(page.element("AXTextArea"))
        assert look(self._ARGS, session_key=_SESSION) == page_only

    @pytest.mark.parametrize("sent", [0, 5], ids=["nothing", "its first click"])
    def test_a_double_click_that_another_reading_stops_says_what_it_sent(
        self, page: _Page, monkeypatch: pytest.MonkeyPatch, manual_clock: Any, sent: int
    ) -> None:
        """Another call of the chat reads the window while a ``sky_click`` waits."""
        args = {**self._ARGS, "click_method": CLICK_METHOD_SKY_CLICK, "click_count": 2}
        named = cu_tools.control_at_point(args, session_key=_SESSION)
        cache, spi = cu_index.get_shared_index(), _FakeSkyLight(page.fakes)
        snap = cache.held(_APP.window_key, session_key=_SESSION)
        assert named is not None and snap is not None
        post = spi.post_to_pid

        def read_again(*_window: object) -> bool:
            if len(spi.posted) == sent:
                cache.put(replace(snap, walk=snap.walk + 1), session_key=_SESSION)
            return True

        def posts(pid: object, event: object) -> None:
            post(pid, event)
            read_again()

        monkeypatch.setattr(spi, "post_to_pid", posts)
        monkeypatch.setattr(macos_skylight, "_get_spi", lambda: spi)
        monkeypatch.setattr(macos_skylight, "_window_is_current", read_again)
        monkeypatch.setattr(apps_macos, "is_frontmost", lambda _pid: False)
        monkeypatch.setattr(apps_macos, "window_changed", lambda *_: "")
        monkeypatch.setattr(pointer_toolkit_macos, "pointer_toolkit", lambda *_: None)
        manual_clock.install(monkeypatch, macos_ffi)
        manual_clock.install(monkeypatch, macos_skylight)
        out = cu_tools.dispatch_tool(TOOL_CLICK, args, session_key=_SESSION, allowed=named)
        assert len(spi.posted) == sent, out
        assert out.startswith(ERROR_PREFIX) and "was read again while this call waited." in out
        assert ("A part of the click was already sent." in out) is bool(sent)
        assert not (sent and "Nothing was done" in out)


class TestTheWindowsOverAPoint:
    """``under_sky_click``: whether an ``auto`` click may go on to it, and what is over the point."""

    @staticmethod
    def _over(
        monkeypatch: pytest.MonkeyPatch,
        *windows: macos_ffi.WindowInfo,
        missing: "tuple[str, ...]" = (),
        off_screen: str = "",
        nothing: "Callable[..., bool]" = lambda *_: True,
    ) -> "list[str] | None":
        able = macos_skylight.SkyLightCapability(missing_symbols=missing)
        monkeypatch.setattr(macos_skylight, "available", lambda: able)
        monkeypatch.setattr(macos_ffi, "window_list", lambda *_, **__: list(windows))
        monkeypatch.setattr(point_hit_macos, "nothing_at", nothing)
        app = replace(_APP, off_screen=off_screen)
        over = macos_driver.MacOSBackend().under_sky_click(app, _POINT)
        return None if over is None else [ref.window_title for ref in over]

    @staticmethod
    def _window(title: str, **changes: Any) -> macos_ffi.WindowInfo:
        return replace(_SHOWN, window_id=900 + len(title), pid=77, title=title, **changes)

    def test_those_of_other_apps_that_hold_the_point_in_front_of_the_window(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        over = self._over(
            monkeypatch,
            self._window("front"),
            self._window("beside", bounds=(500.0, 200.0, 50.0, 50.0)),
            self._window("unknown", bounds=None),
            replace(_SHOWN, window_id=5, title="its own"),
            _SHOWN,
            self._window("behind"),
        )
        assert over == ["front", "unknown"]

    @pytest.mark.parametrize(
        ("listed", "layer", "own", "expected"),
        [
            pytest.param("", 0, "(3) Kiro Crew", ["(3) Kiro Crew"], id="no title in the list"),
            pytest.param("(3) Kiro…", 0, "(3) Kiro Crew", ["(3) Kiro Crew"], id="a short one"),
            pytest.param("", 0, "", [""], id="it has none"),
            pytest.param("", 0, None, None, id="it does not say"),
            pytest.param("", 25, None, [""], id="no window of an app"),
        ],
    )
    def test_one_whose_title_the_list_does_not_have_is_asked(
        self,
        monkeypatch: pytest.MonkeyPatch,
        listed: str,
        layer: int,
        own: "str | None",
        expected: "list[str] | None",
    ) -> None:
        asked: "list[tuple[int, int]]" = []
        monkeypatch.setattr(
            other_space_macos, "title_of", lambda *window: asked.append(window) or own
        )
        window = self._window(listed, layer=layer)
        assert self._over(monkeypatch, window, _SHOWN) == expected
        assert asked == ([] if layer else [(window.window_id, window.pid)])

    def test_none_over_a_window_on_another_space(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assert self._over(monkeypatch, self._window("front")) == []

    def test_no_second_step_where_it_cannot_be_told_or_done(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert self._over(monkeypatch, _SHOWN) == []
        assert self._over(monkeypatch) is None
        assert self._over(monkeypatch, _SHOWN, missing=("SLEventPostToPid",)) is None
        assert self._over(monkeypatch, _SHOWN, off_screen=OFF_MINIMIZED) is None
        assert self._over(monkeypatch, _SHOWN, nothing=lambda *_: False) is None
        fails = Mock(side_effect=ComputerUseError("the app is gone"))
        assert self._over(monkeypatch, _SHOWN, nothing=fails) is None

    @pytest.mark.parametrize("asked", [CLICK_METHOD_AUTO, CLICK_METHOD_SKY_CLICK])
    def test_the_result_of_the_second_step_says_which_way_was_used(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, asked: str
    ) -> None:
        sent: "list[tuple[float, float]]" = []
        monkeypatch.setattr(pointer_toolkit_macos, "pointer_toolkit", lambda *_: None)
        monkeypatch.setattr(apps_macos, "window_bounds", lambda *_: _WINDOW)
        monkeypatch.setattr(
            macos_skylight, "click_at", lambda _app, point, _bounds, **_: sent.append(point)
        )
        req = ClickRequest(method=CLICK_METHOD_SKY_CLICK, point=_POINT, requested_method=asked)
        result = macos_driver.MacOSBackend().click(_APP, None, req)
        assert result.ok and sent == [_POINT], result.text
        assert "(sky_click)" in result.text
        by_itself = result.text.endswith(macos_driver_texts._SECOND_STEP)
        assert by_itself is (asked == CLICK_METHOD_AUTO)


class TestAClickThatWasPosted:
    @staticmethod
    def _post(monkeypatch: pytest.MonkeyPatch, **asked: Any) -> str:
        monkeypatch.setattr(pointer_toolkit_macos, "pointer_toolkit", lambda *_: None)
        monkeypatch.setattr(apps_macos, "window_bounds", lambda *_: _WINDOW)
        monkeypatch.setattr(apps_macos, "is_frontmost", lambda pid: True)
        monkeypatch.setattr(macos_ffi, "window_list", lambda *_, **__: [_SHOWN])
        monkeypatch.setattr(macos_ffi, "post_mouse_click", lambda *_, **__: None)
        req = ClickRequest(method=CLICK_METHOD_APP_POST, point=_POINT, **asked)
        result = macos_driver.MacOSBackend().click(_APP, None, req)
        assert result.ok, result.text
        return result.text

    def test_auto_says_that_no_control_was_found_and_names_sky_click(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        said = self._post(monkeypatch, requested_method=CLICK_METHOD_AUTO)
        assert said.endswith(macos_driver_texts._POSTED_NO_CONTROL)
        assert 'click_method "sky_click"' in said
        # Nothing of the last state: these words also follow an app that did not answer in time.
        assert "computer_get_state" not in said

    def test_a_control_that_changed_since_is_to_be_read_first(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        said = self._post(monkeypatch, requested_method=CLICK_METHOD_AUTO, another_there=True)
        assert said.endswith(macos_driver_texts._POSTED_ANOTHER)
        assert "sky_click" not in said and "computer_get_state" in said

    @pytest.mark.parametrize(
        "asked",
        [
            {"requested_method": CLICK_METHOD_APP_POST},
            {"requested_method": CLICK_METHOD_AUTO, "count": 2},
            {"requested_method": CLICK_METHOD_AUTO, "button": "right"},
        ],
        ids=["named", "double", "right"],
    )
    def test_a_click_for_which_none_was_looked_for_does_not(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, asked: "dict[str, Any]"
    ) -> None:
        assert macos_driver_texts._POSTED_NO_CONTROL not in self._post(monkeypatch, **asked)


class TestTheCaret:
    """The snapshot says where the caret of the focused element is (``what_changed`` compares)."""

    @staticmethod
    def _walk(page: _Page, at: "tuple[int, int]", subrole: str = "", window: int = 0) -> Snapshot:
        text = page.element("AXTextArea", subrole)
        attrs = page.fakes.ax.attrs
        attrs[(_H_ELEMENT, "AXFocusedUIElement")] = text
        attrs[(text, "AXWindow")] = window or page.window
        attrs[(text, "AXSelectedTextRange")] = page.fakes.ax.ax_value(
            macos_ffi.K_AX_VALUE_CF_RANGE, *at
        )
        return snapshot_macos.build_snapshot(_APP, _req())

    def test_it_is_read_from_the_focused_element(self, page: _Page) -> None:
        assert self._walk(page, (12, 0)).caret == (12, 0)

    def test_never_from_a_password_field(self, page: _Page) -> None:
        assert self._walk(page, (12, 0), "AXSecureTextField").caret is None

    def test_never_from_another_window_of_the_app(self, page: _Page) -> None:
        other = page.element("AXWindow")
        page.fakes.ax.attrs[(other, "AXTitle")] = page.fakes.new_string("Notes")
        assert self._walk(page, (12, 0), window=other).caret is None
