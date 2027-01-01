"""On macOS an app that is open comes to the front when the agent asks for its window.

``AXRaise`` on a window orders it among the windows of its own app, and Calculator lists it
and answers -25205, so there was no way to give a person the app they asked for. What these
tests pin:

* ``computer_perform_action`` with ``AXRaise`` on a window makes the app the front one,
  whatever ``AXRaise`` answers, takes the window out of the Dock or out of hiding for good,
  and says so only once the app reads as in front;
* the tree that comes with it says where the window is by then, whoever has the keys;
* a launch of an app that is open still does not bring it forward, and says how to.
"""

# flake8: noqa: F811

from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)
from mcp_computer_helpers import (  # noqa: F401 -- fixtures, by name
    _dispatch,
    _enable,
    _get_state,
    fake_backend_fixture,
    home_fixture,
    keystone_fixture,
)
from test_computer_use_window_state_macos import (  # noqa: F401 -- fixtures, by name
    _Mac,
    element,
    mac,
)

from kiro_crew.computer_use import (
    apps_macos,
    front_macos,
    macos_driver,
    macos_ffi,
    macos_skylight,
    other_space_macos,
    render,
    served_call,
    snapshot_macos,
    type_text_macos,
    window_state_macos,
)
from kiro_crew.computer_use.backend import running_refusal
from kiro_crew.computer_use.types import (
    OFF_HIDDEN,
    OFF_MINIMIZED,
    TOOL_PERFORM_ACTION,
    ComputerUseError,
    ElementRec,
)
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FakeNode

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_ROW = ElementRec(index=0, role="AXWindow", title="Plan", actions=("AXRaise",))
_ITEM = ElementRec(index=4, role="AXMenuItem", title="Woodwork", actions=("AXPress",))


@pytest.fixture
def asked(mac: _Mac, element: SimpleNamespace, monkeypatch) -> SimpleNamespace:
    """The app takes the front when ``AXFrontmost`` is written, unless ``comes`` is False."""
    said = SimpleNamespace(comes=True, raises=0, here=True, wrote=[], on_write=lambda: None)

    def set_true(target, name):
        said.wrote.append((target, name))
        said.on_write()
        if name == "AXFrontmost" and said.comes:
            mac.front = True
        return 0, False

    def perform(target, action):
        mac.did(action)
        return (said.raises if action == "AXRaise" else 0), False

    def sleep(seconds):
        mac.clock += seconds

    monkeypatch.setattr(macos_ffi, "ax_set_true_bounded", set_true)
    monkeypatch.setattr(other_space_macos, "is_shown", lambda *_: said.here)
    monkeypatch.setattr(other_space_macos, "is_key", lambda app: bool(said.wrote))
    monkeypatch.setattr(macos_ffi, "ax_perform_bounded", perform)
    began = time.monotonic()  # the end of a wait is one for the reads too, by the real clock
    clock = SimpleNamespace(sleep=sleep, monotonic=lambda: began + mac.clock)
    monkeypatch.setattr(front_macos, "time", clock)
    return said


def _raise(mac: _Mac):
    return macos_driver.MacOSBackend().perform_action(mac.app(), _ROW, "AXRaise")


class TestARaisedWindow:
    @pytest.mark.parametrize("answer", [0, -25205], ids=["raised", "refused-as-calculator-does"])
    def test_its_app_is_in_front_whatever_the_raise_answered(self, mac, asked, answer):
        asked.raises = answer
        result = _raise(mac)
        assert (result.ok, result.text) == (True, "'Slides' is in front now")
        assert result.took_focus is True
        assert asked.wrote == [("field", "AXMain"), ("app", "AXFrontmost")]
        assert ("AXRaise", "on the screen") in mac.log

    @pytest.mark.parametrize("state", ["hidden", "minimized"])
    def test_a_window_nobody_sees_comes_up_and_stays(self, mac, asked, state):
        setattr(mac, state, True)
        result = _raise(mac)
        assert result.ok and mac.visible and "again" not in result.text

    def test_the_app_alone_is_no_proof_of_the_window(self, mac, asked, monkeypatch):
        """Another document of the app can keep the keys, or a sheet on this one."""
        monkeypatch.setattr(other_space_macos, "is_key", lambda app: False)
        result = _raise(mac)
        assert result.ok and result.effect is None
        assert "not confirmed that this window is the one on top" in result.text

    @pytest.mark.parametrize("here", [False, None])
    def test_one_that_is_still_on_another_desktop_is_not_confirmed(self, mac, asked, here):
        asked.here = here
        result = _raise(mac)
        assert result.effect is None and "not confirmed" in result.text

    def test_an_app_too_busy_to_say_is_not_said_to_be_behind(self, mac, asked):
        asked.comes, mac.front = False, None
        result = _raise(mac)
        assert (result.ok, result.took_focus) == (False, None) and "too busy to say" in result.text

    def test_one_that_said_it_is_behind_and_then_nothing_can_be_there(
        self, mac, asked, monkeypatch
    ):
        answers = iter([False, False])
        monkeypatch.setattr(apps_macos, "is_frontmost", lambda pid: next(answers, None))
        assert "too busy to say" in _raise(mac).text

    def test_an_app_that_left_the_front_again_is_not_confirmed(self, mac, asked, monkeypatch):
        """The person turned to another app while the window came up."""
        monkeypatch.setattr(
            other_space_macos, "is_key", lambda app: (setattr(mac, "front", False), True)[1]
        )
        result = _raise(mac)
        assert result.effect is None and result.took_focus is None  # they came and went

    def test_one_that_leaves_right_after_it_was_seen_there_is_not_confirmed(
        self, mac, asked, monkeypatch
    ):
        """What is read last counts for the text and for the note on the keys."""
        reads = []

        def is_front(pid):
            reads.append(1)
            return mac.front and len(reads) < 4

        monkeypatch.setattr(apps_macos, "is_frontmost", is_front)
        result = _raise(mac)
        assert (result.effect, result.took_focus) == (None, None)
        assert "not confirmed" in result.text

    def test_it_waits_for_a_click_into_a_window_behind(self, mac, asked):
        """That click takes the focus back that it gave, and would take this one."""
        seen = []
        asked.on_write = lambda: seen.append(macos_skylight._dispatch_lock.locked())
        assert _raise(mac).ok
        assert seen == [True, True] and not macos_skylight._dispatch_lock.locked()

    def test_a_stop_after_the_window_took_the_keys_still_says_so(self, mac, asked):
        mac.front = True
        stopped = served_call.ServedCall(
            refusal=lambda: "Stopped by the person." if asked.wrote else None,
            borrowed=lambda: None,
        )
        with served_call.serving(stopped):
            result = _raise(mac)
        assert not result.ok and result.took_focus is True

    def test_another_window_of_the_app_in_front_takes_the_keys(self, mac, asked):
        """The service sees no change: the app was in front before."""
        mac.front = True
        assert _raise(mac).took_focus is True

    def test_a_stop_during_the_last_read_leaves_the_window_where_it_is(self, mac, asked):
        mac.minimized = True
        answers = iter([None, "Stopped by the person."])
        stopped = served_call.ServedCall(
            refusal=lambda: next(answers, "Stopped by the person."), borrowed=lambda: None
        )
        with served_call.serving(stopped), pytest.raises(ComputerUseError):
            served_call.check()
            window_state_macos.show_to_stay(mac.app())
        assert mac.minimized and mac.log == []

    def test_an_app_that_did_not_say_which_window_has_the_keys(self, mac, asked, monkeypatch):
        """No answer is no proof that they moved."""
        mac.front = True
        monkeypatch.setattr(other_space_macos, "is_key", lambda app: True if asked.wrote else None)
        assert _raise(mac).took_focus is None

    def test_the_window_that_has_the_keys_takes_none(self, mac, asked, monkeypatch):
        mac.front = True
        monkeypatch.setattr(other_space_macos, "is_key", lambda app: True)
        result = _raise(mac)
        assert result.ok and result.took_focus is False

    def test_a_window_that_stays_in_the_dock_is_not_confirmed(self, mac, asked):
        mac.minimized, mac.takes = True, False
        result = _raise(mac)
        assert result.effect is None and "not confirmed" in result.text

    def test_a_stop_while_it_is_under_way_takes_no_focus(self, mac, asked, monkeypatch):
        stopped = served_call.ServedCall(
            refusal=lambda: "Stopped by the person." if mac.log else None, borrowed=lambda: None
        )
        with served_call.serving(stopped):
            result = _raise(mac)
        assert not result.ok and "Stopped by the person." in result.text
        assert ("app", "AXFrontmost") not in asked.wrote

    def test_an_app_that_does_not_come_is_said_and_the_wait_ends(self, mac, asked):
        asked.comes = False
        result = _raise(mac)
        assert not result.ok and "is not there" in result.text
        assert mac.clock <= front_macos._FRONT_WAIT_SECS + front_macos._FRONT_POLL_SECS

    def test_one_that_comes_in_the_last_moment_of_the_wait_is_in_front(
        self, mac, asked, monkeypatch
    ):
        """The wait ends with a reading, which has time of its own."""
        over, given = front_macos._FRONT_WAIT_SECS, []

        @contextmanager
        def scope(ends=None):
            given.append((ends, front_macos.time.monotonic()))
            yield SimpleNamespace(timed_out=False)

        monkeypatch.setattr(macos_ffi, "ax_read_scope", scope)
        monkeypatch.setattr(apps_macos, "is_frontmost", lambda pid: mac.clock >= over)
        result = front_macos.bring_forward(mac.app())
        assert (result.ok, result.text) == (True, "'Slides' is in front now")
        ends, now = given[-1]
        assert mac.clock >= over and ends > now

    def test_any_other_action_on_a_window_is_performed_as_before(self, mac, asked, monkeypatch):
        monkeypatch.setattr(macos_ffi, "ax_perform", lambda *_: (mac.did("other"), 0)[1])
        assert macos_driver.MacOSBackend().perform_action(mac.app(), _ROW, "AXShowMenu").ok
        assert asked.wrote == []


class TestTheTreeThatComesWithIt:
    @pytest.mark.parametrize("now", ["", OFF_MINIMIZED], ids=["came-up", "stayed"])
    def test_it_says_where_the_window_is_when_nothing_was_confirmed(
        self, keystone, fake_backend, monkeypatch, now
    ):
        """Another window can have the keys, which says nothing of this one being up."""
        _enable(keystone)
        fake_backend.apps = (replace(FAKE_FILES_APP, off_screen=OFF_MINIMIZED),)
        window = FakeNode(role="AXWindow", title="Documents", actions=("AXRaise",))
        fake_backend.stage_tree(FAKE_FILES_APP.key, window)
        monkeypatch.setattr(
            fake_backend, "as_shown_now", lambda app: replace(app, off_screen=now), raising=False
        )
        assert "(minimized, not on the user's screen)" in _get_state()
        said = _dispatch(
            TOOL_PERFORM_ACTION, app=FAKE_FILES_APP.name, element_index=0, action="AXRaise"
        )
        assert "Refreshed state:" in said
        assert ("(minimized, not on the user's screen)" in said) is bool(now)

    @pytest.mark.parametrize(
        ("left", "now"),
        [({}, ""), ({"hidden": True}, OFF_HIDDEN), ({"busy_until": 1.0}, OFF_MINIMIZED)],
        ids=["up", "app-hidden", "no-answer"],
    )
    def test_the_state_is_read_from_the_app(self, mac, left, now):
        mac.minimized = True
        shown = mac.app()
        mac.minimized = False
        for name, value in left.items():
            setattr(mac, name, value)
        assert macos_driver.MacOSBackend().as_shown_now(shown) == replace(shown, off_screen=now)

    def test_a_read_that_fails_leaves_the_answer_of_the_action(self, mac, monkeypatch):
        mac.minimized = True
        monkeypatch.setattr(window_state_macos, "_states", lambda app: 1 / 0)
        assert macos_driver.MacOSBackend().as_shown_now(mac.app()) == mac.app()


class TestALaunchOfAnOpenApp:
    def _launch(self, mac, monkeypatch):
        monkeypatch.setattr(
            macos_driver, "run_launch", lambda *_a, **_kw: running_refusal("Slides", mac.app())
        )
        return macos_driver.MacOSBackend().launch_app("Slides")

    def test_it_is_not_brought_forward_and_the_answer_says_how(self, mac, asked, monkeypatch):
        result = self._launch(mac, monkeypatch)
        assert mac.front is False and asked.wrote == []
        assert "run AXRaise on its window with computer_perform_action" in result.fact
        assert result.text.startswith(result.fact)

    def test_one_that_is_in_front_needs_no_such_line(self, mac, asked, monkeypatch):
        mac.front = True
        assert "AXRaise" not in self._launch(mac, monkeypatch).text
