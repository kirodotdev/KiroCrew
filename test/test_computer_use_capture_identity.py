"""The window re-check around a capture (``capture_identity.py``) and its macOS caller.

A frame is kept only when the window read just before the capture belongs to the
snapshot's app and the read just after matches it; a change is tried once more, and a
second change omits the frame as ``OMITTED_WINDOW_CHANGED``. The platform-free half is
driven with scripted reads; the macOS half (``capture_macos.capture_snapshot_image``)
with ``macos_ffi.window_identity`` and the encode patched, so no framework loads and
no window is captured.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import inspect
from pathlib import Path
from types import ModuleType

import pytest

from kiro_crew.computer_use import capture_macos, macos_ffi, render
from kiro_crew.computer_use.types import (
    DEFAULT_TEXT_LIMIT,
    SCREENSHOT_DIR_NAME,
    AppRef,
    ElementRec,
    Snapshot,
    SnapshotRequest,
)

_PID = 1041
_WINDOW_ID = 8801
_APP = AppRef(name="TextEdit", pid=_PID, bundle_id="com.apple.TextEdit", window_id=_WINDOW_ID)
_JPEG = b"\xff\xd8\xff\xc0\x00\x11\x08\x03\xf0\x05\x00\x03\x01\x11\x00\xff\xd9"
_HERE = (100.0, 80.0, 900.0, 600.0)
_THERE = (140.0, 80.0, 900.0, 600.0)


@pytest.fixture(name="ci")
def capture_identity_fixture() -> ModuleType:
    """The module under test, imported here so a tree without it fails one test only."""
    return importlib.import_module("kiro_crew.computer_use.capture_identity")


@pytest.fixture(name="window_changed")
def window_changed_fixture() -> str:
    """The omission code, read here so a missing constant fails one test only."""
    return importlib.import_module("kiro_crew.computer_use.types").OMITTED_WINDOW_CHANGED


class _Script:
    """Reads that answer from a list in order, and a capture that counts its runs."""

    def __init__(self, reads: list) -> None:
        self.reads = list(reads)
        self.read_count = 0
        self.captures = 0

    def read(self):
        self.read_count += 1
        return self.reads.pop(0)

    def capture(self):
        self.captures += 1
        return f"frame {self.captures}"


def _at(ci: ModuleType, bounds=_HERE, *, pid: int = _PID, layer: int = 0):
    return ci.WindowIdentity(pid=pid, layer=layer, bounds=bounds)


# ── the platform-free compare and retry ──


class TestCaptureUnchanged:
    def test_a_steady_window_is_captured_once_between_two_reads(self, ci):
        script = _Script([_at(ci), _at(ci)])
        assert ci.capture_unchanged(script.read, script.capture, pid=_PID) == "frame 1"
        assert (script.captures, script.read_count) == (1, 2)

    def test_a_window_that_moved_once_is_captured_again_and_kept(self, ci):
        script = _Script([_at(ci), _at(ci, _THERE), _at(ci, _THERE), _at(ci, _THERE)])
        assert ci.capture_unchanged(script.read, script.capture, pid=_PID) == "frame 2"
        assert script.captures == 2

    def test_a_window_that_keeps_moving_is_omitted_after_one_retry(self, ci):
        moving = [_at(ci, (100.0 + step, 80.0, 900.0, 600.0)) for step in range(6)]
        script = _Script(moving)
        assert ci.capture_unchanged(script.read, script.capture, pid=_PID) is None
        assert script.captures == ci.CAPTURE_ATTEMPTS == 2
        assert script.read_count == 4

    def test_a_window_owned_by_another_process_is_never_captured(self, ci):
        """An id that names another app's window is not read for pixels at all."""
        script = _Script([_at(ci, pid=_PID + 1)] * 2)
        assert ci.capture_unchanged(script.read, script.capture, pid=_PID) is None
        assert script.captures == 0

    def test_a_window_that_cannot_be_read_is_never_captured(self, ci):
        script = _Script([None, None])
        assert ci.capture_unchanged(script.read, script.capture, pid=_PID) is None
        assert script.captures == 0

    def test_a_window_gone_after_the_capture_is_not_kept(self, ci):
        script = _Script([_at(ci), None, _at(ci), None])
        assert ci.capture_unchanged(script.read, script.capture, pid=_PID) is None
        assert script.captures == 2

    def test_an_empty_capture_of_a_steady_window_is_handed_back(self, ci):
        """The caller's own failure stays its own: only a changed window becomes ``None``."""
        result = ci.capture_unchanged(lambda: _at(ci), lambda: (b"", 0, 0), pid=_PID)
        assert result == (b"", 0, 0)

    @pytest.mark.parametrize(
        "after",
        [
            pytest.param({"bounds": _THERE}, id="moved"),
            pytest.param({"bounds": (100.0, 80.0, 900.0, 640.0)}, id="resized"),
            pytest.param({"layer": 3}, id="changed layer"),
            pytest.param({"pid": _PID + 1}, id="changed owner"),
        ],
    )
    def test_any_field_that_changed_makes_another_window(self, ci, after):
        before = _at(ci)
        assert ci.same_window(before, before)
        assert not ci.same_window(before, dataclasses.replace(before, **after))

    def test_an_unread_side_is_never_the_same_window(self, ci):
        assert not ci.same_window(None, None)
        assert not ci.same_window(_at(ci), None)
        assert not ci.same_window(None, _at(ci))

    def test_the_compare_imports_nothing_platform_specific(self, ci):
        """The Windows capture imports the same compare, so it must load anywhere."""
        tree = ast.parse(inspect.getsource(ci))
        imported = {
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module
        } | {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        assert imported <= {"__future__", "dataclasses", "typing"}


# ── the macOS capture ──


@pytest.fixture
def spool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / SCREENSHOT_DIR_NAME
    monkeypatch.setattr(macos_ffi, "shots_dir_default", lambda: str(target))
    return target


@pytest.fixture
def encodes(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Stub the native capture; records the window id of each run."""
    runs: list[int] = []

    def _capture(window_id: int, *, max_px: int, quality: float):
        runs.append(window_id)
        return _JPEG, 1280, 1008

    monkeypatch.setattr(macos_ffi, "capture_window_jpeg", _capture)
    return runs


def _reads(monkeypatch: pytest.MonkeyPatch, answers: list) -> list[int]:
    """Answer ``window_identity`` from *answers* in order; returns the ids it was asked for."""
    asked: list[int] = []

    def _read(window_id: int):
        asked.append(window_id)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(macos_ffi, "window_identity", _read)
    return asked


def _snapshot() -> Snapshot:
    return Snapshot(
        app=_APP,
        elements=(ElementRec(index=0, role="AXWindow", title="Notes.txt"),),
        window_title="Notes.txt",
        captured_at=1234.0,
        window_bounds=_HERE,
    )


@pytest.fixture(autouse=True)
def _the_title_of_the_window_passes(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """These cases are about the capture; ``test_computer_use_other_space_macos.py`` has the title."""
    elsewhere = capture_macos.other_space_macos
    _floor_monkeypatch.setattr(elsewhere, "target_may_be_driven", lambda *_: True)
    _floor_monkeypatch.setattr(macos_ffi, "preflight_screen_capture", lambda: True)


class TestMacosCapture:
    def test_a_steady_window_is_attached_after_reading_its_own_id_twice(
        self, ci, spool, encodes, monkeypatch
    ):
        asked = _reads(monkeypatch, [_at(ci), _at(ci)])
        result = capture_macos.capture_snapshot_image(_snapshot())
        assert result.image_jpeg == _JPEG and result.image_path
        assert result.image_omitted == ""
        assert asked == [_WINDOW_ID, _WINDOW_ID]
        assert encodes == [_WINDOW_ID]

    def test_a_window_that_moved_once_is_attached_from_the_second_capture(
        self, ci, spool, encodes, monkeypatch
    ):
        _reads(monkeypatch, [_at(ci), _at(ci, _THERE), _at(ci, _THERE), _at(ci, _THERE)])
        result = capture_macos.capture_snapshot_image(_snapshot())
        assert result.image_path
        assert len(encodes) == 2

    def test_a_window_that_kept_moving_is_dropped_with_its_reason(
        self, ci, window_changed, spool, encodes, monkeypatch
    ):
        """A drag in progress: every read differs, so the frame is never attached."""
        moving = [_at(ci, (100.0 + step, 80.0, 900.0, 600.0)) for step in range(4)]
        _reads(monkeypatch, moving)
        snap = _snapshot()
        result = capture_macos.capture_snapshot_image(snap)
        assert len(encodes) == 2
        assert result.image_omitted == window_changed
        assert not spool.exists() or not list(spool.iterdir()), "a dropped frame was spooled"
        for field in dataclasses.fields(Snapshot):
            if field.name != "image_omitted":
                assert getattr(result, field.name) == getattr(snap, field.name), field.name

    def test_a_window_another_app_owns_is_never_captured(
        self, ci, window_changed, spool, encodes, monkeypatch
    ):
        _reads(monkeypatch, [_at(ci, pid=_PID + 7)] * 2)
        result = capture_macos.capture_snapshot_image(_snapshot())
        assert result.image_omitted == window_changed
        assert encodes == []

    def test_a_read_that_raises_drops_the_frame_and_does_not_raise(
        self, window_changed, spool, encodes, monkeypatch
    ):
        _reads(monkeypatch, [OSError("window server said no")] * 2)
        result = capture_macos.capture_snapshot_image(_snapshot())
        assert result.image_omitted == window_changed
        assert encodes == []

    def test_the_dropped_frame_is_announced_by_its_note(self, window_changed):
        note = importlib.import_module("kiro_crew.computer_use.types").WINDOW_CHANGED_NOTE
        snap = dataclasses.replace(
            _snapshot(), image_omitted=window_changed, walk_budget=SnapshotRequest(want_image=True)
        )
        assert render.render_tree(snap, text_limit=DEFAULT_TEXT_LIMIT).endswith(f"\n\n{note}")
        assert note.startswith("Screenshot unavailable:") and "complete" in note
        # A read that failed drops the frame too (the test above), so the note names it
        # beside the changes a read can see, and claims no cause it did not observe.
        assert "could not be read" in note
