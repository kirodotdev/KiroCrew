"""The Computer Use setup state machine (every D5 state) and its actions."""

from __future__ import annotations

import dataclasses
import importlib
import os
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.computer_use import (
    check_record,
    desktop_check,
    desktop_session,
    setup,
    windows_desktop,
)
from kiro_crew.computer_use.types import (
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    PLATFORM_WINDOWS,
    DriverResult,
)

#: A Linux X11 desktop the built-in driver can use, named so a check is kept for it.
X11 = desktop_session.SessionInfo(
    kind=desktop_session.KIND_X11,
    detail="X11 session on :1",
    supported=True,
    capabilities=desktop_session.capability_flags(
        tree=True, shot=True, background=False, foreground=True, window=True
    ),
    check_identity=(("route", "x"), ("display", ":1")),
)
WAYLAND = desktop_session.SessionInfo(
    kind=desktop_session.KIND_WAYLAND,
    detail="Wayland session",
    supported=False,
    capabilities=dict(desktop_session.NO_CAPS),
    limitations=("this is a Wayland session",),
)
AQUA = desktop_session.SessionInfo(
    kind=desktop_session.KIND_AQUA,
    detail="macOS desktop session",
    supported=True,
    capabilities={"observe_tree": True},
)
_WIN_SESSION = desktop_session.detect_windows(1)
_SESSION_FOR = {
    PLATFORM_LINUX: X11,
    PLATFORM_MACOS: AQUA,
    PLATFORM_WINDOWS: _WIN_SESSION,
}
#: A passed desktop check, as ``get_setup_status`` hands ``build_status`` the one it found.
CHECKED = check_record.CheckEntry(
    identity=(("host", "process"),), version="0", passed=True, at=0.0, detail="read 2 controls"
)


def _status(**kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = dict(
        platform=PLATFORM_LINUX,
        keystone_enabled=True,
        locked=False,
        session=X11,
        check=CHECKED,
    )
    args.update(kw)
    return setup.build_status(**args)


def _steps(doc: dict) -> dict[str, str]:
    return {s["id"]: s["status"] for s in doc["steps"]}


def _files_under(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.fixture(name="in_a_window_server")
def in_a_window_server_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    """The window server gives this process a session, whatever host runs the test.

    The module is resolved here rather than imported at the top, so a tree without it
    fails only the tests that ask for this fixture.
    """
    session_macos = importlib.import_module("kiro_crew.computer_use.session_macos")
    monkeypatch.setattr(session_macos, "window_server_session", lambda: True)


class TestEveryState:
    def test_ready_needs_keystone_and_a_passed_check(self) -> None:
        doc = _status()
        assert doc["state"] == setup.READY
        assert set(_steps(doc).values()) == {setup.STEP_DONE}
        assert [s["id"] for s in doc["steps"]] == ["verify", "ready"]
        assert doc["driver"] == {"kind": "native", "installed": True}
        assert "permissions" not in doc

    def test_disabled_when_the_keystone_is_off(self) -> None:
        doc = _status(keystone_enabled=False)
        assert doc["state"] == setup.DISABLED and _steps(doc)["ready"] == setup.STEP_CURRENT

    def test_disabled_by_policy(self) -> None:
        assert _status(locked=True)["state"] == setup.DISABLED

    def test_never_checked_is_not_configured_at_verify(self) -> None:
        doc = _status(check=None)
        assert doc["state"] == setup.NOT_CONFIGURED
        assert _steps(doc) == {"verify": setup.STEP_CURRENT, "ready": setup.STEP_PENDING}

    def test_validating(self) -> None:
        assert _status(check=None, verifying=True)["state"] == setup.VALIDATING

    def test_error_on_a_failed_check(self) -> None:
        doc = _status(check=dataclasses.replace(CHECKED, passed=False, detail="no window"))
        assert doc["state"] == setup.ERROR and doc["problem"]["message"] == "no window"
        assert doc["problem"]["code"] == setup.PROBLEM_VERIFY_FAILED
        assert _steps(doc)["verify"] == setup.STEP_FAILED

    def test_an_unnamed_linux_desktop_is_an_error_at_verify(self) -> None:
        from kiro_crew.computer_use import linux_session

        doc = _status(session=dataclasses.replace(X11, check_identity=()), check=None)
        assert doc["state"] == setup.ERROR
        assert doc["problem"]["code"] == setup.PROBLEM_UNNAMED_DESKTOP
        assert doc["user_action"] == linux_session.LIMIT_UNNAMED_DESKTOP
        assert _steps(doc) == {"verify": setup.STEP_FAILED, "ready": setup.STEP_PENDING}

    def test_temporarily_unavailable_in_windows_session0(self) -> None:
        doc = _status(platform=PLATFORM_WINDOWS, session=desktop_session.detect_windows(0))
        assert doc["state"] == setup.TEMPORARILY_UNAVAILABLE
        assert doc["session"]["kind"] == "session0"
        assert _steps(doc) == {"verify": setup.STEP_NA, "ready": setup.STEP_FAILED}
        assert not any(doc["capabilities"].values())

    def test_an_unreadable_windows_session_id_is_no_desktop_session(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Read from the host when no id is passed; one that cannot be read never
        # reads as an interactive desktop.
        monkeypatch.setattr(windows_desktop, "session_id", lambda: None)
        session = desktop_session.detect_windows()
        doc = _status(platform=PLATFORM_WINDOWS, session=session)
        assert doc["driver"]["kind"] == "native"
        assert doc["state"] == setup.TEMPORARILY_UNAVAILABLE
        assert doc["problem"]["code"] == setup.PROBLEM_NO_DESKTOP_SESSION
        assert doc["problem"]["message"] == windows_desktop.UNREADABLE_REASON
        assert doc["session"]["kind"] == desktop_session.KIND_NONE
        assert _steps(doc)["ready"] == setup.STEP_FAILED
        assert not any(doc["capabilities"].values())

    def test_unsupported_on_wayland(self) -> None:
        doc = _status(session=WAYLAND, check=None)
        assert doc["state"] == setup.UNSUPPORTED and doc["session"]["kind"] == "wayland"

    def test_linux_and_windows_never_show_a_permission_step(self) -> None:
        for platform in (PLATFORM_LINUX, PLATFORM_WINDOWS):
            doc = _status(platform=platform, session=_SESSION_FOR[platform])
            ids = [s["id"] for s in doc["steps"]]
            assert "accessibility" not in ids and "screen_recording" not in ids


class TestMacNative:
    def test_native_default_on_mac_is_ready_only_after_its_desktop_check(self) -> None:
        unchecked = _status(platform=PLATFORM_MACOS, session=AQUA, check=None)
        assert unchecked["driver"]["kind"] == "native"
        assert unchecked["state"] == setup.NOT_CONFIGURED
        assert [s["id"] for s in unchecked["steps"]] == ["verify", "ready"]
        assert _steps(unchecked) == {"verify": setup.STEP_CURRENT, "ready": setup.STEP_PENDING}
        doc = _status(platform=PLATFORM_MACOS, session=AQUA, check=CHECKED)
        assert doc["state"] == setup.READY
        assert _steps(doc) == {"verify": setup.STEP_DONE, "ready": setup.STEP_DONE}

    def test_native_mac_status_read_never_probes_grants_in_the_gateway(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The grant rows come from the config route's out-of-process probe: a
        # ctypes fault in the gateway cannot be caught, so the setup read never
        # loads the macOS frameworks and its document carries no grant readings.
        from kiro_crew.computer_use import enable_state, permissions

        def in_process_probe(*_a: Any, **_kw: Any) -> Any:
            raise AssertionError("the setup status read probed the grants in-process")

        for name in ("probe", "probe_dict", "responsible_app"):
            monkeypatch.setattr(permissions, name, in_process_probe)
        # Nor does a read run the desktop check: only the owner's Run check does.
        monkeypatch.setattr(desktop_check, "run", in_process_probe)
        monkeypatch.setattr(setup, "_platform", lambda: PLATFORM_MACOS)
        monkeypatch.setattr(setup, "_keystone", lambda: {"enabled": True})
        monkeypatch.setattr(enable_state, "locked_by_policy", lambda **_kw: False)
        monkeypatch.setattr(desktop_session, "detect_macos", lambda: AQUA)
        doc = setup.get_setup_status(tmp_path)
        assert doc["driver"]["kind"] == "native" and doc["state"] == setup.NOT_CONFIGURED
        assert _steps(doc) == {"verify": setup.STEP_CURRENT, "ready": setup.STEP_PENDING}
        assert "permissions" not in doc
        assert doc["limitations"] == []

    def test_native_driver_is_not_ready_without_a_desktop_session(self) -> None:
        # A Mac at the login window (no one signed in): the native driver cannot work.
        no_session = desktop_session.detect_macos(console_uid=0)
        doc = _status(platform=PLATFORM_MACOS, session=no_session, check=None)
        assert doc["driver"]["kind"] == "native"
        assert doc["state"] == setup.TEMPORARILY_UNAVAILABLE
        assert "login window" in doc["user_action"]
        # The check never ran on a session the driver cannot use.
        assert _steps(doc) == {"verify": setup.STEP_PENDING, "ready": setup.STEP_FAILED}


class TestNativeRunsNoCheckYet:
    """The built-in Windows driver has no desktop check, so setup never says one
    passed. The built-in Linux driver's check is
    ``test_computer_use_setup_native_linux``'s, and the macOS one's is
    ``test_computer_use_macos_desktop_check``'s."""

    def test_windows_ready_shows_no_verify_done(self) -> None:
        doc = _status(platform=PLATFORM_WINDOWS, session=_WIN_SESSION, check=None)
        assert doc["driver"]["kind"] == "native" and doc["state"] == setup.READY
        assert [s["id"] for s in doc["steps"]] == ["verify", "ready"]
        assert _steps(doc) == {"verify": setup.STEP_NA, "ready": setup.STEP_DONE}

    def test_windows_disabled_shows_no_verify_done(self) -> None:
        off = _status(
            platform=PLATFORM_WINDOWS, session=_WIN_SESSION, check=None, keystone_enabled=False
        )
        assert off["state"] == setup.DISABLED
        assert _steps(off) == {"verify": setup.STEP_NA, "ready": setup.STEP_CURRENT}
        locked = _status(platform=PLATFORM_WINDOWS, session=_WIN_SESSION, check=None, locked=True)
        assert locked["state"] == setup.DISABLED
        assert _steps(locked) == {"verify": setup.STEP_NA, "ready": setup.STEP_PENDING}

    @pytest.mark.parametrize(
        ("kw", "state"),
        [
            pytest.param(
                dict(platform=PLATFORM_MACOS, session=desktop_session.detect_macos(console_uid=0)),
                setup.TEMPORARILY_UNAVAILABLE,
                id="macos-login-window",
            ),
            pytest.param(
                dict(platform=PLATFORM_WINDOWS, session=desktop_session.detect_windows(0)),
                setup.TEMPORARILY_UNAVAILABLE,
                id="windows-session0",
            ),
            pytest.param(
                dict(platform=PLATFORM_LINUX, session=WAYLAND),
                setup.UNSUPPORTED,
                id="linux-wayland",
            ),
            pytest.param(dict(platform="unknown"), setup.UNSUPPORTED, id="unknown-os"),
        ],
    )
    def test_a_failure_marks_ready_failed(self, kw: dict, state: str) -> None:
        # A session the driver cannot use names no desktop, so no check is found for it.
        doc = _status(check=None, **kw)
        assert doc["driver"]["kind"] == "native" and doc["state"] == state
        # The Linux and macOS check never ran on a session the driver cannot use.
        checks = kw.get("platform") in (PLATFORM_LINUX, PLATFORM_MACOS)
        verify = setup.STEP_PENDING if checks else setup.STEP_NA
        assert _steps(doc) == {"verify": verify, "ready": setup.STEP_FAILED}


class TestNativeWindowsClaimsItsOwnLimits:
    """Windows setup shows what the built-in driver does."""

    def test_ready_claims_no_background_input(self) -> None:
        session = desktop_session.detect_windows(1)
        doc = _status(platform=PLATFORM_WINDOWS, session=session, check=None)
        assert doc["driver"]["kind"] == "native" and doc["state"] == setup.READY
        # A key press takes the operator's keyboard focus on the built-in driver.
        assert doc["capabilities"]["background_input"] is False
        # The capabilities are the session's own values.
        assert doc["capabilities"] == dict(session.capabilities)
        assert session.capabilities["background_input"] is False
        # The session claims no standing limit, and the document shows none.
        assert session.limitations == ()
        assert doc["limitations"] == []
        assert doc["problem"] is None

    @pytest.mark.parametrize(
        "kw",
        [dict(keystone_enabled=False), dict(locked=True)],
        ids=["keystone-off", "policy-locked"],
    )
    def test_a_disabled_document_makes_the_same_claim(self, kw: dict) -> None:
        doc = _status(
            platform=PLATFORM_WINDOWS,
            session=desktop_session.detect_windows(1),
            check=None,
            **kw,
        )
        assert doc["state"] == setup.DISABLED
        assert doc["capabilities"]["background_input"] is False
        assert doc["limitations"] == []

    @pytest.mark.parametrize(
        ("session_id", "kind", "reason"),
        [
            (0, desktop_session.KIND_SESSION0, windows_desktop.SESSION0_REASON),
            (None, desktop_session.KIND_NONE, windows_desktop.UNREADABLE_REASON),
        ],
        ids=["session0", "unreadable-id"],
    )
    def test_no_desktop_session_is_unchanged_with_the_reason_as_the_problem(
        self,
        monkeypatch: pytest.MonkeyPatch,
        session_id: "int | None",
        kind: str,
        reason: str,
    ) -> None:
        monkeypatch.setattr(windows_desktop, "session_id", lambda: session_id)
        doc = _status(
            platform=PLATFORM_WINDOWS, session=desktop_session.detect_windows(), check=None
        )
        assert doc["session"]["kind"] == kind
        assert doc["state"] == setup.TEMPORARILY_UNAVAILABLE
        assert doc["problem"] == {
            "code": setup.PROBLEM_NO_DESKTOP_SESSION,
            "message": reason,
            "recoverable": True,
        }
        assert doc["capabilities"] == desktop_session.NO_CAPS
        assert doc["limitations"] == []
        assert _steps(doc) == {"verify": setup.STEP_NA, "ready": setup.STEP_FAILED}

    @pytest.mark.usefixtures("in_a_window_server")
    def test_native_macos_is_unchanged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(os, "getuid", lambda: 501, raising=False)
        session = desktop_session.detect_macos(console_uid=501)
        doc = _status(platform=PLATFORM_MACOS, session=session, check=CHECKED)
        assert doc["state"] == setup.READY
        assert doc["capabilities"] == dict(session.capabilities)
        assert doc["capabilities"]["background_input"] is True
        assert doc["limitations"] == list(session.limitations) == []


class TestMacSession:
    def test_root_owned_console_is_the_login_window_even_for_root(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(os, "getuid", lambda: 0, raising=False)
        info = desktop_session.detect_macos(console_uid=0)
        assert not info.supported and info.kind == desktop_session.KIND_NONE

    @pytest.mark.usefixtures("in_a_window_server")
    def test_own_console_is_an_aqua_session(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(os, "getuid", lambda: 501, raising=False)
        assert desktop_session.detect_macos(console_uid=501).kind == desktop_session.KIND_AQUA
        assert not desktop_session.detect_macos(console_uid=502).supported


def test_setup_states_are_non_empty_and_unique() -> None:
    assert setup.STATES
    assert len(set(setup.STATES)) == len(setup.STATES)


# ── actions ──


def _plant_check(home: Path) -> Path:
    """A passed check in *home*'s record; the record's path, at the layout reset owns."""
    check_record.record(
        setup._check_dir(home), X11.check_identity, "0", passed=True, detail="ok", at=0.0
    )
    path = home / "computer-use" / "desktop-check.json"
    assert path.is_file()
    return path


class TestActions:
    def test_a_policy_lock_runs_nothing_but_reset(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.computer_use import enable_state

        ran: list[str] = []
        monkeypatch.setattr(enable_state, "locked_by_policy", lambda **_kw: True)
        monkeypatch.setattr(setup, "_platform", lambda: PLATFORM_LINUX)
        monkeypatch.setattr(setup, "_native_verify", lambda root, platform: ran.append("verify"))
        monkeypatch.setattr(setup, "_private_action", lambda root, action: ran.append(action))
        record = _plant_check(tmp_path)
        for action in ("verify", "start_private_desktop"):
            setup.run_setup_action(action, tmp_path)
        assert ran == []
        assert record.is_file()
        setup.run_setup_action("reset", tmp_path)
        assert not record.exists()

    @pytest.mark.parametrize(
        ("platform", "keystone"),
        [
            pytest.param(PLATFORM_WINDOWS, {}, id="windows"),
            pytest.param(PLATFORM_MACOS, {"enabled": True}, id="macos"),
            pytest.param(PLATFORM_LINUX, {}, id="linux"),
        ],
    )
    def test_verify_runs_only_the_built_in_check(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, keystone: dict
    ) -> None:
        from kiro_crew.computer_use import backend as backend_mod
        from kiro_crew.computer_use import enable_state, linux_session

        resets: list[int] = []
        listed: list[str] = []

        def no_windows() -> DriverResult:
            listed.append("list_apps")
            return DriverResult(ok=True, apps=())

        monkeypatch.setattr(backend_mod, "reset_shared_backend", lambda: resets.append(1))
        # The built-in Linux check reads the shared backend: never this machine's own.
        stub = type("NoWindows", (), {"list_apps": staticmethod(no_windows)})()
        monkeypatch.setattr(backend_mod, "get_shared_backend", lambda: stub)
        monkeypatch.setattr(setup, "_platform", lambda: platform)
        monkeypatch.setattr(setup, "_keystone", lambda: keystone)
        monkeypatch.setattr(enable_state, "locked_by_policy", lambda **_kw: False)
        monkeypatch.setattr(desktop_session, "detect_macos", lambda: _SESSION_FOR[platform])
        monkeypatch.setattr(desktop_session, "detect_windows", lambda: _SESSION_FOR[platform])
        monkeypatch.setattr(linux_session, "setup_session_info", lambda: _SESSION_FOR[platform])
        doc = setup.run_setup_action("verify", tmp_path)
        assert resets == []
        assert doc["driver"]["kind"] == "native"
        if platform == PLATFORM_LINUX:
            # Linux's own check runs on the shared backend, and finds no window here.
            assert listed == ["list_apps"]
            assert _steps(doc)["verify"] == setup.STEP_FAILED
            assert doc["problem"]["code"] == setup.PROBLEM_VERIFY_FAILED
            return
        assert listed == []
        # The macOS check is still to run: this macOS session names no install to
        # check, so its verify records nothing. Windows has no check.
        verify = setup.STEP_CURRENT if platform == PLATFORM_MACOS else setup.STEP_NA
        assert _steps(doc)["verify"] == verify
        assert doc["problem"] is None

    def test_permission_requests_are_not_an_action(self, tmp_path: Path) -> None:
        # Only the downloaded macOS driver asked for grants; it is gone.
        assert "request_permissions" not in setup.ACTIONS
        doc = setup.run_setup_action("request_permissions", tmp_path)
        assert "unknown setup action" in doc["problem"]["message"]

    @pytest.mark.parametrize("action", ["install", "restart_driver", "use_builtin_driver"])
    def test_a_removed_action_is_unknown_and_changes_no_file(
        self, tmp_path: Path, action: str
    ) -> None:
        # The downloaded driver's actions are gone: an older page that posts one
        # gets the document back with the reason, and nothing under the data home moves.
        _plant_check(tmp_path)
        (tmp_path / "computer-use" / "install.json").write_bytes(b'{"version": "1"}\n')
        before = _files_under(tmp_path)
        assert action not in setup.ACTIONS
        doc = setup.run_setup_action(action, tmp_path)
        assert doc["problem"] == {
            "code": setup.PROBLEM_ACTION_FAILED,
            "message": f"unknown setup action {action!r}",
            "recoverable": True,
        }
        assert _files_under(tmp_path) == before

    def test_reset_removes_the_desktop_check_and_leaves_the_install_record(
        self, tmp_path: Path
    ) -> None:
        # The gateway's one-time migration owns ``install.json``; reset only removes
        # the desktop check.
        record = _plant_check(tmp_path)
        install_record = tmp_path / "computer-use" / "install.json"
        install_record.write_bytes(b'{"version": "1"}\n')
        setup.run_setup_action("reset", tmp_path)
        assert not record.exists()
        assert install_record.read_bytes() == b'{"version": "1"}\n'

    def test_reset_with_no_record_is_not_a_failure(self, tmp_path: Path) -> None:
        doc = setup.run_setup_action("reset", tmp_path)
        assert (doc["problem"] or {}).get("code") != setup.PROBLEM_ACTION_FAILED

    def test_unknown_action_is_reported_not_raised(self, tmp_path: Path) -> None:
        doc = setup.run_setup_action("format_disk", tmp_path)
        assert "unknown setup action" in doc["problem"]["message"]
        assert not any("unknown setup action" in line for line in doc["limitations"])

    def test_status_never_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(setup, "_keystone", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        doc = setup.get_setup_status("/nonexistent")
        assert doc["state"] == setup.ERROR and doc["steps"] == []
        assert doc["driver"] == {"kind": "", "installed": False}
        assert doc["problem"]["code"] == setup.PROBLEM_STATUS_UNREADABLE


@pytest.mark.parametrize(
    ("platform", "state"),
    [
        # Linux and macOS wait for their desktop check.
        (PLATFORM_LINUX, setup.NOT_CONFIGURED),
        (PLATFORM_MACOS, setup.NOT_CONFIGURED),
        (PLATFORM_WINDOWS, setup.READY),
        ("unknown", setup.UNSUPPORTED),
    ],
)
def test_every_platform_reports_what_its_built_in_driver_can_do(platform: str, state: str) -> None:
    session = _SESSION_FOR.get(platform, X11)
    doc = _status(platform=platform, session=session, check=None)
    assert doc["driver"]["kind"] == "native"
    assert doc["state"] == state
    if platform not in (PLATFORM_LINUX, PLATFORM_MACOS):
        # No desktop check runs on the other built-in drivers, so no outcome reports one.
        assert _steps(doc)["verify"] == setup.STEP_NA
    if state == setup.UNSUPPORTED:
        # Nothing claims a usable driver or capability on a refused host.
        assert doc["driver"]["installed"] is False
        assert not any(doc["capabilities"].values())
        assert doc["user_action"]


@pytest.mark.parametrize("platform", [PLATFORM_LINUX, PLATFORM_MACOS, PLATFORM_WINDOWS])
def test_the_session_is_read_for_the_platform_the_document_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    # One reading of the OS decides both the platform and the session read for it.
    read_for: list[str] = []

    def session(for_platform: str) -> desktop_session.SessionInfo:
        read_for.append(for_platform)
        return _SESSION_FOR[for_platform]

    monkeypatch.setattr(setup, "_platform", lambda: platform)
    monkeypatch.setattr(setup, "_session", session)
    doc = setup.get_setup_status(tmp_path)
    assert doc["platform"] == platform
    assert read_for == [platform]


def test_linux_with_no_check_walks_the_built_in_driver() -> None:
    # The built-in driver is Linux's only one: nothing to install, its own check next.
    doc = _status(check=None)
    assert doc["driver"] == {"kind": "native", "installed": True}
    assert [(s["id"], s["status"]) for s in doc["steps"]] == [
        ("verify", setup.STEP_CURRENT),
        ("ready", setup.STEP_PENDING),
    ]
    assert doc["state"] == setup.NOT_CONFIGURED
    assert "install" not in doc["user_action"].lower()


def test_linux_native_reports_its_session() -> None:
    doc = _status(platform=PLATFORM_LINUX, session=WAYLAND, check=None)
    assert doc["state"] == setup.UNSUPPORTED
    assert doc["problem"]["code"] == setup.PROBLEM_UNSUPPORTED_SESSION
    assert doc["user_action"] == "this is a Wayland session"
    assert _steps(doc) == {"verify": setup.STEP_PENDING, "ready": setup.STEP_FAILED}


# ── the problem field: failure reasons travel there, never in ``limitations`` ──

_FAILURE_CASES = {
    "unknown_os": (
        dict(platform="unknown"),
        setup.UNSUPPORTED,
        setup.PROBLEM_NO_NATIVE_DRIVER,
        False,
    ),
    "session0": (
        dict(platform=PLATFORM_WINDOWS, session=desktop_session.detect_windows(0)),
        setup.TEMPORARILY_UNAVAILABLE,
        setup.PROBLEM_NO_DESKTOP_SESSION,
        True,
    ),
    "wayland": (
        dict(session=WAYLAND, check=None),
        setup.UNSUPPORTED,
        setup.PROBLEM_UNSUPPORTED_SESSION,
        False,
    ),
    "unnamed_desktop": (
        dict(session=dataclasses.replace(X11, check_identity=()), check=None),
        setup.ERROR,
        setup.PROBLEM_UNNAMED_DESKTOP,
        True,
    ),
    "verify_failed": (
        dict(check=dataclasses.replace(CHECKED, passed=False, detail="no on-screen window")),
        setup.ERROR,
        setup.PROBLEM_VERIFY_FAILED,
        True,
    ),
    "macos_check_waiting": (
        dict(
            platform=PLATFORM_MACOS,
            session=AQUA,
            check=dataclasses.replace(CHECKED, passed=False, waiting=True, detail="still waiting"),
        ),
        setup.ERROR,
        setup.PROBLEM_VERIFY_WAITING,
        True,
    ),
}


@pytest.mark.parametrize("case", sorted(_FAILURE_CASES))
def test_every_failure_state_carries_a_problem_and_no_failure_limitation(case: str) -> None:
    kw, state, code, recoverable = _FAILURE_CASES[case]
    doc = _status(**kw)
    assert doc["state"] == state
    problem = doc["problem"]
    assert problem["code"] == code and problem["code"] in setup.PROBLEM_CODES
    assert problem["message"] and problem["recoverable"] is recoverable
    # The failure reason is never also a "limitation".
    assert problem["message"] not in doc["limitations"]


@pytest.mark.parametrize(
    ("detail", "no_window"),
    [
        (desktop_check.ERR_NO_TARGET, True),
        # A list that was cut short: a window may be open past the cut.
        (f"{desktop_check.ERR_NO_TARGET}. The list was cut.", False),
        ("the accessibility tree of 'Editor' holds no controls", False),
    ],
)
def test_a_check_that_found_no_window_says_so_beside_the_failed_code(
    detail: str, no_window: bool
) -> None:
    from kiro_crew.dashboard.handlers import computer_use_setup as handler

    doc = _status(check=dataclasses.replace(CHECKED, passed=False, detail=detail))
    want = {"code": setup.PROBLEM_VERIFY_FAILED, "message": detail, "recoverable": True}
    if no_window:
        want["no_window"] = True
    assert doc["problem"] == want
    assert handler.shape_document(doc)["problem"] == want


def test_the_failure_table_covers_every_failure_state() -> None:
    covered = {state for _kw, state, _code, _r in _FAILURE_CASES.values()}
    assert setup.FAILURE_STATES - covered == set()


def test_a_specific_failure_reason_is_the_message_and_user_action_is_the_next_step() -> None:
    doc = _status(check=dataclasses.replace(CHECKED, passed=False, detail="no on-screen window"))
    assert doc["problem"]["message"] == "no on-screen window"
    assert doc["user_action"] == "Fix the reason above, then check again."
    assert "no on-screen window" not in doc["limitations"]


@pytest.mark.parametrize(
    "kw",
    [
        dict(),  # ready
        dict(check=None),  # not configured
        dict(check=None, verifying=True),  # validating
        dict(keystone_enabled=False),  # disabled
        dict(locked=True),  # disabled by policy
    ],
)
def test_non_failure_states_carry_no_problem(kw: dict) -> None:
    doc = _status(**kw)
    assert doc["state"] not in setup.FAILURE_STATES
    assert doc["problem"] is None


def test_the_handler_allowlists_exactly_the_setup_problem_codes() -> None:
    from kiro_crew.dashboard.handlers import computer_use_setup as handler

    assert handler._PROBLEM_CODES == frozenset(setup.PROBLEM_CODES)
    assert handler._FAILURE_STATES == setup.FAILURE_STATES


def test_the_handler_keeps_every_step_status_the_setup_module_sets() -> None:
    # A status the handler dropped would read as ``pending``: a native verify
    # step would then show as a check still to run.
    from kiro_crew.dashboard.handlers import computer_use_setup as handler

    assert handler._STEP_STATUSES == {
        setup.STEP_DONE,
        setup.STEP_CURRENT,
        setup.STEP_PENDING,
        setup.STEP_FAILED,
        setup.STEP_NA,
    }
