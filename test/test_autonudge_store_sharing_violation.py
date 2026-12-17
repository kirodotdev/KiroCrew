"""A Windows program holding ``autonudge.json`` without write sharing delays the start.

``_load`` opens the store for read and write at every start, because the Windows lock
needs a writable handle. While another program (a backup or sync tool) holds the file
and shares only reading, that open fails with ``PermissionError``. The read retries
that window with the budget ``read_bytes_with_retry`` uses, so a hold that clears
inside it costs a short wait instead of the start. A hold that outlasts the budget still
raises, and POSIX keeps one attempt. Off Windows the refusal is simulated by patching
the store module's ``open``; on Windows one test holds a real handle.
"""

from __future__ import annotations

import builtins
import json
import sys

import pytest

from kiro_crew import atomic_write as aw
from kiro_crew import platform_compat
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.autonudge_service import store as store_module

_VALID = json.dumps(
    {
        "version": 1,
        "loops": [{"id": "keep", "slot_key": "chat-1-1", "message": "go", "idle_secs": 300}],
    }
).encode()


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(aw, "_REPLACE_BACKOFF_SECONDS", 0)


async def _start(svc: AutoNudgeService) -> None:
    try:
        await svc.start()
    except PermissionError as exc:
        pytest.fail(f"start() raised while the hold cleared inside the budget: {exc}")


def _hold_store(monkeypatch: pytest.MonkeyPatch, *, times: int) -> dict:
    """Make the store's open raise a sharing violation *times* times, then open it."""
    state = {"opens": 0}

    def held_open(file, *args, **kwargs):  # type: ignore[no-untyped-def]
        if str(file).endswith("autonudge.json"):
            state["opens"] += 1
            if state["opens"] <= times:
                raise PermissionError(13, "Permission denied", str(file))
        return builtins.open(file, *args, **kwargs)

    monkeypatch.setattr(store_module, "open", held_open, raising=False)
    return state


@pytest.mark.asyncio
async def test_a_hold_that_clears_inside_the_budget_loads_the_store(
    windows: None, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "autonudge.json").write_bytes(_VALID)
    state = _hold_store(monkeypatch, times=aw._REPLACE_MAX_ATTEMPTS - 1)
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        await _start(svc)

        assert list(svc._loops) == ["keep"]
        assert svc._store.load_refused is False
        assert state["opens"] == aw._REPLACE_MAX_ATTEMPTS
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_hold_past_the_budget_still_raises(
    windows: None, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "autonudge.json").write_bytes(_VALID)
    state = _hold_store(monkeypatch, times=aw._REPLACE_MAX_ATTEMPTS)
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        with pytest.raises(PermissionError):
            await svc.start()

        assert state["opens"] == aw._REPLACE_MAX_ATTEMPTS
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_posix_keeps_one_attempt(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    (tmp_path / "autonudge.json").write_bytes(_VALID)
    state = _hold_store(monkeypatch, times=1)
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        with pytest.raises(PermissionError):
            await svc.start()

        assert state["opens"] == 1
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_store_that_does_not_parse_is_read_once(
    windows: None, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "autonudge.json").write_bytes(b"")
    state = _hold_store(monkeypatch, times=0)
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        await svc.start()

        assert svc._store.load_refused is True
        assert state["opens"] == 1
    finally:
        svc.stop()


@pytest.mark.skipif(sys.platform != "win32", reason="a sharing violation is a Windows refusal")
@pytest.mark.asyncio
async def test_a_real_read_only_holder_delays_the_start_until_it_closes(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ctypes
    from ctypes import wintypes

    store = tmp_path / "autonudge.json"
    store.write_bytes(_VALID)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    generic_read, file_share_read, open_existing, file_attribute_normal = (
        0x80000000,
        0x1,
        3,
        0x80,
    )
    handle = kernel32.CreateFileW(
        str(store), generic_read, file_share_read, None, open_existing, file_attribute_normal, None
    )
    assert handle not in (None, wintypes.HANDLE(-1).value), ctypes.get_last_error()
    held = [handle]
    refusals: list[PermissionError] = []

    def open_then_release(file, *args, **kwargs):  # type: ignore[no-untyped-def]
        try:
            return builtins.open(file, *args, **kwargs)
        except PermissionError as exc:
            refusals.append(exc)
            if held:
                kernel32.CloseHandle(held.pop())
            raise

    monkeypatch.setattr(store_module, "open", open_then_release, raising=False)
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        await _start(svc)

        assert refusals, "the holder did not refuse the store's open"
        assert list(svc._loops) == ["keep"]
    finally:
        svc.stop()
        if held:
            kernel32.CloseHandle(held.pop())
