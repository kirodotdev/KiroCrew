"""With the runtime fabric on, a turn waits out a descriptor shortage instead of failing."""

from __future__ import annotations

import errno
import os

import pytest

from kiro_crew.dashboard.chat_turn import fd_room_fabric as room


def _fail_opens(monkeypatch: pytest.MonkeyPatch, failures: list[int]) -> list[int]:
    """Each open pops one errno from *failures* and raises it; the rest succeed."""
    real, opened = os.open, []

    def fake(path, flags, *args, **kwargs):
        if failures:
            code = failures.pop()
            raise OSError(code, os.strerror(code))
        opened.append(real(path, flags, *args, **kwargs))
        return opened[-1]

    monkeypatch.setattr(room.os, "open", fake)
    return opened


def test_the_probe_gives_back_every_descriptor_it_took(monkeypatch: pytest.MonkeyPatch) -> None:
    opened = _fail_opens(monkeypatch, [])
    assert room.has_room()
    assert len(opened) == room.ROOM
    for fd in opened:
        with pytest.raises(OSError):
            os.fstat(fd)


@pytest.mark.parametrize("code", [errno.EMFILE, errno.ENFILE])
def test_no_descriptor_left_reads_as_no_room(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    _fail_opens(monkeypatch, [code])
    assert not room.has_room()


def test_another_failure_never_holds_a_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    _fail_opens(monkeypatch, [errno.EACCES])
    assert room.has_room()


@pytest.mark.asyncio
async def test_a_turn_goes_on_as_soon_as_there_is_room(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = [False, False, True]
    monkeypatch.setattr(room, "has_room", lambda: answers.pop(0))
    monkeypatch.setattr(room, "_POLL_SECS", 0.0)
    await room.wait_for_room("dashboard:chat-1")
    assert answers == []


@pytest.mark.asyncio
async def test_a_shortage_that_does_not_pass_holds_a_turn_for_the_bound_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(room, "has_room", lambda: False)
    monkeypatch.setattr(room, "MAX_WAIT_SECS", 0.0)
    await room.wait_for_room("dashboard:chat-1")
