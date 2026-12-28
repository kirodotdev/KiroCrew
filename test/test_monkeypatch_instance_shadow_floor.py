"""``conftest_floor_monkeypatch``: an instance patch of a class method leaves nothing behind.

pytest records a bound method as the value to restore, so without the floor ``undo()``
leaves it on the instance and a later class patch never sees a call. On the ``sel()``
singleton that made ``test_chat_rename_directive.py`` fail with ``call_args`` ``None``
whenever ``test_app_update_ask.py`` ran earlier on the same xdist worker.
"""

from __future__ import annotations

from unittest import mock

import pytest


class _Log:
    def write(self) -> str:
        return "real"

    @property
    def level(self) -> str:
        return self.__dict__.get("_level", "info")

    @level.setter
    def level(self, value: str) -> None:
        self.__dict__["_level"] = value


def test_an_instance_patch_of_a_method_is_deleted_on_undo() -> None:
    log = _Log()
    patch = pytest.MonkeyPatch()
    patch.setattr(log, "write", lambda: "patched")
    assert log.write() == "patched"
    patch.undo()

    assert "write" not in vars(log)
    with pytest.MonkeyPatch.context() as later:
        recorder = mock.MagicMock(return_value="recorded")
        later.setattr(_Log, "write", recorder)
        assert log.write() == "recorded"
    assert recorder.call_args is not None
    assert log.write() == "real"


def test_a_value_the_instance_already_held_is_put_back() -> None:
    log = _Log()
    log.write = lambda: "own"  # type: ignore[method-assign]
    patch = pytest.MonkeyPatch()
    patch.setattr(log, "write", lambda: "patched")
    patch.undo()
    assert log.write() == "own"


def test_two_patches_of_one_name_unwind_to_the_class() -> None:
    log = _Log()
    patch = pytest.MonkeyPatch()
    patch.setattr(log, "write", lambda: "first")
    patch.setattr(log, "write", lambda: "second")
    patch.undo()
    assert "write" not in vars(log)
    assert log.write() == "real"


def test_a_property_is_restored_through_its_setter() -> None:
    log = _Log()
    patch = pytest.MonkeyPatch()
    patch.setattr(log, "level", "debug")
    assert log.level == "debug"
    patch.undo()
    assert log.level == "info"


def test_a_mock_target_keeps_pytests_own_undo() -> None:
    target = mock.MagicMock()
    child = target.write
    patch = pytest.MonkeyPatch()
    patch.setattr(target, "write", "patched")
    patch.undo()
    assert target.write is child
