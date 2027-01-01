"""An app that comes to the front during a call is named in that call's result and audited.

Computer use asks for no foreground on its default path, but the app it drives can
bring itself forward while it handles an action or as it finishes starting, and the
user's next keystrokes then go to it. ``focus_guard`` holds the rule, each backend
supplies the probe (``ComputerUseBackend.frontmost``), and the service says it once.
Pinned here, with fake probes and an injected wait:

* **Identity is positive.** A take is the target reading "not in front" before and
  "in front" after. Unknown on either side claims nothing.
* **Only from behind.** A target already in front, or one the driver already said
  took the focus, is not read again, so one take is said once.
* **A launch is watched through its settle.** Read when the window appears and on each
  launch poll until the settle has passed; the first "in front" is a take.
* **The operator's record carries the cause and the outcome.** The cause is the call's
  own, whatever input the session saw during it.

**Windows.** ``focus_guard`` holds the rule and each backend supplies the probe. The Windows driver
answers ``frontmost`` from the foreground window's root, compared with the target's
``AppRef.window_id`` (a window, never a pid). Runs on every platform: the read goes
through a fake ``user32`` behind a flipped ``platform_compat.IS_WINDOWS``.
"""

from __future__ import annotations

import ast
import ctypes
import importlib
from contextlib import nullcontext
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest
import test_computer_use_focus_take_audit as audit_suite
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401 -- fixtures by name
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable, _get_state
from test_computer_use_focus_take_audit import _pressable_index, _search_index, _taking

from kiro_crew import platform_compat
from kiro_crew.computer_use import (
    apps_macos,
    effect,
    focus_guard,
    launch_macos,
    macos_driver,
    macos_ffi,
    structured,
)
from kiro_crew.computer_use import types as cu_types
from kiro_crew.computer_use.backend import ComputerUseBackend
from kiro_crew.computer_use.focus_guard import (
    CAUSE_ACTION,
    CAUSE_LAUNCH,
    LAUNCH_ACTIVATION_SETTLE_SECS,
    NOTE_CAME_TO_FRONT,
    OUTCOME_LEFT,
    took_front,
    watch_launch,
)
from kiro_crew.computer_use.index import SnapshotIndex
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.macos_driver import MacOSBackend
from kiro_crew.computer_use.service import (
    ActionDetail,
    ActionRefused,
    ComputerUseService,
    reported_focus_cause,
    reported_focus_take,
)
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    LAUNCH_POLL_INTERVAL_SECS,
    TOOL_CLICK,
    TOOL_LAUNCH_APP,
    TOOL_TYPE_TEXT,
    AppRef,
    ComputerUseError,
    DriverResult,
    ElementRec,
    LaunchIdentity,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.testing.fake_computer_use import (
    FAKE_DRAW_APP,
    FAKE_FILES_APP,
    FakeComputerUseBackend,
)

# The audit suite's recorder, requested by name.
trail = audit_suite.trail

_FOCUS_KIND = "computer_use_focus"


class _Probe:
    """A frontmost probe that answers from a script and counts its reads."""

    def __init__(self, *answers: "bool | None") -> None:
        self.answers = list(answers)
        self.reads = 0

    def __call__(self, app=None) -> "bool | None":
        self.reads += 1
        if len(self.answers) > 1:
            return self.answers.pop(0)
        return self.answers[0]


def _service(backend: object, waits: "list[float] | None" = None) -> ComputerUseService:
    sink = waits if waits is not None else []
    return ComputerUseService(
        backend=backend, idx=SnapshotIndex(), wait=sink.append  # type: ignore[arg-type]
    )


def _probed(probe: _Probe) -> FakeComputerUseBackend:
    backend = FakeComputerUseBackend()
    backend.frontmost = probe  # type: ignore[method-assign]
    return backend


# ── the rule ──


class TestTheRule:
    @pytest.mark.parametrize("before", [True, False, None])
    @pytest.mark.parametrize("after", [True, False, None])
    def test_only_behind_then_in_front_is_a_take(self, before, after):
        assert took_front(before, after) is (before is False and after is True)


class TestTheLaunchWatch:
    def test_an_app_in_front_when_its_window_appears_is_a_take_at_once(self):
        waits: list[float] = []
        assert watch_launch(_Probe(True), waits.append) is True
        assert waits == []

    def test_an_app_that_comes_forward_on_a_later_poll_is_a_take(self):
        waits: list[float] = []
        probe = _Probe(False, True)
        assert watch_launch(probe, waits.append) is True
        assert waits == [LAUNCH_POLL_INTERVAL_SECS]
        assert probe.reads == 2

    def test_an_app_that_stays_behind_is_read_through_the_settle_and_no_longer(self):
        waits: list[float] = []
        probe = _Probe(False)
        assert watch_launch(probe, waits.append) is False
        assert sum(waits) == pytest.approx(LAUNCH_ACTIVATION_SETTLE_SECS)
        assert set(waits) == {LAUNCH_POLL_INTERVAL_SECS}
        # Once when the window appears, then after each poll.
        assert probe.reads == len(waits) + 1

    @pytest.mark.parametrize("answers", [(None,), (False, None), (False, False, None)])
    def test_an_unknown_read_stops_the_watch_and_claims_nothing(self, answers):
        waits: list[float] = []
        probe = _Probe(*answers)
        assert watch_launch(probe, waits.append) is False
        assert probe.reads == len(answers)


# ── the probe each backend supplies ──


class TestTheProbe:
    def test_the_default_is_unknown(self):
        assert FakeComputerUseBackend().frontmost(FAKE_FILES_APP) is None
        assert ComputerUseBackend.frontmost(FakeComputerUseBackend(), FAKE_FILES_APP) is None

    @pytest.mark.parametrize("answer", [True, False, None])
    def test_macos_reads_the_one_frontmost_probe(self, monkeypatch, answer):
        asked: list[int] = []
        monkeypatch.setattr(apps_macos, "is_frontmost", lambda pid: asked.append(pid) or answer)
        assert MacOSBackend().frontmost(FAKE_FILES_APP) is answer
        assert asked == [FAKE_FILES_APP.pid]

    def test_a_probe_that_raises_reads_as_unknown(self):
        def _boom(app):
            raise RuntimeError("probe failed")

        backend = FakeComputerUseBackend()
        backend.frontmost = _boom  # type: ignore[method-assign]
        assert _service(backend).frontmost(FAKE_FILES_APP) is None


# ── the service says it once ──


class TestTheServiceSaysItOnce:
    def test_a_target_that_came_forward_is_said_and_carried(self):
        probe = _Probe(True)
        detail = _service(_probed(probe)).front_take(
            FAKE_FILES_APP, False, ActionDetail("clicked element 3")
        )
        assert detail == f"clicked element 3; {NOTE_CAME_TO_FRONT}"
        assert reported_focus_take(detail) is True
        assert reported_focus_cause(detail) == CAUSE_ACTION
        assert probe.reads == 1

    @pytest.mark.parametrize("before", [True, None])
    def test_a_target_not_behind_at_the_start_is_not_read_again(self, before):
        probe = _Probe(True)
        detail = ActionDetail("clicked element 3")
        assert _service(_probed(probe)).front_take(FAKE_FILES_APP, before, detail) is detail
        assert probe.reads == 0

    def test_a_take_the_driver_already_reported_is_not_said_twice(self):
        probe = _Probe(True)
        detail = ActionDetail("typed 2 character(s)", focus_take=True)
        assert _service(_probed(probe)).front_take(FAKE_FILES_APP, False, detail) is detail
        assert probe.reads == 0

    def test_a_possible_take_the_guard_sees_becomes_a_take(self):
        detail = ActionDetail("typed 2 character(s)", focus_take=None)
        out = _service(_probed(_Probe(True))).front_take(FAKE_FILES_APP, False, detail)
        assert out.endswith(NOTE_CAME_TO_FRONT)
        assert reported_focus_take(out) is True

    @pytest.mark.parametrize("after", [False, None])
    def test_a_target_still_behind_or_unknown_after_claims_nothing(self, after):
        detail = ActionDetail("clicked element 3")
        assert _service(_probed(_Probe(after))).front_take(FAKE_FILES_APP, False, detail) is detail

    def test_the_note_joins_the_other_notes_and_the_effect_line_stays_last(self):
        """The take is a note like the pointer and focus ones, so it goes before the
        Effect line, which stays the one line that ends the confirmation."""
        svc = _service(_probed(_Probe(True)))
        sent = svc.type_text(FAKE_FILES_APP, ElementRec(index=3, role="x"), "hi")
        out = svc.front_take(FAKE_FILES_APP, False, sent)
        notes, _, last = out.rpartition("\n")
        assert notes == f"{sent.head}; {NOTE_CAME_TO_FRONT}"
        assert last == sent.effect_line == effect.line(None)
        assert out.count(effect.EFFECT_PREFIX) == 1
        assert reported_focus_take(out) is True


class TestTheLaunchSaysIt:
    def test_an_app_that_came_forward_as_it_started_is_said_as_a_launch_take(self):
        waits: list[float] = []
        text, app = _service(_probed(_Probe(False, True)), waits).launch_app(FAKE_DRAW_APP.name)
        assert app is not None and app.pid == FAKE_DRAW_APP.pid
        assert text.endswith(f"; {NOTE_CAME_TO_FRONT}")
        assert reported_focus_take(text) is True
        assert reported_focus_cause(text) == CAUSE_LAUNCH
        assert waits == [LAUNCH_POLL_INTERVAL_SECS]

    @pytest.mark.parametrize("answer", [False, None])
    def test_an_app_that_stayed_behind_or_reads_unknown_claims_nothing(self, answer):
        text, app = _service(_probed(_Probe(answer))).launch_app(FAKE_DRAW_APP.name)
        assert app is not None
        assert NOTE_CAME_TO_FRONT not in text
        assert reported_focus_take(text) is False

    def test_an_app_already_in_front_before_its_launch_is_not_a_take(self, monkeypatch):
        """A macOS app whose last window is closed stays the app in front."""
        spawned: list[str] = []
        who = LaunchIdentity(display="Notes", key="com.apple.Notes")
        window = AppRef(name="Notes", pid=42, bundle_id=who.key, window_id=7)
        monkeypatch.setattr(launch_macos, "resolve_target", lambda _q: ("/x/Notes.app", "Notes"))
        monkeypatch.setattr(launch_macos, "target_identity", lambda _t, _n: who)
        monkeypatch.setattr(launch_macos, "spawn_detached", spawned.append)
        monkeypatch.setattr(macos_driver, "_running_app", lambda _who: window if spawned else None)
        monkeypatch.setattr(apps_macos, "runs_unusable", lambda _who: False)
        monkeypatch.setattr(apps_macos, "is_frontmost", lambda _pid: True)
        # raising=False: without the pre-launch read, this fails on the assertions below.
        monkeypatch.setattr(apps_macos, "launched_is_front", lambda _who: True, raising=False)
        text, app = _service(MacOSBackend()).launch_app("Notes")
        assert app == window
        assert NOTE_CAME_TO_FRONT not in text
        assert reported_focus_take(text) is False

    @pytest.mark.parametrize("already", [True, False])
    def test_the_macos_launch_asks_who_is_in_front_before_it_spawns(self, monkeypatch, already):
        order: list[str] = []
        who = LaunchIdentity(display="Notes", key="com.apple.Notes")
        window = AppRef(name="Notes", pid=42, bundle_id=who.key, window_id=7)
        monkeypatch.setattr(launch_macos, "resolve_target", lambda _q: ("/x/Notes.app", "Notes"))
        monkeypatch.setattr(launch_macos, "target_identity", lambda _t, _n: who)
        monkeypatch.setattr(launch_macos, "spawn_detached", lambda _t: order.append("spawn"))
        monkeypatch.setattr(structured, "gate", lambda: order.append("gate"))
        monkeypatch.setattr(
            macos_driver, "_running_app", lambda _who: window if "spawn" in order else None
        )
        monkeypatch.setattr(apps_macos, "runs_unusable", lambda _who: False)
        monkeypatch.setattr(
            apps_macos, "launched_is_front", lambda asked: order.append(asked.key) or already
        )
        result = MacOSBackend().launch_app("Notes")
        assert result.ok, result.text
        assert result.was_front is already
        # The stop gate stays the last step before the spawn, after the read.
        assert order == [who.key, "gate", "spawn"]

    @pytest.mark.parametrize(
        ("focused", "bundle_id", "frontmost", "answer"),
        [
            (42, "com.apple.Notes", True, True),
            (42, "com.apple.TextEdit", True, False),
            (42, "com.apple.Notes", False, False),
            (42, "com.apple.Notes", None, False),
            (0, "com.apple.Notes", True, False),
        ],
        ids=["it is", "another app", "only has the keys", "unread front", "unread focus"],
    )
    def test_already_in_front_needs_the_focused_app_to_be_it_and_frontmost(
        self, monkeypatch, focused, bundle_id, frontmost, answer
    ):
        monkeypatch.setattr(macos_ffi, "ax_system_wide", lambda: nullcontext("system"))
        monkeypatch.setattr(macos_ffi, "ax_owned_attr", lambda *_a: nullcontext(("app", 0)))
        monkeypatch.setattr(macos_ffi, "ax_pid", lambda _elem: focused)
        monkeypatch.setattr(
            apps_macos,
            "resolve_identity",
            lambda _pid: apps_macos.AppIdentity(bundle_id=bundle_id, display_name="x"),
        )
        monkeypatch.setattr(apps_macos, "is_frontmost", lambda _pid: frontmost)
        who = LaunchIdentity(display="Notes", key="com.apple.Notes")
        assert apps_macos.launched_is_front(who) is answer

    def test_a_focused_app_that_cannot_be_read_is_not_already_in_front(self, monkeypatch):
        def _boom():
            raise OSError("no frameworks here")

        monkeypatch.setattr(macos_ffi, "ax_system_wide", _boom)
        assert apps_macos.launched_is_front(LaunchIdentity(display="Notes")) is False

    def test_a_launch_with_no_window_is_not_watched(self):
        probe = _Probe(True)
        backend = _probed(probe)
        backend.launched_with_window = False
        text, app = _service(backend).launch_app(FAKE_DRAW_APP.name)
        assert app is None
        assert NOTE_CAME_TO_FRONT not in text
        assert probe.reads == 0


# ── through the dispatcher, with the operator's record ──


class TestARefusalSaysItToo:
    def test_a_driver_refusal_whose_target_came_forward_says_it(self) -> None:
        waits: list[float] = []
        svc = _service(_probed(_Probe(True)), waits)
        refused = ActionRefused("the press failed")
        out = svc.refused_take(FAKE_FILES_APP, False, refused)
        assert isinstance(out, ActionRefused)
        assert str(out) == f"the press failed; {NOTE_CAME_TO_FRONT}"
        assert reported_focus_take(out) is True
        assert waits == [cu_types.POST_ACTION_SETTLE_SECS]

    @pytest.mark.parametrize(
        ("front", "exc"),
        [
            (False, ComputerUseError("refused before the driver ran")),
            (False, ActionRefused("the focus write took it", focus_take=True)),
            (True, ActionRefused("the press failed")),
        ],
    )
    def test_no_read_without_a_driver_refusal_from_behind(self, front, exc) -> None:
        probe = _Probe(True)
        out = _service(_probed(probe)).refused_take(FAKE_FILES_APP, front, exc)
        assert out is exc
        assert probe.reads == 0

    def test_a_target_still_behind_keeps_the_refusal(self) -> None:
        refused = ActionRefused("the press failed")
        svc = _service(_probed(_Probe(False)))
        assert svc.refused_take(FAKE_FILES_APP, False, refused) is refused


def _resources(take: str, cause: str, app: str) -> str:
    return f"focus={take} cause={cause} outcome={OUTCOME_LEFT} app={app}"


class TestTheDispatcher:
    def test_a_click_whose_target_came_forward_says_it_and_records_it(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, trail
    ):
        _enable(keystone)
        _get_state()
        probe = _Probe(False, True)
        fake_backend.frontmost = probe  # type: ignore[method-assign]
        result = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=_pressable_index())
        assert not result.startswith(ERROR_PREFIX), result
        assert result.count(NOTE_CAME_TO_FRONT) == 1
        (row,) = trail.of_kind(_FOCUS_KIND)
        assert row["resources"] == _resources("taken", CAUSE_ACTION, FAKE_FILES_APP.label)
        assert probe.reads == 2
        header, _, _ = result.partition("\n\nRefreshed state:")
        notes, _, last = header.rpartition("\n")
        assert notes.endswith(f"; {NOTE_CAME_TO_FRONT}"), header
        assert last.startswith(effect.EFFECT_PREFIX), header
        assert header.count(effect.EFFECT_PREFIX) == 1

    def test_a_refusal_whose_target_came_forward_says_it_and_records_it(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, trail
    ):
        _taking(fake_backend, "type_text", False, refuse="the keystrokes were not sent")
        _enable(keystone)
        _get_state()
        fake_backend.frontmost = _Probe(False, True)  # type: ignore[method-assign]
        result = _dispatch(
            TOOL_TYPE_TEXT, app=FAKE_FILES_APP.name, element_index=_search_index(), text="hi"
        )
        assert result.startswith(ERROR_PREFIX)
        assert result.count(NOTE_CAME_TO_FRONT) == 1
        (row,) = trail.of_kind(_FOCUS_KIND)
        assert row["resources"] == _resources("taken", CAUSE_ACTION, FAKE_FILES_APP.label)

    def test_a_target_already_in_front_says_and_records_nothing(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, trail
    ):
        _enable(keystone)
        _get_state()
        probe = _Probe(True)
        fake_backend.frontmost = probe  # type: ignore[method-assign]
        result = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=_pressable_index())
        assert NOTE_CAME_TO_FRONT not in result
        assert trail.of_kind(_FOCUS_KIND) == []
        assert probe.reads == 1

    def test_a_keyboard_take_is_said_once(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, trail
    ):
        _taking(fake_backend, "type_text", True)
        _enable(keystone)
        _get_state()
        fake_backend.frontmost = _Probe(False, True)  # type: ignore[method-assign]
        result = _dispatch(
            TOOL_TYPE_TEXT, app=FAKE_FILES_APP.name, element_index=_search_index(), text="hi"
        )
        assert cu_types.NOTE_FOCUS_TAKEN in result
        assert NOTE_CAME_TO_FRONT not in result
        (row,) = trail.of_kind(_FOCUS_KIND)
        assert row["resources"] == _resources("taken", CAUSE_ACTION, FAKE_FILES_APP.label)

    def test_a_launch_that_came_forward_says_it_and_records_a_launch_take(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, trail
    ):
        _enable(keystone)
        fake_backend.frontmost = _Probe(True)  # type: ignore[method-assign]
        result = _dispatch(TOOL_LAUNCH_APP, app=FAKE_DRAW_APP.name)
        assert not result.startswith(ERROR_PREFIX), result
        assert result.count(NOTE_CAME_TO_FRONT) == 1
        (row,) = trail.of_kind(_FOCUS_KIND)
        assert row["resources"] == _resources("taken", CAUSE_LAUNCH, FAKE_DRAW_APP.label)
        assert row["tool_name"] == f"{cu_types.AUDIT_TOOL_PREFIX}{TOOL_LAUNCH_APP}"

    def test_a_launch_on_a_driver_without_a_probe_says_and_records_nothing(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, trail
    ):
        _enable(keystone)
        result = _dispatch(TOOL_LAUNCH_APP, app=FAKE_DRAW_APP.name)
        assert not result.startswith(ERROR_PREFIX), result
        assert NOTE_CAME_TO_FRONT not in result
        assert trail.of_kind(_FOCUS_KIND) == []


#: Standard-library modules that do no I/O when imported or used, the only ones the rule
#: module may name besides the shared constants.
_IO_FREE_STDLIB = frozenset({"__future__", "typing", "collections.abc", "dataclasses", "enum"})


def test_the_guard_does_no_io():
    """The rule module imports only I/O-free standard modules and the shared constants."""
    tree = ast.parse(Path(focus_guard.__file__).read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module, ast.dump(node)
            modules.add(node.module)
    assert modules
    for module in modules:
        assert module in _IO_FREE_STDLIB or module.startswith(
            "kiro_crew.computer_use.types"
        ), module


# ── Windows: the foreground root ──


def _reads() -> Any:
    """The Windows reads module, imported when a test runs rather than at collection."""
    return importlib.import_module("kiro_crew.computer_use.windows_foreground")


_TARGET_ROOT = 0x5000
_OTHER_ROOT = 0x6000
_CHILD = 0x5010


class _Export:
    """One ``user32`` export: records its calls and holds the types the read sets."""

    def __init__(self, run: Callable[..., Any]) -> None:
        self._run = run
        self.calls: list[tuple[Any, ...]] = []
        self.argtypes: Any = None
        self.restype: Any = None

    def __call__(self, *args: Any) -> Any:
        self.calls.append(args)
        return self._run(*args)


def _handle(value: Any) -> int:
    return int(value.value if isinstance(value, ctypes.c_void_p) else value)


def _user32(foreground: int = _CHILD, root: int = _TARGET_ROOT) -> SimpleNamespace:
    """A ``user32`` whose foreground is *foreground*, rooted at *root*."""
    return SimpleNamespace(
        GetForegroundWindow=_Export(lambda: foreground or None),
        GetAncestor=_Export(lambda hwnd, flag: root or None),
    )


@pytest.fixture(name="windows")
def windows_fixture(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list]:
    """A Windows host whose ``ctypes.WinDLL`` hands out *user32*, or raises *error*."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)

    def install(user32: Any = None, *, error: "Exception | None" = None) -> list:
        loads: list = []

        def load(name: str, **kwargs: Any) -> Any:
            loads.append((name, kwargs))
            if error is not None:
                raise error
            return user32

        monkeypatch.setattr(ctypes, "WinDLL", load, raising=False)
        return loads

    return install


# ── the read ──


class TestTheForegroundRoot:
    def test_it_is_the_root_of_the_foreground_window(self, windows) -> None:
        user32 = _user32()
        loads = windows(user32)
        assert _reads().foreground_root() == _TARGET_ROOT
        assert loads == [("user32", {"use_last_error": True})]
        ((hwnd, flag),) = user32.GetAncestor.calls
        assert _handle(hwnd) == _CHILD and flag == 2

    def test_both_exports_are_typed_before_the_call(self, windows) -> None:
        user32 = _user32()
        windows(user32)
        _reads().foreground_root()
        assert user32.GetForegroundWindow.argtypes == []
        assert user32.GetForegroundWindow.restype is ctypes.c_void_p
        assert user32.GetAncestor.argtypes == [ctypes.c_void_p, wintypes.UINT]
        assert user32.GetAncestor.restype is ctypes.c_void_p

    def test_no_foreground_window_is_unknown(self, windows) -> None:
        user32 = _user32(foreground=0)
        windows(user32)
        assert _reads().foreground_root() is None
        assert user32.GetAncestor.calls == []

    def test_a_null_root_is_unknown(self, windows) -> None:
        windows(_user32(root=0))
        assert _reads().foreground_root() is None

    def test_a_loader_that_raises_is_unknown(self, windows) -> None:
        windows(error=OSError("user32 could not be loaded"))
        assert _reads().foreground_root() is None

    def test_off_windows_nothing_is_loaded(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Recorded rather than raised: the read turns an exception into ``None``."""
        loads: list = []
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: loads.append(a), raising=False)
        assert _reads().foreground_root() is None
        assert loads == []


def _never(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("ctypes.WinDLL was loaded")


# ── the Windows driver's probe ──


_WIN_APP = AppRef(name="charmap.exe", pid=4242, window_id=_TARGET_ROOT)


class TestTheWindowsProbe:
    def test_the_target_window_holding_the_foreground_is_in_front(self, windows) -> None:
        windows(_user32(root=_TARGET_ROOT))
        assert WindowsBackend().frontmost(_WIN_APP) is True

    def test_another_window_holding_it_is_not(self, windows) -> None:
        windows(_user32(root=_OTHER_ROOT))
        assert WindowsBackend().frontmost(_WIN_APP) is False

    def test_another_window_of_the_same_process_is_not(self, windows) -> None:
        """Identity is the window: a pid fronts many packaged apps."""
        windows(_user32(root=_OTHER_ROOT))
        sibling = AppRef(name=_WIN_APP.name, pid=_WIN_APP.pid, window_id=_TARGET_ROOT + 1)
        assert WindowsBackend().frontmost(sibling) is False

    def test_an_unreadable_foreground_is_unknown(self, windows) -> None:
        windows(_user32(foreground=0))
        assert WindowsBackend().frontmost(_WIN_APP) is None

    def test_a_ref_with_no_window_is_unknown_and_reads_nothing(self, monkeypatch) -> None:
        monkeypatch.setattr(_reads(), "foreground_root", _never)
        assert WindowsBackend().frontmost(AppRef(name="x", pid=1)) is None


# ── the cause is the call's own ──


class _InputSeen:
    """A last-input read whose every answer differs: the session saw input throughout."""

    def __init__(self) -> None:
        self.tick = 100

    def __call__(self) -> int:
        self.tick += 40
        return self.tick


class TestTheCauseIsTheCallsOwn:
    """A user typing in another app during a call does not make the take theirs."""

    def test_a_take_while_the_session_saw_input_is_recorded_as_the_action(
        self, keystone: Path, fake_backend: FakeComputerUseBackend, trail
    ) -> None:
        _enable(keystone)
        _get_state()
        fake_backend.frontmost = _Probe(False, True)  # type: ignore[method-assign]
        fake_backend.last_input_tick = _InputSeen()  # type: ignore[attr-defined]
        result = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=_pressable_index())
        assert not result.startswith(ERROR_PREFIX), result
        assert result.count(NOTE_CAME_TO_FRONT) == 1
        (row,) = trail.of_kind(_FOCUS_KIND)
        assert row["resources"] == _resources("taken", CAUSE_ACTION, FAKE_FILES_APP.label)

    def test_a_launch_while_the_session_saw_input_is_a_launch_take(self) -> None:
        backend = _probed(_Probe(True))
        backend.last_input_tick = _InputSeen()  # type: ignore[attr-defined]
        text, app = _service(backend).launch_app(FAKE_DRAW_APP.name)
        assert app is not None
        assert reported_focus_cause(text) == CAUSE_LAUNCH

    @pytest.mark.parametrize("verb", ["type_text", "press_key"])
    def test_a_keyboard_verb_take_is_the_actions(self, verb: str) -> None:
        # An unconfirmed focus write (``took_focus`` None) leaves the take to this read.
        backend = _probed(_Probe(True))
        sent = DriverResult(ok=True, text="sent", took_focus=None)
        setattr(backend, verb, lambda *_args, **_kw: sent)
        svc = _service(backend)
        out = svc.front_take(FAKE_FILES_APP, False, getattr(svc, verb)(FAKE_FILES_APP, None, "a"))
        notes, _, last = out.rpartition("\n")
        assert notes.endswith(NOTE_CAME_TO_FRONT)
        assert last.startswith(effect.EFFECT_PREFIX)
        assert reported_focus_cause(out) == CAUSE_ACTION


# ── what each reader is told ──

_ROOT = Path(__file__).resolve().parents[1]


def _flat(path: str) -> str:
    return " ".join((_ROOT / path).read_text(encoding="utf-8").replace("**", "").split())


def test_every_reader_is_told_windows_results_name_the_take() -> None:
    spec = _flat("docs/system-specs/modules/computer-use.md")
    assert "The Windows driver answers whether `windows_foreground.foreground_root()`" in spec
    assert "No input read relabels a take as the user's." in spec
    assert "two give-back rows (macOS, and Windows when the user is idle) drop out" in spec
    assert "and the result says so: the foreground window is read before and after" in spec
    guide = _flat("src/kiro_crew/docs/computer-use.md")
    assert "when the window the agent works in came to the front during the call" in guide
    skill = _flat("src/kiro_crew/builtin_skills/computer-use/SKILL.md")
    assert "On macOS and on the built-in Windows driver a result also says" in skill
    assert "says when the target's window came to the front" in _flat(
        "src/kiro_crew/computer_use/windows_driver.py"
    )


def test_every_reader_is_told_linux_results_do_not_name_the_take() -> None:
    """The built-in Linux driver has no probe, so no Linux result names the take."""
    assert LinuxBackend.frontmost is ComputerUseBackend.frontmost
    spec = _flat("docs/system-specs/modules/computer-use.md")
    assert "on Linux no result says so yet" in spec
    skill = _flat("src/kiro_crew/builtin_skills/computer-use/SKILL.md")
    assert "On Linux no result says so" in skill


def test_the_guide_says_what_a_take_record_holds() -> None:
    """The record names the app and the call's own cause, and nothing of the user's input."""
    guide = _flat("src/kiro_crew/docs/computer-use.md")
    assert (
        "The audit log records each cursor move and each keyboard focus take, with the app "
        "that took your focus and whether an action or an app launch was under way." in guide
    )
    assert "using the keyboard or mouse during that call" not in guide
