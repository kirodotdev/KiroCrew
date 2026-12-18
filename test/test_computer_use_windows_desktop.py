"""``windows_desktop``: the Windows desktop-session fact, read through a fake ``kernel32``.

Runs on every platform: ``platform_compat.IS_WINDOWS`` is flipped and
``ctypes.WinDLL`` is replaced by a loader handing out a fake ``kernel32``, so a
macOS or Linux shard runs the same read a Windows host does. The one test that
needs the real kernel runs on Windows only.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from kiro_crew import platform_compat
from kiro_crew.computer_use import windows_desktop

_PID = 4242


class _Export:
    """One ``kernel32`` export: records its calls and holds the types the read sets."""

    def __init__(self, run: Callable[..., int]) -> None:
        self._run = run
        self.calls: list[tuple[Any, ...]] = []
        self.argtypes: Any = None
        self.restype: Any = None

    def __call__(self, *args: Any) -> int:
        self.calls.append(args)
        return self._run(*args)


def _kernel32(session: int, *, ok: bool = True) -> SimpleNamespace:
    """A ``kernel32`` whose ``ProcessIdToSessionId`` writes *session* or returns FALSE."""

    def to_session(_pid: int, out: Any) -> int:
        if not ok:
            return 0
        ctypes.cast(out, ctypes.POINTER(wintypes.DWORD)).contents.value = session
        return 1

    return SimpleNamespace(
        GetCurrentProcessId=_Export(lambda: _PID), ProcessIdToSessionId=_Export(to_session)
    )


@pytest.fixture(name="loads")
def loads_fixture(monkeypatch: pytest.MonkeyPatch) -> "list[tuple[str, dict]]":
    """Every ``ctypes.WinDLL`` load; raises if a test reaches it without installing one."""
    seen: list[tuple[str, dict]] = []

    def unexpected(name: str, **kwargs: Any) -> Any:
        seen.append((name, kwargs))
        raise AssertionError("ctypes.WinDLL was loaded")

    monkeypatch.setattr(ctypes, "WinDLL", unexpected, raising=False)
    return seen


@pytest.fixture(name="windows")
def windows_fixture(
    monkeypatch: pytest.MonkeyPatch, loads: "list[tuple[str, dict]]"
) -> Callable[..., None]:
    """A Windows host whose ``ctypes.WinDLL`` hands out *kernel32*, or raises *error*."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)

    def install(kernel32: Any = None, *, error: "Exception | None" = None) -> None:
        def load(name: str, **kwargs: Any) -> Any:
            loads.append((name, kwargs))
            if error is not None:
                raise error
            return kernel32

        monkeypatch.setattr(ctypes, "WinDLL", load, raising=False)

    return install


class TestSessionId:
    @pytest.mark.parametrize("session", [0, 1, 7])
    def test_the_id_is_read_for_this_process(
        self, windows: Callable[..., None], loads: list, session: int
    ) -> None:
        kernel32 = _kernel32(session)
        windows(kernel32)
        assert windows_desktop.session_id() == session
        assert loads == [("kernel32", {"use_last_error": True})]
        assert kernel32.ProcessIdToSessionId.calls[0][0] == _PID

    def test_both_exports_are_typed_before_the_call(self, windows: Callable[..., None]) -> None:
        kernel32 = _kernel32(1)
        windows(kernel32)
        windows_desktop.session_id()
        assert kernel32.GetCurrentProcessId.argtypes == []
        assert kernel32.GetCurrentProcessId.restype is wintypes.DWORD
        to_session = kernel32.ProcessIdToSessionId
        assert to_session.argtypes == [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        assert to_session.restype is wintypes.BOOL

    def test_a_false_return_is_unreadable(self, windows: Callable[..., None]) -> None:
        windows(_kernel32(1, ok=False))
        assert windows_desktop.session_id() is None

    def test_a_loader_that_raises_is_unreadable(self, windows: Callable[..., None]) -> None:
        windows(error=OSError("kernel32 could not be loaded"))
        assert windows_desktop.session_id() is None

    def test_a_missing_export_is_unreadable(self, windows: Callable[..., None]) -> None:
        windows(SimpleNamespace(GetCurrentProcessId=_Export(lambda: _PID)))
        assert windows_desktop.session_id() is None

    def test_it_is_read_fresh_on_every_call(
        self, windows: Callable[..., None], loads: list
    ) -> None:
        """Never memoized: a second read loads ``kernel32`` again and sees its answer."""
        windows(_kernel32(0))
        assert windows_desktop.session_id() == 0
        windows(_kernel32(3))
        assert windows_desktop.session_id() == 3
        assert len(loads) == 2

    def test_off_windows_it_answers_none_without_touching_ctypes(
        self, monkeypatch: pytest.MonkeyPatch, loads: list
    ) -> None:
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
        assert windows_desktop.session_id() is None
        assert loads == []

    @pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="reads the real kernel32")
    def test_a_real_windows_host_reads_an_id(self) -> None:
        assert isinstance(windows_desktop.session_id(), int)


class TestRefusalReason:
    @pytest.mark.parametrize(
        ("session", "reason"),
        [
            pytest.param(0, windows_desktop.SESSION0_REASON, id="session0"),
            pytest.param(None, windows_desktop.UNREADABLE_REASON, id="unreadable"),
            pytest.param(1, None, id="session1"),
            pytest.param(7, None, id="session7"),
        ],
    )
    def test_only_a_signed_in_session_has_no_reason(
        self, session: "int | None", reason: "str | None"
    ) -> None:
        assert windows_desktop.refusal_reason(session) == reason

    def test_the_session0_sentence_is_the_one_setup_already_showed(self) -> None:
        assert windows_desktop.SESSION0_REASON == (
            "Kiro Crew is running in Windows Session 0, which has no desktop; start it "
            "from a signed-in desktop session (not as a service or over SSH)"
        )

    def test_the_unreadable_sentence_names_the_fix(self) -> None:
        assert windows_desktop.UNREADABLE_REASON.endswith(
            "start it from a signed-in desktop session"
        )
