"""The macOS desktop-session facts and their two readers.

``session_macos`` owns two facts, read fresh on every call: who owns ``/dev/console``
and whether CoreGraphics gives this process a GUI session dictionary. Setup
(``desktop_session.detect_macos``) refuses on either; the dispatch chokepoint,
through ``MacOSBackend.session_refusal``, refuses only when the window server gives no
session, and then names the outside-the-desktop cause unless nobody is signed in. Runs
on every platform: both facts are injected, and the CoreGraphics read runs over a fake
framework.

The module is resolved per test (the ``session_macos`` fixture) and the cause codes are
spelled out, so a tree without the module fails each of these tests on its own instead
of stopping the collection of every other test file in the same run.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable

from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import desktop_session
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import macos_driver, macos_ffi
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use.macos_driver import MacOSBackend
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    PLATFORM_MACOS,
    REFUSAL_UNSUPPORTED,
    TOOL_END_TURN,
    TOOL_GET_STATE,
    TOOL_LIST_APPS,
)

_ME = 501
_NOBODY = "nobody_signed_in"
_OTHER_USER = "other_user_at_console"
_OUTSIDE = "outside_window_server"


@pytest.fixture(name="session_macos")
def session_macos_fixture() -> Any:
    """The module under test."""
    return importlib.import_module("kiro_crew.computer_use.session_macos")


@pytest.fixture(name="facts")
def facts_fixture(monkeypatch: pytest.MonkeyPatch, session_macos: Any) -> Any:
    """Set this process's uid, the console owner and the window server's answer."""
    monkeypatch.setattr(session_macos.os, "getuid", lambda: _ME, raising=False)

    def at(console: int, window_server: "bool | None") -> None:
        monkeypatch.setattr(session_macos, "window_server_session", lambda: window_server)
        monkeypatch.setattr(session_macos, "console_owner", lambda: console)

    return at


class TestTheConsoleOwner:
    @pytest.mark.parametrize(
        ("owner", "cause"),
        [
            pytest.param(0, _NOBODY, id="login-window"),
            pytest.param(-1, _NOBODY, id="unreadable"),
            pytest.param(502, _OTHER_USER, id="other-user"),
            pytest.param(_ME, None, id="this-user"),
        ],
    )
    def test_each_owner_has_its_cause(
        self, facts: Any, session_macos: Any, owner: int, cause: "str | None"
    ) -> None:
        facts(owner, True)
        assert session_macos.console_cause() == cause

    def test_a_console_that_cannot_be_read_is_nobody_signed_in(
        self, monkeypatch: pytest.MonkeyPatch, session_macos: Any
    ) -> None:
        real_stat = session_macos.os.stat

        def stat(path: Any, *args: Any, **kwargs: Any) -> Any:
            if path == "/dev/console":
                raise FileNotFoundError(path)
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(session_macos.os, "stat", stat)
        assert session_macos.console_owner() == -1
        assert session_macos.console_cause() == _NOBODY


class TestTheWindowServerRead:
    def _frameworks(
        self, monkeypatch: pytest.MonkeyPatch, copy: Any, released: "list[int]"
    ) -> None:
        cg = (
            SimpleNamespace()
            if copy is None
            else SimpleNamespace(CGSessionCopyCurrentDictionary=copy)
        )
        cf = SimpleNamespace(CFRelease=lambda ref: released.append(int(ref.value)))
        monkeypatch.setattr(macos_ffi, "_frameworks", lambda: SimpleNamespace(cg=cg, cf=cf))

    def test_a_dictionary_is_a_session_and_is_released(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        released: list[int] = []
        self._frameworks(monkeypatch, lambda: 0x5150, released)
        assert macos_ffi.session_dictionary_present() is True
        assert released == [0x5150]

    def test_null_is_no_session(self, monkeypatch: pytest.MonkeyPatch) -> None:
        released: list[int] = []
        self._frameworks(monkeypatch, lambda: None, released)
        assert macos_ffi.session_dictionary_present() is False
        assert released == []

    def test_a_macos_without_the_symbol_is_unknown(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._frameworks(monkeypatch, None, [])
        assert macos_ffi.session_dictionary_present() is None

    def test_a_read_that_raises_is_unknown(
        self, monkeypatch: pytest.MonkeyPatch, session_macos: Any
    ) -> None:
        def fails() -> Any:
            raise OSError("frameworks will not load")

        monkeypatch.setattr(macos_ffi, "session_dictionary_present", fails)
        assert session_macos.window_server_session() is None

    def test_the_symbol_is_an_optional_row(self) -> None:
        """A required row would disable the whole driver on a macOS without it."""
        optional = {row[1] for row in macos_ffi._OPTIONAL_FN_SPECS}
        required = {row[1] for row in macos_ffi._FN_SPECS}
        assert "CGSessionCopyCurrentDictionary" in optional
        assert "CGSessionCopyCurrentDictionary" not in required


class TestSetupReadsEitherInput:
    @pytest.mark.parametrize(
        ("console", "window_server", "cause"),
        [
            pytest.param(_ME, False, _OUTSIDE, id="over-ssh"),
            pytest.param(502, True, _OTHER_USER, id="switched"),
            pytest.param(0, False, _NOBODY, id="login-window"),
            pytest.param(502, False, _OUTSIDE, id="ssh-while-switched"),
        ],
    )
    def test_each_cause_is_unsupported_with_its_sentence(
        self,
        facts: Any,
        session_macos: Any,
        console: int,
        window_server: "bool | None",
        cause: str,
    ) -> None:
        facts(console, window_server)
        info = desktop_session.detect_macos()
        assert (info.kind, info.supported) == (desktop_session.KIND_NONE, False)
        assert info.detail == session_macos.CAUSE_DETAIL[cause]
        assert info.limitations == (session_macos.CAUSE_TEXT[cause],)
        # The setup document carries the code, so the dialog says it in its own words.
        assert info.cause == cause and info.as_dict()["cause"] == cause

    @pytest.mark.parametrize("window_server", [True, None])
    def test_this_user_with_a_session_or_an_unknown_one_is_aqua(
        self, facts: Any, window_server: "bool | None"
    ) -> None:
        facts(_ME, window_server)
        info = desktop_session.detect_macos()
        assert (info.kind, info.supported) == (desktop_session.KIND_AQUA, True)
        assert info.cause == ""

    def test_the_causes_are_a_closed_set_and_no_sentence_names_settings(
        self, session_macos: Any
    ) -> None:
        causes = {_NOBODY, _OTHER_USER, _OUTSIDE}
        assert {
            session_macos.CAUSE_NOBODY_SIGNED_IN,
            session_macos.CAUSE_OTHER_USER_AT_CONSOLE,
            session_macos.CAUSE_OUTSIDE_WINDOW_SERVER,
        } == causes
        assert set(session_macos.CAUSE_TEXT) == causes
        assert set(session_macos.CAUSE_DETAIL) == causes
        for text in session_macos.CAUSE_TEXT.values():
            assert "Settings" not in text

    def test_outside_the_window_server_names_both_fixes(self, session_macos: Any) -> None:
        text = session_macos.CAUSE_TEXT[_OUTSIDE]
        assert "from Terminal at the Mac's desktop" in text
        assert "`kirocrew service install`" in text


class TestTheCauseLeavesTheHandlerFromTheClosedSetOnly:
    def test_the_handler_knows_exactly_the_causes(self, session_macos: Any) -> None:
        from kiro_crew.dashboard.handlers import computer_use_setup as setup_api

        assert setup_api._SESSION_CAUSES == frozenset(session_macos.CAUSE_TEXT)

    @pytest.mark.parametrize("cause", [_NOBODY, _OTHER_USER, _OUTSIDE])
    def test_a_known_cause_is_kept(self, cause: str) -> None:
        from kiro_crew.dashboard.handlers import computer_use_setup as setup_api

        doc = setup_api.shape_document({"session": {"kind": "none", "cause": cause}})
        assert doc["session"]["cause"] == cause

    @pytest.mark.parametrize("raw", ["not_a_cause", "", None, 3, ["nobody_signed_in"]])
    def test_anything_else_leaves_as_empty(self, raw: object) -> None:
        from kiro_crew.dashboard.handlers import computer_use_setup as setup_api

        doc = setup_api.shape_document({"session": {"kind": "none", "cause": raw}})
        assert doc["session"]["cause"] == ""


class TestTheDispatchReader:
    @pytest.mark.parametrize(
        ("console", "cause"),
        [
            pytest.param(_ME, _OUTSIDE, id="this-user"),
            pytest.param(0, _NOBODY, id="login-window"),
            pytest.param(502, _OUTSIDE, id="other-user"),
        ],
    )
    def test_no_window_server_session_refuses_outside_unless_nobody_is_signed_in(
        self, facts: Any, session_macos: Any, console: int, cause: str
    ) -> None:
        """A NULL dictionary means a process outside every GUI session: switching back to
        this user would not change it, so only nobody signed in names another step."""
        facts(console, False)
        assert MacOSBackend().session_refusal() == REFUSAL_UNSUPPORTED.format(
            platform=PLATFORM_MACOS, reason=session_macos.CAUSE_TEXT[cause]
        )

    @pytest.mark.parametrize("window_server", [True, None])
    @pytest.mark.parametrize("console", [_ME, 0, 502])
    def test_a_session_or_an_unknown_one_refuses_nothing(
        self, facts: Any, console: int, window_server: "bool | None"
    ) -> None:
        """Another user at the console is a setup state only: no verb refuses on it."""
        facts(console, window_server)
        assert MacOSBackend().session_refusal() is None


@pytest.fixture(name="registered_mac")
def registered_mac_fixture(home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """A ``MacOSBackend`` behind the dispatcher whose first native reads record themselves."""
    reached: list[str] = []

    def tripwire(name: str) -> Any:
        def trip(*_args: Any, **_kwargs: Any) -> Any:
            reached.append(name)
            raise AssertionError(f"{name} ran outside the window server")

        return trip

    for name in ("list_apps", "resolve_app"):
        monkeypatch.setattr(macos_driver.apps_macos, name, tripwire(name))
    backend = MacOSBackend()
    cu_backend.register_computer_use_backend(lambda: backend)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()
    yield reached
    cu_backend.register_computer_use_backend(None)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()


class TestThroughTheDispatcher:
    @pytest.mark.parametrize("tool", [TOOL_LIST_APPS, TOOL_GET_STATE])
    def test_outside_the_window_server_no_window_is_listed(
        self,
        tool: str,
        facts: Any,
        session_macos: Any,
        keystone: Path,
        registered_mac: "list[str]",
    ) -> None:
        _enable(keystone)
        facts(_ME, False)
        args = {"app": "TextEdit"} if tool == TOOL_GET_STATE else {}
        out = _dispatch(tool, **args)
        reason = session_macos.CAUSE_TEXT[_OUTSIDE]
        assert (
            out == f"{ERROR_PREFIX}computer use is not supported on this platform (macos): {reason}"
        )
        assert registered_mac == []

    def test_end_turn_still_runs(
        self, facts: Any, keystone: Path, registered_mac: "list[str]"
    ) -> None:
        _enable(keystone)
        facts(_ME, False)
        assert not _dispatch(TOOL_END_TURN).startswith(ERROR_PREFIX)
