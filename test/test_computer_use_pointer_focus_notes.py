"""One owner says when the real pointer moved or keyboard focus was taken.

A model-named ``global`` click or drag leaves the operator's real pointer where the
action put it, and the window under it may come to the front with keyboard focus. An
element-addressed keyboard verb that focuses the element leaves the operator's
keyboard focus there: always on Windows, and on macOS when the target app is the
frontmost one. Nothing gives either back, so the result has to say so.

The service writes both notes, for every driver: the pointer note on an ok result
and on a refusal whose driver set ``DriverResult.moved_pointer``, and the focus note on
any result whose driver set ``DriverResult.took_focus``, a refusal that came after the
focus write included. A driver writes no pointer or focus wording of its own, which the
structural test at the bottom pins. The macOS answer to "is the target frontmost" comes
from one probe, ``apps_macos.is_frontmost``, shared by the focus flag, the Cmd shortcut
caveat and ``sky_click``'s synthetic focus, so the three cannot disagree. It reads the
app's ``AXFrontmost`` and never the window order, and it answers ``None`` when that
cannot be read, which each reader turns into its own safe side. A failed refresh walk
after the action keeps the action's line and both notes.
"""

from __future__ import annotations

import ast
import inspect
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
    keys_fixture,
)
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _dispatch, _enable, _get_state
from test_computer_use_ffi import _H_ELEMENT, _Fakes

from kiro_crew.computer_use import (
    apps_macos,
    apps_windows,
    effect,
    lookup_drift,
    macos_driver,
    macos_ffi,
    macos_skylight,
    snapshot_macos,
    snapshot_windows,
)
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use import types as cu_types
from kiro_crew.computer_use import (
    windows_desktop,
    windows_ffi,
)
from kiro_crew.computer_use.index import SnapshotIndex, get_shared_index
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import (
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_GLOBAL,
    ERROR_PREFIX,
    TOOL_CLICK,
    TOOL_LAUNCH_APP,
    TOOL_TYPE_TEXT,
    ClickRequest,
    ComputerUseError,
    DragRequest,
    DriverResult,
    ElementRec,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.fake_computer_use import (
    FAKE_CREDENTIAL_FIXTURE,
    FAKE_DRAW_APP,
    FAKE_FILES_APP,
    FakeComputerUseBackend,
)

# This file replaces ctypes.CDLL, find_library or a cached libc handle for a test,
# so the shared macOS handle caches are put back after each one (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_PACKAGE = Path(inspect.getfile(cu_types)).parent


def _service(backend: object) -> ComputerUseService:
    return ComputerUseService(backend=backend, idx=SnapshotIndex())  # type: ignore[arg-type]


def _detail(text: str) -> str:
    """An ok result's line and notes, without the one Effect line that ends it.

    The notes sit on the action's own line, and the Effect line follows on its own, so
    a note never lands after it.
    """
    detail, _, last = text.rpartition("\n")
    assert last.startswith(effect.EFFECT_PREFIX), text
    assert effect.EFFECT_PREFIX not in detail, "one Effect line, and it comes last"
    return detail


class _FocusTaking(FakeComputerUseBackend):
    """The shipped fake, reporting a focus take on both keyboard verbs."""

    def type_text(self, app, rec, text, *, budget=None):
        return replace(super().type_text(app, rec, text, budget=budget), took_focus=True)

    def press_key(self, app, rec, key, *, budget=None):
        return replace(super().press_key(app, rec, key, budget=budget), took_focus=True)


class TestTheServiceWritesBothNotes:
    """Platform-free: the notes follow the request and the flag, not the driver."""

    def test_a_global_click_says_the_pointer_moved(self) -> None:
        req = ClickRequest(method=CLICK_METHOD_GLOBAL, point=(10.0, 20.0))
        text = _service(FakeComputerUseBackend()).click(FAKE_FILES_APP, None, req, session_key=None)
        assert _detail(text).endswith(cu_types.NOTE_POINTER_MOVED)

    def test_a_global_drag_says_the_pointer_moved(self) -> None:
        req = DragRequest(start=(1.0, 2.0), end=(30.0, 40.0), method=CLICK_METHOD_GLOBAL)
        text = _service(FakeComputerUseBackend()).drag(FAKE_FILES_APP, req, session_key=None)
        assert _detail(text).endswith(cu_types.NOTE_POINTER_MOVED)

    def test_an_app_scoped_click_and_drag_say_nothing(self) -> None:
        svc = _service(FakeComputerUseBackend())
        click = svc.click(
            FAKE_FILES_APP,
            None,
            ClickRequest(method=CLICK_METHOD_APP_POST, point=(1.0, 2.0)),
            session_key=None,
        )
        drag = svc.drag(
            FAKE_FILES_APP,
            DragRequest(start=(1.0, 2.0), end=(3.0, 4.0), method=CLICK_METHOD_APP_POST),
            session_key=None,
        )
        assert cu_types.NOTE_POINTER_MOVED not in click
        assert cu_types.NOTE_POINTER_MOVED not in drag

    def test_a_refused_global_click_carries_no_note(self) -> None:
        """A gesture refused before it was sent moved nothing, so nothing is said."""
        backend = FakeComputerUseBackend()
        backend.force_error = "the click was not sent"
        req = ClickRequest(method=CLICK_METHOD_GLOBAL, point=(10.0, 20.0))
        with pytest.raises(ComputerUseError) as raised:
            _service(backend).click(FAKE_FILES_APP, None, req, session_key=None)
        assert str(raised.value) == "the click was not sent"

    def test_a_focus_take_is_said_on_both_keyboard_verbs(self) -> None:
        svc = _service(_FocusTaking())
        rec = ElementRec(index=3, role="AXTextField")
        typed = svc.type_text(FAKE_FILES_APP, rec, "hi")
        sent = svc.press_key(FAKE_FILES_APP, rec, "return")
        assert _detail(typed) == f"typed 2 character(s) into element 3; {cu_types.NOTE_FOCUS_TAKEN}"
        assert _detail(sent) == f"sent return; {cu_types.NOTE_FOCUS_TAKEN}"

    def test_no_focus_note_without_the_flag(self) -> None:
        svc = _service(FakeComputerUseBackend())
        rec = ElementRec(index=3, role="AXTextField")
        typed = svc.type_text(FAKE_FILES_APP, rec, "hi")
        assert typed == f"typed 2 character(s) into element 3\n{effect.line(None)}"

    def test_a_refusal_after_the_focus_moved_says_so(self) -> None:
        """The keystrokes that were not sent did not give the focus back."""
        backend = _FocusTaking()
        backend.force_error = "the keystrokes were not sent"
        with pytest.raises(ComputerUseError) as raised:
            _service(backend).type_text(FAKE_FILES_APP, ElementRec(index=3, role="x"), "hi")
        assert str(raised.value) == f"the keystrokes were not sent; {cu_types.NOTE_FOCUS_TAKEN}"

    def test_a_refusal_without_a_focus_take_says_nothing_of_focus(self) -> None:
        backend = FakeComputerUseBackend()
        backend.force_error = "the keystrokes were not sent"
        with pytest.raises(ComputerUseError) as raised:
            _service(backend).press_key(FAKE_FILES_APP, ElementRec(index=3, role="x"), "a")
        assert str(raised.value) == "the keystrokes were not sent"

    def test_a_refused_gesture_that_moved_the_pointer_says_so(self) -> None:
        """The part of the gesture that landed left the pointer moved, refusal or not."""
        backend = FakeComputerUseBackend()
        req = ClickRequest(method=CLICK_METHOD_GLOBAL, point=(10.0, 20.0))
        backend.click = lambda app, rec, req, *, budget=None: DriverResult(  # type: ignore[method-assign]
            ok=False, text="the click was only partly delivered", moved_pointer=True
        )
        with pytest.raises(ComputerUseError) as raised:
            _service(backend).click(FAKE_FILES_APP, None, req, session_key=None)
        message = str(raised.value)
        assert message == f"the click was only partly delivered; {cu_types.NOTE_POINTER_MOVED}"

    def test_an_unattributed_focus_take_is_said_as_possible(self) -> None:
        """``took_focus=None``: the focus write landed, whose focus it moved is unknown."""
        backend = FakeComputerUseBackend()
        typed = backend.type_text
        backend.type_text = lambda app, rec, text, *, budget=None: replace(  # type: ignore[method-assign]
            typed(app, rec, text, budget=budget), took_focus=None
        )
        text = _service(backend).type_text(FAKE_FILES_APP, ElementRec(index=3, role="x"), "hi")
        assert _detail(text) == (
            f"typed 2 character(s) into element 3; {cu_types.NOTE_FOCUS_MAY_HAVE_MOVED}"
        )
        assert cu_types.NOTE_FOCUS_TAKEN not in text

    def test_the_focus_notes_name_no_element(self) -> None:
        """Tab, Shift+Tab, Return closing a dialog and Escape move focus on by themselves,
        so a note added to every key that took focus can only say where it is not."""
        for note in (cu_types.NOTE_FOCUS_TAKEN, cu_types.NOTE_FOCUS_MAY_HAVE_MOVED):
            assert "element" not in note
            assert "this app" in note

    def test_the_notes_are_plain_short_text(self) -> None:
        for note in (
            cu_types.NOTE_POINTER_MOVED,
            cu_types.NOTE_FOCUS_TAKEN,
            cu_types.NOTE_FOCUS_MAY_HAVE_MOVED,
        ):
            assert note and note == note.strip()
            assert "\u2014" not in note, "no em-dash"
            assert "Windows" not in note and "macOS" not in note


def _front(pid: int) -> macos_ffi.WindowInfo:
    return macos_ffi.WindowInfo(
        window_id=1, pid=pid, owner_name="Front", title="", layer=0, bounds=(0, 0, 10, 10)
    )


def _active(fakes: _Fakes, active: bool) -> None:
    """Stage the app element's ``AXFrontmost``: whether the app is the active one."""
    fakes.ax.attrs[(_H_ELEMENT, "AXFrontmost")] = fakes.new_bool(active)


@pytest.mark.usefixtures("keys")
class TestMacOS:
    """The macOS driver, through the service, with the fake frameworks."""

    @pytest.fixture
    def owns_the_point(self, monkeypatch) -> None:
        monkeypatch.setattr(apps_macos, "point_verdict", lambda *_: apps_macos.PointVerdict(True))

    @staticmethod
    def _staged(fakes: _Fakes) -> ElementRec:
        _stage_window(fakes, children=[{"role": "AXTextField", "title": "Name"}])
        snap = snapshot_macos.build_snapshot(_APP, _req())
        return next(r for r in snap.elements if r.role == "AXTextField")

    def test_a_global_click_says_the_pointer_moved(self, fakes: _Fakes, owns_the_point) -> None:
        svc = _service(macos_driver.MacOSBackend())
        text = svc.click(
            _APP,
            None,
            ClickRequest(method=CLICK_METHOD_GLOBAL, point=(70.0, 50.0)),
            session_key=None,
        )
        assert "pointer" in text
        assert _detail(text).endswith(cu_types.NOTE_POINTER_MOVED)

    def test_a_global_drag_says_the_pointer_moved(self, fakes: _Fakes, owns_the_point) -> None:
        svc = _service(macos_driver.MacOSBackend())
        req = DragRequest(start=(0.0, 0.0), end=(50.0, 50.0), method=CLICK_METHOD_GLOBAL)
        text = svc.drag(_APP, req, session_key=None)
        assert "pointer" in text
        assert _detail(text).endswith(cu_types.NOTE_POINTER_MOVED)

    def test_typing_into_the_frontmost_app_takes_focus(self, fakes: _Fakes) -> None:
        rec = self._staged(fakes)
        _active(fakes, True)
        result = macos_driver.MacOSBackend().type_text(_APP, rec, "hi")
        assert result.ok is True
        assert result.took_focus is True
        assert "focus" not in result.text, "the driver writes no focus wording of its own"

    def test_typing_into_a_background_app_takes_no_focus(self, fakes: _Fakes) -> None:
        """``AXFocused`` in a background app moves only that app's own focus."""
        rec = self._staged(fakes)
        _active(fakes, False)
        result = macos_driver.MacOSBackend().type_text(_APP, rec, "hi")
        assert result.ok is True
        assert result.took_focus is False

    @pytest.mark.parametrize(
        "staged",
        [None, macos_ffi.AX_ERR_CANNOT_COMPLETE],
        ids=["unsupported", "busy-app-timeout"],
    )
    def test_an_unreadable_frontmost_state_is_a_possible_focus_take(
        self, fakes: _Fakes, staged: "int | None"
    ) -> None:
        """Unread is not "background": a busy frontmost app past the 2 s messaging
        timeout is the likeliest to answer an error right after our keystrokes, and its
        focus really was taken."""
        rec = self._staged(fakes)
        if staged is not None:
            fakes.ax.attrs[(_H_ELEMENT, "AXFrontmost")] = staged
        assert apps_macos.is_frontmost(_APP.pid) is None
        svc = _service(macos_driver.MacOSBackend())
        assert _detail(svc.type_text(_APP, rec, "hi")).endswith(cu_types.NOTE_FOCUS_MAY_HAVE_MOVED)
        sent = svc.press_key(_APP, rec, "cmd+a")
        assert _detail(sent).endswith(cu_types.NOTE_FOCUS_MAY_HAVE_MOVED)
        assert "may not have been the frontmost app" in sent, "the caveat is a possibility too"
        assert "was not the frontmost app" not in sent

    def test_a_failed_frontmost_read_is_unknown(self, monkeypatch) -> None:
        """The probe never raises: a driver that asks it must still answer."""

        @contextmanager
        def broken(pid: int):
            raise OSError("accessibility unavailable")
            yield

        monkeypatch.setattr(macos_ffi, "ax_application", broken)
        assert apps_macos.is_frontmost(_APP.pid) is None

    def test_an_indexless_key_focuses_nothing(self, fakes: _Fakes) -> None:
        """With no element there is no ``AXFocused`` write, so no focus was taken."""
        _active(fakes, True)
        result = macos_driver.MacOSBackend().press_key(_APP, None, "return")
        assert result.ok is True
        assert result.took_focus is False

    def test_a_cmd_key_into_the_frontmost_app_takes_focus_and_has_no_caveat(
        self, fakes: _Fakes
    ) -> None:
        rec = self._staged(fakes)
        _active(fakes, True)
        result = macos_driver.MacOSBackend().press_key(_APP, rec, "cmd+a")
        assert result.ok is True
        assert result.took_focus is True
        assert result.text == "sent cmd+a"

    def test_a_cmd_key_into_a_background_app_has_the_caveat_and_no_focus(
        self, fakes: _Fakes
    ) -> None:
        """One probe answers both, so the reply never says "background" and "focus"."""
        rec = self._staged(fakes)
        _active(fakes, False)
        result = macos_driver.MacOSBackend().press_key(_APP, rec, "cmd+a")
        assert result.ok is True
        assert result.took_focus is False
        assert "not the frontmost app" in result.text

    def test_text_that_cannot_be_typed_still_says_the_focus_moved(self, fakes: _Fakes) -> None:
        """``post_text`` refuses a lone surrogate after ``AXFocused`` moved the caret.

        Nothing was typed, and the focus is still where the write put it.
        """
        rec = self._staged(fakes)
        _active(fakes, True)
        with pytest.raises(ComputerUseError) as raised:
            _service(macos_driver.MacOSBackend()).type_text(_APP, rec, "a\ud800")
        message = str(raised.value)
        assert "nothing was sent" in message
        assert message.endswith(cu_types.NOTE_FOCUS_TAKEN)

    def test_the_same_refusal_in_a_background_app_took_no_focus(self, fakes: _Fakes) -> None:
        rec = self._staged(fakes)
        _active(fakes, False)
        with pytest.raises(ComputerUseError) as raised:
            _service(macos_driver.MacOSBackend()).type_text(_APP, rec, "a\ud800")
        assert cu_types.NOTE_FOCUS_TAKEN not in str(raised.value)

    def test_a_failed_focus_write_took_no_focus(self, fakes: _Fakes, monkeypatch) -> None:
        """The keystrokes were refused before the focus moved, so neither is said."""
        rec = self._staged(fakes)
        _active(fakes, True)
        monkeypatch.setattr(macos_ffi, "ax_set_true", lambda elem, name: -25200)
        backend = macos_driver.MacOSBackend()
        for result in (backend.type_text(_APP, rec, "hi"), backend.press_key(_APP, rec, "a")):
            assert result.ok is False
            assert result.took_focus is False

    def test_sky_click_reads_the_same_frontmost_probe(self, monkeypatch) -> None:
        """A target already in front is not given synthetic focus, so no release can
        take real focus away from it. Nothing is posted, so ``spi`` is never read."""
        asked: list[int] = []

        def frontmost(pid: int) -> bool:
            asked.append(pid)
            return True

        monkeypatch.setattr(apps_macos, "is_frontmost", frontmost)
        began = macos_skylight._begin_synthetic_focus(object(), pid=4242, window_id=7)
        assert began is False
        assert asked == [4242]


@pytest.mark.usefixtures("keys")
class TestTheCmdShortcutCaveat:
    """macOS hands a Cmd shortcut to the frontmost app, so a background one may be lost.

    Measured: Cmd+A posted to a background TextEdit selected nothing while the tool
    answered "sent cmd+a". The key is still sent and the reply carries a caveat. Whether
    the app is frontmost comes from the same probe as the focus flag.
    """

    @staticmethod
    def _posted(fakes: _Fakes) -> list:
        return [a for (n, a) in fakes.cg.calls if n == "CGEventPostToPid"]

    def test_a_background_app_gets_the_caveat(self, fakes: _Fakes) -> None:
        _active(fakes, False)
        result = macos_driver.MacOSBackend().press_key(_APP, None, "cmd+a")
        assert result.ok is True
        assert self._posted(fakes)
        assert "not the frontmost app" in result.text
        assert "may ignore" in result.text

    def test_an_unreadable_frontmost_state_gets_the_caveat(self, fakes: _Fakes) -> None:
        """Without the caveat the reply would claim a key landed that may have been lost."""
        result = macos_driver.MacOSBackend().press_key(_APP, None, "cmd+a")
        assert result.ok is True
        assert self._posted(fakes)
        assert "may not have been the frontmost app" in result.text
        assert "may ignore" in result.text

    def test_the_frontmost_app_gets_no_caveat(self, fakes: _Fakes) -> None:
        _active(fakes, True)
        result = macos_driver.MacOSBackend().press_key(_APP, None, "cmd+a")
        assert result.ok is True
        assert result.text == "sent cmd+a"

    def test_a_plain_key_to_a_background_app_gets_no_caveat(self, fakes: _Fakes) -> None:
        """Only Cmd shortcuts were measured to need the frontmost app."""
        _active(fakes, False)
        result = macos_driver.MacOSBackend().press_key(_APP, None, "return")
        assert result.ok is True
        assert self._posted(fakes)
        assert result.text == "sent return"

    def test_a_plain_key_with_no_element_reads_no_frontmost_state(self, fakes: _Fakes) -> None:
        """Neither question is asked, so a busy app is not read after its key."""
        macos_driver.MacOSBackend().press_key(_APP, None, "return")
        reads = fakes.calls_named(fakes.ax, "AXUIElementCopyAttributeValue")
        assert [args for args in reads if args[1] == "AXFrontmost"] == []


@pytest.mark.usefixtures("keys")
class TestOneFrontmostProbe:
    """A keyboard verb reads the frontmost probe at most once, and only when it needs it.

    The Cmd shortcut caveat and ``took_focus`` both come from that one answer, so a
    reply can never say the app is in the background and that the key took the user's
    focus. The stand-in probe answers ``first`` once and the opposite on every later
    call, so a second read turns into a reply that disagrees with itself.
    """

    @staticmethod
    def _probe(monkeypatch, first: bool) -> list[int]:
        asked: list[int] = []

        def frontmost(pid: int) -> bool:
            asked.append(pid)
            return first if len(asked) == 1 else not first

        monkeypatch.setattr(apps_macos, "is_frontmost", frontmost)
        return asked

    @pytest.mark.parametrize("first", [True, False], ids=["frontmost", "background"])
    def test_a_cmd_key_into_an_element_reads_one_answer_for_both(
        self, fakes: _Fakes, monkeypatch, first: bool
    ) -> None:
        rec = TestMacOS._staged(fakes)
        asked = self._probe(monkeypatch, first)
        result = macos_driver.MacOSBackend().press_key(_APP, rec, "cmd+a")
        assert result.ok is True
        assert asked == [_APP.pid]
        background = "not the frontmost app" in result.text
        assert background is not first
        assert result.took_focus is first
        assert background is not result.took_focus, "background and focus taken at once"

    @pytest.mark.parametrize(
        ("key", "addressed", "probes"),
        [("return", False, 0), ("cmd+a", False, 1), ("return", True, 1), ("cmd+a", True, 1)],
        ids=["plain-key", "cmd-key", "plain-key-element", "cmd-key-element"],
    )
    def test_press_key_reads_it_only_for_a_cmd_key_or_an_element(
        self, fakes: _Fakes, monkeypatch, key: str, addressed: bool, probes: int
    ) -> None:
        rec = TestMacOS._staged(fakes) if addressed else None
        asked = self._probe(monkeypatch, True)
        result = macos_driver.MacOSBackend().press_key(_APP, rec, key)
        assert result.ok is True
        assert len(asked) == probes
        assert result.took_focus is addressed
        assert result.text == f"sent {key}"

    @pytest.mark.parametrize("addressed", [False, True], ids=["no-element", "element"])
    def test_type_text_reads_it_only_for_an_element(
        self, fakes: _Fakes, monkeypatch, addressed: bool
    ) -> None:
        rec = TestMacOS._staged(fakes) if addressed else None
        asked = self._probe(monkeypatch, True)
        result = macos_driver.MacOSBackend().type_text(_APP, rec, "hi")
        assert result.ok is True
        assert len(asked) == int(addressed)
        assert result.took_focus is addressed

    @pytest.mark.parametrize("first", [True, False], ids=["frontmost", "background"])
    def test_a_key_refused_after_the_focus_write_reads_it_once_with_no_caveat(
        self, fakes: _Fakes, monkeypatch, first: bool
    ) -> None:
        """A key that never posted gets no caveat, and still reports the focus take."""
        rec = TestMacOS._staged(fakes)
        asked = self._probe(monkeypatch, first)

        def refuse(pid: int, keycode: int, flags: int = 0, *, name: str = "") -> None:
            raise ComputerUseError("the key could not be posted")

        monkeypatch.setattr(macos_ffi, "post_key", refuse)
        result = macos_driver.MacOSBackend().press_key(_APP, rec, "cmd+a")
        assert result.ok is False
        assert result.text == "the key could not be posted"
        assert asked == [_APP.pid]
        assert result.took_focus is first


class _ActivationSpi:
    """The two SkyLight calls ``_begin_synthetic_focus`` makes, counted."""

    #: As on a macOS without that call, so the app itself goes on being asked.
    get_front_process = None

    def __init__(self) -> None:
        self.posted = 0

    def get_process_for_pid(self, pid, buffer) -> int:
        return 0

    def post_event_record(self, psn, record) -> int:
        self.posted += 1
        return 0


@pytest.mark.usefixtures("keys")
class TestTheActiveAppDecides:
    """The owner of the front normal window is not always the active app.

    Click the desktop and Finder becomes active with no normal window of its own, so
    the window list still starts with the last app's window. Cmd-Tab to an app whose
    windows are all closed does the same. The other way round, an active app can show
    a window owned by another process, such as a sandboxed open panel. The operator's
    keystrokes and the Cmd shortcut routing both follow the active app, so the probe
    reads ``AXFrontmost`` and never the window order.
    """

    @pytest.fixture
    def target_window_in_front(self, monkeypatch) -> None:
        monkeypatch.setattr(macos_ffi, "window_list", lambda: [_front(_APP.pid)])

    @pytest.fixture
    def another_process_window_in_front(self, monkeypatch) -> None:
        monkeypatch.setattr(
            macos_ffi, "window_list", lambda: [_front(_APP.pid + 1), _front(_APP.pid)]
        )

    def test_an_inactive_app_with_the_front_window_is_background(
        self, fakes: _Fakes, target_window_in_front
    ) -> None:
        rec = TestMacOS._staged(fakes)
        _active(fakes, False)
        backend = macos_driver.MacOSBackend()
        sent = backend.press_key(_APP, rec, "cmd+a")
        assert sent.ok is True
        assert "not the frontmost app" in sent.text, "the shortcut may have been ignored"
        assert sent.took_focus is False, "the user's keystrokes go to the active app"
        assert backend.type_text(_APP, rec, "hi").took_focus is False

    def test_an_active_app_behind_another_process_window_takes_focus(
        self, fakes: _Fakes, another_process_window_in_front
    ) -> None:
        rec = TestMacOS._staged(fakes)
        _active(fakes, True)
        backend = macos_driver.MacOSBackend()
        sent = backend.press_key(_APP, rec, "cmd+a")
        assert sent.ok is True
        assert sent.text == "sent cmd+a"
        assert sent.took_focus is True, "the focus write moved the operator's caret"
        assert backend.type_text(_APP, rec, "hi").took_focus is True

    def test_sky_click_focuses_an_inactive_app_with_the_front_window(
        self, fakes: _Fakes, target_window_in_front, monkeypatch
    ) -> None:
        """Skipping the synthetic focus would leave the click without what it needs."""
        _active(fakes, False)
        monkeypatch.setattr(macos_skylight, "_DELAY_FOCUS_SETTLE", 0.0)
        spi = _ActivationSpi()
        assert macos_skylight._begin_synthetic_focus(spi, pid=_APP.pid, window_id=7) is True
        assert spi.posted == 1

    def test_sky_click_leaves_an_active_app_behind_another_window_alone(
        self, fakes: _Fakes, another_process_window_in_front
    ) -> None:
        """Its release would take real focus away from the app the operator is using."""
        _active(fakes, True)
        spi = _ActivationSpi()
        assert macos_skylight._begin_synthetic_focus(spi, pid=_APP.pid, window_id=7) is False
        assert spi.posted == 0

    def test_sky_click_leaves_an_app_it_cannot_read_alone(
        self, fakes: _Fakes, target_window_in_front
    ) -> None:
        """Unknown may be the operator's frontmost app, whose release would take their
        focus with nothing to report it. A missed background click shows in the tree."""
        fakes.ax.attrs[(_H_ELEMENT, "AXFrontmost")] = macos_ffi.AX_ERR_CANNOT_COMPLETE
        spi = _ActivationSpi()
        assert macos_skylight._begin_synthetic_focus(spi, pid=_APP.pid, window_id=7) is False
        assert spi.posted == 0


_E_ELEMENT = object()


@contextmanager
def _addressed(app, rec, req, *, for_write: bool = False):
    yield _E_ELEMENT


@contextmanager
def _null_scope():
    yield


class TestWindows:
    """Windows has no per-process key route, so an addressed keystroke takes focus."""

    @pytest.fixture
    def focus_held(self, monkeypatch) -> None:
        """The focus write succeeds and reads back as held; nothing is sent yet. The
        input-desktop probe answers as off Windows, so no test reads the host's."""
        monkeypatch.setattr(windows_desktop, "input_desktop_reachable", lambda: None)
        monkeypatch.setattr(snapshot_windows, "addressed", _addressed)
        monkeypatch.setattr(windows_ffi, "set_element_focus", lambda e: windows_ffi.S_OK)
        monkeypatch.setattr(windows_ffi, "element_has_focus", lambda e: True)
        monkeypatch.setattr(snapshot_windows, "_secure_for_role", lambda e, role: False)
        monkeypatch.setattr(windows_ffi, "dpi_awareness_scope", _null_scope)

    @pytest.fixture
    def focusable(self, focus_held, monkeypatch) -> None:
        monkeypatch.setattr(windows_ffi, "send_text", lambda text: len(text))
        monkeypatch.setattr(windows_ffi, "send_key_chord", lambda k, m: None)

    def test_both_keyboard_verbs_say_the_focus_moved(self, focusable) -> None:
        app = FAKE_FILES_APP
        rec = ElementRec(index=3, role="Edit")
        svc = _service(WindowsBackend())
        assert _detail(svc.type_text(app, rec, "hi")).endswith(cu_types.NOTE_FOCUS_TAKEN)
        assert _detail(svc.press_key(app, rec, "return")).endswith(cu_types.NOTE_FOCUS_TAKEN)

    def test_an_indexless_keystroke_focuses_nothing(self, focusable) -> None:
        result = WindowsBackend().type_text(FAKE_FILES_APP, None, "hi")
        assert result.ok is True
        assert result.took_focus is False

    def test_a_short_accept_says_the_focus_moved(self, focus_held, monkeypatch) -> None:
        """The input queue took part of the text after the focus moved.

        The refusal says how much was typed, and the service adds that the caret
        stays in the field: the tail that was not sent did not give the focus back.
        """
        monkeypatch.setattr(windows_ffi, "send_text", lambda text: 1)
        rec = ElementRec(index=3, role="Edit")
        with pytest.raises(ComputerUseError) as raised:
            _service(WindowsBackend()).type_text(FAKE_FILES_APP, rec, "hi")
        message = str(raised.value)
        assert message.startswith("only 1 of 2 characters were accepted")
        assert message.endswith(cu_types.NOTE_FOCUS_TAKEN)

    def test_a_chord_refused_after_the_focus_write_says_the_focus_moved(self, focus_held) -> None:
        """``fn`` has no virtual-key code, which the real chord builder finds only
        after ``_focus`` has already moved the caret."""
        rec = ElementRec(index=3, role="Edit")
        with pytest.raises(ComputerUseError) as raised:
            _service(WindowsBackend()).press_key(FAKE_FILES_APP, rec, "fn+f5")
        message = str(raised.value)
        assert "'fn' has no virtual-key code" in message
        assert message.endswith(cu_types.NOTE_FOCUS_TAKEN)

    @pytest.fixture
    def pointer_owned(self, monkeypatch) -> list[int]:
        """Every point is inside the window; ``_send`` cuts the first batch it sees.

        Returns the list the test fills with that batch's accepted count; every later
        batch (the release) is accepted whole. A cut batch reports error 5, and the
        input-desktop probe answers as off Windows, so no test reads the host's.
        """
        cut: list[int] = []
        calls: list[int] = []

        def send(records) -> "tuple[int, int]":
            calls.append(len(records))
            accepted = cut[0] if len(calls) == 1 else len(records)
            return accepted, 0 if accepted >= len(records) else 5

        monkeypatch.setattr(apps_windows, "hwnd_owns_point", lambda app, x, y: True)
        monkeypatch.setattr(windows_ffi, "dpi_awareness_scope", _null_scope)
        monkeypatch.setattr(windows_ffi, "_virtual_screen", lambda: (0, 0, 1920, 1200))
        monkeypatch.setattr(windows_ffi, "_send", send)
        monkeypatch.setattr(windows_desktop, "input_desktop_reachable", lambda: None)
        return cut

    @pytest.mark.parametrize(
        ("accepted", "moved"), [(0, False), (1, True)], ids=["nothing", "move-only"]
    )
    def test_a_partly_delivered_drag_says_so_once_its_move_landed(
        self, pointer_owned: list[int], accepted: int, moved: bool
    ) -> None:
        """A press batch Windows accepted none of moved nothing; one that went out up to
        its move left the pointer at the start, with no button pressed."""
        pointer_owned.append(accepted)
        req = DragRequest(start=(10.0, 10.0), end=(90.0, 90.0), method=CLICK_METHOD_GLOBAL)
        with pytest.raises(ComputerUseError) as raised:
            _service(WindowsBackend()).drag(FAKE_FILES_APP, req, session_key=None)
        message = str(raised.value)
        opening = "the drag was only partly delivered" if moved else "nothing was sent"
        assert message.startswith(opening)
        assert message.endswith(cu_types.NOTE_POINTER_MOVED) is moved

    @pytest.mark.parametrize(
        ("accepted", "moved"),
        [(0, False), (1, True), (2, True)],
        ids=["nothing", "move-only", "move-and-press"],
    )
    def test_a_partly_delivered_click_says_so_once_its_move_landed(
        self, pointer_owned: list[int], accepted: int, moved: bool
    ) -> None:
        """``SendInput`` accepts a prefix and the move is record 0."""
        pointer_owned.append(accepted)
        req = ClickRequest(method=CLICK_METHOD_GLOBAL, point=(50.0, 60.0))
        with pytest.raises(ComputerUseError) as raised:
            _service(WindowsBackend()).click(FAKE_FILES_APP, None, req, session_key=None)
        message = str(raised.value)
        opening = "the click was only partly delivered" if moved else "nothing was sent"
        assert message.startswith(opening)
        assert message.endswith(cu_types.NOTE_POINTER_MOVED) is moved

    @pytest.mark.parametrize(
        ("gesture", "accepted", "moved"),
        [("click", 0, False), ("click", 1, True), ("click", 2, True)]
        + [("drag", 0, False), ("drag", 1, True)],
    )
    def test_the_error_says_whether_its_move_landed(
        self, pointer_owned: list[int], gesture: str, accepted: int, moved: bool
    ) -> None:
        """Only a :class:`PartialPointerGesture` carries ``pointer_moved``: a gesture
        Windows accepted none of raises the plain refusal."""
        pointer_owned.append(accepted)
        with pytest.raises(ComputerUseError) as raised:
            if gesture == "click":
                windows_ffi.post_mouse_click(10.0, 20.0, button="left", count=1)
            else:
                windows_ffi.post_mouse_drag((1.0, 2.0), (30.0, 40.0), button="left")
        partial = isinstance(raised.value, cu_types.PartialPointerGesture)
        assert (partial and raised.value.pointer_moved) is moved

    def test_a_tab_into_an_element_says_nothing_of_where_focus_is(self, focusable) -> None:
        """Tab moved focus off element 3, so the note must not place it there."""
        rec = ElementRec(index=3, role="Edit")
        text = _detail(_service(WindowsBackend()).press_key(FAKE_FILES_APP, rec, "tab"))
        assert text == f"sent tab; {cu_types.NOTE_FOCUS_TAKEN}"
        assert "element" not in text.split("; ", 1)[1]

    @pytest.mark.parametrize("refused", ["element-gone", "set-focus-failed"])
    def test_a_refusal_before_the_focus_moved_says_nothing_of_focus(
        self, focusable, monkeypatch, refused: str
    ) -> None:
        """No focus request was carried out, so the refusal says no keystrokes were sent
        and nothing of the operator's focus."""
        if refused == "element-gone":

            @contextmanager
            def gone(app, rec, req, *, for_write: bool = False):
                yield lookup_drift.refused(rec.index, None)

            monkeypatch.setattr(snapshot_windows, "addressed", gone)
        else:
            monkeypatch.setattr(windows_ffi, "set_element_focus", lambda e: 0x80004005)
        rec = ElementRec(index=3, role="Edit")
        for result in (
            WindowsBackend().type_text(FAKE_FILES_APP, rec, "hi"),
            WindowsBackend().press_key(FAKE_FILES_APP, rec, "return"),
        ):
            assert result.ok is False
            assert result.took_focus is False

    def test_a_focus_the_element_does_not_hold_may_have_moved(self, focusable, monkeypatch) -> None:
        """``SetFocus`` answered ``S_OK`` and the element does not hold the focus.

        A container hands it to a child and a dialog pulls it back, both inside the app,
        and Windows keyboard focus is the operator's. So the refusal says no keystrokes
        were sent and that the operator's focus may have moved."""
        ManualClock().install(monkeypatch, effect)
        monkeypatch.setattr(windows_ffi, "element_has_focus", lambda e: False)
        rec = ElementRec(index=3, role="Pane")
        svc = _service(WindowsBackend())
        for verb in (
            lambda: svc.type_text(FAKE_FILES_APP, rec, "hi"),
            lambda: svc.press_key(FAKE_FILES_APP, rec, "return"),
        ):
            with pytest.raises(ComputerUseError) as raised:
                verb()
            message = str(raised.value)
            assert message.startswith("element 3 in ")
            assert "did not take keyboard focus" in message
            assert message.endswith(cu_types.NOTE_FOCUS_MAY_HAVE_MOVED)

    @pytest.fixture
    def releases_rejected(self, monkeypatch) -> None:
        """A ``SendInput`` that refuses every button-up record, each time with error 5.

        ``SendInput`` inserts a prefix, so each batch lands up to its first up: the
        click's move and press, the drag's aim, press and travel, and the move of the
        drag's aimed release. Every release is then rejected on each of its attempts."""
        ups = {
            windows_ffi.MOUSEEVENTF_LEFTUP,
            windows_ffi.MOUSEEVENTF_RIGHTUP,
            windows_ffi.MOUSEEVENTF_MIDDLEUP,
        }

        def send(records) -> "tuple[int, int]":
            landed = 0
            for record in records:
                if record.u.mi.dwFlags in ups:
                    return landed, 5
                landed += 1
            return landed, 0

        monkeypatch.setattr(apps_windows, "hwnd_owns_point", lambda app, x, y: True)
        monkeypatch.setattr(windows_ffi, "dpi_awareness_scope", _null_scope)
        monkeypatch.setattr(windows_ffi, "_virtual_screen", lambda: (0, 0, 1920, 1200))
        monkeypatch.setattr(windows_ffi, "_send", send)

    def test_a_click_whose_release_is_rejected_says_the_pointer_moved(
        self, releases_rejected
    ) -> None:
        """The held-button message outranks the partial click, and the move it follows
        still left the real pointer at the point."""
        req = ClickRequest(method=CLICK_METHOD_GLOBAL, point=(50.0, 60.0))
        with pytest.raises(ComputerUseError) as raised:
            _service(WindowsBackend()).click(FAKE_FILES_APP, None, req, session_key=None)
        message = str(raised.value)
        assert message.startswith("the left mouse button may still be held")
        assert "The click may have landed." in message
        assert message.endswith(cu_types.NOTE_POINTER_MOVED)

    def test_a_drag_whose_release_is_rejected_says_the_pointer_moved(
        self, releases_rejected
    ) -> None:
        req = DragRequest(start=(10.0, 10.0), end=(90.0, 90.0), method=CLICK_METHOD_GLOBAL)
        with pytest.raises(ComputerUseError) as raised:
            _service(WindowsBackend()).drag(FAKE_FILES_APP, req, session_key=None)
        message = str(raised.value)
        assert message.startswith("the left mouse button may still be held")
        assert message.endswith(cu_types.NOTE_POINTER_MOVED)

    @pytest.mark.parametrize("gesture", ["click", "drag"])
    def test_a_gesture_windows_accepted_none_of_says_nothing_moved(
        self, releases_rejected, monkeypatch, gesture: str
    ) -> None:
        """No record went out, so no release follows it and nothing is said to be held
        or to have moved."""
        monkeypatch.setattr(windows_desktop, "input_desktop_reachable", lambda: False)
        sent: list[int] = []
        monkeypatch.setattr(windows_ffi, "_send", lambda records: sent.append(1) or (0, 5))
        if gesture == "click":
            req = ClickRequest(method=CLICK_METHOD_GLOBAL, point=(50.0, 60.0))
            call = lambda svc: svc.click(FAKE_FILES_APP, None, req, session_key=None)  # noqa: E731
        else:
            drag = DragRequest(start=(10.0, 10.0), end=(90.0, 90.0), method=CLICK_METHOD_GLOBAL)
            call = lambda svc: svc.drag(FAKE_FILES_APP, drag, session_key=None)  # noqa: E731
        with pytest.raises(ComputerUseError) as raised:
            call(_service(WindowsBackend()))
        message = str(raised.value)
        assert message.startswith("nothing was sent: Windows accepted none of the")
        assert windows_desktop.INPUT_DESKTOP_REASON in message
        assert "may still be held" not in message
        assert not message.endswith(cu_types.NOTE_POINTER_MOVED)
        assert sent == [1], "a release followed a press that never went out"

    def test_a_drag_cut_by_a_travel_refusal_says_the_pointer_moved(
        self, pointer_owned: list[int], monkeypatch
    ) -> None:
        """The screen reports a zero extent once the press was sent. The release reuses
        the press's own move, so it still returns, with the pointer at the start."""
        pointer_owned.append(2)
        extents = iter([(0, 0, 1920, 1200)])
        monkeypatch.setattr(windows_ffi, "_virtual_screen", lambda: next(extents, (0, 0, 0, 0)))
        req = DragRequest(start=(10.0, 10.0), end=(90.0, 90.0), method=CLICK_METHOD_GLOBAL)
        with pytest.raises(ComputerUseError) as raised:
            _service(WindowsBackend()).drag(FAKE_FILES_APP, req, session_key=None)
        message = str(raised.value)
        assert message.startswith("the virtual screen reported a zero extent")
        assert message.endswith(cu_types.NOTE_POINTER_MOVED)

    def test_a_rejected_release_outranks_a_travel_refusal(
        self, releases_rejected, monkeypatch
    ) -> None:
        """The press went out, the screen then reports a zero extent, and the release's
        button-up is refused on every attempt: the held button is what the operator has
        to act on, so its message is the one raised, and the pointer moved."""
        extents = iter([(0, 0, 1920, 1200)])
        monkeypatch.setattr(windows_ffi, "_virtual_screen", lambda: next(extents, (0, 0, 0, 0)))
        req = DragRequest(start=(10.0, 10.0), end=(90.0, 90.0), method=CLICK_METHOD_GLOBAL)
        with pytest.raises(ComputerUseError) as raised:
            _service(WindowsBackend()).drag(FAKE_FILES_APP, req, session_key=None)
        message = str(raised.value)
        assert message.startswith("the left mouse button may still be held")
        assert message.endswith(cu_types.NOTE_POINTER_MOVED)


class TestAFailedRefreshKeepsTheResult:
    """The walk after an action can fail, and the action still happened.

    A ``global`` click on a window's close button leaves nothing to walk, and a busy app
    can miss the messaging timeout right after the keystrokes. An ``Error:`` there would
    drop the action's line and both notes and tell the model to retry an action that
    landed, so a second real click. Driven through the dispatcher with the shipped fake.
    """

    _GONE = "'Fake Files' exposed no accessible window"

    @staticmethod
    def _walks_fail_after(fake: FakeComputerUseBackend, verb: str, reason: str) -> None:
        """Make every walk after *verb* fail with *reason*, as a closed window does."""
        acted: list[bool] = []
        perform = getattr(fake, verb)
        walk = fake.snapshot

        def act(*args, **kwargs):
            acted.append(True)
            return perform(*args, **kwargs)

        def snapshot(app, req):
            return DriverResult(ok=False, text=reason) if acted else walk(app, req)

        setattr(fake, verb, act)
        fake.snapshot = snapshot  # type: ignore[method-assign]

    def test_a_global_click_keeps_its_pointer_note(self, keystone: Path, fake_backend) -> None:
        _enable(keystone)
        _get_state()
        self._walks_fail_after(fake_backend, "click", self._GONE)
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, x=10, y=10, click_method="global")
        assert not out.startswith(ERROR_PREFIX), "the click landed; it must not read as failed"
        detail, body = out.split("\n\nRefreshed state:\n", 1)
        assert _detail(detail).endswith(cu_types.NOTE_POINTER_MOVED)
        assert body == cu_tools.REFRESH_UNAVAILABLE.format(reason=self._GONE)

    def test_a_focus_take_keeps_its_focus_note(self, keystone: Path, fake_backend) -> None:
        _enable(keystone)
        _get_state()
        typed = fake_backend.type_text
        fake_backend.type_text = lambda app, rec, text, *, budget=None: replace(  # type: ignore[method-assign]
            typed(app, rec, text, budget=budget), took_focus=True
        )
        self._walks_fail_after(fake_backend, "type_text", self._GONE)
        snap = get_shared_index().get(FAKE_FILES_APP.window_key, session_key=_SESSION)
        assert snap is not None
        field = next(rec.index for rec in snap.elements if rec.title == "Search")
        out = _dispatch(TOOL_TYPE_TEXT, app=FAKE_FILES_APP.name, element_index=field, text="hi")
        assert not out.startswith(ERROR_PREFIX)
        detail, body = out.split("\n\nRefreshed state:\n", 1)
        assert _detail(detail).endswith(cu_types.NOTE_FOCUS_TAKEN)
        assert body.startswith("unavailable. The action above did happen")

    def test_the_pre_action_tree_is_dropped(self, keystone: Path, fake_backend) -> None:
        """Its indices predate the action, so the next indexed call needs a fresh walk."""
        _enable(keystone)
        _get_state()
        self._walks_fail_after(fake_backend, "click", self._GONE)
        _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, x=10, y=10, click_method="global")
        assert get_shared_index().get(FAKE_FILES_APP.window_key, session_key=_SESSION) is None

    def test_a_launch_is_still_reported(self, keystone: Path, fake_backend, monkeypatch) -> None:
        """The process started, so an ``Error:`` would make the model launch a second copy."""
        _enable(keystone)
        reason = "'Fake Draw' exposed no accessible window"
        monkeypatch.setattr(
            fake_backend, "snapshot", lambda app, req: DriverResult(ok=False, text=reason)
        )
        out = _dispatch(TOOL_LAUNCH_APP, app=FAKE_DRAW_APP.name)
        assert not out.startswith(ERROR_PREFIX)
        detail, body = out.split("\n\nRefreshed state:\n", 1)
        assert detail.startswith(f"launched {FAKE_DRAW_APP.name}")
        assert effect.EFFECT_PREFIX not in out, "a launch is not a mutation result"
        assert body == cu_tools.REFRESH_UNAVAILABLE.format(reason=reason)

    def test_the_reason_is_redacted(self, keystone: Path, fake_backend) -> None:
        """The reason is desktop text, shaped as a refusal sentence is."""
        _enable(keystone)
        _get_state()
        reason = f"'Notes aws_secret_access_key={FAKE_CREDENTIAL_FIXTURE}' exposed no window"
        self._walks_fail_after(fake_backend, "click", reason)
        out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, x=10, y=10, click_method="global")
        assert "Refreshed state:" in out
        assert FAKE_CREDENTIAL_FIXTURE not in out


# Every module that implements a backend or part of one. Each answers through ``DriverResult``
# and none of them may phrase the pointer or focus disclosure itself.
_DRIVER_MODULES = (
    "macos_driver.py",
    "windows_driver.py",
    "linux_driver.py",
    "linux_driver_texts.py",
    "linux_driver_apps.py",
    "linux_driver_keys.py",
    "linux_driver_pointer.py",
    "linux_driver_elements.py",
)
_SHIPPED_FAKE = Path(inspect.getfile(FakeComputerUseBackend))
# Pointer and focus wording no driver may write itself, beside the notes.
_DRIVER_FORBIDDEN_FRAGMENTS = ("real cursor moved", "keyboard focus moved")
_NOTE_NAMES = {"NOTE_POINTER_MOVED", "NOTE_FOCUS_TAKEN", "NOTE_FOCUS_MAY_HAVE_MOVED"}


def _notes() -> tuple[str, ...]:
    """The three notes, read when a test runs rather than when the file is collected."""
    return tuple(getattr(cu_types, name) for name in sorted(_NOTE_NAMES))


def _strings(tree: ast.AST) -> list[str]:
    """Every string literal in *tree* except docstrings."""
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


def _names(tree: ast.AST) -> set[str]:
    found = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    found |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    found |= {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    return found


@pytest.mark.parametrize(
    "path",
    [_PACKAGE / name for name in _DRIVER_MODULES] + [_SHIPPED_FAKE],
    ids=lambda path: path.name,
)
def test_no_driver_module_phrases_the_pointer_or_focus_note(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    assert not _NOTE_NAMES & _names(tree)
    literals = _strings(tree)
    for phrase in _DRIVER_FORBIDDEN_FRAGMENTS:
        assert not [s for s in literals if phrase in s], f"{path.name} says {phrase!r} itself"
    for note in _notes():
        assert not [s for s in literals if note in s], f"{path.name} phrases a note itself"


def test_only_the_service_appends_the_notes() -> None:
    """Every module of the package but the one that defines them and the one owner."""
    owners = {"types.py", "service.py"}
    readers = sorted(
        str(path.relative_to(_PACKAGE))
        for path in _PACKAGE.rglob("*.py")
        if path.name not in owners and _NOTE_NAMES & _names(ast.parse(path.read_text("utf-8")))
    )
    assert readers == []
    service_names = _names(ast.parse((_PACKAGE / "service.py").read_text("utf-8")))
    assert _NOTE_NAMES <= service_names


_SKILL = _PACKAGE.parent / "builtin_skills" / "computer-use" / "SKILL.md"


def test_the_skill_says_every_driver_reports_the_pointer_and_focus() -> None:
    """Every driver's results carry the notes, so the model relays them on every one.

    A skill that tied the disclosure to the Windows driver would leave a macOS
    ``global`` click or a typed field in the frontmost app unreported to the user.
    """
    flat = " ".join(_SKILL.read_text(encoding="utf-8").replace("**", "").split())
    assert "Relay what a result says about the user's pointer and focus." in flat
    assert "On every driver, when an action moved the user's real pointer" in flat
    assert "or took their keyboard focus" in flat
