"""``conftest_floor_monkeypatch``: an instance patch of a class method leaves nothing behind.

After ``undo()`` the instance holds no attribute the patch created, so a later patch of
the same name on the class sees every call. Targets the floor does not handle keep
pytest's own undo.
"""

from __future__ import annotations

import functools
import types
from unittest import mock

import pytest


class _Log:
    def write(self) -> str:
        return "real"

    @staticmethod
    def kind() -> str:
        return "static"

    @property
    def level(self) -> str:
        return self.__dict__.get("_level", "info")

    @level.setter
    def level(self, value: str) -> None:
        self.__dict__["_level"] = value


class _SetOnly:
    """A data descriptor with ``__set__`` only, storing under its own name."""

    def __set_name__(self, owner: type, name: str) -> None:
        self.name = name

    def __get__(self, obj: object, owner: type | None = None) -> object:
        return self if obj is None else obj.__dict__.get(self.name, "unset")

    def __set__(self, obj: object, value: object) -> None:
        obj.__dict__[self.name] = value


class _Cached:
    flag = _SetOnly()

    @functools.cached_property
    def pool(self) -> object:
        return object()


class _Slotted:
    __slots__ = ("value",)

    def __init__(self) -> None:
        self.value = "real"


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


def test_a_property_keeps_pytests_undo_through_its_setter() -> None:
    log = _Log()
    patch = pytest.MonkeyPatch()
    patch.setattr(log, "level", "debug")
    assert log.level == "debug"
    patch.undo()
    assert log.level == "info"
    assert "level" not in vars(log)


def test_a_mock_target_keeps_pytests_own_undo() -> None:
    target = mock.MagicMock()
    child = target.write
    patch = pytest.MonkeyPatch()
    patch.setattr(target, "write", "patched")
    patch.undo()
    assert target.write is child


def test_a_class_target_keeps_its_staticmethod() -> None:
    patch = pytest.MonkeyPatch()
    patch.setattr(_Log, "kind", lambda: "patched")
    patch.undo()
    assert isinstance(_Log.__dict__["kind"], staticmethod)
    assert _Log().kind() == "static"


def test_a_module_target_is_restored() -> None:
    module = types.ModuleType("floor_probe")
    module.value = "real"  # type: ignore[attr-defined]
    patch = pytest.MonkeyPatch()
    patch.setattr(module, "value", "patched")
    patch.undo()
    assert module.value == "real"  # type: ignore[attr-defined]


def test_a_missing_attribute_set_without_raising_is_deleted() -> None:
    log = _Log()
    patch = pytest.MonkeyPatch()
    patch.setattr(log, "extra", "patched", raising=False)
    patch.undo()
    assert not hasattr(log, "extra")


def test_a_set_only_descriptor_is_restored_through_its_setter() -> None:
    cached = object.__new__(_Cached)
    patch = pytest.MonkeyPatch()
    patch.setattr(cached, "flag", "patched")
    assert cached.flag == "patched"
    patch.undo()
    assert cached.flag == "unset"


def test_a_filled_cached_property_keeps_its_object() -> None:
    cached = _Cached()
    pool = cached.pool
    patch = pytest.MonkeyPatch()
    patch.setattr(cached, "pool", "patched")
    patch.undo()
    assert cached.pool is pool


def test_an_empty_cached_property_keeps_the_object_built_for_the_patch() -> None:
    cached = _Cached()
    patch = pytest.MonkeyPatch()
    patch.setattr(cached, "pool", "patched")
    patch.undo()
    assert "pool" in vars(cached)
    assert cached.pool is cached.pool


def test_a_slotted_target_is_restored() -> None:
    slotted = _Slotted()
    patch = pytest.MonkeyPatch()
    patch.setattr(slotted, "value", "patched")
    patch.undo()
    assert slotted.value == "real"
