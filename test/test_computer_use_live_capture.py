"""The owner's live stream from the backend down: the seam every backend inherits, the
service's floors on each frame, the dispatch marks, and the platform sources
``live_capture_macos.py`` and ``live_capture_windows.py``.

Each tick asks about the lock first, walks the window at the session's budget (or
uses the walk kept from the last frame), and only then captures it in memory, between
two reads of the window's identity, then walks it again and sends the frame on that
walk, so a password field that appeared before the capture holds the frame. On Windows
a window that does not answer the shared ``WM_NULL`` probe at the stream's 250 ms bound
is held before any walk; the probe runs as it ships against a fake ``user32``. The
walk, the window reads and the encode are patched, so no framework loads and no window
is captured on any host; the floor, the re-check and the service's reasons run as they
ship.

* ``ComputerUseBackend.live_frame`` answers ``unsupported``, so every backend that does
  not stream refuses by inheritance: the fake, ``UnsupportedBackend`` and the native
  Linux driver.
* ``ComputerUseService.live_frame`` holds a frame for the screenshot floor on its own
  walk, the screenshot channel, the desktop session and the target policy on the title
  that walk read; it never writes the index, spools or relays, and never raises.
* ``screencast.frame_scope`` marks a dispatch in flight, ``service.snapshot`` publishes
  the target, and ``service.end_turn`` ends the turn.
"""

from __future__ import annotations

import contextlib
import dataclasses
import importlib
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import pytest

from kiro_crew.computer_use import (
    capture_identity,
    capture_macos,
    capture_windows,
    floors,
)
from kiro_crew.computer_use import live_source as ls
from kiro_crew.computer_use import (
    macos_ffi,
    macos_skylight,
    screencast,
    session_macos,
    snapshot_macos,
    snapshot_windows,
    windows_desktop,
    windows_ffi,
)
from kiro_crew.computer_use.backend import ComputerUseBackend, UnsupportedBackend
from kiro_crew.computer_use.index import SnapshotIndex
from kiro_crew.computer_use.macos_driver import MacOSBackend
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import (
    OMITTED_BLANK_FRAME,
    OMITTED_CAPTURE_FAILED,
    OMITTED_MINIMIZED,
    OMITTED_WINDOW_CHANGED,
    SCREENSHOT_DIR_NAME,
    AppRef,
    ComputerUseError,
    DriverResult,
    ElementRec,
    Snapshot,
    SnapshotRequest,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.testing.fake_computer_use import FakeComputerUseBackend
from kiro_crew.testing.ids import unallocatable_pids

#: The window's owner, and another process the re-check reads it under.
_PID, _OTHER_PID = unallocatable_pids(2)
_WINDOW_ID = 8801
_APP = AppRef(name="TextEdit", pid=_PID, bundle_id="com.apple.TextEdit", window_id=_WINDOW_ID)
_JPEG = b"\xff\xd8\xff\xc0\x00\x11\x08\x03\xf0\x05\x00\x03\x01\x11\x00\xff\xd9"
_HERE = (100.0, 80.0, 900.0, 600.0)
_THERE = (140.0, 80.0, 900.0, 600.0)
#: A session budget that is not the default, at the second picture rung.
_REQ = ls.rung_request(SnapshotRequest(max_nodes=321, max_depth=17), ls.LIVE_RUNGS[1])


@pytest.fixture(name="live")
def live_capture_fixture() -> ModuleType:
    """The module under test, imported here so a tree without it fails one test only."""
    return importlib.import_module("kiro_crew.computer_use.live_capture_macos")


@pytest.fixture(autouse=True)
def _the_title_of_the_window_passes(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """These cases are about the capture; ``test_computer_use_other_space_macos.py`` has the title."""
    elsewhere = capture_macos.other_space_macos
    _floor_monkeypatch.setattr(elsewhere, "target_may_be_driven", lambda *_: True)


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data home whose keystone turns Computer Use on, as every live frame asks."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / "computer_use.json").write_text('{"enabled": true}', encoding="utf-8")
    return tmp_path


class Desk:
    """The Mac this test drives: a scripted lock, walks, identity reads and encodes."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, spool: Path) -> None:
        self.events: list[str] = []
        self.locked = False
        self.walks: list[Snapshot | BaseException] = []
        self.reads: list[object] = []
        self.encoded: list[tuple[int, int, float]] = []
        self.image: tuple[bytes, int, int] = (_JPEG, 960, 640)
        self.budgets: list[SnapshotRequest] = []
        self.spooled: list[bytes] = []
        monkeypatch.setattr(session_macos, "screen_locked", self._locked)
        monkeypatch.setattr(session_macos, "dispatch_cause", lambda: None)
        monkeypatch.setattr(snapshot_macos, "build_snapshot", self._walk)
        monkeypatch.setattr(macos_ffi, "window_identity", self._read)
        monkeypatch.setattr(macos_ffi, "preflight_screen_capture", lambda: True)
        monkeypatch.setattr(macos_ffi, "capture_window_jpeg", self._encode)
        monkeypatch.setattr(macos_ffi, "shots_dir_default", lambda: str(spool))
        monkeypatch.setattr(capture_macos, "persist_jpeg", self._persist)

    def _locked(self) -> bool:
        self.events.append("lock")
        return self.locked

    def _walk(self, app: AppRef, req: SnapshotRequest) -> Snapshot:
        self.events.append("walk")
        self.budgets.append(req)
        walk = self.walks.pop(0) if self.walks else _walked()
        if isinstance(walk, BaseException):
            raise walk
        return walk

    def _read(self, window_id: int) -> object:
        self.events.append("read")
        answer = self.reads.pop(0) if self.reads else _at()
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def _encode(self, window_id: int, *, max_px: int, quality: float) -> tuple[bytes, int, int]:
        self.events.append("encode")
        self.encoded.append((window_id, max_px, quality))
        return self.image

    def _persist(self, raw: bytes) -> str:
        self.spooled.append(raw)
        return "/spooled.jpg"


@pytest.fixture(name="desk")
def desk_fixture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Desk:
    return Desk(monkeypatch, tmp_path / SCREENSHOT_DIR_NAME)


def _at(bounds=_HERE, *, pid: int = _PID) -> capture_identity.WindowIdentity:
    return capture_identity.WindowIdentity(pid=pid, layer=0, bounds=bounds)


def _walked(**changes: object) -> Snapshot:
    base = Snapshot(
        app=_APP,
        elements=(ElementRec(index=0, role="AXTextArea", value="draft"),),
        window_title="Notes.txt",
        captured_at=1234.0,
        window_bounds=_HERE,
    )
    return dataclasses.replace(base, **changes)


def _service() -> ComputerUseService:
    return ComputerUseService(backend=MacOSBackend(), idx=SnapshotIndex())


def _tick(svc: ComputerUseService) -> ls.LiveFrame:
    return svc.live_frame(_APP, _REQ, session_key="chat-1")


class TestOneTick:
    def test_the_walk_comes_before_the_capture_and_the_capture_between_two_reads(self, live, desk):
        result = MacOSBackend().live_frame(_APP, _REQ)
        assert desk.events == ["lock", "walk", "read", "encode", "read", "walk", "lock"]
        assert result.ok and result.snapshot is not None
        assert result.snapshot.image_jpeg == _JPEG
        assert (result.snapshot.image_width, result.snapshot.image_height) == (960, 640)

    def test_the_walk_runs_at_the_session_budget_and_the_capture_at_the_rung(self, live, desk):
        MacOSBackend().live_frame(_APP, _REQ)
        assert desk.budgets == [_REQ, _REQ]
        assert desk.encoded == [(_WINDOW_ID, 960, 0.45)]

    def test_the_frame_stays_in_memory(self, live, desk, tmp_path):
        result = MacOSBackend().live_frame(_APP, _REQ)
        assert result.snapshot is not None and result.snapshot.image_path == ""
        assert desk.spooled == []
        assert not (tmp_path / SCREENSHOT_DIR_NAME).exists()

    def test_a_passing_frame_leaves_the_service_as_a_jpeg(self, live, desk):
        frame = _tick(_service())
        assert (frame.reason, frame.jpeg, frame.width, frame.height) == ("", _JPEG, 960, 640)

    def test_a_backend_that_yields_leaves_the_service_as_a_yielded_tick(
        self, live, desk, monkeypatch
    ):
        monkeypatch.setattr(
            MacOSBackend,
            "live_frame",
            lambda self, app, req: DriverResult(ok=False, app=app, text=ls.TICK_YIELDED),
        )
        frame = _tick(_service())
        assert (frame.yielded, frame.reason, frame.jpeg) == (True, "", b"")

    def test_the_backend_asks_for_a_model_capture_before_it_streams(self, live):
        assert MacOSBackend.live_capture_needs_consent is True


class TestTheFloor:
    def test_a_secure_field_that_appeared_after_a_permitted_walk_holds_the_frame(self, live, desk):
        svc = _service()
        assert _tick(svc).jpeg == _JPEG
        secure = ElementRec(index=1, role="AXTextField", secure=True, value="hunter2")
        desk.walks.extend([_walked(elements=(secure,)), _walked(elements=(secure,))])
        frame = _tick(svc)
        assert (frame.reason, frame.jpeg) == (ls.REASON_SECURE_FIELD, b"")
        assert len(desk.encoded) == 2
        frame = _tick(svc)
        assert (frame.reason, frame.jpeg) == (ls.REASON_SECURE_FIELD, b"")
        assert len(desk.encoded) == 2, "the window was encoded while a secure field showed"

    @pytest.mark.parametrize(
        ("changes", "reason"),
        [
            ({"has_secure": True}, ls.REASON_SECURE_FIELD),
            ({"truncated": True}, ls.REASON_WALK_INCOMPLETE),
            ({"depth_truncated": True}, ls.REASON_WALK_INCOMPLETE),
            ({"app": dataclasses.replace(_APP, window_id=0)}, ls.REASON_WINDOW_UNAVAILABLE),
        ],
    )
    def test_a_withheld_walk_is_never_encoded(self, live, desk, changes, reason):
        desk.walks.append(_walked(**changes))
        frame = _tick(_service())
        assert frame.reason == reason
        assert desk.encoded == []


class TestTheWindowRecheck:
    def test_a_window_that_kept_moving_drops_the_frame(self, live, desk):
        desk.reads.extend(_at((100.0 + step, 80.0, 900.0, 600.0)) for step in range(4))
        result = MacOSBackend().live_frame(_APP, _REQ)
        assert result.snapshot is not None
        assert result.snapshot.image_jpeg == b""
        assert result.snapshot.image_omitted == OMITTED_WINDOW_CHANGED
        assert floors.live_hold_reason(result.snapshot) == ls.REASON_WINDOW_UNAVAILABLE

    def test_a_window_that_moved_once_sends_the_second_capture(self, live, desk):
        desk.reads.extend([_at(), _at(_THERE), _at(_THERE), _at(_THERE)])
        frame = _tick(_service())
        assert frame.jpeg == _JPEG
        assert len(desk.encoded) == 2

    def test_a_window_another_app_owns_is_never_encoded(self, live, desk):
        desk.reads.extend([_at(pid=_OTHER_PID)] * 2)
        frame = _tick(_service())
        assert frame.reason == ls.REASON_WINDOW_UNAVAILABLE
        assert desk.encoded == []

    def test_a_null_image_holds_the_frame(self, live, desk):
        desk.image = (b"", 0, 0)
        result = MacOSBackend().live_frame(_APP, _REQ)
        assert result.snapshot is not None
        assert result.snapshot.image_omitted == OMITTED_CAPTURE_FAILED
        assert _tick(_service()).reason == ls.REASON_WINDOW_UNAVAILABLE


#: Each way a walk can withhold the window, and the reason the stream names for it.
_WITHHELD_WALKS = [
    ({"has_secure": True}, ls.REASON_SECURE_FIELD),
    ({"truncated": True}, ls.REASON_WALK_INCOMPLETE),
    ({"depth_truncated": True}, ls.REASON_WALK_INCOMPLETE),
    ({"app": dataclasses.replace(_APP, window_id=0)}, ls.REASON_WINDOW_UNAVAILABLE),
]


class TestTheWalkAfterTheCapture:
    def test_a_secure_field_that_appeared_during_the_capture_holds_the_frame(self, live, desk):
        secure = ElementRec(index=1, role="AXTextField", secure=True, value="hunter2")
        desk.walks.extend([_walked(), _walked(elements=(secure,))])
        result = MacOSBackend().live_frame(_APP, _REQ)
        assert result.snapshot is not None and result.snapshot.image_jpeg == b""
        desk.walks.extend([_walked(), _walked(elements=(secure,))])
        frame = _tick(_service())
        assert (frame.reason, frame.jpeg) == (ls.REASON_SECURE_FIELD, b"")

    @pytest.mark.parametrize(("changes", "reason"), _WITHHELD_WALKS)
    def test_a_walk_after_the_capture_that_withholds_the_window_holds_it(
        self, live, desk, changes, reason
    ):
        desk.walks.extend([_walked(), _walked(**changes)])
        frame = _tick(_service())
        assert (frame.reason, frame.jpeg) == (reason, b"")

    def test_a_walk_after_the_capture_that_reads_another_window_holds_it(self, live, desk):
        other = dataclasses.replace(_APP, window_id=_WINDOW_ID + 1)
        desk.walks.extend([_walked(), _walked(app=other)])
        frame = _tick(_service())
        assert (frame.reason, frame.jpeg) == (ls.REASON_WINDOW_UNAVAILABLE, b"")

    def test_a_fault_in_the_walk_after_the_capture_is_a_held_frame(self, live, desk):
        desk.walks.extend([_walked(), OSError("AX said no")])
        result = MacOSBackend().live_frame(_APP, _REQ)
        assert result.ok is False and result.snapshot is None
        desk.walks.extend([_walked(), OSError("AX said no")])
        assert _tick(_service()).reason == ls.REASON_WINDOW_UNAVAILABLE

    def test_a_frame_the_floor_withheld_is_not_walked_again(self, live, desk):
        desk.walks.append(_walked(has_secure=True))
        MacOSBackend().live_frame(_APP, _REQ)
        assert desk.events == ["lock", "walk"]

    def test_a_capture_that_attached_nothing_is_not_walked_again(self, live, desk):
        desk.image = (b"", 0, 0)
        MacOSBackend().live_frame(_APP, _REQ)
        assert desk.events.count("walk") == 1


class TestTheWalkBetweenFrames:
    def test_a_running_stream_walks_once_per_frame(self, live, desk):
        backend = MacOSBackend()
        frames = [backend.live_frame(_APP, _REQ) for _ in range(3)]
        assert [f.snapshot.image_jpeg for f in frames if f.snapshot] == [_JPEG] * 3
        assert desk.events.count("walk") == 4
        assert desk.events.count("encode") == 3

    def test_the_frame_leaves_on_the_walk_after_its_capture(self, live, desk):
        desk.walks.extend([_walked(window_title="before"), _walked(window_title="after")])
        result = MacOSBackend().live_frame(_APP, _REQ)
        assert result.snapshot is not None
        assert (result.snapshot.window_title, result.snapshot.image_jpeg) == ("after", _JPEG)

    def test_the_next_frame_is_captured_on_the_walk_kept_from_the_last(self, live, desk):
        backend = MacOSBackend()
        backend.live_frame(_APP, _REQ)
        desk.walks.append(_walked(window_title="kept for the third frame"))
        backend.live_frame(_APP, _REQ)
        desk.events.clear()
        result = backend.live_frame(_APP, _REQ)
        assert desk.events == ["lock", "read", "encode", "read", "walk", "lock"]
        assert result.snapshot is not None and result.snapshot.image_jpeg == _JPEG

    def test_a_new_walk_budget_walks_afresh_and_a_new_rung_does_not(self, live, desk):
        backend = MacOSBackend()
        backend.live_frame(_APP, _REQ)
        backend.live_frame(_APP, ls.rung_request(_REQ, ls.LIVE_RUNGS[2]))
        assert desk.events.count("walk") == 3
        backend.live_frame(_APP, dataclasses.replace(_REQ, max_nodes=_REQ.max_nodes + 1))
        assert desk.events.count("walk") == 5

    def test_another_window_walks_afresh(self, live, desk):
        backend = MacOSBackend()
        other = dataclasses.replace(_APP, window_id=_WINDOW_ID + 1)
        backend.live_frame(_APP, _REQ)
        desk.walks.extend([_walked(app=other), _walked(app=other)])
        result = backend.live_frame(other, _REQ)
        assert desk.events.count("walk") == 4
        assert result.snapshot is not None and result.snapshot.image_jpeg == _JPEG

    def test_a_pause_before_the_walks_keeps_the_walk_and_the_walk_after_still_decides(
        self, live, desk
    ):
        svc = _service()
        assert _tick(svc).jpeg == _JPEG
        desk.locked = True
        assert _tick(svc).reason == ls.REASON_SCREEN_LOCKED
        desk.locked = False
        secure = ElementRec(index=1, role="AXTextField", secure=True, value="hunter2")
        desk.walks.append(_walked(elements=(secure,)))
        desk.events.clear()
        frame = _tick(svc)
        assert desk.events == ["lock", "read", "encode", "read", "walk"]
        assert (frame.reason, frame.jpeg) == (ls.REASON_SECURE_FIELD, b"")

    def test_a_held_frame_leaves_nothing_for_the_next(self, live, desk):
        backend = MacOSBackend()
        backend.live_frame(_APP, _REQ)
        desk.image = (b"", 0, 0)
        backend.live_frame(_APP, _REQ)
        desk.image = (_JPEG, 960, 640)
        desk.events.clear()
        backend.live_frame(_APP, _REQ)
        assert desk.events.count("walk") == 2

    def test_each_backend_keeps_its_own_walk(self, live, desk):
        MacOSBackend().live_frame(_APP, _REQ)
        MacOSBackend().live_frame(_APP, _REQ)
        assert desk.events.count("walk") == 4


class _Clock:
    """A clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = 500.0

    def __call__(self) -> float:
        return self.now


class TestTheKeptWalk:
    def test_a_kept_walk_serves_one_capture(self):
        walks = floors.LiveWalks(_Clock())
        walks.keep(_APP, _REQ, _walked())
        assert walks.take(_APP, _REQ) == _walked()
        assert walks.take(_APP, _REQ) is None

    def test_nothing_kept_gives_nothing(self):
        assert floors.LiveWalks(_Clock()).take(_APP, _REQ) is None

    @pytest.mark.parametrize(
        "asked",
        [
            dataclasses.replace(_APP, pid=_OTHER_PID),
            dataclasses.replace(_APP, window_id=_WINDOW_ID + 1),
        ],
    )
    def test_a_walk_of_another_window_is_not_used(self, asked):
        walks = floors.LiveWalks(_Clock())
        walks.keep(_APP, _REQ, _walked())
        assert walks.take(asked, _REQ) is None

    @pytest.mark.parametrize("field", ["max_nodes", "max_depth", "text_limit"])
    def test_a_walk_at_another_budget_is_not_used(self, field):
        walks = floors.LiveWalks(_Clock())
        walks.keep(_APP, _REQ, _walked())
        asked = dataclasses.replace(_REQ, **{field: getattr(_REQ, field) + 1})
        assert walks.take(_APP, asked) is None

    def test_a_walk_at_another_picture_rung_is_used(self):
        walks = floors.LiveWalks(_Clock())
        walks.keep(_APP, _REQ, _walked())
        assert walks.take(_APP, ls.rung_request(_REQ, ls.LIVE_RUNGS[3])) == _walked()

    @pytest.mark.parametrize(("beyond", "used"), [(0.0, True), (0.001, False)])
    def test_a_walk_is_used_only_within_the_reuse_bound(self, beyond, used):
        clock = _Clock()
        walks = floors.LiveWalks(clock)
        walks.keep(_APP, _REQ, _walked())
        clock.now += floors.LIVE_WALK_REUSE_SECS + beyond
        assert (walks.take(_APP, _REQ) is not None) is used

    def test_a_walk_read_later_than_the_clock_now_reads_is_not_used(self):
        clock = _Clock()
        walks = floors.LiveWalks(clock)
        walks.keep(_APP, _REQ, _walked())
        clock.now -= 0.001
        assert walks.take(_APP, _REQ) is None

    def test_the_bound_is_the_longest_gap_between_two_ticks_that_did_not_stall(self):
        gap = ls.LIVE_SLOW_CALL_SECS / ls.LIVE_TARGET_DUTY
        assert floors.LIVE_WALK_REUSE_SECS == gap

    @pytest.mark.parametrize(("changes", "reason"), _WITHHELD_WALKS)
    def test_a_walk_that_withholds_the_window_is_not_used(self, changes, reason):
        walks = floors.LiveWalks(_Clock())
        walks.keep(_APP, _REQ, _walked(**changes))
        assert walks.take(_APP, _REQ) is None

    def test_a_walk_that_read_another_window_is_not_used(self):
        walks = floors.LiveWalks(_Clock())
        other = dataclasses.replace(_APP, window_id=_WINDOW_ID + 1)
        walks.keep(_APP, _REQ, _walked(app=other))
        assert walks.take(_APP, _REQ) is None

    def test_the_newest_walk_replaces_the_kept_one(self):
        walks = floors.LiveWalks(_Clock())
        walks.keep(_APP, _REQ, _walked(window_title="old"))
        walks.keep(_APP, _REQ, _walked(window_title="new"))
        kept = walks.take(_APP, _REQ)
        assert kept is not None and kept.window_title == "new"

    def test_each_window_keeps_its_own_walk(self):
        walks = floors.LiveWalks(_Clock())
        other = dataclasses.replace(_APP, window_id=_WINDOW_ID + 1)
        walks.keep(_APP, _REQ, _walked())
        walks.keep(other, _REQ, _walked(app=other))
        assert walks.take(_APP, _REQ) == _walked()
        assert walks.take(other, _REQ) == _walked(app=other)
        assert walks.take(_APP, _REQ) is None

    def test_a_take_for_one_window_leaves_another_windows_walk(self):
        walks = floors.LiveWalks(_Clock())
        other = dataclasses.replace(_APP, pid=_OTHER_PID)
        walks.keep(_APP, _REQ, _walked())
        assert walks.take(other, _REQ) is None
        assert walks.take(_APP, _REQ) == _walked()

    def test_walks_are_kept_for_at_most_as_many_windows_as_streams_run(self):
        walks = floors.LiveWalks(_Clock())
        apps = [
            dataclasses.replace(_APP, window_id=_WINDOW_ID + n)
            for n in range(ls.MAX_LIVE_STREAMS + 1)
        ]
        for app in apps:
            walks.keep(app, _REQ, _walked(app=app))
        # The oldest window kept is the one dropped.
        assert walks.take(apps[0], _REQ) is None
        for app in apps[1:]:
            assert walks.take(app, _REQ) == _walked(app=app)

    def test_a_window_kept_again_is_the_newest(self):
        walks = floors.LiveWalks(_Clock())
        apps = [
            dataclasses.replace(_APP, window_id=_WINDOW_ID + n)
            for n in range(ls.MAX_LIVE_STREAMS + 1)
        ]
        for app in apps[:-1]:
            walks.keep(app, _REQ, _walked(app=app))
        walks.keep(apps[0], _REQ, _walked(app=apps[0]))
        walks.keep(apps[-1], _REQ, _walked(app=apps[-1]))
        assert walks.take(apps[0], _REQ) == _walked(app=apps[0])
        assert walks.take(apps[1], _REQ) is None


class TestTheSession:
    def test_a_locked_screen_holds_the_frame_before_any_read_of_the_window(self, live, desk):
        desk.locked = True
        result = MacOSBackend().live_frame(_APP, _REQ)
        assert (result.ok, result.text) == (False, ls.REASON_SCREEN_LOCKED)
        assert desk.events == ["lock"]
        assert _tick(_service()).reason == ls.REASON_SCREEN_LOCKED

    def test_a_screen_that_locks_during_the_tick_drops_its_frame(self, live, desk, monkeypatch):
        answers = iter([False, True])
        monkeypatch.setattr(session_macos, "screen_locked", lambda: next(answers))
        result = MacOSBackend().live_frame(_APP, _REQ)
        assert len(desk.encoded) == 1
        assert (result.ok, result.text, result.snapshot) == (False, ls.REASON_SCREEN_LOCKED, None)

    def test_no_desktop_session_holds_the_frame_before_any_read(self, live, desk, monkeypatch):
        monkeypatch.setattr(
            session_macos, "dispatch_cause", lambda: session_macos.CAUSE_OUTSIDE_WINDOW_SERVER
        )
        assert _tick(_service()).reason == ls.REASON_NO_DESKTOP_SESSION
        assert desk.events == []


class TestNeverRaisesNorMovesThePointer:
    @pytest.mark.parametrize(
        "fault",
        [OSError("access violation reading 0x0"), ValueError("bad CFType"), ComputerUseError("x")],
    )
    def test_a_fault_in_the_walk_is_a_held_frame(self, live, desk, fault):
        desk.walks.extend([fault, fault])
        result = MacOSBackend().live_frame(_APP, _REQ)
        assert result.ok is False and result.snapshot is None
        assert _tick(_service()).reason == ls.REASON_WINDOW_UNAVAILABLE
        assert desk.encoded == []

    def test_a_fault_in_the_identity_read_drops_the_frame(self, live, desk):
        desk.reads.extend([OSError("window server said no")] * 2)
        assert _tick(_service()).reason == ls.REASON_WINDOW_UNAVAILABLE
        assert desk.encoded == []

    def test_no_tick_sends_input_or_moves_the_pointer(self, live, desk, monkeypatch):
        sent: list[str] = []
        for module, names in (
            (macos_ffi, [n for n in dir(macos_ffi) if n.startswith(("post_", "_post_"))]),
            (macos_ffi, ["ax_perform", "ax_set_str", "ax_set_true"]),
            (macos_skylight, ["sky_click"]),
        ):
            for name in names:
                monkeypatch.setattr(module, name, lambda *a, _n=name, **k: sent.append(_n))
        for _ in range(3):
            result = MacOSBackend().live_frame(_APP, _REQ)
            assert result.ok and not result.moved_pointer
        assert sent == []


# ── the Windows source ──

_HWND = 0x1A2B
_WIN_APP = AppRef(name="Notepad", pid=_PID, bundle_id="notepad.exe", window_id=_HWND)


@pytest.fixture(name="live_win")
def live_capture_windows_fixture() -> ModuleType:
    """The module under test, imported here so a tree without it fails one test only."""
    return importlib.import_module("kiro_crew.computer_use.live_capture_windows")


class WinDesk:
    """The Windows PC this test drives: the input desktop, walks, window reads, captures."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.events: list[str] = []
        self.reachable: "bool | None" = True
        self.responds = True
        self.minimized = False
        self.walks: list[Snapshot | BaseException] = []
        self.reads: list[object] = []
        self.printed: list[BaseException | None] = []
        self.encoded: list[tuple[int, int]] = []
        self.budgets: list[SnapshotRequest] = []
        self.spooled: list[bytes] = []
        self.disposed = 0
        desk = self

        class _GdiPlus:
            def GdipDisposeImage(self, bitmap: object) -> None:
                desk.disposed += 1

        monkeypatch.setattr(windows_desktop, "session_id", lambda: 1)
        monkeypatch.setattr(windows_desktop, "input_desktop_reachable", self._reachable)
        monkeypatch.setattr(windows_ffi, "window_responds", self._responds)
        monkeypatch.setattr(snapshot_windows, "build_snapshot", self._walk)
        monkeypatch.setattr(windows_ffi, "window_is_live", lambda hwnd: True)
        monkeypatch.setattr(windows_ffi, "window_bounds", self._bounds)
        monkeypatch.setattr(windows_ffi, "window_pid", self._pid)
        monkeypatch.setattr(windows_ffi, "window_is_minimized", self._minimized)
        # The capture's own checks before ``PrintWindow``: a plain window that answers.
        monkeypatch.setattr(windows_ffi, "window_is_layered", lambda hwnd: False)
        monkeypatch.setattr(windows_ffi, "dpi_awareness_scope", contextlib.nullcontext)
        monkeypatch.setattr(capture_windows, "_capture_window_bitmap", self._print)
        monkeypatch.setattr(capture_windows, "_encode_jpeg", self._encode)
        monkeypatch.setattr(capture_windows, "_gdi_libraries", lambda: (None, None, _GdiPlus()))
        monkeypatch.setattr(capture_windows, "persist_jpeg", self._persist)

    def _reachable(self) -> "bool | None":
        self.events.append("desktop")
        return self.reachable

    def _responds(self, hwnd: int, *, timeout_ms: int = windows_ffi.RESPONSE_PROBE_MS) -> bool:
        """The probe: the check before a frame (its own bound) answers *responds*, and the
        capture's own check before ``PrintWindow`` (the default bound) that it answers."""
        if timeout_ms == windows_ffi.RESPONSE_PROBE_MS:
            return True
        self.events.append("responds")
        return self.responds

    def _walk(self, app: AppRef, req: SnapshotRequest) -> Snapshot:
        self.events.append("walk")
        self.budgets.append(req)
        walk = self.walks.pop(0) if self.walks else _win_walked()
        if isinstance(walk, BaseException):
            raise walk
        return walk

    def _read(self) -> capture_identity.WindowIdentity:
        answer = self.reads.pop(0) if self.reads else _at()
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def _bounds(self, hwnd: int) -> "tuple[float, float, float, float]":
        self.events.append("read")
        self._current = self._read()
        return self._current.bounds

    def _pid(self, hwnd: int) -> int:
        return self._current.pid

    def _minimized(self, hwnd: int) -> bool:
        self.events.append("minimized")
        return self.minimized

    def _print(self, hwnd: int) -> "tuple[object, int, int]":
        self.events.append("print")
        fault = self.printed.pop(0) if self.printed else None
        if fault is not None:
            raise fault
        return object(), 1600, 1000

    def _encode(self, bitmap: object, w: int, h: int, *, max_px: int, quality: int):
        self.events.append("encode")
        self.encoded.append((max_px, quality))
        return _JPEG, 960, 600

    def _persist(self, raw: bytes) -> str:
        self.spooled.append(raw)
        return "C:\\spooled.jpg"


@pytest.fixture(name="win")
def win_desk_fixture(monkeypatch: pytest.MonkeyPatch) -> WinDesk:
    return WinDesk(monkeypatch)


def _win_walked(**changes: object) -> Snapshot:
    base = Snapshot(
        app=_WIN_APP,
        elements=(ElementRec(index=0, role="Edit", value="draft"),),
        window_title="notes.txt - Notepad",
        captured_at=1234.0,
        window_bounds=_HERE,
    )
    return dataclasses.replace(base, **changes)


def _win_tick(svc: "ComputerUseService | None" = None) -> ls.LiveFrame:
    svc = svc or ComputerUseService(backend=WindowsBackend(), idx=SnapshotIndex())
    return svc.live_frame(_WIN_APP, _REQ, session_key="chat-1")


class TestOneWindowsTick:
    def test_the_walk_comes_before_printwindow_and_printwindow_between_two_reads(
        self, live_win, win
    ):
        result = WindowsBackend().live_frame(_WIN_APP, _REQ)
        assert win.events == [
            "desktop",
            "responds",
            "walk",
            "read",
            "minimized",
            "print",
            "encode",
            "read",
            "walk",
            "desktop",
        ]
        assert result.ok and result.snapshot is not None
        assert result.snapshot.image_jpeg == _JPEG
        assert (result.snapshot.image_width, result.snapshot.image_height) == (960, 600)
        assert win.disposed == 1

    def test_the_walk_runs_at_the_session_budget_and_the_encode_at_the_rung(self, live_win, win):
        WindowsBackend().live_frame(_WIN_APP, _REQ)
        assert win.budgets == [_REQ, _REQ]
        assert win.encoded == [(960, 45)]

    def test_the_frame_stays_in_memory(self, live_win, win):
        result = WindowsBackend().live_frame(_WIN_APP, _REQ)
        assert result.snapshot is not None and result.snapshot.image_path == ""
        assert win.spooled == []

    def test_a_passing_frame_leaves_the_service_as_a_jpeg(self, live_win, win):
        frame = _win_tick()
        assert (frame.reason, frame.jpeg, frame.width, frame.height) == ("", _JPEG, 960, 600)

    def test_the_backend_streams_without_waiting_for_a_model_capture(self, live_win):
        assert WindowsBackend.live_capture_needs_consent is False


class TestTheWindowsFloor:
    def test_a_secure_field_that_appeared_after_a_permitted_walk_holds_the_frame(
        self, live_win, win
    ):
        svc = ComputerUseService(backend=WindowsBackend(), idx=SnapshotIndex())
        assert _win_tick(svc).jpeg == _JPEG
        secure = ElementRec(index=1, role="Edit", secure=True, value="hunter2")
        win.walks.extend([_win_walked(elements=(secure,)), _win_walked(elements=(secure,))])
        frame = _win_tick(svc)
        assert (frame.reason, frame.jpeg) == (ls.REASON_SECURE_FIELD, b"")
        assert win.events.count("print") == 2
        frame = _win_tick(svc)
        assert (frame.reason, frame.jpeg) == (ls.REASON_SECURE_FIELD, b"")
        assert win.events.count("print") == 2, "the window was captured with a password box"

    @pytest.mark.parametrize(
        ("changes", "reason"),
        [
            ({"has_secure": True}, ls.REASON_SECURE_FIELD),
            ({"truncated": True}, ls.REASON_WALK_INCOMPLETE),
            ({"depth_truncated": True}, ls.REASON_WALK_INCOMPLETE),
            ({"app": dataclasses.replace(_WIN_APP, window_id=0)}, ls.REASON_WINDOW_UNAVAILABLE),
        ],
    )
    def test_a_withheld_walk_is_never_captured(self, live_win, win, changes, reason):
        win.walks.append(_win_walked(**changes))
        assert _win_tick().reason == reason
        assert "print" not in win.events and "read" not in win.events

    def test_a_minimized_window_holds_the_frame(self, live_win, win):
        win.minimized = True
        assert _win_tick().reason == ls.REASON_MINIMIZED
        assert "print" not in win.events

    def test_a_blank_frame_holds_the_frame(self, live_win, win):
        win.printed.append(capture_windows.BlankFrame())
        assert _win_tick().reason == ls.REASON_BLANK


class TestTheWindowsRecheck:
    def test_a_window_that_kept_moving_drops_the_frame(self, live_win, win):
        win.reads.extend(_at((100.0 + step, 80.0, 900.0, 600.0)) for step in range(4))
        result = WindowsBackend().live_frame(_WIN_APP, _REQ)
        assert result.snapshot is not None
        assert result.snapshot.image_jpeg == b""
        assert result.snapshot.image_omitted == OMITTED_WINDOW_CHANGED
        assert floors.live_hold_reason(result.snapshot) == ls.REASON_WINDOW_UNAVAILABLE

    def test_a_window_that_moved_once_sends_the_second_capture(self, live_win, win):
        win.reads.extend([_at(), _at(_THERE), _at(_THERE), _at(_THERE)])
        assert _win_tick().jpeg == _JPEG
        assert win.events.count("print") == 2

    def test_a_window_another_process_owns_is_never_captured(self, live_win, win):
        win.reads.extend([_at(pid=_OTHER_PID)] * 2)
        assert _win_tick().reason == ls.REASON_WINDOW_UNAVAILABLE
        assert "print" not in win.events

    def test_a_window_that_is_gone_is_never_captured(self, live_win, win, monkeypatch):
        monkeypatch.setattr(windows_ffi, "window_is_live", lambda hwnd: False)
        assert _win_tick().reason == ls.REASON_WINDOW_UNAVAILABLE
        assert "print" not in win.events


class TestTheWindowsWalkAfterTheCapture:
    def test_a_password_box_that_appeared_during_the_capture_holds_the_frame(self, live_win, win):
        secure = ElementRec(index=1, role="Edit", secure=True, value="hunter2")
        win.walks.extend([_win_walked(), _win_walked(elements=(secure,))])
        frame = _win_tick()
        assert (frame.reason, frame.jpeg) == (ls.REASON_SECURE_FIELD, b"")
        assert win.events.count("print") == 1

    @pytest.mark.parametrize(
        ("changes", "reason"),
        [
            ({"has_secure": True}, ls.REASON_SECURE_FIELD),
            ({"truncated": True}, ls.REASON_WALK_INCOMPLETE),
            ({"depth_truncated": True}, ls.REASON_WALK_INCOMPLETE),
            ({"app": dataclasses.replace(_WIN_APP, window_id=0)}, ls.REASON_WINDOW_UNAVAILABLE),
            (
                {"app": dataclasses.replace(_WIN_APP, window_id=_HWND + 1)},
                ls.REASON_WINDOW_UNAVAILABLE,
            ),
        ],
    )
    def test_a_walk_after_the_capture_that_withholds_the_window_holds_it(
        self, live_win, win, changes, reason
    ):
        win.walks.extend([_win_walked(), _win_walked(**changes)])
        frame = _win_tick()
        assert (frame.reason, frame.jpeg) == (reason, b"")

    def test_a_fault_in_the_walk_after_the_capture_is_a_held_frame(self, live_win, win):
        win.walks.extend([_win_walked(), OSError("UI Automation said no")])
        assert _win_tick().reason == ls.REASON_WINDOW_UNAVAILABLE

    def test_a_minimized_window_is_not_walked_again(self, live_win, win):
        win.minimized = True
        _win_tick()
        assert win.events.count("walk") == 1


class TestTheWindowsWalkBetweenFrames:
    def test_a_running_stream_walks_once_per_frame_and_checks_the_window_each_time(
        self, live_win, win
    ):
        backend = WindowsBackend()
        frames = [backend.live_frame(_WIN_APP, _REQ) for _ in range(3)]
        assert [f.snapshot.image_jpeg for f in frames if f.snapshot] == [_JPEG] * 3
        assert win.events.count("walk") == 4
        assert (win.events.count("print"), win.events.count("responds")) == (3, 3)

    def test_the_frame_leaves_on_the_walk_after_its_capture(self, live_win, win):
        win.walks.extend([_win_walked(window_title="before"), _win_walked(window_title="after")])
        result = WindowsBackend().live_frame(_WIN_APP, _REQ)
        assert result.snapshot is not None
        assert (result.snapshot.window_title, result.snapshot.image_jpeg) == ("after", _JPEG)

    def test_a_window_that_stopped_answering_is_held_before_the_kept_walk_is_used(
        self, live_win, win
    ):
        backend = WindowsBackend()
        backend.live_frame(_WIN_APP, _REQ)
        win.responds = False
        win.events.clear()
        assert backend.live_frame(_WIN_APP, _REQ).text == ls.REASON_NOT_RESPONDING
        assert win.events == ["desktop", "responds"]


class TestTheWindowsResponseCheck:
    def test_a_window_that_does_not_answer_is_held_before_any_walk(self, live_win, win):
        win.responds = False
        result = WindowsBackend().live_frame(_WIN_APP, _REQ)
        assert (result.ok, result.text) == (False, ls.REASON_NOT_RESPONDING)
        assert win.events == ["desktop", "responds"]
        assert _win_tick().reason == ls.REASON_NOT_RESPONDING

    def test_a_locked_session_is_named_before_the_window_is_asked(self, live_win, win):
        win.reachable = False
        win.responds = False
        assert _win_tick().reason == ls.REASON_SCREEN_LOCKED
        assert "responds" not in win.events


#: The shipped probe, read before any fixture replaces the facade's name.
_WINDOW_RESPONDS = windows_ffi.window_responds


class _User32:
    """The ``user32`` behind the shipped probe: ``SendMessageTimeoutW`` answers *answer*.

    The send leaves *error* as the thread's last error, or leaves the slot as the probe
    reset it when *error* is ``None``, as a send ``SMTO_ABORTIFHUNG`` cut short does.
    """

    def __init__(self, answer: int, error: "int | None") -> None:
        self.answer = answer
        self.error = error
        self.last_error = 0
        self.bounds: list[int] = []

    def set_last_error(self, code: int) -> int:
        previous, self.last_error = self.last_error, code
        return previous

    def SendMessageTimeoutW(self, hwnd, msg, wparam, lparam, flags, timeout, out):  # noqa: N802
        assert (msg, wparam, lparam) == (windows_ffi.WM_NULL, 0, 0)
        assert flags == windows_ffi.SMTO_ABORTIFHUNG | windows_ffi.SMTO_BLOCK
        self.bounds.append(timeout)
        if self.error is not None:
            self.last_error = self.error
        return self.answer


def _probe_through(monkeypatch: pytest.MonkeyPatch, user32: _User32) -> None:
    """Run the shipped ``windows_ffi.window_responds`` against *user32*."""
    monkeypatch.setattr(windows_ffi, "window_responds", _WINDOW_RESPONDS)
    monkeypatch.setattr(windows_ffi, "_libraries", lambda: {"user32": user32})
    monkeypatch.setattr(windows_ffi._ct, "set_last_error", user32.set_last_error, raising=False)
    monkeypatch.setattr(windows_ffi._ct, "get_last_error", lambda: user32.last_error, raising=False)


class _Published:
    """The hub's sink as the source calls it: what it would publish, and no socket."""

    def __init__(self) -> None:
        self.frames: list[ls.OutFrame] = []
        self.states: list[tuple[str, str]] = []

    def frame(self, out: ls.OutFrame) -> None:
        self.frames.append(out)

    def state(self, session_key: str, stream: str, state: str, reason: str) -> None:
        self.states.append((state, reason))

    def audit(self, event: str, record: dict) -> None:
        pass


def _first_windows_tick() -> _Published:
    """The first tick of a watched stream of the Notepad window, through the shipped service."""

    def clock() -> float:
        return 100.0

    published = _Published()
    registry = ls.DrivingRegistry(clock=clock)
    source = ls.LiveSource(
        sink=published,
        facts=lambda: ls.LiveFacts(
            computer_use_enabled=True,
            live_enabled=True,
            max_fps=5,
            consent_ready=True,
            backend_streams=True,
        ),
        registry=registry,
        clock=clock,
        new_stream_id=lambda: "s1",
    )
    registry.dispatch_started("chat-1")
    registry.target_published("chat-1", _WIN_APP, _REQ, had_image=True)
    registry.dispatch_ended("chat-1")
    source.set_visible("chat-1", True)
    tick = source.step()
    assert isinstance(tick, ls.Tick), tick
    svc = ComputerUseService(backend=WindowsBackend(), idx=SnapshotIndex())
    source.tick_done(tick, svc.live_frame(tick.app, tick.request, session_key="chat-1"), 0.01)
    return published


class TestTheResponseCheckIsTheSharedProbe:
    """The check before a frame is ``windows_ffi.window_responds`` at the stream's bound."""

    def test_it_waits_250_ms_and_the_captures_own_check_the_default(
        self, live_win, win, monkeypatch
    ):
        user32 = _User32(answer=1, error=None)
        _probe_through(monkeypatch, user32)
        assert _win_tick().jpeg == _JPEG
        assert live_win.LIVE_RESPONSE_TIMEOUT_MS == 250
        assert user32.bounds == [250, windows_ffi.RESPONSE_PROBE_MS]

    @pytest.mark.parametrize(
        "error",
        [
            pytest.param(None, id="already-counted-as-hung"),
            pytest.param(windows_ffi.ERROR_TIMEOUT, id="waited-out-the-bound"),
        ],
    )
    def test_a_window_that_does_not_answer_pauses_the_stream_from_the_first_tick(
        self, live_win, win, monkeypatch, error
    ):
        """``SMTO_ABORTIFHUNG`` returns 0 at once for a thread Windows already counts as
        hung and sets no last error, so the slot still reads the 0 the probe reset it to;
        that answer pauses the stream as a timeout does, before any walk."""
        user32 = _User32(answer=0, error=error)
        _probe_through(monkeypatch, user32)
        published = _first_windows_tick()
        assert published.states[-1] == (ls.STATE_PAUSED, ls.REASON_NOT_RESPONDING)
        assert published.frames == []
        assert win.events == ["desktop"]
        assert user32.bounds == [250]

    @pytest.mark.parametrize("error", [5, 1400])
    def test_a_send_that_fails_any_other_way_refuses_nothing(
        self, live_win, win, monkeypatch, error
    ):
        _probe_through(monkeypatch, _User32(answer=0, error=error))
        assert _win_tick().jpeg == _JPEG

    def test_a_probe_that_raises_holds_the_frame_before_any_walk(self, live_win, win, monkeypatch):
        def unloadable() -> dict:
            raise ComputerUseError("user32 did not load")

        _probe_through(monkeypatch, _User32(answer=1, error=None))
        monkeypatch.setattr(windows_ffi, "_libraries", unloadable)
        assert _win_tick().reason == ls.REASON_WINDOW_UNAVAILABLE
        assert win.events == ["desktop"]


class TestTheWindowsSession:
    def test_a_locked_or_disconnected_session_holds_the_frame_before_any_read(self, live_win, win):
        win.reachable = False
        result = WindowsBackend().live_frame(_WIN_APP, _REQ)
        assert (result.ok, result.text) == (False, ls.REASON_SCREEN_LOCKED)
        assert win.events == ["desktop"]
        assert _win_tick().reason == ls.REASON_SCREEN_LOCKED

    def test_a_session_that_locks_during_the_tick_drops_its_frame(self, live_win, win, monkeypatch):
        answers = iter([True, False])
        monkeypatch.setattr(windows_desktop, "input_desktop_reachable", lambda: next(answers))
        result = WindowsBackend().live_frame(_WIN_APP, _REQ)
        assert len(win.encoded) == 1
        assert (result.ok, result.text, result.snapshot) == (False, ls.REASON_SCREEN_LOCKED, None)

    def test_an_unreadable_input_desktop_refuses_nothing(self, live_win, win):
        win.reachable = None
        assert _win_tick().jpeg == _JPEG

    def test_session_zero_holds_the_frame_before_any_read(self, live_win, win, monkeypatch):
        monkeypatch.setattr(windows_desktop, "session_id", lambda: 0)
        assert _win_tick().reason == ls.REASON_NO_DESKTOP_SESSION
        assert win.events == []


class TestTheWindowsSourceNeverRaisesNorMovesThePointer:
    @pytest.mark.parametrize(
        "fault",
        [OSError("access violation"), ValueError("bad VARIANT"), ComputerUseError("gone")],
    )
    def test_a_fault_in_the_walk_is_a_held_frame(self, live_win, win, fault):
        win.walks.extend([fault, fault])
        result = WindowsBackend().live_frame(_WIN_APP, _REQ)
        assert result.ok is False and result.snapshot is None
        assert _win_tick().reason == ls.REASON_WINDOW_UNAVAILABLE

    def test_a_fault_in_the_window_read_drops_the_frame(self, live_win, win):
        win.reads.extend([OSError("GetWindowRect failed")] * 2)
        assert _win_tick().reason == ls.REASON_WINDOW_UNAVAILABLE
        assert "print" not in win.events

    def test_a_fault_in_printwindow_holds_the_frame(self, live_win, win):
        win.printed.extend([OSError("GDI failed")] * 2)
        assert _win_tick().reason == ls.REASON_WINDOW_UNAVAILABLE

    def test_no_tick_sends_input_or_moves_the_pointer(self, live_win, win, monkeypatch):
        sent: list[str] = []
        for name in (
            "_send",
            "_send_release",
            "invoke_element",
            "post_mouse_click",
            "post_mouse_drag",
            "scroll_element",
            "scroll_percent",
            "send_key_chord",
            "send_text",
            "set_element_focus",
        ):
            monkeypatch.setattr(windows_ffi, name, lambda *a, _n=name, **k: sent.append(_n))
        for _ in range(3):
            result = WindowsBackend().live_frame(_WIN_APP, _REQ)
            assert result.ok and not result.moved_pointer
        assert sent == []


class TestTheHubThreadsClient:
    def test_an_ending_hub_thread_releases_the_clients(self, live_win, monkeypatch):
        released: list[str] = []
        monkeypatch.setattr(windows_ffi, "release_all_clients", lambda: released.append("all"))
        WindowsBackend().live_thread_done()
        assert released == ["all"]

    def test_a_failed_release_never_raises(self, live_win, monkeypatch):
        def boom() -> None:
            raise OSError("apartment gone")

        monkeypatch.setattr(windows_ffi, "release_all_clients", boom)
        WindowsBackend().live_thread_done()


# ── the backend seam, the service's floors and the dispatch marks ──


def _streamed(**changes: object) -> Snapshot:
    base = Snapshot(
        app=_APP,
        elements=(ElementRec(index=0, role="AXTextArea", value="hello"),),
        window_title="Untitled",
        image_jpeg=_JPEG,
        image_width=640,
        image_height=400,
    )
    return dataclasses.replace(base, **changes)


class StreamingFake(FakeComputerUseBackend):
    """The fake with a scripted ``live_frame`` and a scripted desktop session."""

    def __init__(self, result: DriverResult, refusal: "str | None" = None) -> None:
        super().__init__()
        self.result = result
        self.refusal = refusal
        self.live_calls = 0

    def live_frame(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        self.live_calls += 1
        return self.result

    def session_refusal(self) -> "str | None":
        return self.refusal


def _streaming_service(
    result: DriverResult, **kw: object
) -> tuple[ComputerUseService, StreamingFake]:
    backend = StreamingFake(result, **kw)
    return ComputerUseService(backend=backend, idx=SnapshotIndex()), backend


class TestTheSeam:
    @pytest.mark.parametrize("cls", [UnsupportedBackend, FakeComputerUseBackend])
    def test_a_backend_that_does_not_stream_inherits_the_refusal(self, cls) -> None:
        assert cls.live_frame is ComputerUseBackend.live_frame

    def test_the_inherited_answer_is_unsupported(self) -> None:
        result = UnsupportedBackend("plan9", "no driver").live_frame(_APP, _REQ)
        assert (result.ok, result.text, result.snapshot) == (False, ls.REASON_UNSUPPORTED, None)

    def test_the_service_reads_the_inherited_answer_as_unsupported(self) -> None:
        svc = ComputerUseService(backend=FakeComputerUseBackend(), idx=SnapshotIndex())
        assert _tick(svc).reason == ls.REASON_UNSUPPORTED


class TestTheServiceFloors:
    def test_a_passing_frame_comes_back_in_memory_only(self, _home: Path) -> None:
        svc, backend = _streaming_service(DriverResult(ok=True, snapshot=_streamed()))
        with patch.object(floors, "emit_live_frame") as relay:
            frame = _tick(svc)
        assert (frame.reason, frame.jpeg, frame.width, frame.height) == ("", _JPEG, 640, 400)
        assert frame.fingerprint == ls.walk_fingerprint(_streamed())
        assert backend.live_calls == 1
        relay.assert_not_called()
        # Nothing was cached for the model and nothing was spooled.
        with pytest.raises(Exception):
            svc.cached(_APP, session_key="chat-1")
        assert not list(_home.rglob("*.jpg"))

    @pytest.mark.parametrize(
        ("changes", "reason"),
        [
            ({"has_secure": True}, ls.REASON_SECURE_FIELD),
            (
                {"elements": (ElementRec(index=0, role="AXTextField", secure=True),)},
                ls.REASON_SECURE_FIELD,
            ),
            ({"truncated": True}, ls.REASON_WALK_INCOMPLETE),
            ({"depth_truncated": True}, ls.REASON_WALK_INCOMPLETE),
            ({"app": dataclasses.replace(_APP, window_id=0)}, ls.REASON_WINDOW_UNAVAILABLE),
            ({"image_jpeg": b"\x89PNG\r\n\x1a\n" + b"x" * 8}, ls.REASON_WINDOW_UNAVAILABLE),
            ({"image_jpeg": b"", "image_omitted": OMITTED_MINIMIZED}, ls.REASON_MINIMIZED),
            ({"image_jpeg": b"", "image_omitted": OMITTED_BLANK_FRAME}, ls.REASON_BLANK),
            (
                {"image_jpeg": b"", "image_omitted": OMITTED_WINDOW_CHANGED},
                ls.REASON_WINDOW_UNAVAILABLE,
            ),
            (
                {"image_jpeg": b"", "image_omitted": OMITTED_CAPTURE_FAILED},
                ls.REASON_WINDOW_UNAVAILABLE,
            ),
            ({"image_jpeg": b""}, ls.REASON_WINDOW_UNAVAILABLE),
        ],
    )
    def test_the_floor_holds_the_frame(self, changes: dict, reason: str) -> None:
        svc, _ = _streaming_service(DriverResult(ok=True, snapshot=_streamed(**changes)))
        frame = _tick(svc)
        assert frame.reason == reason
        assert frame.jpeg == b""

    def test_a_secure_value_never_reaches_the_fingerprint(self) -> None:
        secret = ElementRec(index=0, role="AXTextField", secure=True, value="hunter2")
        raw = _streamed(elements=(secret,))
        svc, _ = _streaming_service(DriverResult(ok=True, snapshot=raw))
        frame = _tick(svc)
        assert frame.reason == ls.REASON_SECURE_FIELD
        assert frame.fingerprint == ls.walk_fingerprint(floors.harden_snapshot(raw))
        assert frame.fingerprint != ls.walk_fingerprint(raw)

    def test_the_title_the_walk_read_is_checked_again(self) -> None:
        svc, backend = _streaming_service(
            DriverResult(ok=True, snapshot=_streamed(window_title="Kiro Crew"))
        )
        frame = _tick(svc)
        assert backend.live_calls == 1
        assert (frame.reason, frame.jpeg) == (ls.REASON_DENIED_APP, b"")

    def test_a_denied_target_is_never_captured(self) -> None:
        svc, backend = _streaming_service(DriverResult(ok=True, snapshot=_streamed()))
        frame = svc.live_frame(
            dataclasses.replace(_APP, window_title="Kiro Crew"), _REQ, session_key="chat-1"
        )
        assert frame.reason == ls.REASON_DENIED_APP
        assert backend.live_calls == 0

    def test_a_withheld_screenshot_channel_holds_the_frame_before_any_capture(self) -> None:
        svc, backend = _streaming_service(DriverResult(ok=True, snapshot=_streamed()))
        with patch(
            "kiro_crew.computer_use.gate.permitted_observation_channels",
            return_value=frozenset(),
        ):
            frame = _tick(svc)
        assert frame.reason == ls.REASON_OBSERVATION_WITHHELD
        assert backend.live_calls == 0

    @pytest.mark.parametrize("keystone", ['{"enabled": false}', "{}"])
    def test_computer_use_off_holds_the_frame_before_any_capture(
        self, _home: Path, keystone: str
    ) -> None:
        (_home / "computer_use.json").write_text(keystone, encoding="utf-8")
        svc, backend = _streaming_service(DriverResult(ok=True, snapshot=_streamed()))
        assert _tick(svc).reason == ls.REASON_DISABLED
        assert backend.live_calls == 0

    def test_a_policy_that_keeps_computer_use_off_holds_the_frame(self) -> None:
        svc, backend = _streaming_service(DriverResult(ok=True, snapshot=_streamed()))
        with patch("kiro_crew.computer_use.enable_state.locked_by_policy", return_value=True):
            frame = _tick(svc)
        assert frame.reason == ls.REASON_NOT_ALLOWED
        assert backend.live_calls == 0

    def test_what_keeps_every_frame_back_is_read_without_the_backend(self) -> None:
        svc, backend = _streaming_service(DriverResult(ok=True, snapshot=_streamed()))
        assert svc.live_block(session_key="chat-1") == ""
        with patch.object(StreamingFake, "may_capture", return_value=False):
            assert svc.live_block(session_key="chat-1") == ls.REASON_NO_SCREEN_RECORDING
        with patch(
            "kiro_crew.computer_use.gate.permitted_observation_channels",
            return_value=frozenset(),
        ):
            assert svc.live_block(session_key="chat-1") == ls.REASON_OBSERVATION_WITHHELD
            # No screenshot of the agent ends that wait, so the card must not say so.
            with patch("kiro_crew.computer_use.gate.screenshots_wait_for_check", return_value=True):
                assert svc.live_block(session_key="chat-1") == ls.REASON_CHECK_PENDING
        svc, backend = _streaming_service(
            DriverResult(ok=True, snapshot=_streamed()), refusal="no session"
        )
        assert svc.live_block(session_key="chat-1") == ls.REASON_NO_DESKTOP_SESSION
        assert backend.live_calls == 0

    def test_no_desktop_session_holds_the_frame_before_any_capture(self) -> None:
        svc, backend = _streaming_service(
            DriverResult(ok=True, snapshot=_streamed()), refusal="no session"
        )
        assert _tick(svc).reason == ls.REASON_NO_DESKTOP_SESSION
        assert backend.live_calls == 0

    @pytest.mark.parametrize(
        ("text", "reason"),
        [
            (ls.REASON_SCREEN_LOCKED, ls.REASON_SCREEN_LOCKED),
            (ls.REASON_MINIMIZED, ls.REASON_MINIMIZED),
            ("the window went away", ls.REASON_WINDOW_UNAVAILABLE),
            ("", ls.REASON_WINDOW_UNAVAILABLE),
        ],
    )
    def test_a_backend_refusal_names_a_code_from_the_closed_set(self, text, reason) -> None:
        svc, _ = _streaming_service(DriverResult(ok=False, text=text))
        assert _tick(svc).reason == reason

    def test_an_ok_result_without_a_snapshot_is_held(self) -> None:
        svc, _ = _streaming_service(DriverResult(ok=True))
        assert _tick(svc).reason == ls.REASON_WINDOW_UNAVAILABLE

    def test_a_backend_that_raises_does_not_reach_the_caller(self) -> None:
        class Raising(StreamingFake):
            def live_frame(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
                raise RuntimeError("native fault")

        svc = ComputerUseService(backend=Raising(DriverResult(ok=True)), idx=SnapshotIndex())
        assert _tick(svc).reason == ls.REASON_WINDOW_UNAVAILABLE

    def test_a_malformed_policy_holds_the_frame(self, _home: Path) -> None:
        (_home / "computer_use.json").write_text(
            '{"enabled": true, "allowed_apps": "TextEdit"}', encoding="utf-8"
        )
        svc, backend = _streaming_service(DriverResult(ok=True, snapshot=_streamed()))
        frame = _tick(svc)
        assert frame.jpeg == b""
        assert backend.live_calls == 0


class TestTheDispatchMarks:
    def test_frame_scope_marks_a_dispatch_in_flight(self) -> None:
        registry = ls.DrivingRegistry()
        with patch.object(ls, "_shared_driving", registry):
            with screencast.frame_scope(session_key="chat-1", agent="a", app="x"):
                view = registry.view("chat-1")
                assert view is not None and view.in_flight == 1
                assert (view.agent, view.scope_app) == ("a", "x")
            assert registry.view("chat-1").in_flight == 0

    def test_a_failing_registry_never_breaks_the_dispatch(self) -> None:
        class Broken(ls.DrivingRegistry):
            def dispatch_started(self, *args, **kwargs) -> None:
                raise RuntimeError("start")

            def dispatch_ended(self, *args, **kwargs) -> None:
                raise RuntimeError("end")

        with patch.object(ls, "_shared_driving", Broken()):
            with screencast.frame_scope(session_key="chat-1"):
                ran = True
        assert ran

    def test_the_model_walk_publishes_the_target_and_its_budget(self) -> None:
        registry = ls.DrivingRegistry()
        backend = FakeComputerUseBackend()
        svc = ComputerUseService(backend=backend, idx=SnapshotIndex())
        app = backend.apps[0]
        req = SnapshotRequest(max_nodes=321, want_image=False)
        with patch.object(ls, "_shared_driving", registry):
            with screencast.frame_scope(session_key="chat-1"):
                svc.snapshot(app, req, session_key="chat-1")
        view = registry.view("chat-1")
        assert view.target == app
        assert view.budget == req
        assert not registry.any_model_image()

    def test_a_walk_with_no_scope_publishes_nothing(self) -> None:
        registry = ls.DrivingRegistry()
        backend = FakeComputerUseBackend()
        svc = ComputerUseService(backend=backend, idx=SnapshotIndex())
        with patch.object(ls, "_shared_driving", registry):
            svc.snapshot(backend.apps[0], SnapshotRequest(), session_key="chat-1")
        assert registry.view("chat-1") is None

    def test_computer_end_turn_ends_the_turn(self) -> None:
        registry = ls.DrivingRegistry()
        backend = FakeComputerUseBackend()
        svc = ComputerUseService(backend=backend, idx=SnapshotIndex())
        with patch.object(ls, "_shared_driving", registry):
            with screencast.frame_scope(session_key="chat-1"):
                svc.snapshot(backend.apps[0], SnapshotRequest(), session_key="chat-1")
            svc.end_turn(session_key="chat-1")
        assert registry.view("chat-1").turn_open is False
