"""A Mac element is read with two requests, and no answer outlives the visit of its element.

``snapshot_macos._walk`` asks an element who it is and then for all the rest at once
(``macos_ffi.AttributeBatch``); ``read_again`` asks once, and twice of a text field. What these
tests pin: how many requests an element takes, that the tree is the one that single reads give, that
a password field is never asked for its value, what an answer settles and what is read alone, and
that every read around an act asks the app again. All of it runs through the fake frameworks on
every host.
"""

from __future__ import annotations

import collections
import ctypes
from dataclasses import replace
from typing import Any, Callable

import pytest
from computer_use_several_attributes_fake import SEVERAL, requests
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _H_ELEMENT, _Fakes
from test_computer_use_macos_row_select import _Row, _takes_selection
from test_computer_use_set_value_macos import _apply_writes

from kiro_crew.computer_use import (
    ax_select_macos,
    effect,
    macos_driver,
    macos_ffi,
    macos_ffi_ax,
    set_value_macos,
    snapshot_macos,
    structured,
)
from kiro_crew.computer_use.types import (
    AX_CHILD_ATTRIBUTES,
    AX_TEXT_ROLES,
    CLICK_METHOD_ACCESSIBILITY,
    READBACK_MATCHED,
    ClickRequest,
    ElementRec,
)
from kiro_crew.testing.clock import ManualClock

# The ``fakes`` fixture replaces ctypes.CDLL and find_library, so the shared macOS
# handle caches are put back after each test (see the helpers module).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

DRIVER = macos_driver.MacOSBackend()
_LEFT = ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)
_WHO = ("AXRole", "AXSubrole")
_BOUNDS = (100.0, 50.0, 800.0, 600.0)
_TIMEOUT = macos_ffi.AX_MESSAGING_TIMEOUT_SECS
#: ``kAXErrorFailure`` and ``kAXErrorInvalidUIElement``: neither says that there is no attribute.
_FAILURE, _INVALID = -25200, -25202
_TRUTHS = ("AXEnabled", "AXSelected", "AXExpanded")
#: The types that a value can have, one of each.
_FORMS: "dict[str, Callable[[_Fakes], int]]" = {
    "a text": lambda fakes: fakes.new_string("1"),
    "a number": lambda fakes: fakes.new_number(1),
    "yes": lambda fakes: fakes.new_bool(True),
    "a list": lambda fakes: fakes.new_array([]),
    "an element": lambda fakes: fakes.new_element(),
    "a place": lambda fakes: fakes.ax.ax_value(macos_ffi.K_AX_VALUE_CG_POINT, 1, 1),
    "an address": lambda fakes: fakes.new_url("file:///1"),
    "a text with a style": lambda fakes: fakes.heap.new(98, "1"),
    "a null": lambda fakes: fakes.heap.new(99, None),
}
#: The ones that the reader of an attribute takes, where that is not just a text.
_TAKEN = {
    "AXValue": {"a text", "a number", "yes"},
    "AXPosition": {"a place"},
    "AXSize": {"a place"},
    "AXTitleUIElement": {"an element"},
    **dict.fromkeys(_TRUTHS, {"a number", "yes"}),
    **dict.fromkeys(AX_CHILD_ATTRIBUTES, {"a list"}),
}
_PASSWORDS = [
    {"role": "AXTextField", "subrole": "AXSecureTextField"},
    {"role": "AXSecureTextField"},
]


@pytest.fixture(autouse=True)
def one_walk(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """A window this small could be one that still loads, and would be walked a second time."""
    _floor_monkeypatch.setattr(snapshot_macos, "ELECTRON_STUB_NODE_THRESHOLD", 0)


@pytest.fixture(name="clock")
def clock_fixture(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(monotonic_start=500.0)
    for module in (ax_select_macos, effect, macos_ffi_ax, set_value_macos, snapshot_macos):
        clock.install(monkeypatch, module)
    return clock


class _Unread(str):
    """A text in an app that fails the test when it is taken out of its box."""

    def encode(self, *_args: Any, **_kwargs: Any) -> bytes:
        raise AssertionError("the value of a password field was read")


def _several(fakes: _Fakes, answer: "Callable[..., int]") -> "Callable[..., int]":
    """*answer* stands in for the request for several attributes. What it was is given back."""
    was = fakes.ax.AXUIElementCopyMultipleAttributeValues._fn
    fakes.ax.AXUIElementCopyMultipleAttributeValues._fn = answer
    return was


def _asked(fakes: _Fakes, element: int) -> "list[tuple[str, ...]]":
    return [names for asked, names in requests(fakes.ax.calls) if asked == element]


def _sent_several(fakes: _Fakes) -> int:
    return len(fakes.calls_named(fakes.ax, SEVERAL))


def _live(fakes: _Fakes) -> collections.Counter:
    return collections.Counter(fakes.heap.live)


def _one(fakes: _Fakes, **spec: Any) -> int:
    """The only control of a window."""
    element = fakes.new_element()
    _stage_window(fakes, children=[{"handle": element, **spec}], bounds=_BOUNDS)
    return element


def _record(element_role: str) -> ElementRec:
    snap = snapshot_macos.build_snapshot(_APP, _req())
    return next(rec for rec in snap.elements if rec.role == element_role)


def _rich(fakes: _Fakes) -> None:
    """A window with one of everything that a walk tells apart."""
    label, field, box, slider, row = (fakes.new_element() for _ in range(5))
    nested = {"role": "AXGroup", "children": [{"role": "AXStaticText", "value": "deep"}]}
    for _ in range(4):
        nested = {"role": "AXGroup", "title": "in", "children": [nested]}
    children: "list[dict]" = [
        {"role": "AXButton", "title": "Save", "actions": ["AXPress"], "frame": (110, 60, 80, 20)},
        {"handle": box, "role": "AXCheckBox", "title": "Dark"},
        {"handle": label, "role": "AXStaticText", "value": "Name:"},
        {"handle": field, "role": "AXTextField", "value": "Ada", "settable": True},
        {"handle": slider, "role": "AXSlider"},
        {"role": "AXImage"},
        *({"title": "Password", "value": "hunter2", **names} for names in _PASSWORDS),
        {
            "role": "AXTable",
            "title": "Items",
            "rows": [
                {"handle": row, "role": "AXRow", "selected": True, "children": [{"value": "one"}]},
                {"role": "AXRow", "expanded": True, "children": [{"value": "two"}]},
            ],
            "visible_children": [row],
        },
        nested,
    ]
    window = _stage_window(fakes, children=children, bounds=_BOUNDS)
    attrs = fakes.ax.attrs
    attrs[(box, "AXValue")] = fakes.new_number(1)
    attrs[(box, "AXEnabled")] = fakes.new_bool(False)
    attrs[(slider, "AXValue")] = fakes.new_number(7)
    attrs[(slider, "AXDescription")] = fakes.new_string("Volume")
    attrs[(field, "AXTitleUIElement")] = label
    attrs[(_H_ELEMENT, "AXFocusedUIElement")] = field
    attrs[(window, "AXFocused")] = fakes.new_bool(True)


class TestWhatAnElementCosts:
    @pytest.mark.parametrize(
        "spec",
        [
            {"role": "AXButton", "title": "Save", "actions": ["AXPress"]},
            {"role": "AXStaticText", "value": "Total"},
            {"role": "AXTextField", "value": "Ada", "settable": True},
            {"role": "AXCheckBox", "title": "Dark", "frame": (110.0, 60.0, 80.0, 20.0)},
            {"role": "AXRadioButton", "title": "Map", "selected": True, "expanded": False},
            {"role": "AXCheckBox", "subrole": "AXSwitch", "value": "1"},
        ],
    )
    def test_two_requests_its_actions_and_whether_it_takes_a_value(
        self, fakes: _Fakes, spec: dict
    ) -> None:
        element = _one(fakes, **spec)
        fakes.ax.attrs[(element, "AXEnabled")] = fakes.new_bool(True)
        snapshot_macos.build_snapshot(_APP, _req())
        who, rest, *others = _asked(fakes, element)
        assert (who, rest[:2], others) == (_WHO, _WHO, [("actions",), ("settable",)])
        assert {"AXTitle", "AXValue", "AXDescription", *AX_CHILD_ATTRIBUTES} < set(rest)

    def test_one_that_gets_no_row_takes_two(self, fakes: _Fakes) -> None:
        """Below the depth and past the number of rows that were asked for."""
        inner, last = fakes.new_element(), fakes.new_element()
        group = {"role": "AXGroup", "title": "in", "children": [{"handle": inner, "value": "x"}]}
        _stage_window(fakes, children=[group, {"handle": last, "role": "AXButton", "title": "b"}])
        for budget, element in ((_req(max_depth=1), inner), (_req(max_nodes=2), last)):
            fakes.ax.calls.clear()
            snapshot_macos.build_snapshot(_APP, budget)
            assert _asked(fakes, element) == [_WHO, AX_CHILD_ATTRIBUTES]

    def test_the_rows_of_a_list_are_not_asked_for_with_it(self, fakes: _Fakes) -> None:
        """Which of them are read is decided first."""
        table = _one(fakes, role="AXTable", title="Items", rows=[{"role": "AXRow", "title": "r"}])
        for budget in (_req(), _req(max_nodes=1)):
            fakes.ax.calls.clear()
            snapshot_macos.build_snapshot(_APP, budget)
            together = [names for names in _asked(fakes, table) if len(names) > 1]
            assert not {name for names in together for name in names} & set(AX_CHILD_ATTRIBUTES)

    def test_a_second_look_takes_one(self, fakes: _Fakes) -> None:
        element = _one(fakes, role="AXCheckBox", title="Dark")
        for state in (fakes.new_number(1), fakes.new_string("1")):  # an app on the iOS frameworks
            fakes.ax.attrs[(element, "AXValue")] = state
            rec = _record("AXCheckBox")
            fakes.ax.calls.clear()
            again = snapshot_macos.read_again(element, replace(rec, title="", on=None))
            assert (again, again.on) == (rec, True)
            assert len(_asked(fakes, element)) == 1

    @pytest.mark.parametrize("role", AX_TEXT_ROLES)
    def test_a_second_look_at_a_text_field_takes_two(self, fakes: _Fakes, role: str) -> None:
        """It can be a password field by now, so it is asked who it is first."""
        field = _one(fakes, role=role, title="Name", value="Ada")
        rec = _record(role)
        fakes.ax.calls.clear()
        assert snapshot_macos.read_again(field, replace(rec, title="", value="")) == rec
        who, rest = _asked(fakes, field)
        assert who == _WHO and rest[:2] == _WHO and {"AXTitle", "AXValue"} < set(rest)

    def test_the_names_are_made_once_for_a_walk(self, fakes: _Fakes) -> None:
        buttons = [{"role": "AXButton", "title": f"b{n}"} for n in range(40)]
        _stage_window(fakes, children=buttons)
        before = _live(fakes)
        snapshot_macos.build_snapshot(_APP, _req())
        assert len(fakes.calls_named(fakes.cf, "CFArrayCreate")) == 2
        assert _live(fakes) == before

    @pytest.mark.parametrize("budget", [{}, {"max_depth": 2}, {"max_nodes": 6}])
    def test_the_tree_is_the_one_that_single_reads_give(
        self, fakes: _Fakes, clock: ManualClock, budget: dict
    ) -> None:
        _rich(fakes)
        trees, held = [], []
        together = fakes.ax.AXUIElementCopyMultipleAttributeValues._fn
        for answer in (together, lambda *_args: _FAILURE, together):
            _several(fakes, answer)
            snap = snapshot_macos.build_snapshot(_APP, _req(**budget))
            trees.append(replace(snap, captured_at=0))
            held.append(_live(fakes))
        assert trees[0] == trees[1] == trees[2] and held[0] == held[1] == held[2]
        assert trees[0].has_secure and len(trees[0].elements) >= 4


class TestAPasswordField:
    @pytest.mark.parametrize("names", _PASSWORDS, ids=["by its subrole", "by its role"])
    def test_it_is_never_asked_for_its_value(self, fakes: _Fakes, names: dict) -> None:
        field = _one(fakes, title="Password", **names)
        fakes.ax.attrs[(field, "AXValue")] = fakes.new_string(_Unread("hunter2"))
        snap = snapshot_macos.build_snapshot(_APP, _req())
        rec = next(rec for rec in snap.elements if rec.secure)
        again = snapshot_macos.read_again(field, rec)
        assert (rec.value, again.value, again.secure, snap.has_secure) == ("", "", True, True)
        asked = _asked(fakes, field)
        assert "AXValue" not in {name for one in asked for name in one}
        assert asked[-2:] == [_WHO, ("AXTitle",)], "the second look asks who it is as well"

    @pytest.mark.parametrize("again", [False, True], ids=["the walk", "the second look"])
    @pytest.mark.parametrize("names", _PASSWORDS, ids=["by its subrole", "by its role"])
    def test_one_that_becomes_it_between_the_two_requests_gives_nothing_away(
        self, fakes: _Fakes, names: dict, again: bool
    ) -> None:
        """The second request did ask for the value. That answer is let go of unread."""
        field = _one(fakes, role="AXTextField", title="Password")
        shown = _record("AXTextField")
        fakes.ax.attrs[(field, "AXValue")] = fakes.new_string(_Unread("hunter2"))
        fakes.ax.calls.clear()
        before, asked = _live(fakes), []

        def copy(elem: Any, *args: Any) -> int:
            if fakes.ax._id(elem) == field:
                asked.append(field)
                for name, text in zip(_WHO, (names["role"], names.get("subrole", ""))):
                    if len(asked) == 2:
                        fakes.ax.attrs[(field, name)] = fakes.new_string(text)
                        before.update([fakes.ax.attrs[(field, name)]])
            return real(elem, *args)

        real = _several(fakes, copy)
        if again:
            rec = snapshot_macos.read_again(field, shown)
        else:
            snap = snapshot_macos.build_snapshot(_APP, _req())
            rec = next(rec for rec in snap.elements if rec.title == "Password")
            assert snap.has_secure, "no picture is taken of it either"
        assert (rec.secure, rec.value, rec.actions, rec.traits) == (True, "", (), ())
        alone = _asked(fakes, field)[2:]
        assert len(asked) == 2 and ("AXTitle",) in alone and ("AXValue",) not in alone
        assert _live(fakes) == before

    @pytest.mark.parametrize("role", AX_TEXT_ROLES)
    def test_one_that_became_it_before_the_second_look_is_not_asked_for_its_value(
        self, fakes: _Fakes, role: str
    ) -> None:
        field = _one(fakes, role=role, title="Password")
        rec = _record(role)
        fakes.ax.attrs[(field, "AXValue")] = fakes.new_string(_Unread("hunter2"))
        fakes.ax.attrs[(field, "AXSubrole")] = fakes.new_string("AXSecureTextField")
        fakes.ax.calls.clear()
        now = snapshot_macos.read_again(field, rec)
        assert (now.secure, now.value) == (True, "")
        assert _asked(fakes, field) == [_WHO, ("AXTitle",)]


class TestWhatAnAnswerSettles:
    @pytest.mark.parametrize(
        ("answer", "alone"),
        [
            (macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED, False),
            (macos_ffi.AX_ERR_NO_VALUE, False),
            (_FAILURE, True),
            (_INVALID, True),
            ("a null", True),
            ("nothing", True),
        ],
    )
    def test_what_it_leaves_open_is_read_alone(
        self, fakes: _Fakes, answer: "int | str", alone: bool
    ) -> None:
        element = fakes.new_element()
        staged = {"a null": fakes.heap.new(99, None), "nothing": 0}.get(str(answer), answer)
        fakes.ax.attrs[(element, "AXTitle")] = staged
        fakes.ax.attrs[(element, "AXRole")] = fakes.new_string("AXButton")
        single = macos_ffi.ax_attr_error(element, "AXTitle")
        batch = macos_ffi.AttributeBatch()
        assert batch.ask(element, ("AXTitle", "AXRole"))
        fakes.ax.calls.clear()
        assert macos_ffi.ax_attr_error(element, "AXTitle") == single
        assert macos_ffi.ax_str(element, "AXRole") == "AXButton"
        assert _asked(fakes, element) == ([("AXTitle",)] if alone else [])
        batch.close()

    @pytest.mark.parametrize("said", [True, False])
    def test_a_number_for_a_yes_or_no_says_the_same(self, fakes: _Fakes, said: bool) -> None:
        """An app built on the iOS frameworks, as Podcasts is, gives a boolean only alone."""
        button = _one(fakes, role="AXButton", title="Play", actions=["AXPress"])
        for name in _TRUTHS:
            fakes.ax.attrs[(button, name)] = fakes.new_bool(said)
            fakes.ax.at_once[(button, name)] = fakes.new_number(int(said))
        rec = _record("AXButton")
        assert (rec.enabled, rec.traits) == (said, ("selected", "expanded") if said else ())
        assert len(_asked(fakes, button)) == 4, "none of them took a request of its own"

    @pytest.mark.parametrize("name", [*_WHO, "AXTitle", "AXDescription", *_TAKEN])
    def test_a_value_in_a_form_that_its_reader_does_not_take_is_read_alone(
        self, fakes: _Fakes, clock: ManualClock, name: str
    ) -> None:
        _rich(fakes)
        together = _several(fakes, lambda *_args: _FAILURE)
        alone = replace(snapshot_macos.build_snapshot(_APP, _req()), captured_at=0)
        _several(fakes, together)
        having = [at for at in fakes.ax.attrs if at[1] == name]
        assert having
        for form in [form for form in _FORMS if form not in _TAKEN.get(name, {"a text"})]:
            fakes.ax.at_once = dict.fromkeys(having, _FORMS[form](fakes))
            snap = snapshot_macos.build_snapshot(_APP, _req())
            assert replace(snap, captured_at=0) == alone, form

    def test_it_answers_for_no_other_element_and_no_other_attribute(self, fakes: _Fakes) -> None:
        element, other = fakes.new_element(), fakes.new_element()
        for handle, text in ((element, "Save"), (other, "Delete")):
            fakes.ax.attrs[(handle, "AXTitle")] = fakes.new_string(text)
        fakes.ax.attrs[(element, "AXHelp")] = fakes.new_string("Keeps it")
        batch = macos_ffi.AttributeBatch()
        batch.ask(element, ("AXTitle",))
        fakes.ax.calls.clear()
        assert macos_ffi.ax_str(ctypes.c_void_p(element), "AXTitle") == "Save"
        assert requests(fakes.ax.calls) == []
        assert macos_ffi.ax_str(other, "AXTitle") == "Delete"
        assert macos_ffi.ax_str(element, "AXHelp") == "Keeps it"
        assert requests(fakes.ax.calls) == [(other, ("AXTitle",)), (element, ("AXHelp",))]
        batch.close()

    @pytest.mark.parametrize("gives", ["one too few", "no array", "none at all", "an error"])
    def test_a_request_with_no_whole_answer_leaves_all_of_it_open(
        self, fakes: _Fakes, gives: str
    ) -> None:
        element = fakes.new_element()
        fakes.ax.attrs[(element, "AXTitle")] = fakes.new_string("Save")
        before = _live(fakes)

        def copy(_elem: Any, _names: Any, _options: Any, out: Any) -> int:
            if gives == "one too few":
                out._obj.value = fakes.new_array([fakes.ax.attrs[(element, "AXTitle")]])
            elif gives == "no array":
                out._obj.value = fakes.new_string("Save")
            return _FAILURE if gives == "an error" else 0

        _several(fakes, copy)
        batch = macos_ffi.AttributeBatch()
        assert batch.ask(element, ("AXTitle", "AXRole")) is False
        assert macos_ffi._ASKED.get() is None
        assert macos_ffi.ax_str(element, "AXTitle") == "Save"
        batch.close()
        assert _live(fakes) == before

    def test_names_that_cannot_be_made_are_read_alone(self, fakes: _Fakes) -> None:
        element = fakes.new_element()
        before, make = _live(fakes), fakes.cf.CFStringCreateWithCString._fn
        for broken in ("CFArrayCreate", "CFStringCreateWithCString"):
            batch, made = macos_ffi.AttributeBatch(), []

            def fails(*args: Any, name: str = broken, so_far: list = made) -> int:
                so_far.append(name)
                return 0 if name == "CFArrayCreate" or len(so_far) == 2 else make(*args)

            fn = getattr(fakes.cf, broken)
            was, fn._fn = fn._fn, fails
            assert batch.ask(element, _WHO) is False
            fn._fn = was
            batch.close()
        assert (_sent_several(fakes), _live(fakes)) == (0, before)

    def test_nothing_is_asked_of_no_element_or_when_the_time_is_up(
        self, fakes: _Fakes, clock: ManualClock
    ) -> None:
        batch = macos_ffi.AttributeBatch()
        assert batch.ask(0, _WHO) is False
        assert batch.ask(None, _WHO) is False
        with macos_ffi.ax_read_scope(clock.monotonic()):
            assert batch.ask(fakes.new_element(), _WHO) is False
        batch.close()
        assert _sent_several(fakes) == 0


class TestAnAppThatTakesNoSuchRequest:
    def test_a_refusal_at_once_ends_no_read(self, fakes: _Fakes, clock: ManualClock) -> None:
        """An app answers -25204 at once for what it does not do. That is no time-out."""
        element = fakes.new_element()
        fakes.ax.attrs[(element, "AXTitle")] = fakes.new_string("Save")
        _several(fakes, lambda *_args: macos_ffi.AX_ERR_CANNOT_COMPLETE)
        batch = macos_ffi.AttributeBatch()
        with macos_ffi.ax_read_scope() as scope, macos_ffi.ax_read_scope() as untouched:
            pass
        with macos_ffi.ax_read_scope() as scope:
            assert batch.ask(element, _WHO) is False
            for slot in scope.__slots__:
                assert getattr(scope, slot) == getattr(untouched, slot), slot
            assert macos_ffi.ax_str(element, "AXTitle") == "Save"
        batch.close()

    def test_after_three_in_a_row_a_walk_asks_for_one_at_a_time(self, fakes: _Fakes) -> None:
        buttons = [{"role": "AXButton", "title": f"b{n}"} for n in range(9)]
        _stage_window(fakes, children=buttons)
        sent: "list[int]" = []
        _several(fakes, lambda *_args: sent.append(1) or _FAILURE)
        for walk in (1, 2):
            snap = snapshot_macos.build_snapshot(_APP, _req())
            assert [rec.title for rec in snap.elements[1:]] == [f"b{n}" for n in range(9)]
            assert len(sent) == walk * macos_ffi.MOST_REFUSED

    def test_an_answer_in_between_starts_the_count_anew(self, fakes: _Fakes) -> None:
        element, batch = fakes.new_element(), macos_ffi.AttributeBatch()
        real = fakes.ax.AXUIElementCopyMultipleAttributeValues._fn
        got = []
        for refused in (True, True, False, True, True, False):
            _several(fakes, (lambda *_args: _FAILURE) if refused else real)
            got.append(batch.ask(element, _WHO))
        batch.close()
        assert got == [False, False, True, False, False, True]

    def test_one_that_does_not_answer_in_time_ends_the_reads(
        self, fakes: _Fakes, clock: ManualClock
    ) -> None:
        handles = [fakes.new_element() for _ in range(9)]
        buttons = [{"handle": one, "role": "AXButton", "title": "b"} for one in handles]
        _stage_window(fakes, children=buttons)
        sent: "list[int]" = []

        def copy(elem: Any, *args: Any) -> int:
            sent.append(fakes.ax._id(elem))
            if len(sent) < 6:
                return real(elem, *args)
            clock.advance(_TIMEOUT)
            fakes.ax.calls.clear()
            return macos_ffi.AX_ERR_CANNOT_COMPLETE

        real = _several(fakes, copy)
        snap = snapshot_macos.build_snapshot(_APP, _req())
        assert snap.truncated and len(snap.elements) == 2
        assert sent[2:] == [handles[0]] * 2 + [handles[1]] * 2
        assert not {asked for asked, _names in requests(fakes.ax.calls)} & set(handles)

    def test_a_request_gets_no_more_time_than_is_left(
        self, fakes: _Fakes, clock: ManualClock
    ) -> None:
        element, batch = fakes.new_element(), macos_ffi.AttributeBatch()
        with macos_ffi.ax_read_scope(clock.monotonic() + 0.5):
            batch.ask(element, _WHO)
        batch.close()
        given = fakes.calls_named(fakes.ax, "AXUIElementSetMessagingTimeout")
        assert given == [(element, 0.5), (element, _TIMEOUT)]


def _while_the_lookup_is_at(fakes: _Fakes, element: int, happens: "Callable[[], Any]") -> None:
    """*happens* in the visit of *element*, once its two requests were answered."""
    real = fakes.ax.AXUIElementCopyActionNames._fn

    def copy(elem: Any, out: Any) -> int:
        if fakes.ax._id(elem) == element:
            happens()
        return real(elem, out)

    fakes.ax.AXUIElementCopyActionNames._fn = copy


def _after(fakes: _Fakes, call: str) -> "list[tuple[int, tuple[str, ...]]]":
    """What the app was asked after the first *call*."""
    at = next(at for at, (name, _args) in enumerate(fakes.ax.calls) if name == call)
    return requests(fakes.ax.calls[at + 1 :])


class TestNothingIsAnsweredFromAVisitThatIsOver:
    """The lookup of an act ends at the very element that the act is for."""

    def test_a_written_value_is_read_back_from_the_app(
        self, fakes: _Fakes, clock: ManualClock
    ) -> None:
        field = _one(fakes, role="AXTextField", title="Name", value="old", settable=True)
        fakes.ax.attrs[(field, "AXParent")] = fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")]
        rec = _record("AXTextField")
        _apply_writes(fakes)
        fakes.ax.calls.clear()
        result = DRIVER.set_value(_APP, rec, "new")
        assert result.ok and result.effect is not None
        assert result.effect.readback == READBACK_MATCHED
        assert (field, ("AXValue",)) in _after(fakes, "AXUIElementSetAttributeValue")

    def test_a_selected_row_is_read_back_from_the_app(
        self, fakes: _Fakes, clock: ManualClock
    ) -> None:
        row = _Row(fakes)
        _takes_selection(fakes, row.handle)
        row.selection("AXSelectedRows", row.handle)
        fakes.ax.calls.clear()
        result = DRIVER.click(_APP, row.rec, _LEFT)
        assert result.ok and result.effect is not None
        assert result.effect.readback == READBACK_MATCHED
        assert (row.handle, ("AXSelected",)) in _after(fakes, "AXUIElementSetAttributeValue")

    @pytest.mark.parametrize("refused", [False, True])
    def test_the_gate_asks_what_the_control_is_now(self, fakes: _Fakes, refused: bool) -> None:
        box = _one(fakes, role="AXCheckBox", title="Dark", actions=["AXPress"])
        fakes.ax.attrs[(box, "AXValue")] = fakes.new_number(0)
        rec, on = _record("AXCheckBox"), fakes.new_number(1)

        def flips() -> None:
            fakes.ax.attrs[(box, "AXValue")] = on
            if refused:
                _several(fakes, lambda *_args: _FAILURE)

        _while_the_lookup_is_at(fakes, box, flips)
        fakes.ax.calls.clear()
        with structured._collecting(None, structured.Leave(lambda: True)) as call:
            result = DRIVER.click(_APP, rec, _LEFT)
        assert (rec.on, result.ok, call.refusal) == (False, False, structured.OTHER_CONTROL)
        assert fakes.calls_named(fakes.ax, "AXUIElementPerformAction") == []
        asked = _asked(fakes, box)
        assert any("AXValue" in names for names in asked[asked.index(("settable",)) + 1 :])

    def test_a_control_that_is_disabled_by_now_is_not_pressed(self, fakes: _Fakes) -> None:
        button, off = _one(fakes, role="AXButton", title="Save", actions=["AXPress"]), False
        rec = _record("AXButton")
        disabled = {(button, "AXEnabled"): fakes.new_bool(off)}
        _while_the_lookup_is_at(fakes, button, lambda: fakes.ax.attrs.update(disabled))
        fakes.ax.calls.clear()
        result = DRIVER.click(_APP, rec, _LEFT)
        assert rec.enabled and not result.ok and "disabled" in result.text
        assert fakes.calls_named(fakes.ax, "AXUIElementPerformAction") == []
        assert ("AXEnabled",) in _asked(fakes, button)

    def test_it_is_gone_before_the_walk_lets_go_of_the_element(self, fakes: _Fakes) -> None:
        handles = [fakes.new_element() for _ in range(5)]
        buttons = [{"handle": one, "role": "AXButton", "title": "b"} for one in handles]
        _stage_window(fakes, children=buttons)
        real, left = fakes.cf.CFRelease._fn, []

        def release(ref: Any) -> None:
            if (getattr(ref, "value", None) or ref) in handles:
                left.append(macos_ffi._ASKED.get())
            return real(ref)

        fakes.cf.CFRelease._fn = release
        snapshot_macos.build_snapshot(_APP, _req())
        assert len(left) >= len(handles) and set(left) == {None}

    @pytest.mark.parametrize("fails", ["_first_text", "_title"])
    def test_none_is_left_when_a_visit_breaks_off(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, fails: str
    ) -> None:
        button = _one(fakes, role="AXButton", title="Save")
        rec, before = _record("AXButton"), _live(fakes)

        def breaks(*_args: Any, **_kwargs: Any) -> Any:
            assert macos_ffi._ASKED.get() is not None, "the answer is there during the visit"
            raise RuntimeError("broke off")

        monkeypatch.setattr(snapshot_macos, fails, breaks)
        for act in (
            lambda: snapshot_macos.build_snapshot(_APP, _req()),
            lambda: snapshot_macos.read_again(button, rec),
        ):
            with pytest.raises(RuntimeError, match="broke off"):
                act()
            assert macos_ffi._ASKED.get() is None
        assert _live(fakes) == before

    def test_the_element_is_held_as_long_as_its_answer(self, fakes: _Fakes) -> None:
        """macOS gives the address of a freed element to the next one."""
        element, batch = fakes.new_element(), macos_ffi.AttributeBatch()
        before = fakes.heap.live.count(element)
        batch.ask(element, _WHO)
        assert fakes.heap.live.count(element) == before + 1
        batch.drop()
        batch.drop()
        assert fakes.heap.live.count(element) == before
        batch.close()
