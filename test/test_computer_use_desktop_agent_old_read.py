"""A reading that turned too old while a desktop agent's call waited for the person.

The age is asked before the wait, and the wait does not use it up. A number is held to its
fingerprint. A point is looked at again where it is bound to its reading, a Mac and Windows, and
wherever they can have changed what is there.
"""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from itertools import product
from types import SimpleNamespace
from typing import Any, Callable

import pytest
from computer_use_api_helpers import home_fixture  # noqa: F401 -- requested by name
from computer_use_desktop_agent_helpers import (  # noqa: F401 -- fixtures are requested by name
    DESK,
    FILES,
    ON_NO_CONTROL,
    ON_SAVE,
    PRESS,
    Idle,
    Person,
    _as_a_mac,
    _calls,
    _get_state,
    _read_and_run,
    _shows,
    clock_fixture,
    fake_fixture,
    held_fixture,
    idle_fixture,
    keystone_fixture,
    person_fixture,
)

from kiro_crew.computer_use import card_control, commit_rule
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools
from kiro_crew.computer_use.desktop_agent.hold import CG_EVENT_KEY_DOWN, POINT_OLD, Hold
from kiro_crew.computer_use.types import DriverResult
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FAKE_WINDOW_BOUNDS, FakeNode


def _runs_out_in_the_wait(
    held: Hold, idle: Idle, monkeypatch: pytest.MonkeyPatch, meanwhile: "Callable[[], Any]"
) -> None:
    """The person types on in the app, and as they stop the last reading is 120 s old."""
    index, passes = cu_service.get_shared_service().index, held._wait
    read = index.held(FAKE_FILES_APP.window_key, session_key=DESK)
    idle.by_type[CG_EVENT_KEY_DOWN] = 0.1

    def long_wait(secs: float) -> None:
        passes(secs)
        idle.by_type[CG_EVENT_KEY_DOWN] = 60.0
        later = SimpleNamespace(monotonic=lambda: read.captured_at + 120.5)
        monkeypatch.setattr(cu_index, "time", later)
        meanwhile()

    held._wait = long_wait


#: What lets a call through: nobody has to be asked, a yes on a card, or Approve for me.
LET_THROUGH = ["nothing", "a card", "judged"]


def _let_through(by: str, tool: str, args: "dict[str, Any]") -> Any:
    """What the approval step hands on: a yes on a card, or a press that asked nobody."""
    read = cu_service.get_shared_service().index.held(FAKE_FILES_APP.window_key, session_key=DESK)
    if by == "judged":
        allowed = commit_rule.judged(DESK, tool, args)
        assert allowed is not None
        return allowed
    return card_control.in_window(read) if by == "a card" else None


@pytest.mark.parametrize("swept", [False, True])
@pytest.mark.parametrize("by", LET_THROUGH[:2])
@pytest.mark.parametrize("mac", [False, True], ids=["as on Linux", "as on a Mac"])
@pytest.mark.parametrize(
    ("tool", "args", "method"),
    [
        PRESS,
        (PRESS[0], {**FILES, **ON_SAVE}, "click"),
        (PRESS[0], {**FILES, **ON_SAVE, "click_method": "app_post"}, "click"),
        (
            "computer_drag",
            {**FILES, "from_x": 280, "from_y": 140, "to_x": 310, "to_y": 140}
            | {"click_method": "app_post"},
            "drag",
        ),
    ],
    ids=["number", "point", "posted", "drag"],
)
def test_a_reading_that_only_ran_out_during_the_wait_is_still_the_one(
    fake,
    held,
    idle: Idle,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    args: dict,
    method: str,
    mac: bool,
    by: str,
    swept: bool,
) -> None:
    """Nobody read the window again, so the call is still about what the agent and the person
    saw. A point is looked at again where it is bound to its reading, and of a drag that look
    tells too little."""
    from kiro_crew.computer_use import served_call

    if mac:
        _as_a_mac(fake, monkeypatch)
    _get_state(DESK)
    held.start_run(DESK)
    acts = getattr(fake, method)

    def as_a_driver(*args: Any, **kwargs: Any) -> DriverResult:
        served_call.check()
        served_call.check_over()
        return acts(*args, **kwargs)

    monkeypatch.setattr(fake, method, as_a_driver)
    index = cu_service.get_shared_service().index
    _runs_out_in_the_wait(held, idle, monkeypatch, index.sweep if swept else lambda: None)
    allowed = _let_through(by, tool, args)
    out = tools.dispatch_tool(tool, args, session_key=DESK, attested=True, allowed=allowed)
    if mac and method == "drag":
        assert _calls(fake, method) == [], out
        assert "is 120s old." in out and tools.REFUSAL_READ_AGAIN in out, out
        return
    assert len(_calls(fake, method)) == 1, out


@pytest.mark.parametrize(
    ("then", "by"),
    [
        *product(["another control", "the window moved", "no answer"], LET_THROUGH),
        *product(["old from the start"], LET_THROUGH),
        # A click where no control is asks, and so is never judged alone.
        *product(["no control"], LET_THROUGH[:2]),
    ],
)
def test_a_point_of_a_reading_that_ran_out_is_pressed_only_when_it_is_the_same_there(
    fake, held, idle: Idle, monkeypatch: pytest.MonkeyPatch, then: str, by: str
) -> None:
    """On a Mac and on Windows, where the picture that the point was chosen in is the reading."""
    _as_a_mac(fake, monkeypatch)
    _shows(fake, "Save")
    _get_state(DESK)
    held.start_run(DESK)
    svc = cu_service.get_shared_service()
    args = {**FILES, **(ON_NO_CONTROL if then == "no control" else ON_SAVE)}
    allowed = _let_through(by, PRESS[0], args)

    def meanwhile() -> None:
        if then == "another control":
            _shows(fake, "Delete")
        if then == "the window moved":
            reads, moved = fake.snapshot, (260.0, *FAKE_WINDOW_BOUNDS[1:])

            def elsewhere(*args: Any, **kwargs: Any) -> DriverResult:
                done = reads(*args, **kwargs)
                return replace(done, snapshot=replace(done.snapshot, window_bounds=moved))

            monkeypatch.setattr(fake, "snapshot", elsewhere)
            monkeypatch.setattr(fake, "window_bounds", lambda _app: moved)
        if then == "no answer":
            monkeypatch.setattr(svc, "look_again", lambda _app, _read: None)

    _runs_out_in_the_wait(held, idle, monkeypatch, meanwhile)
    if then == "old from the start":
        monkeypatch.setattr(svc.index, "_ttl", -1.0)
    out = tools.dispatch_tool(PRESS[0], args, session_key=DESK, attested=True, allowed=allowed)
    assert _calls(fake, "click") == [], out
    assert "s old." in out and tools.REFUSAL_READ_AGAIN in out, out


def test_a_reading_that_another_call_drops_after_the_look_is_not_used(
    fake, held, idle: Idle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As the end of the other call's turn does, or a press that closed the window."""
    _as_a_mac(fake, monkeypatch)
    _get_state(DESK)
    held.start_run(DESK)
    svc = cu_service.get_shared_service()
    looks = svc.look_again

    def looks_and_loses_it(app: Any, read: Any) -> Any:
        found = looks(app, read)
        svc.index.invalidate(FAKE_FILES_APP.window_key, session_key=DESK)
        return found

    monkeypatch.setattr(svc, "look_again", looks_and_loses_it)
    _runs_out_in_the_wait(held, idle, monkeypatch, lambda: None)
    out = tools.dispatch_tool(PRESS[0], {**FILES, **ON_SAVE}, session_key=DESK, attested=True)
    assert _calls(fake, "click") == [] and "no state for" in out, out


def _with_a_note(fake: Any, words: str, *, beside: bool) -> None:
    """The beds with their Save button in one group, and a note of *words*, there or in another."""
    note = FakeNode(role="AXTextField", title="Note", value=words, frame=(54.0, 60.0, 200.0, 20.0))
    beds = FakeNode(role="AXStaticText", value="Water the beds", frame=(120.0, 12.0, 90.0, 20.0))
    save = FakeNode(role="AXButton", title="Save", frame=(54.0, 12.0, 44.0, 24.0))
    parts = [(beds, save, note)] if beside else [(beds, save), (note,)]
    groups = tuple(FakeNode(role="AXGroup", children=part) for part in parts)
    whole = (0.0, 0.0, 900.0, 600.0)
    window = FakeNode(role="AXWindow", title="Garden", frame=whole, children=groups)
    fake.stage_tree(FAKE_FILES_APP.key, window)


@pytest.mark.parametrize("beside", [False, True], ids=["in another group", "beside the button"])
def test_what_the_person_typed_holds_back_only_what_it_stands_beside(
    fake, held, idle: Idle, monkeypatch: pytest.MonkeyPatch, beside: bool
) -> None:
    """That they used the window refuses nothing by itself. The words of a field can be all that
    tells one line of a list from the next, so beside the button they count."""
    _as_a_mac(fake, monkeypatch)
    _with_a_note(fake, "", beside=beside)
    _get_state(DESK)
    held.start_run(DESK)
    types = partial(_with_a_note, fake, "ten litres each", beside=beside)
    _runs_out_in_the_wait(held, idle, monkeypatch, types)
    out = tools.dispatch_tool(PRESS[0], {**FILES, **ON_SAVE}, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == (0 if beside else 1), out
    assert ("is 120s old." in out) == beside, out


@pytest.mark.parametrize("names", ["Ana Ben Old", "Ben Ana Old"], ids=["the same", "sorted"])
@pytest.mark.parametrize("tool", ["click", "drag"])
@pytest.mark.parametrize(
    "role, by, listed",
    [
        *product(("AXTextField", "AXCell"), ("title", "value"), (True,)),
        *product(("AXImage", "AXGroup"), ("title",), (True, False)),
        *(("AXTextField", "title", False), ("AXTextArea", "value", False)),
        ("AXWebArea", "title", False),
    ],
)
def test_a_point_is_for_the_entry_that_was_there(
    fake, held, person: Person, role: str, by: str, listed: bool, tool: str, names: str
) -> None:
    """They sorted the files of an app behind, and went back to their own. What a log shows, and
    what a page is called, goes on by itself."""

    def stand(names: str) -> None:
        files = [
            FakeNode(role=role, frame=(0.0, 40.0 + 30.0 * at, 300.0, 30.0), **{by: name})
            for at, name in enumerate(names.split())
        ]
        rows = tuple(FakeNode(role="AXRow", frame=one.frame, children=(one,)) for one in files)
        inside = (FakeNode(role="AXOutline", children=rows),) if listed else tuple(files)
        frame = (0.0, 0.0, 900.0, 600.0)
        window = FakeNode(role="AXWindow", title="Files", frame=frame, children=inside)
        fake.stage_tree(FAKE_FILES_APP.key, window)

    person.front = False
    stand("Ana Ben Old")
    _read_and_run(held)
    person.types()
    stand(names)
    at = {"x": 290, "y": 183}
    if tool == "drag":
        at = {"from_x": 290, "from_y": 183, "to_x": 290, "to_y": 243}
    args = {**FILES, **at, "click_method": "app_post"}
    out = tools.dispatch_tool(f"computer_{tool}", args, session_key=DESK, attested=True)
    sent = names == "Ana Ben Old" or role in ("AXTextArea", "AXWebArea")
    assert len(_calls(fake, tool)) == sent, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not sent, out
