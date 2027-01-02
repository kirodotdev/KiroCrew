"""A poll that loses the Windows sharing window reads again instead of failing.

On Windows a read of a file fails with ``[Errno 13]`` for a moment while another
thread's ``os.replace`` puts a new copy in place. ``wait_until`` and
``async_wait_until`` take that as "not yet" there, also when a product reader
wraps it in its own error; on POSIX the ``PermissionError`` is a real fault and
propagates at once. The platform is forced through the module's flag, so both
halves run on every runner.
"""

from __future__ import annotations

import pytest

from kiro_crew.testing import wait


class _StoreUnreadable(Exception):
    """A product reader's own error, raised from the refused read."""


def _refused_twice(wrapped: bool):
    """A predicate whose first two reads are refused, and whose third returns the state."""
    reads: list[int] = []

    def predicate():
        reads.append(1)
        if len(reads) <= 2:
            refused = PermissionError(13, "Permission denied", "state.json")
            if wrapped:
                raise _StoreUnreadable("state.json is unreadable") from refused
            raise refused
        return {"stage": "paused"}

    return predicate, reads


@pytest.mark.parametrize("wrapped", [False, True], ids=["bare", "wrapped"])
def test_wait_until_reads_again_after_a_refused_read_on_windows(monkeypatch, wrapped):
    monkeypatch.setattr(wait, "_SHARING_WINDOW_IS_NOT_YET", True)
    predicate, reads = _refused_twice(wrapped)

    assert wait.wait_until(predicate, timeout=wait.default_timeout()) == {"stage": "paused"}
    assert len(reads) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("off_loop", [False, True], ids=["on-loop", "off-loop"])
@pytest.mark.parametrize("wrapped", [False, True], ids=["bare", "wrapped"])
async def test_async_wait_until_reads_again_after_a_refused_read_on_windows(
    monkeypatch, wrapped, off_loop
):
    monkeypatch.setattr(wait, "_SHARING_WINDOW_IS_NOT_YET", True)
    predicate, reads = _refused_twice(wrapped)

    value = await wait.async_wait_until(
        predicate, timeout=wait.default_timeout(), off_loop=off_loop
    )

    assert value == {"stage": "paused"}
    assert len(reads) == 3


def test_a_read_refused_until_the_deadline_names_the_refusal(monkeypatch):
    monkeypatch.setattr(wait, "_SHARING_WINDOW_IS_NOT_YET", True)

    def refused():
        raise PermissionError(13, "Permission denied", "state.json")

    with pytest.raises(AssertionError, match="still false") as caught:
        wait.wait_until(refused, timeout=0)
    assert isinstance(caught.value.__cause__, PermissionError)


@pytest.mark.parametrize("wrapped", [False, True], ids=["bare", "wrapped"])
def test_a_refused_read_propagates_at_once_off_windows(monkeypatch, wrapped):
    monkeypatch.setattr(wait, "_SHARING_WINDOW_IS_NOT_YET", False)
    predicate, reads = _refused_twice(wrapped)

    with pytest.raises(_StoreUnreadable if wrapped else PermissionError):
        wait.wait_until(predicate, timeout=wait.default_timeout())
    assert len(reads) == 1


def test_a_refusal_the_code_raises_itself_propagates_on_windows(monkeypatch):
    monkeypatch.setattr(wait, "_SHARING_WINDOW_IS_NOT_YET", True)
    reads: list[int] = []

    def refused_by_policy():
        reads.append(1)
        raise PermissionError("the path must be under the data home")

    with pytest.raises(PermissionError, match="must be under"):
        wait.wait_until(refused_by_policy, timeout=wait.default_timeout())
    assert len(reads) == 1


def test_an_error_raised_while_handling_a_refused_read_propagates(monkeypatch):
    monkeypatch.setattr(wait, "_SHARING_WINDOW_IS_NOT_YET", True)
    reads: list[int] = []

    def checks_the_refusal():
        reads.append(1)
        try:
            raise PermissionError(13, "Permission denied", "state.json")
        except PermissionError:
            raise KeyError("stage")  # noqa: B904

    with pytest.raises(KeyError):
        wait.wait_until(checks_the_refusal, timeout=wait.default_timeout())
    assert len(reads) == 1


@pytest.mark.asyncio
async def test_another_error_still_propagates_at_once_on_windows(monkeypatch):
    monkeypatch.setattr(wait, "_SHARING_WINDOW_IS_NOT_YET", True)
    reads: list[int] = []

    def broken():
        reads.append(1)
        raise KeyError("stage")

    with pytest.raises(KeyError):
        await wait.async_wait_until(broken, timeout=wait.default_timeout())
    assert len(reads) == 1
