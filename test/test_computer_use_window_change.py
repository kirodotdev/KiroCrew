"""A mutating action says when it closed the window it acted on or opened another one.

The app's windows are read before and after every mutating action
(``ComputerUseBackend.app_windows``), and ``window_change`` compares the two reads. What
these tests pin:

* a window that was listed before and is gone after is said in place of the refreshed
  tree, with no walk of it, its cached state dropped and no ``Error:`` (so the SEL row
  records completed);
* a new window is named after the action's own line, in front of or behind the window
  acted on, and it is not read: the refreshed tree is still the window acted on;
* a new window the target policy refuses is not named, a title is redacted and clipped,
  and a title cannot add lines to the reply;
* a backend that cannot list windows, a read that raises and a refused action leave the
  reply as it was;
* on Windows the windows compared are the program's, never the pid's; on macOS they come
  from the pid's own ``AXWindows``, ordered by the on-screen list;
* a dialog that holds the input of the window read (``ComputerUseBackend.blocking_window``)
  is named on ``computer_get_state`` and after an action, the window asked for is still
  the one read, a dialog the policy refuses is not named, and on Windows the dialog is the
  enabled window of the same pid whose owner chain ends at the disabled window.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Callable

import pytest
from computer_use_snapshot_macos_helpers import fakes_fixture  # noqa: F401
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable, _get_state
from test_computer_use_ffi import _H_ELEMENT, _FakeFn, _Fakes

from kiro_crew.computer_use import (
    apps_windows,
    effect,
    gate,
)
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import (
    macos_driver,
    macos_ffi,
    macos_ffi_ax,
    snapshot_macos,
    window_change,
    windows_driver,
    windows_ffi,
)
from kiro_crew.computer_use.app_identity import ANCHOR_HOST_TITLE, ANCHOR_IMAGE_PATH
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    OBS_SUPPRESSED_KEY,
    TOOL_CLICK,
    TOOL_TYPE_TEXT,
    AppRef,
    DriverResult,
)
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.fake_computer_use import (
    FAKE_FILES_APP,
    FakeComputerUseBackend,
    FakeNode,
)
from kiro_crew.testing.synthetic_credentials import github_classic

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_SESSION = "dashboard:main"
_HEADER = "\n\nRefreshed state:\n"
_DIALOG = replace(FAKE_FILES_APP, window_id=9901, window_title="Save As")
_INSPECTOR = replace(FAKE_FILES_APP, window_id=9902, window_title="Inspector")


def _window_notes(line: str) -> list[str]:
    """The lines a window change adds, after the action's own line and its Effect line."""
    own, effect_line, *notes = line.splitlines()
    assert own and effect_line.startswith(effect.EFFECT_PREFIX), line
    return notes


def _window(*titles: str) -> FakeNode:
    return FakeNode(
        role="AXWindow",
        title="Documents",
        children=tuple(FakeNode(role="AXButton", title=t, actions=("AXPress",)) for t in titles),
    )


@pytest.fixture(name="files")
def files_fixture(keystone: Path, fake_backend: FakeComputerUseBackend) -> FakeComputerUseBackend:
    _enable(keystone)
    fake_backend.stage_tree(FAKE_FILES_APP.key, _window("Save", "Close"))
    _get_state()
    return fake_backend


def _stage_reads(
    monkeypatch: pytest.MonkeyPatch,
    fake: FakeComputerUseBackend,
    *reads: "tuple[AppRef, ...] | None",
) -> list[AppRef]:
    """Answer ``app_windows`` with *reads* in order (``None`` is unknown); return the asks."""
    asked: list[AppRef] = []
    pending = list(reads)

    def app_windows(app: AppRef, max_secs: "float | None" = None) -> DriverResult:
        asked.append(app)
        answer = pending.pop(0)
        return DriverResult(ok=answer is not None, apps=answer or ())

    monkeypatch.setattr(fake, "app_windows", app_windows)
    return asked


def _index_of(title: str) -> int:
    snap = cu_index.get_shared_index().get(FAKE_FILES_APP.window_key, session_key=_SESSION)
    assert snap is not None
    return next(rec.index for rec in snap.elements if rec.title == title)


def _click(title: str) -> str:
    return _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=_index_of(title))


def _snapshots(fake: FakeComputerUseBackend) -> int:
    return sum(1 for name, _kw in fake.calls if name == "snapshot")


class TestAClosedWindowIsSaid:
    def test_the_reply_says_the_window_left_instead_of_a_refreshed_tree(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stage_reads(monkeypatch, files, (FAKE_FILES_APP, _DIALOG), (_DIALOG,))
        walks = _snapshots(files)
        out = _click("Close")
        assert not out.startswith(ERROR_PREFIX), out
        line, _, body = out.partition(_HEADER)
        assert line.startswith("pressed element ")
        assert body == window_change.WINDOW_CLOSED
        # The drift walk ran; the refresh walk did not.
        assert _snapshots(files) == walks + 1

    def test_the_cached_state_of_that_window_is_dropped(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stage_reads(monkeypatch, files, (FAKE_FILES_APP,), ())
        _click("Close")
        assert (
            cu_index.get_shared_index().get(FAKE_FILES_APP.window_key, session_key=_SESSION) is None
        )

    def test_a_window_not_listed_before_is_not_said_closed(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stage_reads(monkeypatch, files, (_DIALOG,), (_DIALOG,))
        out = _click("Save")
        assert window_change.WINDOW_CLOSED not in out
        assert '"Save"' in out.partition(_HEADER)[2]


class TestANewWindowIsNamed:
    def test_a_window_in_front_is_named_and_not_read(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stage_reads(monkeypatch, files, (FAKE_FILES_APP,), (_DIALOG, FAKE_FILES_APP))
        out = _click("Save")
        line, _, body = out.partition(_HEADER)
        assert _window_notes(line) == [
            "New window of this app: 'Save As', in front of the window acted on.",
            window_change.NOT_READ,
        ]
        # The refreshed tree is the window acted on, walked as before.
        assert '"Save"' in body and '"Close"' in body

    def test_a_window_behind_says_so(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stage_reads(monkeypatch, files, (FAKE_FILES_APP,), (FAKE_FILES_APP, _INSPECTOR))
        out = _click("Save")
        assert "New window of this app: 'Inspector', behind the window acted on." in out

    def test_a_window_the_policy_refuses_is_not_named(
        self, keystone: Path, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _enable(keystone, extra_denied_apps=["Inspector"])
        _stage_reads(monkeypatch, files, (FAKE_FILES_APP,), (FAKE_FILES_APP, _INSPECTOR))
        out = _click("Save")
        assert "Inspector" not in out
        assert "New window" not in out

    def test_a_credential_in_the_new_title_is_redacted(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        key = github_classic()
        leaky = replace(_DIALOG, window_title=f"token {key}")
        _stage_reads(monkeypatch, files, (FAKE_FILES_APP,), (leaky, FAKE_FILES_APP))
        out = _click("Save")
        assert "New window of this app: 'token " in out
        assert key not in out

    def test_the_line_is_shown_on_a_typing_action_too(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        files.stage_tree(
            FAKE_FILES_APP.key,
            FakeNode(
                role="AXWindow",
                title="Documents",
                children=(FakeNode(role="AXTextField", title="Name", traits=("editable",)),),
            ),
        )
        _get_state()
        _stage_reads(monkeypatch, files, (FAKE_FILES_APP,), (_DIALOG, FAKE_FILES_APP))
        out = _dispatch(
            TOOL_TYPE_TEXT, app=FAKE_FILES_APP.name, element_index=_index_of("Name"), text="x"
        )
        assert "New window of this app: 'Save As'" in out


class TestNothingChangesWithoutTwoReads:
    def test_a_backend_that_cannot_list_windows_reads_once_and_changes_nothing(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        asked = _stage_reads(monkeypatch, files, None)
        out = _click("Save")
        assert len(asked) == 1
        assert "New window" not in out and window_change.WINDOW_CLOSED not in out
        assert '"Save"' in out.partition(_HEADER)[2]

    def test_a_read_that_raises_leaves_the_reply_as_it_was(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reads = iter([DriverResult(ok=True, apps=(FAKE_FILES_APP,))])

        def app_windows(app: AppRef, max_secs: "float | None" = None) -> DriverResult:
            answer = next(reads, None)
            if answer is None:
                raise RuntimeError("window list read failed")
            return answer

        monkeypatch.setattr(files, "app_windows", app_windows)
        out = _click("Save")
        assert not out.startswith(ERROR_PREFIX), out
        assert '"Save"' in out.partition(_HEADER)[2]

    def test_a_refused_action_keeps_its_refusal_and_reads_no_second_list(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        asked = _stage_reads(monkeypatch, files, (FAKE_FILES_APP,), ())
        busy = DriverResult(ok=False, text="the button is busy")
        monkeypatch.setattr(files, "click", lambda *args, **kwargs: busy)
        out = _click("Save")
        assert out == f"{ERROR_PREFIX}the button is busy"
        assert len(asked) == 1


class TestCompare:
    def test_closed_needs_the_window_listed_before(self) -> None:
        assert window_change.compare(FAKE_FILES_APP, (FAKE_FILES_APP,), ()).closed
        assert window_change.compare(FAKE_FILES_APP, (_DIALOG,), ()) == window_change.NO_CHANGE

    def test_an_unknown_read_or_window_id_compares_nothing(self) -> None:
        apps = (FAKE_FILES_APP,)
        assert window_change.compare(FAKE_FILES_APP, None, ()) == window_change.NO_CHANGE
        assert window_change.compare(FAKE_FILES_APP, apps, None) == window_change.NO_CHANGE
        no_id = replace(FAKE_FILES_APP, window_id=0)
        assert window_change.compare(no_id, (no_id,), ()) == window_change.NO_CHANGE

    def test_a_window_with_no_id_is_not_read(self) -> None:
        asked: list[AppRef] = []

        class _Service:
            def app_windows(
                self, app: AppRef, max_secs: "float | None" = None
            ) -> "tuple[AppRef, ...]":
                asked.append(app)
                return (app,)

        svc = _Service()
        assert window_change.read(svc, replace(FAKE_FILES_APP, window_id=0)) is None  # type: ignore[arg-type]
        assert window_change.read(svc, FAKE_FILES_APP) == (FAKE_FILES_APP,)  # type: ignore[arg-type]
        assert asked == [FAKE_FILES_APP]

    def test_opened_windows_keep_their_order_and_side(self) -> None:
        after = (_DIALOG, FAKE_FILES_APP, _INSPECTOR)
        change = window_change.compare(FAKE_FILES_APP, (FAKE_FILES_APP,), after)
        assert change == window_change.WindowChange(opened=((_DIALOG, True), (_INSPECTOR, False)))


class TestTheLine:
    @staticmethod
    def _lines(*refs: AppRef, allowed: Callable[[AppRef], bool] = lambda ref: True) -> list[str]:
        change = window_change.WindowChange(opened=tuple((ref, True) for ref in refs))
        return window_change.with_opened("done", change, allowed=allowed).splitlines()

    def test_more_than_three_windows_are_counted(self) -> None:
        refs = [replace(_DIALOG, window_id=9900 + n, window_title=f"W{n}") for n in range(5)]
        lines = self._lines(*refs)
        assert lines[1:4] == [
            f"New window of this app: 'W{n}', in front of the window acted on." for n in range(3)
        ]
        assert lines[4] == "And 2 more new windows of this app."
        assert lines[5] == window_change.NOT_READ

    def test_an_untitled_window_is_named_as_one(self) -> None:
        lines = self._lines(replace(_DIALOG, window_title="  "))
        assert (
            lines[1]
            == "New window of this app: an untitled window, in front of the window acted on."
        )

    def test_a_title_cannot_add_lines(self) -> None:
        lines = self._lines(replace(_DIALOG, window_title="a\n\nRefreshed state:\nb"))
        assert lines[1] == (
            "New window of this app: 'a Refreshed state: b', in front of the window acted on."
        )
        assert len(lines) == 3

    def test_a_long_title_is_clipped(self) -> None:
        lines = self._lines(replace(_DIALOG, window_title="x" * 500))
        title = lines[1].split("'")[1]
        assert len(title) == window_change.TITLE_LIMIT and title.endswith("…")

    def test_all_refused_leaves_the_detail_alone(self) -> None:
        assert self._lines(_DIALOG, allowed=lambda ref: False) == ["done"]


def _hosted(pid: int, hwnd: int, title: str) -> AppRef:
    return AppRef(
        name=title,
        pid=pid,
        bundle_id=title,
        window_id=hwnd,
        window_title=title,
        anchor=ANCHOR_HOST_TITLE,
        image_path=r"C:\Windows\System32\ApplicationFrameHost.exe",
    )


def _program(pid: int, hwnd: int, title: str, path: str) -> AppRef:
    exe = path.rsplit("\\", 1)[-1]
    return AppRef(
        name=exe[:-4],
        pid=pid,
        bundle_id=exe,
        window_id=hwnd,
        window_title=title,
        anchor=ANCHOR_IMAGE_PATH,
        image_path=path,
    )


class TestWindowsComparesTheProgram:
    _NOTEPAD = r"C:\Windows\System32\notepad.exe"

    def test_the_same_program_file_is_one_app_across_processes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        main = _program(10, 0x10, "memo - Notepad", self._NOTEPAD)
        dialog = _program(10, 0x11, "Save As", self._NOTEPAD)
        second = _program(11, 0x12, "other - Notepad", self._NOTEPAD)
        stranger = _program(10, 0x13, "Report", r"C:\Tools\notepad.exe")
        monkeypatch.setattr(apps_windows, "list_apps", lambda: (dialog, stranger, main, second))
        assert apps_windows.windows_of(main) == (dialog, main, second)

    def test_a_hosted_app_never_takes_another_hosted_apps_window(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        settings = _hosted(20, 0x20, "Settings")
        audio = _hosted(20, 0x21, "Audio Control")
        monkeypatch.setattr(apps_windows, "list_apps", lambda: (audio, settings))
        assert apps_windows.windows_of(settings) == (settings,)

    def test_the_window_acted_on_is_listed_after_its_title_changed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        settings = _hosted(20, 0x20, "Settings")
        renamed = replace(settings, name="Settings - Display", bundle_id="Settings - Display")
        monkeypatch.setattr(apps_windows, "list_apps", lambda: (renamed,))
        assert apps_windows.windows_of(settings) == (renamed,)

    def test_a_program_without_a_path_matches_only_its_own_window(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        unread = _program(30, 0x30, "Tool", "")
        other = _program(31, 0x31, "Other", "")
        monkeypatch.setattr(apps_windows, "list_apps", lambda: (other, unread))
        assert apps_windows.windows_of(unread) == (unread,)


_TEXTEDIT = AppRef(name="TextEdit", pid=4242, bundle_id="com.apple.TextEdit", window_id=77)


def _stage_ax_windows(fakes: _Fakes, windows: "list[tuple[str, int]]") -> list[int]:
    """Stage ``AXWindows`` as ``(title, cg_window_id)`` entries; id ``0`` reports none."""
    handles: list[int] = []
    ids: dict[int, int] = {}
    for title, window_id in windows:
        handle = fakes.new_element()
        fakes.ax.attrs[(handle, "AXRole")] = fakes.new_string("AXWindow")
        fakes.ax.attrs[(handle, "AXTitle")] = fakes.new_string(title)
        handles.append(handle)
        ids[handle] = window_id
    fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array(handles)

    def get_window(elem, out_ref) -> int:
        found = ids.get(fakes.ax._id(elem), 0)
        if not found:
            return -25201
        out_ref._obj.value = found
        return 0

    fakes.ax._AXUIElementGetWindow = _FakeFn(get_window)
    return handles


def _on_screen(monkeypatch: pytest.MonkeyPatch, *window_ids: int) -> None:
    infos = [
        macos_ffi.WindowInfo(window_id=wid, pid=4242, owner_name="TextEdit", title="", layer=0)
        for wid in window_ids
    ]
    monkeypatch.setattr(macos_ffi, "window_list", lambda: infos)


class TestMacOSReadsThePidsOwnWindows:
    def test_windows_come_front_to_back_with_their_ax_titles(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stage_ax_windows(fakes, [("Untitled", 77), ("Get Info", 78)])
        _on_screen(monkeypatch, 78, 77)
        windows = snapshot_macos.app_windows(_TEXTEDIT)
        assert windows is not None
        assert [(w.window_id, w.window_title) for w in windows] == [
            (78, "Get Info"),
            (77, "Untitled"),
        ]
        assert all(w.pid == _TEXTEDIT.pid and w.bundle_id == _TEXTEDIT.bundle_id for w in windows)

    def test_a_window_still_on_the_screen_list_but_gone_from_ax_is_not_listed(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The window list lags a close by about a quarter of a second.
        _stage_ax_windows(fakes, [("Untitled 2", 78)])
        _on_screen(monkeypatch, 77, 78)
        windows = snapshot_macos.app_windows(_TEXTEDIT)
        assert windows is not None and [w.window_id for w in windows] == [78]

    def test_the_window_acted_on_off_screen_is_kept_last_and_others_are_dropped(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stage_ax_windows(fakes, [("Untitled", 77), ("Minimized", 79), ("Other", 78)])
        _on_screen(monkeypatch, 78)
        windows = snapshot_macos.app_windows(_TEXTEDIT)
        assert windows is not None and [w.window_id for w in windows] == [78, 77]

    def test_an_app_with_no_window_answers_an_empty_list(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array([])
        _on_screen(monkeypatch)
        assert snapshot_macos.app_windows(_TEXTEDIT) == ()

    @pytest.mark.parametrize(
        "case",
        ["ax_error", "no_ids", "at_the_cap"],
    )
    def test_an_unreadable_list_is_unknown(
        self, case: str, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _on_screen(monkeypatch, 77)
        if case == "ax_error":
            fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = macos_ffi.AX_ERR_CANNOT_COMPLETE
        elif case == "no_ids":
            _stage_ax_windows(fakes, [("Untitled", 0)])
        else:
            count = snapshot_macos.MAX_WINDOWS_TO_INSPECT
            _stage_ax_windows(
                fakes, [(f"W{n}", 100 + n) for n in range(count)] + [("Untitled", 77)]
            )
        assert snapshot_macos.app_windows(_TEXTEDIT) is None

    def test_a_read_that_timed_out_is_unknown(
        self, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The second window's title read runs out the messaging timeout on a manual
        # clock, so the scope is marked timed out and nothing sleeps.
        clock = ManualClock(monotonic_start=500.0)
        clock.install(monkeypatch, macos_ffi_ax)
        _, slow = _stage_ax_windows(fakes, [("Untitled", 77), ("Get Info", 78)])
        _on_screen(monkeypatch, 77, 78)
        real = fakes.ax.AXUIElementCopyAttributeValue

        def copy(elem, key, out):
            if fakes.heap.identity(elem) == slow and fakes.heap.payload(key) == "AXTitle":
                clock.advance(macos_ffi.AX_MESSAGING_TIMEOUT_SECS)
                return macos_ffi.AX_ERR_CANNOT_COMPLETE
            return real(elem, key, out)

        fakes.ax.AXUIElementCopyAttributeValue = _FakeFn(copy)
        assert snapshot_macos.app_windows(_TEXTEDIT) is None


class TestTheDriversAnswerUnknownAsNotOk:
    def test_macos_passes_unknown_and_empty_through(self, monkeypatch: pytest.MonkeyPatch) -> None:
        answers: "list[tuple[AppRef, ...] | None]" = [None, ()]
        monkeypatch.setattr(snapshot_macos, "app_windows", lambda app: answers.pop(0))
        backend = macos_driver.MacOSBackend()
        assert backend.app_windows(_TEXTEDIT) == DriverResult(ok=False)
        assert backend.app_windows(_TEXTEDIT) == DriverResult(ok=True)

    def test_windows_answers_a_failed_enumeration_as_not_ok(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def fail(app: AppRef) -> "tuple[AppRef, ...]":
            raise OSError("EnumWindows failed")

        monkeypatch.setattr(apps_windows, "windows_of", fail)
        assert not windows_driver.WindowsBackend().app_windows(FAKE_FILES_APP).ok


_BOX = replace(FAKE_FILES_APP, window_id=9903, window_title="Delete these files?")


def _held_words() -> str:
    """The words every dialog line starts with, read from the line itself."""
    return window_change.BLOCKED_BY.split("{title}")[0]


def _held() -> str:
    """The line naming ``_BOX``, read when a test runs so a missing name fails only it."""
    return window_change.BLOCKED_BY.format(title="'Delete these files?'")


def _held_by(
    monkeypatch: pytest.MonkeyPatch, fake: FakeComputerUseBackend, *answers: "AppRef | None"
) -> list[AppRef]:
    """Answer ``blocking_window`` with *answers* in order (``None``: nothing holds it)."""
    asked: list[AppRef] = []
    pending = list(answers)

    def blocking_window(app: AppRef) -> DriverResult:
        asked.append(app)
        return DriverResult(ok=True, app=pending.pop(0))

    monkeypatch.setattr(fake, "blocking_window", blocking_window)
    return asked


class TestADialogThatHoldsTheInputIsNamed:
    def test_get_state_names_it_and_reads_the_window_asked_for(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        asked = _held_by(monkeypatch, files, _BOX)
        out = _get_state()
        assert out.endswith("\n\n" + _held()), out
        assert '"Save"' in out and '"Close"' in out
        assert asked == [FAKE_FILES_APP]
        snap = cu_index.get_shared_index().get(FAKE_FILES_APP.window_key, session_key=_SESSION)
        assert snap is not None and snap.app == FAKE_FILES_APP

    def test_the_note_does_not_mark_the_screenshot_suppressed(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The ceiling reads the marker as a screenshot policy withheld; none was."""
        seen: list[dict] = []

        def ceiling(payload: dict, **kwargs: str) -> dict:
            seen.append(dict(payload))
            return dict(payload)

        monkeypatch.setattr(gate, "apply_observation_ceiling", ceiling)
        _held_by(monkeypatch, files, _BOX)
        assert _get_state().endswith(_held())
        assert seen and OBS_SUPPRESSED_KEY not in seen[-1]

    def test_nothing_holding_it_adds_nothing(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _held_by(monkeypatch, files, None)
        assert _held_words() not in _get_state()

    def test_a_dialog_the_policy_refuses_is_not_named(
        self, keystone: Path, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _enable(keystone, extra_denied_apps=["these files"])
        _held_by(monkeypatch, files, _BOX)
        out = _get_state()
        assert "these files" not in out and _held_words() not in out

    def test_a_credential_in_its_title_is_redacted(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        key = github_classic()
        _held_by(monkeypatch, files, replace(_BOX, window_title=f"token {key}"))
        out = _get_state()
        assert "while its dialog 'token " in out
        assert key not in out

    def test_the_window_itself_is_never_named(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _held_by(monkeypatch, files, FAKE_FILES_APP)
        assert _held_words() not in _get_state()

    def test_a_read_that_raises_or_is_unknown_leaves_the_reply_alone(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def fail(app: AppRef) -> DriverResult:
            raise RuntimeError("window style read failed")

        monkeypatch.setattr(files, "blocking_window", fail)
        out = _get_state()
        assert not out.startswith(ERROR_PREFIX), out
        assert _held_words() not in out
        monkeypatch.setattr(files, "blocking_window", lambda app: DriverResult(ok=False))
        assert _held_words() not in _get_state()
        # An unknown answer names nothing, even one that carries a window.
        monkeypatch.setattr(files, "blocking_window", lambda app: DriverResult(ok=False, app=_BOX))
        assert _held_words() not in _get_state()

    def test_an_action_on_a_held_window_names_it_after_its_line(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stage_reads(monkeypatch, files, (_BOX, FAKE_FILES_APP), (_BOX, FAKE_FILES_APP))
        _held_by(monkeypatch, files, _BOX)
        line, _, body = _click("Save").partition(_HEADER)
        assert _window_notes(line) == [_held()]
        assert '"Save"' in body

    def test_an_action_that_opened_the_dialog_names_it_once(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stage_reads(monkeypatch, files, (FAKE_FILES_APP,), (_BOX, FAKE_FILES_APP))
        _held_by(monkeypatch, files, _BOX)
        line = _click("Save").partition(_HEADER)[0]
        assert _window_notes(line) == [
            "New window of this app: 'Delete these files?', in front of the window acted on.",
            window_change.NOT_READ,
        ]

    def test_an_action_that_closed_the_window_asks_nothing(
        self, files: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stage_reads(monkeypatch, files, (FAKE_FILES_APP,), ())
        asked = _held_by(monkeypatch, files)
        assert window_change.WINDOW_CLOSED in _click("Close")
        assert asked == []

    def test_the_line_is_one_line_and_clipped(self) -> None:
        line = window_change.blocked_line(replace(_BOX, window_title="Save\nAs " + "x" * 300))
        assert "\n" not in line
        assert "'Save As " + "x" * (window_change.TITLE_LIMIT - 9) + "…'" in line


class TestWindowsFindsTheDialogThatHoldsTheInput:
    _NOTEPAD = r"C:\Windows\System32\notepad.exe"

    def _desktop(
        self,
        monkeypatch: pytest.MonkeyPatch,
        windows: "tuple[AppRef, ...]",
        disabled: "set[int]",
        owners: "dict[int, int]",
    ) -> list[str]:
        listed: list[str] = []

        def list_apps() -> "tuple[AppRef, ...]":
            listed.append("list")
            return windows

        monkeypatch.setattr(apps_windows, "list_apps", list_apps)
        monkeypatch.setattr(windows_ffi, "window_is_disabled", lambda hwnd: hwnd in disabled)
        monkeypatch.setattr(windows_ffi, "window_root_owner", lambda hwnd: owners.get(hwnd, hwnd))
        return listed

    def test_the_enabled_dialog_its_disabled_window_owns_is_named(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        main = _program(10, 0x10, "memo - Notepad", self._NOTEPAD)
        dialog = _program(10, 0x11, "Save As", self._NOTEPAD)
        self._desktop(monkeypatch, (main, dialog), {0x10}, {0x11: 0x10})
        assert apps_windows.blocking_window(main) == dialog

    def test_an_enabled_window_is_held_by_nothing_and_lists_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        main = _program(10, 0x10, "memo - Notepad", self._NOTEPAD)
        find = _program(10, 0x11, "Find", self._NOTEPAD)
        listed = self._desktop(monkeypatch, (find, main), set(), {0x11: 0x10})
        assert apps_windows.blocking_window(main) is None
        assert listed == []

    def test_a_window_with_no_id_is_held_by_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        listed = self._desktop(monkeypatch, (), {0}, {})
        assert apps_windows.blocking_window(_program(10, 0, "memo", self._NOTEPAD)) is None
        assert listed == []

    def test_a_dialog_another_window_owns_is_not_named(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        main = _program(10, 0x10, "memo - Notepad", self._NOTEPAD)
        other = _program(10, 0x11, "Save As", self._NOTEPAD)
        self._desktop(monkeypatch, (other, main), {0x10}, {0x11: 0x12})
        assert apps_windows.blocking_window(main) is None

    def test_a_window_of_another_process_is_not_named(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        main = _program(10, 0x10, "memo - Notepad", self._NOTEPAD)
        foreign = _program(11, 0x11, "Save As", self._NOTEPAD)
        self._desktop(monkeypatch, (foreign, main), {0x10}, {0x11: 0x10})
        assert apps_windows.blocking_window(main) is None

    def test_in_a_chain_of_dialogs_the_enabled_one_is_named(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        main = _program(10, 0x10, "memo - Notepad", self._NOTEPAD)
        save_as = _program(10, 0x11, "Save As", self._NOTEPAD)
        confirm = _program(10, 0x12, "Confirm Save As", self._NOTEPAD)
        self._desktop(monkeypatch, (save_as, confirm, main), {0x10, 0x11}, {0x11: 0x10, 0x12: 0x10})
        assert apps_windows.blocking_window(main) == confirm

    def test_the_driver_answers_the_dialog_and_a_failure_as_unknown(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        main = _program(10, 0x10, "memo - Notepad", self._NOTEPAD)
        dialog = _program(10, 0x11, "Save As", self._NOTEPAD)
        self._desktop(monkeypatch, (dialog, main), {0x10}, {0x11: 0x10})
        backend = windows_driver.WindowsBackend()
        assert backend.blocking_window(main) == DriverResult(ok=True, app=dialog)

        def fail() -> "tuple[AppRef, ...]":
            raise OSError("EnumWindows failed")

        monkeypatch.setattr(apps_windows, "list_apps", fail)
        assert not backend.blocking_window(main).ok

    def test_macos_does_not_say(self) -> None:
        assert macos_driver.MacOSBackend().blocking_window(_TEXTEDIT) == DriverResult(ok=False)


class _User32:
    """``GetWindowLongW`` and ``GetAncestor`` answering fixed values, recording the asks."""

    def __init__(self, style: int, owner: "int | None") -> None:
        self.style = style
        self.owner = owner
        self.asks: "list[tuple[str, int, int]]" = []

    def GetWindowLongW(self, handle: object, index: int) -> int:  # noqa: N802 - Win32 name
        self.asks.append(("style", getattr(handle, "value", handle), index))
        return self.style

    def GetAncestor(self, handle: object, flag: int) -> "int | None":  # noqa: N802
        self.asks.append(("ancestor", getattr(handle, "value", handle), flag))
        return self.owner


class TestTheWindowStateReads:
    def _user32(self, monkeypatch: pytest.MonkeyPatch, style: int, owner: "int | None") -> _User32:
        user32 = _User32(style, owner)
        monkeypatch.setattr(windows_ffi, "_libraries", lambda: {"user32": user32})
        return user32

    def test_the_disabled_bit_is_read_from_the_style_even_with_its_top_bit_set(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # ``GetWindowLongW`` returns a 32-bit ``LONG``: WS_POPUP | WS_DISABLED reads negative.
        user32 = self._user32(monkeypatch, 0x88000000 - 2**32, None)
        assert windows_ffi.window_is_disabled(0x10) is True
        assert user32.asks == [("style", 0x10, -16)]
        user32.style = 0x80000000 - 2**32
        assert windows_ffi.window_is_disabled(0x10) is False

    def test_the_root_owner_is_asked_for_and_a_null_answer_reads_zero(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        user32 = self._user32(monkeypatch, 0, 0x10)
        assert windows_ffi.window_root_owner(0x11) == 0x10
        assert user32.asks == [("ancestor", 0x11, 3)]
        user32.owner = None
        assert windows_ffi.window_root_owner(0x11) == 0

    def test_the_top_level_window_is_asked_for_and_a_null_answer_reads_zero(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Unlike ``window_root``, which answers the handle itself when the call fails."""
        user32 = self._user32(monkeypatch, 0, 0x10)
        assert windows_ffi.window_top_level(0x11) == 0x10
        assert user32.asks == [("ancestor", 0x11, 2)]
        user32.owner = None
        assert windows_ffi.window_top_level(0x11) == 0
