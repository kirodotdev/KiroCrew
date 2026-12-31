"""A further window on another Space is reached by its id, though its app hands it out nowhere."""

from __future__ import annotations

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _req,
    fakes_fixture,
)
from test_computer_use_ffi import _H_ELEMENT, _addr, _FakeFn, _Fakes
from test_computer_use_macos_window_key import _stage_windows, _walked
from test_computer_use_other_space_macos import (  # noqa: F401 -- the fixtures are requested by name
    _HERE,
    _PID,
    _THERE,
    _THERE_TOO,
    _parked_app,
    _win,
    desk,
    parked,
)

from kiro_crew.computer_use import (
    apps_macos,
    macos_ffi,
    macos_ffi_ax,
    other_space_macos,
    snapshot_macos,
    window_name_macos,
)
from kiro_crew.computer_use.types import ComputerUseError
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.ids import UNALLOCATABLE_PID

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


class _App:
    """An app that has one window here, which it hands out, and one there, which it does not."""

    def __init__(self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch) -> None:
        self.here, self.there, self.alert = _stage_windows(
            fakes, [("Budget", _HERE, True), ("Plan", _THERE, False), ("", _THERE_TOO, False)]
        )
        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array([self.here])
        fakes.ax.attrs[(_H_ELEMENT, "AXFocusedWindow")] = self.here
        self.fakes, self.pid, self.tokens = fakes, _PID, []
        #: What the app has under each number.
        self.elements = {7: self.here, 42: self.there}
        fakes.ax._AXUIElementCreateWithRemoteToken = _FakeFn(self._make)
        monkeypatch.setattr(
            macos_ffi, "ax_pid", lambda one: self.pid if fakes.ax._id(one) == self.there else _PID
        )
        #: So that a slow machine does not end a look.
        self.clock = ManualClock()
        self.clock.install(monkeypatch, macos_ffi_ax)
        macos_ffi.reset_frameworks()

    def _make(self, data):
        raw = self.fakes.cf._data_buffers[_addr(data)]
        assert (raw[:4], raw[4:12], len(raw)) == (_PID.to_bytes(4, "little"), b"\0\0\0\0ococ", 20)
        self.tokens.append(int.from_bytes(raw[12:], "little"))
        element = self.elements.get(self.tokens[-1])
        if element is None:
            return None
        self.fakes.cf._retain(element)
        return element


@pytest.fixture
def app(fakes: _Fakes, parked, monkeypatch: pytest.MonkeyPatch) -> _App:  # noqa: F811
    parked.shown = [_win(_HERE, "Budget")]
    # At once and without its deadline, which a slow machine can miss.
    monkeypatch.setattr(
        apps_macos, "ask_at_once", lambda apps, ask: {one.pid: ask(one) for one in apps}
    )
    return _App(fakes, monkeypatch)


def _named() -> "dict[int, bool]":
    listed = window_name_macos.with_windows(apps_macos.list_apps())
    assert [a.more_away for a in listed if not a.named] == [0]
    return {a.window_id: a.other_space for a in listed if a.named}


class TestReached:
    def test_it_is_named_resolved_and_read(self, app):
        assert _named() == {_HERE: False, _THERE: True}
        target = apps_macos.resolve_app(f"Slides#{_THERE}")
        assert (target.window_id, target.window_title) == (_THERE, "Plan")
        assert _walked(snapshot_macos.build_snapshot(target, _req())) == ["in Plan"]

    def test_an_app_that_hands_out_no_window_there_is_reached_by_its_own_name(
        self, app, parked  # noqa: F811
    ):
        parked.shown = [_win(_HERE, "Inbox", pid=99)]
        app.fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = app.fakes.new_array([])
        app.fakes.ax.attrs.pop((_H_ELEMENT, "AXFocusedWindow"))
        assert apps_macos.resolve_app("Slides").window_id == _THERE

    def test_one_whose_title_only_accessibility_has_is_reached(
        self, app, parked, monkeypatch  # noqa: F811
    ):
        parked.hidden = [_win(_THERE, "")]
        monkeypatch.setattr(macos_ffi, "preflight_screen_capture", lambda: True)
        assert _named() == {}, "it is mostly a helper, so the list does not look for it"
        assert app.tokens == []
        assert apps_macos.resolve_app(f"Slides#{_THERE}").window_title == "Plan"
        monkeypatch.setattr(macos_ffi, "preflight_screen_capture", lambda: False)
        parked.shown = [_win(_HERE, "")]
        assert _named() == {_HERE: False, _THERE: True}, "nobody has a title in the window list"

    def test_a_call_looks_only_for_the_window_it_names(self, app, parked):  # noqa: F811
        parked.hidden.append(_win(_THERE_TOO, "Notes"))
        parked.elsewhere.add(_THERE_TOO)
        assert apps_macos.resolve_app(f"Slides#{_THERE}").window_id == _THERE
        assert max(app.tokens) == 42, "the other one is not there, and would take all numbers"

    def test_every_element_is_given_back(self, app):
        heap = app.fakes.heap

        def held() -> "list[int]":
            return [heap.created.count(n) - heap.released.count(n) for n in (app.here, app.there)]

        before = held()
        for _ in range(3):
            with macos_ffi.ax_application(_PID) as element:
                with other_space_macos.by_attribute(element, [_THERE]) as (_window, found):
                    assert found == _THERE
        assert held() == before

    def test_its_title_is_judged_like_any_other(self, app):
        app.fakes.ax.attrs[(app.there, "AXTitle")] = app.fakes.new_string("Kiro Crew")
        assert _named() == {}
        with pytest.raises(ComputerUseError, match="has no window #"):
            apps_macos.resolve_app(f"Slides#{_THERE}")

    @pytest.mark.parametrize("beside", ["Plan", "Kiro Crew"])
    def test_an_alert_there_is_part_of_a_refused_window_that_only_a_look_finds(
        self, app, parked, monkeypatch, beside  # noqa: F811
    ):
        """The window list has another title for it, and the app hands out neither."""
        parked.hidden.append(_win(_THERE_TOO, ""))
        parked.elsewhere.add(_THERE_TOO)
        app.fakes.ax.attrs[(app.there, "AXTitle")] = app.fakes.new_string(beside)
        app.elements[50] = app.alert
        allowed = beside == "Plan"
        if not allowed:  # and the window list has caught up since it was listed
            monkeypatch.setattr(
                macos_ffi, "window_identity", lambda i: _win(i, "Kiro Crew" * (i == _THERE))
            )
        assert other_space_macos.target_may_be_driven(_THERE_TOO, _PID) is allowed

    def test_an_alert_that_is_the_only_window_there_is_reached(
        self, app, parked, monkeypatch  # noqa: F811
    ):
        """Without titles in the window list it is not its own unread sibling."""
        monkeypatch.setattr(macos_ffi, "preflight_screen_capture", lambda: False)
        parked.shown, parked.hidden = [_win(_HERE, "", pid=99)], [_win(_THERE_TOO, "")]
        parked.elsewhere = {_THERE_TOO}
        app.elements[50] = app.alert
        app.fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = app.fakes.new_array([])
        app.fakes.ax.attrs.pop((_H_ELEMENT, "AXFocusedWindow"))
        assert apps_macos.resolve_app("Slides").window_id == _THERE_TOO

    def test_a_panel_without_a_title_does_not_stand_for_the_document(
        self, app, parked  # noqa: F811
    ):
        """The app counts the panel first, and hands out neither."""
        parked.shown = [_win(_HERE, "Inbox", pid=99)]
        parked.hidden.append(_win(_THERE_TOO, ""))
        parked.elsewhere.add(_THERE_TOO)
        app.elements[5] = app.alert
        app.fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = app.fakes.new_array([])
        app.fakes.ax.attrs.pop((_H_ELEMENT, "AXFocusedWindow"))
        assert apps_macos.resolve_app("Slides").window_id == _THERE

    @pytest.mark.parametrize("title", ["Kiro Crew", "Ki\u2026ew"], ids=["refused", "shortened"])
    def test_one_whose_title_changed_since_it_was_listed_is_no_more_than_a_closed_one(
        self, app, monkeypatch, title
    ):
        monkeypatch.setattr(macos_ffi, "window_identity", lambda i: _win(i, title))
        app.elements.pop(42)
        with pytest.raises(ComputerUseError, match="has no window #"):
            apps_macos.resolve_app(f"Slides#{_THERE}")
        assert _named() == {}

    def test_nor_one_beside_a_window_whose_whole_title_nobody_gives(
        self, app, parked  # noqa: F811
    ):
        parked.hidden = [_win(_THERE, "Ki\u2026ew"), _win(_THERE_TOO, "")]
        parked.elsewhere.add(_THERE_TOO)
        app.fakes.ax.attrs[(app.there, "AXTitle")] = app.fakes.new_string("")
        app.elements[50] = app.alert
        assert other_space_macos.target_may_be_driven(_THERE_TOO, _PID) is None

    def test_one_with_a_refused_title_in_the_window_list_is_not_looked_for(
        self, app, parked  # noqa: F811
    ):
        """An action can have changed the document since the window was looked up."""
        target = apps_macos.resolve_app(f"Slides#{_THERE}")
        assert other_space_macos.target_may_be_driven(_THERE, _PID) is True
        parked.hidden = [_win(_THERE, "Kiro Crew")]
        app.tokens.clear()
        with pytest.raises(ComputerUseError, match="is open on another desktop"):
            snapshot_macos.build_snapshot(target, _req())
        assert other_space_macos.target_may_be_driven(_THERE, _PID) is False, "so no picture"
        assert app.tokens == []


class TestNothingElse:
    @pytest.mark.parametrize("why", ["no symbol", "another process", "a control in it", "too late"])
    def test_what_is_not_that_window_leaves_all_as_it_was(self, app, monkeypatch, why):
        if why == "no symbol":
            del app.fakes.ax._AXUIElementCreateWithRemoteToken
        elif why == "another process":
            app.pid = UNALLOCATABLE_PID
        elif why == "a control in it":
            app.fakes.ax.attrs[(app.there, "AXRole")] = app.fakes.new_string("AXButton")
        else:
            monkeypatch.setattr(macos_ffi_ax, "_TOKEN_SECS", 0.0)
        with pytest.raises(ComputerUseError, match="is on another desktop"):
            apps_macos.resolve_app(f"Slides#{_THERE}")
        with pytest.raises(ComputerUseError, match="is open on another desktop"):
            snapshot_macos.build_snapshot(_parked_app(), _req())

    def test_only_a_window_that_macos_says_is_there_is_looked_for(self, app, parked):  # noqa: F811
        parked.hidden.append(_win(_THERE_TOO))
        app.elements[43] = app.here
        with macos_ffi.ax_application(_PID) as element:
            with other_space_macos.by_attribute(element, [_THERE_TOO]) as (window, _found):
                assert window is None
        assert app.tokens == []

    def test_a_window_the_app_hands_out_costs_no_look(self, app):
        app.fakes.ax.attrs[(_H_ELEMENT, "AXMainWindow")] = app.there
        assert _named() == {_HERE: False, _THERE: True}
        assert app.tokens == []

    def test_the_look_ends_with_the_window_and_with_its_time(self, app):
        assert set(macos_ffi.ax_windows_by_id(_PID, [_THERE])) == {_THERE}
        assert app.tokens[-1] == 42
        app.elements.clear()
        make = app._make

        def slow(data):
            app.clock.advance(0.05)
            return make(data)

        app.tokens.clear()
        app.fakes.ax._AXUIElementCreateWithRemoteToken = _FakeFn(slow)
        assert macos_ffi.ax_windows_by_id(_PID, [_THERE]) == {}
        assert len(app.tokens) == 2

    def test_a_window_that_closed_after_the_read_is_not_said_to_be_elsewhere(
        self, app, parked  # noqa: F811
    ):
        parked.hidden, parked.elsewhere = [], set()
        app.elements.pop(42)
        with pytest.raises(ComputerUseError, match="it may be closing") as gone:
            snapshot_macos.build_snapshot(_parked_app(), _req())
        assert "is open on another desktop" not in str(gone.value)
