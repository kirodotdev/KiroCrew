"""On Windows a closed chat's folder is free, and a memory reading still refuses.

Windows refuses to delete a running process's current directory. A shared KAS engine
runs in the folder of the chat that founded it, so an engine shared across folders, or
kept as a warm spare, held that folder after its last chat closed. There the folder is
in the engine's key and such an engine is never kept.
"""

from __future__ import annotations

import importlib.util
import itertools
import sys
from types import SimpleNamespace
from typing import Any

import pytest

import kiro_crew.runtime_ownership as ro
from kiro_crew import limits_off, runtime_spare
from kiro_crew.acp import chat_runtime_sharing_fabric as sharing_fabric
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.testing.ids import UNALLOCATABLE_PID

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _module_on(monkeypatch: pytest.MonkeyPatch, module: Any, platform: str) -> Any:
    """A private copy of *module* imported as on *platform*: its constants are set once."""
    name = f"{module.__name__}_on_{platform}"
    spec = importlib.util.spec_from_file_location(name, module.__file__)
    assert spec is not None and spec.loader is not None
    copy = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, copy)
    with monkeypatch.context() as m:
        m.setattr(sys, "platform", platform)
        spec.loader.exec_module(copy)
    return copy


def _key(sharing: Any, folder: str) -> Any:
    return sharing.ChatRuntimeKey.build(
        work_dir=folder,
        agent="a",
        sandbox_mode="auto",
        extra_env={},
        acp_backend=ACP_BACKEND_KAS,
        tool_search=None,
        memory_mode="persistent",
        mcp_gateway_overlay=None,
        mcp_gateway_socket=None,
        trust_scope=("pool", "", ""),
    )


class _Runtime:
    acp_backend = ACP_BACKEND_KAS

    def __init__(self, offset: int) -> None:
        self.pid = UNALLOCATABLE_PID + offset

    def is_alive(self) -> bool:
        return True

    async def kill(self, *, expected: bool, reason: str) -> None:
        return None


@pytest.fixture
def table(runtime_fabric_on):
    ro._reset_for_tests()
    yield ro.table()
    ro._reset_for_tests()


def _spawner():
    counter = itertools.count(1)

    async def spawn():
        return _Runtime(next(counter))

    return spawn


@pytest.mark.asyncio
async def test_rf_row_13_two_folders_are_two_engines_and_the_last_chat_ends_its_own(
    monkeypatch, table, tmp_path
):
    windows = _module_on(monkeypatch, sharing_fabric, "win32")
    monkeypatch.setattr(runtime_spare, "sys", SimpleNamespace(platform="win32"))
    one, two = (_key(windows, str(tmp_path / n)) for n in ("one", "two"))
    spawn = _spawner()
    a = await table.acquire(one, "dashboard:chat-1-1", spawn, cap=64)
    b = await table.acquire(two, "dashboard:chat-2-1", spawn, cap=64)
    again = await table.acquire(one, "dashboard:chat-3-1", spawn, cap=64)
    assert a.runtime is not b.runtime and again.runtime is a.runtime

    assert await table.release(a.lease, keep_spare=True) is None, "a chat is still in it"
    # The release hands the engine back to be killed, so the folder is free now.
    assert await table.release(again.lease, keep_spare=True) is a.runtime
    assert runtime_spare._spares(table) == []


@pytest.mark.parametrize(("platform", "engines"), [("linux", 1), ("darwin", 2), ("win32", 2)])
def test_rf_row_13_the_folder_is_in_the_key_on_macos_and_windows(monkeypatch, platform, engines):
    sharing = _module_on(monkeypatch, sharing_fabric, platform)
    assert len({_key(sharing, "/one"), _key(sharing, "/two")}) == engines


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("platform", "kept"), [("linux", True), ("darwin", True), ("win32", False)]
)
async def test_rf_row_72_only_windows_keeps_no_spare_for_a_folder(
    monkeypatch, table, platform, kept
):
    sharing = _module_on(monkeypatch, sharing_fabric, platform)
    monkeypatch.setattr(runtime_spare, "sys", SimpleNamespace(platform=platform))
    acq = await table.acquire(_key(sharing, "/one"), "dashboard:chat-1-1", _spawner(), cap=64)
    left = await table.release(acq.lease, keep_spare=True)
    assert (left is None) is kept
    assert len(runtime_spare._spares(table)) == int(kept)


@pytest.mark.parametrize(
    ("platform", "lifted"), [("linux", True), ("darwin", True), ("win32", False)]
)
def test_rf_row_14_a_memory_reading_still_refuses_on_windows(monkeypatch, platform, lifted):
    assert _module_on(monkeypatch, limits_off, platform).HOST_MEMORY_LIFTS is lifted
    monkeypatch.setattr(limits_off, "HOST_MEMORY_LIFTS", lifted)
    monkeypatch.setattr(limits_off, "_shares", lambda: True)
    assert limits_off.lifted(limits_off.HOST_MEMORY) is lifted
    assert limits_off.gateway_lifted(limits_off.HOST_MEMORY) is lifted
    others = limits_off.OFF_BY_DEFAULT - {limits_off.HOST_MEMORY}
    assert all(limits_off.lifted(name) for name in others)


def test_rf_row_14_off_is_mains_answer(monkeypatch):
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC")
    for lifts in (True, False):
        monkeypatch.setattr(limits_off, "HOST_MEMORY_LIFTS", lifts)
        assert limits_off.lifted(limits_off.HOST_MEMORY) is False


def test_these_platform_copies_leave_the_real_modules_alone(monkeypatch):
    before = sharing_fabric.KAS_PER_SESSION_FIELDS
    _module_on(monkeypatch, sharing_fabric, "win32")
    assert sharing_fabric.KAS_PER_SESSION_FIELDS is before
