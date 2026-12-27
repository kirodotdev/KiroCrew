"""The per-tool refusal on a locked Mac, asked at dispatch step 1b.

``session_macos.LockCheck`` is ``MacOSBackend``'s ``session_refusal_for_tool``: its
answer for a call first, then ``REFUSAL_SCREEN_LOCKED`` for a tool in
``SCREEN_LOCK_REFUSAL_TOOLS`` while the lock read says locked. The read is faked here
(locked, unlocked, unknown), so this runs on every platform. The shipped set is empty
until a locked run of every tool is recorded, so most tests put one tool in it.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import MagicMock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from computer_use_api_helpers import _make_app
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable

from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import private_desktop
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import session_macos
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.backend import ComputerUseBackend
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.macos_driver import MacOSBackend
from kiro_crew.computer_use.types import (
    ALL_TOOLS,
    ERROR_PREFIX,
    TOOL_CLICK,
    TOOL_END_TURN,
    TOOL_GET_STATE,
    TOOL_LIST_APPS,
)
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FakeComputerUseBackend
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_LOCKED = (
    "The Mac's screen is locked, so computer_click was not sent and nothing was done. "
    "Ask the owner to unlock the Mac, then call it again."
)
_CLICK = {"app": FAKE_FILES_APP.name, "element_index": 1}


class _Read:
    """The lock read ``session_macos.screen_locked`` makes, answering :attr:`value`."""

    def __init__(self) -> None:
        self.value: "bool | None" = True
        self.count = 0

    def __call__(self) -> "bool | None":
        self.count += 1
        return self.value


@pytest.fixture(name="read")
def read_fixture(monkeypatch: pytest.MonkeyPatch) -> _Read:
    """A fake lock read, and ``computer_click`` in the refusal set."""
    fake = _Read()
    monkeypatch.setattr(session_macos.macos_ffi, "session_screen_locked", fake)
    monkeypatch.setattr(session_macos, "SCREEN_LOCK_REFUSAL_TOOLS", frozenset({TOOL_CLICK}))
    return fake


class _LockedFake(session_macos.LockCheck, FakeComputerUseBackend):
    """The shipped fake with the macOS driver's answer for a call."""


@pytest.fixture(name="registered")
def registered_fixture(home: Path) -> Iterator[Any]:
    def register(backend: ComputerUseBackend) -> None:
        cu_backend.register_computer_use_backend(lambda: backend)
        cu_backend.reset_shared_backend()
        cu_service.reset_shared_service()
        cu_index.reset_shared_index()

    yield register
    cu_backend.register_computer_use_backend(None)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()


def test_the_shipped_set_is_empty_so_a_locked_mac_refuses_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shipped set is empty, so no tool is refused and the lock is not read."""
    fake = _Read()
    monkeypatch.setattr(session_macos.macos_ffi, "session_screen_locked", fake)
    assert session_macos.SCREEN_LOCK_REFUSAL_TOOLS == frozenset()
    assert [session_macos.lock_refusal(tool) for tool in ALL_TOOLS] == [None] * len(ALL_TOOLS)
    assert fake.count == 0


def test_the_macos_driver_answers_a_tool_with_the_lock_check() -> None:
    assert MacOSBackend.session_refusal_for_tool is session_macos.LockCheck.session_refusal_for_tool


@pytest.mark.parametrize("value, refused", [(True, True), (False, False), (None, False)])
def test_only_a_definite_locked_read_refuses(read: _Read, value: Any, refused: bool) -> None:
    read.value = value
    assert session_macos.lock_refusal(TOOL_CLICK) == (_LOCKED if refused else None)


def test_a_tool_outside_the_set_is_never_read(read: _Read) -> None:
    assert session_macos.lock_refusal(TOOL_GET_STATE) is None
    assert read.count == 0


@pytest.mark.parametrize("hook", ["session_refusal", "session_refusal_for_call"])
@pytest.mark.parametrize("own", ["no session", ""])
def test_the_session_refusal_answers_first(
    read: _Read, own: str, hook: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whichever of the two older hooks a backend answers through, it comes before the lock."""
    backend = _LockedFake()
    monkeypatch.setattr(backend, hook, lambda: own)
    assert backend.session_refusal_for_tool(TOOL_CLICK) == own
    assert (read.count, session_macos.take_lock_notice()) == (0, False)


def test_one_notice_per_locked_spell_and_any_unlocked_read_ends_it(read: _Read) -> None:
    session_macos.lock_refusal(TOOL_CLICK)
    assert session_macos.take_lock_notice() is True
    session_macos.lock_refusal(TOOL_CLICK)
    assert session_macos.lock_refusal(TOOL_GET_STATE) is None  # read, never refused
    assert session_macos.take_lock_notice() is False
    read.value = False
    assert session_macos.lock_refusal(TOOL_GET_STATE) is None
    read.value = True
    session_macos.lock_refusal(TOOL_CLICK)
    assert session_macos.take_lock_notice() is True
    read.value = False
    session_macos.lock_refusal(TOOL_CLICK)  # the spell ends; its notice was taken above
    assert session_macos.take_lock_notice() is False


def test_an_unlocked_read_drops_a_notice_not_yet_taken(read: _Read) -> None:
    session_macos.lock_refusal(TOOL_CLICK)  # the spell's first refusal owes a notice
    read.value = False
    assert session_macos.lock_refusal(TOOL_GET_STATE) is None  # any call's unlocked read
    assert session_macos.take_lock_notice() is False


def test_the_notice_is_owed_to_the_call_that_was_refused(read: _Read) -> None:
    """A thread with another id, as a request dispatched at the same time has, cannot take it."""
    with ThreadPoolExecutor(max_workers=1) as dispatch:
        refusal = dispatch.submit(session_macos.lock_refusal, TOOL_CLICK)
        assert refusal.result(timeout=FALLBACK_TIMEOUT_SECS) == _LOCKED
        assert session_macos.take_lock_notice() is False
        taken = dispatch.submit(session_macos.take_lock_notice)
        assert taken.result(timeout=FALLBACK_TIMEOUT_SECS) is True


def test_the_test_floor_clears_the_spell_and_the_owed_notice(
    read: _Read, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A later test on the same worker starts with no spell and no notice a test left owed."""
    from conftest_resets_computer_use import _fresh_screen_lock_spell

    session_macos.lock_refusal(TOOL_CLICK)  # opens a spell and owes this thread a notice
    _fresh_screen_lock_spell(monkeypatch)
    assert session_macos.take_lock_notice() is False
    assert session_macos.lock_refusal(TOOL_GET_STATE) is None and read.count == 1


def test_an_unknown_read_keeps_the_spell_and_the_notice_it_owes(read: _Read) -> None:
    read.value = None
    assert session_macos.lock_refusal(TOOL_CLICK) is None  # at the start: no spell opens
    assert session_macos.take_lock_notice() is False
    read.value = True
    session_macos.lock_refusal(TOOL_CLICK)
    read.value = None
    assert session_macos.lock_refusal(TOOL_CLICK) is None  # in the middle: never a refusal
    assert session_macos.take_lock_notice() is True  # the notice the spell still owed
    read.value = True
    session_macos.lock_refusal(TOOL_CLICK)
    assert session_macos.take_lock_notice() is False  # locked, unknown, locked: one notice
    read.value = None
    session_macos.lock_refusal(TOOL_GET_STATE)  # at the end, outside the set: still open
    read.value = True
    session_macos.lock_refusal(TOOL_CLICK)
    assert session_macos.take_lock_notice() is False
    read.value = False
    session_macos.lock_refusal(TOOL_GET_STATE)  # only an unlocked read ends the spell
    read.value = True
    session_macos.lock_refusal(TOOL_CLICK)
    assert session_macos.take_lock_notice() is True


@pytest.mark.parametrize("error", [OSError, AttributeError])
def test_a_lock_read_that_raises_is_an_unknown_read(
    read: _Read, monkeypatch: pytest.MonkeyPatch, error: "type[Exception]"
) -> None:
    """Frameworks that will not load raise ``OSError``; a missing symbol, ``AttributeError``."""
    session_macos.lock_refusal(TOOL_CLICK)
    failing = MagicMock(side_effect=error("the read failed"))
    monkeypatch.setattr(session_macos.macos_ffi, "session_screen_locked", failing)
    assert (session_macos.screen_locked(), session_macos.lock_refusal(TOOL_CLICK)) == (False, None)
    assert session_macos.take_lock_notice() is True


def test_the_default_and_linux_ignore_the_tool_name(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Refusing(FakeComputerUseBackend):
        def session_refusal(self) -> "str | None":
            return "no session"

    assert _Refusing().session_refusal_for_tool(TOOL_CLICK) == "no session"
    monkeypatch.setattr(private_desktop, "dispatch_refusal", lambda: "starting")
    assert LinuxBackend().session_refusal_for_tool(TOOL_CLICK) == "starting"


def test_the_service_asks_the_tool_aware_method_after_the_offer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An override of both is asked by the new one; the private desktop's offer comes before."""
    asked: list = []

    class _Both(FakeComputerUseBackend):
        def session_refusal_for_call(self) -> "str | None":
            asked.append("the old hook")
            return "for a call"

        def session_refusal_for_tool(self, tool_name: str) -> "str | None":
            asked.append(tool_name)
            return f"no {tool_name}"

    svc = cu_service.ComputerUseService(backend=_Both())
    state = {"enabled": True}
    assert svc.session_refusal_for_call(state, TOOL_CLICK) == f"no {TOOL_CLICK}"
    assert svc.session_refusal_for_call(state) == "no "  # asked with no tool name
    monkeypatch.setattr(private_desktop, "offer_refusal", lambda _state, _backend: "an offer")
    assert svc.session_refusal_for_call(state, TOOL_CLICK) == "an offer"
    assert asked == [TOOL_CLICK, ""]


def test_a_backend_whose_override_takes_no_tool_name_is_asked_and_answers(
    keystone: Path, registered: Any
) -> None:
    """A backend written for the hook as main has it is asked at step 1b and answers."""

    class _OldHook(FakeComputerUseBackend):
        def session_refusal_for_call(self) -> "str | None":
            return "no desktop here"

    _enable(keystone)
    backend = _OldHook()
    registered(backend)
    assert _dispatch(TOOL_LIST_APPS) == f"{ERROR_PREFIX}no desktop here"
    assert backend.calls == []
    assert not _dispatch(TOOL_END_TURN).startswith(ERROR_PREFIX)


class TestDispatch:
    def test_a_locked_refusal_set_tool_is_refused_and_audited_with_nothing_sent(
        self, read: _Read, keystone: Path, registered: Any
    ) -> None:
        _enable(keystone)
        backend = _LockedFake()
        registered(backend)
        with patch("kiro_crew.computer_use.tools.sel") as sel_factory:
            recorder = MagicMock()
            sel_factory.return_value = recorder
            out = _dispatch(TOOL_CLICK, **_CLICK)
        assert out == f"{ERROR_PREFIX}{_LOCKED}"
        assert backend.calls == []
        row = recorder.log_tool_invocation.call_args.kwargs
        assert (row["tool_name"], row["outcome"]) == (TOOL_CLICK, "refused")

    @pytest.mark.parametrize("value", [False, None])
    def test_unlocked_or_unknown_matches_a_backend_with_no_lock_check(
        self, read: _Read, value: Any, keystone: Path, registered: Any
    ) -> None:
        _enable(keystone)
        read.value = value
        plain = FakeComputerUseBackend()
        registered(plain)
        base = (_dispatch(TOOL_CLICK, **_CLICK), list(plain.calls))
        checked = _LockedFake()
        registered(checked)
        assert (_dispatch(TOOL_CLICK, **_CLICK), list(checked.calls)) == base

    def test_other_tools_and_end_turn_run_while_locked(
        self, read: _Read, keystone: Path, registered: Any
    ) -> None:
        _enable(keystone)
        backend = _LockedFake()
        registered(backend)
        assert not _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name).startswith(ERROR_PREFIX)
        assert backend.calls != []
        out = _dispatch(TOOL_END_TURN)
        assert out == cu_tools.END_TURN_TEXT.format(tool=TOOL_GET_STATE)

    @pytest.mark.asyncio
    async def test_the_invoke_handler_relays_the_dispatcher_s_refusal(
        self, read: _Read, keystone: Path, registered: Any
    ) -> None:
        """Handler, dispatcher, service and lock check as shipped, with no stand-in between."""
        _enable(keystone)
        backend = _LockedFake()
        registered(backend)
        app = _make_app()
        app["state"].notify = MagicMock()
        body = {"tool": TOOL_CLICK, "args": _CLICK, "session_key": "dashboard:main"}
        headers = {"X-Session-Key": "dashboard:main"}
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/computer-use/invoke", json=body, headers=headers)
            text = (await resp.json())["text"]
        assert (resp.status, text) == (200, f"{ERROR_PREFIX}{_LOCKED}")
        assert backend.calls == []
        assert app["state"].notify.call_count == 1
