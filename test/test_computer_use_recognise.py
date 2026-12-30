"""The element a model was shown is found in the window as it is now, or nothing is done.

``recognise`` decides, and every element action goes through it. What these tests pin:

* rows added or removed elsewhere, an index that moved and a page that loaded more: the
  action runs on the element, at the index it has now, and the reply says so;
* never the wrong one: buttons of one name that changed places, a list that was sorted
  anew, a page drawn again with other content under the same words, a row whose text is
  another one now. Each of these is refused with nothing sent;
* a time or a percentage that runs on beside a control does not make it another one, while
  a sorted column of numbers does.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _dispatch, _enable

from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import policy, recognise
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    TOOL_CLICK,
    TOOL_GET_STATE,
    TOOL_TYPE_TEXT,
    TRAIT_SELECTED,
    ElementRec,
)
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FakeComputerUseBackend, FakeNode


def _records(*names: str) -> "tuple[ElementRec, ...]":
    """One record a name: ``[Delete]`` is a button, ``[]`` one with no name, the rest text."""
    return tuple(
        (
            ElementRec(index=at, role="AXButton", title=name[1:-1], actions=("AXPress",))
            if name.startswith("[")
            else ElementRec(index=at, role="AXStaticText", value=name)
        )
        for at, name in enumerate(names)
    )


def _found(
    shown: "tuple[str, ...]", at: int, now: "tuple[str, ...]", passed: float = 0.0
) -> "int | None":
    before = _records(*shown)
    found = recognise.element(before, before[at], _records(*now), passed)
    return None if found is None else found.index


_FORM = ("Name", "[Edit]", "Address", "[Save]", "Help")
#: Three rows, each a name with its button.
_ROWS = ("People", "Ann", "[Delete]", "Ben", "[Delete]", "Cyd", "[Delete]", "3 people")


@pytest.mark.parametrize(
    ("now", "where"),
    [
        pytest.param(_FORM, 3, id="nothing-changed"),
        pytest.param(("Saved", *_FORM), 4, id="a-line-above"),
    ],
)
def test_the_only_one_of_its_kind_is_found_wherever_it_is(
    now: "tuple[str, ...]", where: int
) -> None:
    assert _found(_FORM, 3, now) == where


def test_what_comes_and_goes_past_two_texts_changes_nothing() -> None:
    shown = ("Name", "[Edit]", "Street", "City", "[Save]", "Help", "Terms")
    now = ("Name", "Street", "City", "[Save]", "Help", "Terms", "More", "[Undo]")
    assert _found(shown, 4, now) == 3


def test_a_button_beside_another_selected_row_acts_on_another_row() -> None:
    ann, ben = ElementRec(0, "ListItem", title="Ann"), ElementRec(1, "ListItem", title="Ben")
    delete = ElementRec(2, "Button", title="Delete", actions=("press",))
    chosen = (replace(ann, traits=(TRAIT_SELECTED,)), ben, delete)
    assert recognise.element(chosen, delete, chosen) == delete
    now = (ann, replace(ben, traits=(TRAIT_SELECTED,)), delete)
    assert recognise.element(chosen, delete, now) is None


def test_a_selected_row_is_known_by_its_cells() -> None:
    def table(chosen: int) -> "tuple[ElementRec, ...]":
        rows = []
        for at, name in enumerate(("Ann", "Ben")):
            traits = (TRAIT_SELECTED,) if at == chosen else ()
            rows += [ElementRec(at * 2, "AXRow", traits=traits)]
            rows += [ElementRec(at * 2 + 1, "AXStaticText", value=name)]
        return (*rows, ElementRec(4, "AXButton", title="Delete", actions=("AXPress",)))

    assert recognise.element(table(0), table(0)[4], table(0)) is not None
    assert recognise.element(table(0), table(0)[4], table(1)) is None


def test_a_box_that_was_ticked_meanwhile_is_another_one() -> None:
    box = ElementRec(1, "AXCheckBox", title="Mail", on=False, actions=("AXPress",))
    shown = (ElementRec(0, "AXStaticText", value="Settings"), box)
    assert recognise.element(shown, box, shown) == box
    assert recognise.element(shown, box, (shown[0], replace(box, on=True))) is None


def test_two_texts_cleaned_to_the_same_words_are_told_apart() -> None:
    revoke = ElementRec(1, "AXButton", title="Revoke", actions=("AXPress",))
    key = ElementRec(0, "AXStaticText", value="[REDACTED]", identity=("", "one"))
    shown = (key, revoke)
    assert recognise.element(shown, revoke, shown) == revoke
    assert recognise.element(shown, revoke, (replace(key, identity=("", "two")), revoke)) is None


def test_a_text_with_a_title_is_known_by_what_it_says_too() -> None:
    cancel = ElementRec(1, "AXButton", title="Cancel", actions=("AXPress",))
    order = ElementRec(0, "AXStaticText", title="Order number", value="1201")
    assert recognise.element((order, cancel), cancel, (order, cancel)) == cancel
    now = (replace(order, value="1377"), cancel)
    assert recognise.element((order, cancel), cancel, now) is None


@pytest.mark.parametrize(
    "now",
    [
        pytest.param(("Name", "[Edit]", "Address", "[Send]", "Help"), id="another-name"),
        pytest.param(("Name", "[Edit]", "Address", "Help"), id="gone"),
        pytest.param(("Title", "[Edit]", "Body", "[Save]", "Tips"), id="other-content-same-words"),
        pytest.param(("New", "Title", "[Edit]", "Body", "[Save]", "Tips"), id="and-moved"),
        pytest.param(("Name", "[Edit]", "[Save]", "[Save]", "Help"), id="a-second-one"),
        pytest.param(("[Save]", "Name", "[Edit]", "Address", "Help"), id="between-others-now"),
    ],
)
def test_what_cannot_be_told_is_not_found(now: "tuple[str, ...]") -> None:
    assert _found(_FORM, 3, now) is None


def test_the_button_of_another_row_is_not_the_one() -> None:
    """One result is left on the page, and it is another person's."""
    shown = ("Search", "Results", "Ann", "[Delete]", "Next page")
    assert _found(shown, 3, ("Search", "Results", "Ben", "[Delete]", "Next page")) is None


def test_a_button_only_the_selected_row_has_is_another_one_in_another_row() -> None:
    """Both names are still there, and the one Delete acts on the other person now."""
    shown = ("People", "Ann", "[Delete]", "Ben", "2 people")
    assert _found(shown, 2, ("People", "Ann", "Ben", "[Delete]", "2 people")) is None


def test_a_button_of_a_row_that_came_and_was_selected_is_another_one() -> None:
    assert _found(("Ann", "[Delete]", "End"), 1, ("Ann", "Ben", "[Delete]", "End")) is None


def test_a_caption_beside_it_does_not_say_whose_it_is() -> None:
    shown = ("Order 1201", "Actions", "[Cancel]", "Help")
    assert _found(shown, 2, ("Order 1377", "Actions", "[Cancel]", "Help")) is None
    assert _found(shown, 2, ("Order 1377", "Paid", "Actions", "[Cancel]", "Help")) is None
    assert _found(shown, 2, ("Shop", *shown)) == 3


def test_the_like_row_that_a_list_was_scrolled_to_is_another_one() -> None:
    row = ElementRec(index=0, role="ListItem", title="Untitled", walk_place=(4,))
    scrolled = replace(row, walk_place=(5,))
    assert recognise.element((row,), row, (row,)) == row
    assert recognise.element((row,), row, (scrolled,)) is None


def test_the_buttons_around_it_do_not_say_whose_it_is() -> None:
    """The same buttons, in the same order, under another contact."""
    shown = ("Contacts", "Ann", "[Edit]", "[Delete]", "[Close]")
    assert _found(shown, 3, ("Contacts", "Ben", "[Edit]", "[Delete]", "[Close]")) is None
    now = ("Contacts", "Status", "Ben", "[Edit]", "[Delete]", "[Close]")
    assert _found(shown, 3, now) is None
    assert _found(shown, 3, ("Status", *shown)) == 4


@pytest.mark.parametrize("at", [2, 4, 6])
def test_every_row_of_a_list_keeps_its_button(at: int) -> None:
    assert _found(_ROWS, at, _ROWS) == at


@pytest.mark.parametrize("at", [2, 4, 6])
def test_a_list_sorted_anew_never_gives_another_rows_button(at: int) -> None:
    now = ("People", "Cyd", "[Delete]", "Ben", "[Delete]", "Ann", "[Delete]", "3 people")
    found = _found(_ROWS, at, now)
    assert found is None or now[found - 1] == _ROWS[at - 1]


@pytest.mark.parametrize("at", [4, 6])
def test_a_row_more_above_moves_the_button_with_its_row(at: int) -> None:
    assert _found(_ROWS, at, ("People", "Abe", "[Delete]", *_ROWS[1:])) == at + 2


def test_a_count_that_changed_beside_the_row_costs_a_read() -> None:
    """It reads like an order number that changed, so it is not told from one."""
    now = ("People", "Abe", "[Delete]", *_ROWS[1:-1], "4 people")
    assert _found(_ROWS, 6, now) is None


def test_a_row_that_came_or_went_right_beside_costs_a_read() -> None:
    """ "Ann, Actions" with "Ben" put between them reads the same as a row put above Ann."""
    assert _found(_ROWS, 2, ("People", "Abe", "[Delete]", *_ROWS[1:])) is None
    shown = ("Team", "Ann", "Actions", "[Delete]", "End")
    assert _found(shown, 3, ("Team", "Ann", "Ben", "Actions", "[Delete]", "End")) is None


def test_a_row_less_above_moves_the_button_with_its_row() -> None:
    assert _found(_ROWS, 6, ("People", *_ROWS[3:])) == 4


def test_two_buttons_of_one_name_that_changed_places_are_not_taken_for_each_other() -> None:
    shown = ("From", "[OK]", "To", "[OK]")
    assert _found(shown, 1, ("To", "[OK]", "From", "[OK]")) is None


def test_buttons_that_every_row_has_are_no_landmarks() -> None:
    """The nearest name beside each Delete is an Edit, and every row has one."""
    shown = ("Ann", "[Edit]", "[Delete]", "Ben", "[Edit]", "[Delete]", "Cyd", "[Edit]", "[Delete]")
    now = ("Cyd", "[Edit]", "[Delete]", "Ben", "[Edit]", "[Delete]", "Ann", "[Edit]", "[Delete]")
    assert _found(shown, 2, now) is None
    assert _found(shown, 2, shown) == 2


def test_nameless_buttons_stand_where_they_stood_or_not_at_all() -> None:
    assert _found(("[]", "[]", "[]"), 1, ("[]", "[]", "[]")) == 1
    assert _found(("[]", "[]", "[]"), 1, ("[]", "[]")) is None


@pytest.mark.parametrize(
    ("shown", "now"),
    [
        (("Song", "0:31", "[Pause]"), ("Song", "1:35", "[Pause]")),
        (("Song", "-2:49", "[Pause]"), ("Song", "-1:45", "[Pause]")),
        (("a", "45%", "[Cancel]"), ("a", "61%", "[Cancel]")),
    ],
    ids=["a-time", "the-time-left", "a-percentage"],
)  # fmt: skip
def test_a_number_that_runs_on_beside_it_is_no_other_place(
    shown: "tuple[str, ...]", now: "tuple[str, ...]"
) -> None:
    bar = ElementRec(index=9, role="AXSlider", title="Position")
    before = (*_records(*shown), bar)
    found = recognise.element(before, before[2], (*_records(*now), bar), 64.6)
    assert found is not None and found.index == 2
    far = (*_records("a", "b", "c", "d", "e")[1:], bar)
    before, after = (*_records(*shown), *far), (*_records(*now), *far)
    assert recognise.element(before, before[2], after, 64.6) is None


@pytest.mark.parametrize(
    ("then", "now"), [("Order 1201", "Order 1377"), ("1201", "1377"), ("10:30", "10:50")]
)
def test_any_other_number_beside_it_makes_it_another_one(then: str, now: str) -> None:
    """One order, or one free hour, is shown, and then the next one in its place."""
    assert _found(("Shop", then, "[Cancel]"), 2, ("Shop", now, "[Cancel]"), passed=20.0) is None


def _placed(*boxes: "tuple[str, float, float, float, float]") -> "tuple[ElementRec, ...]":
    window = ElementRec(index=0, role="AXWindow", title="w", frame=(0, 0, 500, 500))
    return (
        window,
        *(
            ElementRec(at, "AXButton", title=name, frame=(x, y, w, h), actions=("AXPress",))
            for at, (name, x, y, w, h) in enumerate(boxes, 1)
        ),
    )


def test_a_point_goes_with_the_control_under_it() -> None:
    shown, now = _placed(("Save", 10, 10, 50, 20)), _placed(("Save", 10, 90, 50, 20))
    assert recognise.point(shown, now, (20, 15))[1] == (20, 95)


def test_a_larger_control_that_opened_over_the_point_is_not_pressed() -> None:
    shown = _placed(("Save", 10, 10, 50, 20))
    now = _placed(("Save", 10, 10, 50, 20), ("Delete all", 0, 0, 200, 200))
    assert recognise.point(shown, now, (20, 15))[1] is None


def test_a_control_that_slid_away_from_the_point_was_what_was_meant() -> None:
    shown = _placed(("Save", 10, 10, 50, 20), ("Menu", 0, 0, 200, 200))
    now = _placed(("Save", 10, 10, 50, 20), ("Menu", 300, 0, 200, 200))
    assert recognise.point(shown, now, (20, 15))[1] is None


def test_a_point_on_two_controls_goes_nowhere_when_one_moved() -> None:
    """Which of them was on top, and so was meant, the walk does not say."""
    shown = _placed(("Save", 10, 10, 50, 20), ("Menu", 0, 0, 200, 200))
    now = _placed(("Save", 10, 300, 50, 20), ("Menu", 0, 0, 200, 200))
    assert recognise.point(shown, now, (20, 15))[1] is None
    assert recognise.point(shown, shown, (20, 15))[1] == (20, 15)


def test_a_point_on_nothing_holds_only_while_nothing_is_there() -> None:
    bare, one = _placed()[1:], _placed(("Buy", 10, 10, 50, 20))[1:]
    assert recognise.point(bare, bare, (20, 15)) == (None, (20, 15))
    assert recognise.point(bare, one, (20, 15)) == (None, None)


def test_percentages_that_changed_places_are_other_rows() -> None:
    bar = ElementRec(index=9, role="AXSlider", title="Position")
    before = (*_records("10%", "[Remove]", "20%", "[Remove]"), bar)
    now = (*_records("20%", "[Remove]", "10%", "[Remove]"), bar)
    assert recognise.element(before, before[1], now) is None
    assert _found(("Sale", "10%", "[Remove]"), 2, ("Sale", "20%", "[Remove]")) is None


def test_numbers_that_only_changed_places_are_other_rows() -> None:
    shown = ("Orders", "1201", "[Cancel]", "1202", "[Cancel]")
    assert _found(shown, 2, ("Orders", "1202", "[Cancel]", "1201", "[Cancel]")) is None


def test_a_number_beside_one_that_moved_has_to_be_the_same() -> None:
    shown = ("Orders", "1201", "[Cancel]", "Total")
    assert _found(shown, 2, ("Paid", "Orders", "1377", "[Cancel]", "Total")) is None


def test_a_line_of_text_is_known_by_its_words() -> None:
    """A row that is text alone, clicked by its index, in a list sorted anew."""
    found = recognise.element(
        _records("Ann", "Ben"), _records("Ann", "Ben")[0], _records("Ben", "Ann")
    )
    assert found is None or found.value == "Ann"


# ── through the dispatcher ──


def _tree(*names: str) -> FakeNode:
    return FakeNode(
        role="AXWindow",
        title="People",
        children=tuple(
            (
                FakeNode(role="AXButton", title=name[1:-1], actions=("AXPress",))
                if name.startswith("[")
                else FakeNode(role="AXStaticText", value=name)
            )
            for name in names
        ),
    )


@pytest.fixture(name="files")
def files_fixture(keystone: Path, fake_backend: FakeComputerUseBackend) -> FakeComputerUseBackend:
    _enable(keystone)
    return fake_backend


def _show(fake: FakeComputerUseBackend, *names: str, **args: object) -> None:
    fake.stage_tree(FAKE_FILES_APP.key, _tree(*names))
    out = _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, screenshot=False, **args)
    assert not out.startswith(ERROR_PREFIX), out


def _clicked(fake: FakeComputerUseBackend) -> list[object]:
    return [kwargs["index"] for name, kwargs in fake.calls if name == "click"]


def test_the_action_runs_where_the_element_is_now_and_says_so(
    files: FakeComputerUseBackend,
) -> None:
    _show(files, *_FORM)
    files.stage_tree(FAKE_FILES_APP.key, _tree("Saved", *_FORM))
    out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=4)
    assert not out.startswith(ERROR_PREFIX), out
    assert "element 4 is element 5 now" in out.splitlines()[0]
    assert _clicked(files) == [5]


def test_an_action_on_an_element_that_did_not_move_says_nothing_of_it(
    files: FakeComputerUseBackend,
) -> None:
    _show(files, *_FORM)
    out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=4)
    assert " now" not in out.splitlines()[0]


def test_an_element_the_reply_had_no_room_for_still_tells_two_apart(
    files: FakeComputerUseBackend,
) -> None:
    """Every row of the walk counts, also those the reply left out."""
    _show(files, *_ROWS)
    index = cu_index.get_shared_index()
    snap = index.get(FAKE_FILES_APP.window_key, session_key=_SESSION)
    assert snap is not None
    index.keep_shown(snap, frozenset({0, 3}), session_key=_SESSION)
    files.stage_tree(FAKE_FILES_APP.key, _tree("People", *_ROWS[3:-1], *_ROWS[1:3], "3 people"))
    out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=3)
    assert out.startswith(ERROR_PREFIX) or _clicked(files) == [7]


def test_a_field_that_became_a_password_field_takes_no_text(
    files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The element is judged as it is now, by role, subrole and secrecy."""
    _show(files, *_FORM)
    secure = FakeNode(role="AXButton", subrole="AXSecureTextField", title="Save")
    tree = _tree(*_FORM)
    files.stage_tree(
        FAKE_FILES_APP.key,
        FakeNode(
            role="AXWindow", title="People", children=(*tree.children[:3], secure, tree.children[4])
        ),
    )
    out = _dispatch(TOOL_TYPE_TEXT, app=FAKE_FILES_APP.name, element_index=4, text="x")
    assert out.startswith(ERROR_PREFIX), out
    assert [name for name, _ in files.calls if name == "type_text"] == []


def test_a_window_that_may_not_be_driven_is_not_read_again(
    files: FakeComputerUseBackend, keystone: Path
) -> None:
    """A permission or security window, say: the target policy comes before the walk."""
    _show(files, *_FORM)
    _enable(keystone, extra_denied_apps=[FAKE_FILES_APP.window_title])
    before = len(files.calls)
    out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=4)
    assert out.startswith(ERROR_PREFIX), out
    assert [name for name, _ in files.calls[before:]] == ["resolve_app"]
    assert policy.check_app(FAKE_FILES_APP, policy.PolicyConfig()) is None


@pytest.mark.parametrize("cut", [False, True])
def test_a_point_on_nothing_in_a_cut_tree_is_not_carried(cut: bool) -> None:
    """Past the end of a cut tree a point on nothing can be on a control that was not read."""
    from kiro_crew.computer_use import service
    from kiro_crew.computer_use.types import (
        CLICK_METHOD_APP_POST,
        ClickRequest,
        ComputerUseError,
        Snapshot,
    )

    shown = Snapshot(app=FAKE_FILES_APP, elements=(), window_bounds=(0, 0, 500, 500), truncated=cut)
    now = replace(shown, window_bounds=(40, 0, 500, 500))
    svc = service.ComputerUseService(backend=FakeComputerUseBackend())
    click = ClickRequest(method=CLICK_METHOD_APP_POST, point=(20.0, 15.0))
    if not cut:
        with pytest.raises(ComputerUseError) as other:
            svc.aim(FAKE_FILES_APP, shown, click, now, session_key=_SESSION)
        assert "moved or changed size" not in str(other.value), "only the frame check is left"
        return
    with pytest.raises(ComputerUseError) as refused:
        svc.aim(FAKE_FILES_APP, shown, click, now, session_key=_SESSION)
    assert "moved or changed size" in str(refused.value)
