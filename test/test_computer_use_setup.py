"""The Computer Use setup state machine (every D5 state) and its actions."""

from __future__ import annotations

import dataclasses
import importlib
import json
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
from kiro_crew.computer_use.driver_runtime import backend as upstream_backend
from kiro_crew.computer_use.driver_runtime import install as install_mod
from kiro_crew.computer_use.driver_runtime import pin
from kiro_crew.computer_use.driver_runtime import session as session_mod
from kiro_crew.computer_use.types import (
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    PLATFORM_WINDOWS,
    DriverResult,
)
from kiro_crew.testing.wait import default_timeout

SHA = "ab" * 32
INSTALLED = install_mod.InstallState(installed=True, version="0.47.8", binary_sha256=SHA)
MISSING_INSTALL = install_mod.InstallState(installed=False, detail="not installed")
X11 = session_mod.detect_linux({"DISPLAY": ":1", "DBUS_SESSION_BUS_ADDRESS": "x"}, uinput=False)
AQUA = desktop_session.SessionInfo(
    kind=desktop_session.KIND_AQUA,
    detail="macOS desktop session",
    supported=True,
    capabilities={"observe_tree": True},
)
VERIFIED = {"verify": {"ok": True, "binary_sha256": SHA}}
#: A passed desktop check, as ``get_setup_status`` hands ``build_status`` the one it found.
CHECKED = check_record.CheckEntry(
    identity=(("host", "process"),), version="0", passed=True, at=0.0, detail="read 2 controls"
)
TEST_ASSET = pin.PinnedAsset(
    os="linux",
    arch="x86_64",
    name="test-asset.tar.gz",
    size=1,
    sha256="0" * 64,
    binary="cua-driver",
    binary_sha256=SHA,
)


def _status(**kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = dict(
        platform=PLATFORM_LINUX,
        choice="upstream",
        keystone_enabled=True,
        locked=False,
        install_state=INSTALLED,
        install_progress={},
        session=X11,
        progress=dict(VERIFIED),
    )
    args.update(kw)
    return setup.build_status(**args)


def _steps(doc: dict) -> dict[str, str]:
    return {s["id"]: s["status"] for s in doc["steps"]}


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
        assert [s["id"] for s in doc["steps"]] == ["install", "session", "verify", "ready"]
        assert doc["driver"] == {
            "kind": "upstream",
            "version": "0.47.8",
            "installed": True,
            "healthy": True,
        }
        assert "permissions" not in doc

    def test_disabled_when_the_keystone_is_off(self) -> None:
        doc = _status(keystone_enabled=False)
        assert doc["state"] == setup.DISABLED and _steps(doc)["ready"] == setup.STEP_CURRENT

    def test_disabled_by_policy(self) -> None:
        assert _status(locked=True)["state"] == setup.DISABLED

    def test_not_configured(self) -> None:
        doc = _status(install_state=MISSING_INSTALL, progress={})
        assert doc["state"] == setup.NOT_CONFIGURED and _steps(doc)["install"] == setup.STEP_CURRENT

    def test_installing(self) -> None:
        doc = _status(
            install_state=MISSING_INSTALL,
            install_progress={
                "running": True,
                "stage": "downloading",
                "bytes_done": 5,
                "bytes_total": 10,
            },
        )
        assert doc["state"] == setup.INSTALLING and doc["progress"]["bytes_total"] == 10

    def test_install_failed(self) -> None:
        doc = _status(install_state=MISSING_INSTALL, install_progress={"error": "sha256 mismatch"})
        assert (
            doc["state"] == setup.INSTALL_FAILED and doc["problem"]["message"] == "sha256 mismatch"
        )
        assert _steps(doc)["install"] == setup.STEP_FAILED

    def test_never_checked_is_not_configured_at_verify(self) -> None:
        doc = _status(progress={})
        assert doc["state"] == setup.NOT_CONFIGURED and _steps(doc)["verify"] == setup.STEP_CURRENT
        assert (
            _steps(doc)["install"] == setup.STEP_DONE and _steps(doc)["session"] == setup.STEP_DONE
        )

    def test_a_check_on_an_older_binary_does_not_count(self) -> None:
        doc = _status(progress={"verify": {"ok": True, "binary_sha256": "cd" * 32}})
        assert doc["state"] == setup.NOT_CONFIGURED

    def test_validating(self) -> None:
        assert _status(progress={}, verifying=True)["state"] == setup.VALIDATING

    def test_error_on_a_failed_check(self) -> None:
        doc = _status(
            progress={"verify": {"ok": False, "binary_sha256": SHA, "detail": "no window"}}
        )
        assert doc["state"] == setup.ERROR and doc["problem"]["message"] == "no window"

    def test_error_when_the_driver_fails_its_own_checks(self) -> None:
        doc = _status(supervisor_status={"state": "unavailable", "last_error": "hash mismatch"})
        assert doc["state"] == setup.ERROR and doc["driver"]["healthy"] is False

    def test_temporarily_unavailable_in_windows_session0(self) -> None:
        doc = _status(
            platform=PLATFORM_WINDOWS, choice="upstream", session=desktop_session.detect_windows(0)
        )
        assert doc["state"] == setup.TEMPORARILY_UNAVAILABLE
        assert doc["session"]["kind"] == "session0"
        assert _steps(doc)["session"] == setup.STEP_FAILED
        assert not any(doc["capabilities"].values())

    def test_session0_is_reported_before_any_install(self) -> None:
        doc = _status(
            platform=PLATFORM_WINDOWS,
            choice="upstream",
            session=desktop_session.detect_windows(0),
            install_state=MISSING_INSTALL,
            progress={},
        )
        assert doc["state"] == setup.TEMPORARILY_UNAVAILABLE
        assert _steps(doc)["install"] == setup.STEP_PENDING
        assert _steps(doc)["session"] == setup.STEP_FAILED

    @pytest.mark.parametrize(("choice", "failed"), [("native", "ready"), ("upstream", "session")])
    def test_an_unreadable_windows_session_id_is_no_desktop_session(
        self, monkeypatch: pytest.MonkeyPatch, choice: str, failed: str
    ) -> None:
        # Read from the host when no id is passed; one that cannot be read never
        # reads as an interactive desktop.
        monkeypatch.setattr(windows_desktop, "session_id", lambda: None)
        session = desktop_session.detect_windows()
        doc = _status(platform=PLATFORM_WINDOWS, choice=choice, session=session)
        assert doc["driver"]["kind"] == choice
        assert doc["state"] == setup.TEMPORARILY_UNAVAILABLE
        assert doc["problem"]["code"] == setup.PROBLEM_NO_DESKTOP_SESSION
        assert doc["problem"]["message"] == windows_desktop.UNREADABLE_REASON
        assert doc["session"]["kind"] == desktop_session.KIND_NONE
        assert _steps(doc)[failed] == setup.STEP_FAILED
        assert not any(doc["capabilities"].values())

    def test_temporarily_unavailable_on_a_crash_loop(self) -> None:
        assert (
            _status(supervisor_status={"state": "crash_loop"})["state"]
            == setup.TEMPORARILY_UNAVAILABLE
        )

    def test_unsupported_without_an_archive_for_this_host(self) -> None:
        assert _status(has_asset=False)["state"] == setup.UNSUPPORTED

    def test_unsupported_on_wayland_without_xwayland(self) -> None:
        wl = session_mod.detect_linux(
            {"WAYLAND_DISPLAY": "w", "DBUS_SESSION_BUS_ADDRESS": "x"}, uinput=True
        )
        doc = _status(session=wl)
        assert doc["state"] == setup.UNSUPPORTED and doc["session"]["kind"] == "wayland"

    def test_linux_and_windows_never_show_a_permission_step(self) -> None:
        for platform in (PLATFORM_LINUX, PLATFORM_WINDOWS):
            doc = _status(platform=platform, choice="upstream")
            ids = [s["id"] for s in doc["steps"]]
            assert "accessibility" not in ids and "screen_recording" not in ids


class TestMacNative:
    def test_windows_auto_stays_native_even_with_the_upstream_driver_installed(self) -> None:
        # Only ``driver: upstream`` reaches the open-source driver on Windows.
        win = desktop_session.detect_windows(1)
        before = _status(
            platform=PLATFORM_WINDOWS, choice="auto", session=win, install_state=MISSING_INSTALL
        )
        assert before["driver"]["kind"] == "native" and before["state"] == setup.READY
        after = _status(platform=PLATFORM_WINDOWS, choice="auto", session=win)
        assert after["driver"]["kind"] == "native" and after["state"] == setup.READY
        assert [s["id"] for s in after["steps"]] == ["verify", "ready"]
        # The leftover install and its passed check say nothing about the native driver.
        assert after["driver"]["healthy"] is False
        assert (
            _steps(after)
            == _steps(before)
            == {
                "verify": setup.STEP_NA,
                "ready": setup.STEP_DONE,
            }
        )

    def test_native_default_on_mac_is_ready_only_after_its_desktop_check(self) -> None:
        unchecked = _status(platform=PLATFORM_MACOS, choice="auto", session=AQUA)
        assert unchecked["driver"]["kind"] == "native"
        assert unchecked["state"] == setup.NOT_CONFIGURED
        assert [s["id"] for s in unchecked["steps"]] == ["verify", "ready"]
        assert _steps(unchecked) == {"verify": setup.STEP_CURRENT, "ready": setup.STEP_PENDING}
        doc = _status(platform=PLATFORM_MACOS, choice="auto", session=AQUA, check=CHECKED)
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
        doc = _status(platform=PLATFORM_MACOS, choice="auto", session=no_session)
        assert doc["driver"]["kind"] == "native"
        assert doc["state"] == setup.TEMPORARILY_UNAVAILABLE
        assert "login window" in doc["user_action"]
        # The check never ran on a session the driver cannot use.
        assert _steps(doc) == {"verify": setup.STEP_PENDING, "ready": setup.STEP_FAILED}

    def test_the_upstream_driver_is_not_offered_on_mac(self) -> None:
        # Before or after an install, ``driver: upstream`` on macOS is refused
        # with a plain reason: no install step, no permission step, no capability.
        for install_state in (MISSING_INSTALL, INSTALLED):
            doc = _status(
                platform=PLATFORM_MACOS,
                choice="upstream",
                session=AQUA,
                install_state=install_state,
            )
            assert doc["state"] == setup.UNSUPPORTED
            assert doc["driver"] == {
                "kind": "upstream",
                "version": "",
                "installed": False,
                "healthy": False,
            }
            assert [s["id"] for s in doc["steps"]] == ["verify", "ready"]
            assert _steps(doc)["verify"] == setup.STEP_FAILED
            assert "not offered on macOS" in doc["user_action"]
            assert doc["problem"]["code"] == setup.PROBLEM_UNSUPPORTED_PLATFORM
            assert not any(doc["capabilities"].values())


_NATIVE_HOSTS = [
    pytest.param(PLATFORM_WINDOWS, "auto", desktop_session.detect_windows(1), id="windows-auto"),
    pytest.param(
        PLATFORM_WINDOWS, "native", desktop_session.detect_windows(1), id="windows-native"
    ),
]


class TestNativeRunsNoCheckYet:
    """The built-in Windows driver has no desktop check, so setup never says one
    passed. The built-in Linux driver's check is
    ``test_computer_use_setup_native_linux``'s, and the macOS one's is
    ``test_computer_use_macos_desktop_check``'s."""

    @pytest.mark.parametrize(("platform", "choice", "session"), _NATIVE_HOSTS)
    @pytest.mark.parametrize(
        "install_state", [MISSING_INSTALL, INSTALLED], ids=["clean", "leftover"]
    )
    def test_ready_shows_no_verify_done(
        self,
        platform: str,
        choice: str,
        session: desktop_session.SessionInfo,
        install_state: install_mod.InstallState,
    ) -> None:
        doc = _status(
            platform=platform, choice=choice, session=session, install_state=install_state
        )
        assert doc["state"] == setup.READY
        assert _steps(doc) == {"verify": setup.STEP_NA, "ready": setup.STEP_DONE}
        assert doc["driver"]["healthy"] is False

    @pytest.mark.parametrize(("platform", "choice", "session"), _NATIVE_HOSTS)
    def test_disabled_shows_no_verify_done(
        self, platform: str, choice: str, session: desktop_session.SessionInfo
    ) -> None:
        off = _status(platform=platform, choice=choice, session=session, keystone_enabled=False)
        assert off["state"] == setup.DISABLED
        assert _steps(off) == {"verify": setup.STEP_NA, "ready": setup.STEP_CURRENT}
        locked = _status(platform=platform, choice=choice, session=session, locked=True)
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
                dict(
                    platform=PLATFORM_LINUX,
                    choice="native",
                    session=desktop_session.SessionInfo(
                        kind=desktop_session.KIND_WAYLAND,
                        detail="Wayland session",
                        supported=False,
                        capabilities=dict(desktop_session.NO_CAPS),
                        limitations=("this is a Wayland session",),
                    ),
                ),
                setup.UNSUPPORTED,
                id="linux-native-wayland",
            ),
            pytest.param(dict(platform="unknown"), setup.UNSUPPORTED, id="unknown-os"),
        ],
    )
    def test_a_failure_marks_ready_failed(self, kw: dict, state: str) -> None:
        doc = _status(**{"choice": "auto", **kw})
        assert doc["driver"]["kind"] == "native" and doc["state"] == state
        # The Linux and macOS check never ran on a session the driver cannot use.
        checks = kw.get("platform") in (PLATFORM_LINUX, PLATFORM_MACOS)
        verify = setup.STEP_PENDING if checks else setup.STEP_NA
        assert _steps(doc) == {"verify": verify, "ready": setup.STEP_FAILED}
        assert doc["driver"]["healthy"] is False

    def test_the_upstream_driver_still_needs_its_check(self) -> None:
        # The upstream ``ready`` still waits for its check; only the native walk has none.
        for platform in (PLATFORM_LINUX, PLATFORM_WINDOWS):
            ready = _status(platform=platform, choice="upstream")
            assert ready["state"] == setup.READY and ready["driver"]["healthy"] is True
            assert _steps(ready)["verify"] == setup.STEP_DONE
            unchecked = _status(platform=platform, choice="upstream", progress={})
            assert unchecked["state"] == setup.NOT_CONFIGURED
            assert _steps(unchecked)["verify"] == setup.STEP_CURRENT


#: The upstream driver's Windows line, verbatim: its documents stay byte-identical.
_UPSTREAM_WINDOWS_LINE = (
    "background clicks on some surfaces (browsers, GTK, WPF text) are refused; "
    "the model must address the control by element instead"
)
_WINDOWS_NATIVE_CHOICES = pytest.mark.parametrize("choice", ["auto", "native"])


class TestNativeWindowsClaimsItsOwnLimits:
    """Native Windows setup shows what the built-in driver does, not the upstream one."""

    @_WINDOWS_NATIVE_CHOICES
    @pytest.mark.parametrize(
        "install_state", [MISSING_INSTALL, INSTALLED], ids=["clean", "leftover"]
    )
    def test_ready_claims_no_background_input_and_no_upstream_line(
        self, choice: str, install_state: install_mod.InstallState
    ) -> None:
        session = desktop_session.detect_windows(1)
        doc = _status(
            platform=PLATFORM_WINDOWS, choice=choice, session=session, install_state=install_state
        )
        assert doc["driver"]["kind"] == "native" and doc["state"] == setup.READY
        # A key press takes the operator's keyboard focus on the built-in driver.
        assert doc["capabilities"]["background_input"] is False
        # The other four are the session's own values.
        assert doc["capabilities"] == {**session.capabilities, "background_input": False}
        # The write went to the document's copy: the session still describes the
        # upstream driver, whose document reads the same session.
        assert session.capabilities["background_input"] is True
        assert session.limitations == (_UPSTREAM_WINDOWS_LINE,)
        # The upstream line is gone, and no line takes its place.
        assert doc["limitations"] == []
        assert doc["problem"] is None

    @_WINDOWS_NATIVE_CHOICES
    @pytest.mark.parametrize(
        "kw",
        [dict(keystone_enabled=False), dict(locked=True)],
        ids=["keystone-off", "policy-locked"],
    )
    def test_a_disabled_document_makes_the_same_claim(self, choice: str, kw: dict) -> None:
        doc = _status(
            platform=PLATFORM_WINDOWS,
            choice=choice,
            session=desktop_session.detect_windows(1),
            **kw,
        )
        assert doc["state"] == setup.DISABLED
        assert doc["capabilities"]["background_input"] is False
        assert doc["limitations"] == []

    @_WINDOWS_NATIVE_CHOICES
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
        choice: str,
        session_id: "int | None",
        kind: str,
        reason: str,
    ) -> None:
        monkeypatch.setattr(windows_desktop, "session_id", lambda: session_id)
        doc = _status(
            platform=PLATFORM_WINDOWS, choice=choice, session=desktop_session.detect_windows()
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

    def test_the_upstream_driver_on_windows_keeps_its_own_claims(self) -> None:
        for install_state in (MISSING_INSTALL, INSTALLED):
            doc = _status(
                platform=PLATFORM_WINDOWS,
                choice="upstream",
                session=desktop_session.detect_windows(1),
                install_state=install_state,
            )
            assert doc["driver"]["kind"] == "upstream"
            assert doc["capabilities"]["background_input"] is True
            assert all(doc["capabilities"].values())
            assert doc["limitations"] == [_UPSTREAM_WINDOWS_LINE, setup.LIMIT_UPSTREAM_RETIRING]

    @pytest.mark.parametrize("choice", ["auto", "native"])
    @pytest.mark.usefixtures("in_a_window_server")
    def test_native_macos_is_unchanged(self, monkeypatch: pytest.MonkeyPatch, choice: str) -> None:
        monkeypatch.setattr(os, "getuid", lambda: 501, raising=False)
        session = desktop_session.detect_macos(console_uid=501)
        doc = _status(platform=PLATFORM_MACOS, choice=choice, session=session, check=CHECKED)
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


class FakeSup:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.restarted = 0

    def call(self, tool: str, args: dict, *, timeout: float, idempotent: bool = False) -> dict:
        self.calls.append(tool)
        if tool == "list_windows":
            return {"structuredContent": {"windows": [{"pid": 5, "window_id": 9}]}}
        if tool == "get_window_state":
            assert "screenshot_out_file" not in args, "the verify capture must stay off disk"
            return {
                "content": [{"type": "image", "mimeType": "image/png", "data": "cG5n"}],
                "structuredContent": {"elements": []},
            }
        if tool == "health_report":
            return {"structuredContent": {"overall": "ok"}}
        raise AssertionError(f"setup must not call {tool}")

    def restart(self) -> None:
        self.restarted += 1


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> "tuple[Path, FakeSup]":
    install_mod.runtime_root(tmp_path).mkdir(parents=True)
    install_mod.record_path(tmp_path).write_text(
        json.dumps({"version": "0.47.8", "asset": TEST_ASSET.name, "binary": "cua-driver"})
    )
    monkeypatch.setattr(install_mod, "_pinned_for_host", lambda asset: asset or TEST_ASSET)
    vdir = install_mod.version_dir(tmp_path)
    vdir.mkdir(parents=True)
    (vdir / "cua-driver").write_bytes(b"x")
    fake = FakeSup()
    monkeypatch.setattr(setup, "_supervisor", lambda root: fake)
    # The planted install is the upstream driver's, and ``driver: upstream`` runs
    # it: verify and restart act on the upstream driver only.
    monkeypatch.setattr(setup, "_platform", lambda: PLATFORM_LINUX)
    monkeypatch.setattr(setup, "_keystone", lambda: {"driver": "upstream"})
    return tmp_path, fake


class TestActions:
    def test_verify_is_non_destructive_and_persists(self, installed) -> None:  # type: ignore[no-untyped-def]
        installed_home, fake = installed
        doc = setup.run_setup_action("verify", installed_home)
        assert fake.calls == ["list_windows", "get_window_state", "health_report"]
        progress = setup.load_progress(installed_home)
        assert progress["verify"]["ok"] is True and progress["verify"]["binary_sha256"] == SHA
        assert progress["last_step"] == "verify"
        # The capture came back inline: no capture file or directory exists.
        assert not (install_mod.runtime_root(installed_home) / "capture").exists()
        assert doc["state"] in (
            setup.READY,
            setup.DISABLED,
            setup.UNSUPPORTED,
            setup.TEMPORARILY_UNAVAILABLE,
            setup.NOT_CONFIGURED,
        )

    def test_a_policy_lock_runs_nothing_but_reset(
        self, installed, monkeypatch: pytest.MonkeyPatch
    ) -> None:  # type: ignore[no-untyped-def]
        installed_home, fake = installed
        from kiro_crew.computer_use import enable_state

        monkeypatch.setattr(enable_state, "locked_by_policy", lambda: True)
        started: list[Path] = []
        monkeypatch.setattr(setup, "_start_install", lambda root: started.append(root))
        for action in ("install", "verify", "restart_driver"):
            setup.run_setup_action(action, installed_home)
        assert fake.calls == [] and fake.restarted == 0 and started == []
        setup.save_progress(installed_home, {"last_step": "verify"})
        setup.run_setup_action("reset", installed_home)
        assert setup.load_progress(installed_home) == {}

    @pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
    def test_verify_skips_a_denied_window_and_writes_no_capture(
        self, installed
    ) -> None:  # type: ignore[no-untyped-def]
        installed_home, fake = installed
        read: list[int] = []
        original = fake.call

        def call(tool: str, args: dict, *, timeout: float, idempotent: bool = False) -> dict:
            if tool == "list_windows":
                fake.calls.append(tool)
                return {
                    "structuredContent": {
                        "windows": [
                            {
                                "pid": 3,
                                "window_id": 1,
                                "app_name": "firefox",
                                "title": "Settings - Kiro Crew",
                            },
                            {"pid": 5, "window_id": 9, "app_name": "gedit", "title": "notes"},
                        ]
                    }
                }
            if tool == "get_window_state":
                read.append(args["pid"])
            return original(tool, args, timeout=timeout, idempotent=idempotent)

        fake.call = call  # type: ignore[method-assign]
        setup.run_setup_action("verify", installed_home)
        assert read == [5]
        assert not (install_mod.runtime_root(installed_home) / "capture").exists()

    def test_actions_before_install_do_not_touch_the_driver(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake = FakeSup()
        monkeypatch.setattr(setup, "_supervisor", lambda root: fake)
        # The upstream driver is chosen, so the not-installed guard is what
        # stops both actions, not the native early return.
        monkeypatch.setattr(setup, "_platform", lambda: PLATFORM_LINUX)
        monkeypatch.setattr(setup, "_keystone", lambda: {"driver": "upstream"})
        for action in ("verify", "restart_driver"):
            setup.run_setup_action(action, tmp_path)
        assert fake.calls == [] and fake.restarted == 0

    @pytest.mark.parametrize(
        ("platform", "keystone"),
        [
            pytest.param(PLATFORM_WINDOWS, {}, id="windows-auto"),
            pytest.param(PLATFORM_WINDOWS, {"driver": "native"}, id="windows-native"),
            pytest.param(PLATFORM_MACOS, {"enabled": True}, id="macos-auto"),
            pytest.param(PLATFORM_LINUX, {}, id="linux-auto"),
            pytest.param(PLATFORM_LINUX, {"driver": "native"}, id="linux-native"),
        ],
    )
    @pytest.mark.parametrize("action", ["verify", "restart_driver"])
    def test_on_the_native_driver_a_leftover_install_is_never_run(
        self, installed, monkeypatch: pytest.MonkeyPatch, platform: str, keystone: dict, action: str
    ) -> None:  # type: ignore[no-untyped-def]
        # The card offers neither action on native, so only a direct POST gets
        # here. It must return the native document and leave the upstream
        # driver, its supervisor and the saved progress alone.
        installed_home, fake = installed
        from kiro_crew.computer_use import backend as backend_mod
        from kiro_crew.computer_use import enable_state

        built: list[Path] = []
        resets: list[int] = []
        listed: list[str] = []

        def no_windows() -> DriverResult:
            listed.append("list_apps")
            return DriverResult(ok=True, apps=())

        monkeypatch.setattr(setup, "_supervisor", lambda root: built.append(root) or fake)
        monkeypatch.setattr(backend_mod, "reset_shared_backend", lambda: resets.append(1))
        # The built-in Linux check reads the shared backend: never this machine's own.
        stub = type("NoWindows", (), {"list_apps": staticmethod(no_windows)})()
        monkeypatch.setattr(backend_mod, "get_shared_backend", lambda: stub)
        monkeypatch.setattr(setup, "_platform", lambda: platform)
        monkeypatch.setattr(setup, "_keystone", lambda: keystone)
        monkeypatch.setattr(enable_state, "locked_by_policy", lambda **_kw: False)
        monkeypatch.setattr(desktop_session, "detect_macos", lambda: _SESSION_FOR[platform])
        monkeypatch.setattr(desktop_session, "detect_windows", lambda: _SESSION_FOR[platform])
        from kiro_crew.computer_use import linux_session

        monkeypatch.setattr(linux_session, "setup_session_info", lambda: _SESSION_FOR[platform])
        doc = setup.run_setup_action(action, installed_home)
        assert built == [] and fake.calls == [] and fake.restarted == 0 and resets == []
        assert setup.load_progress(installed_home) == {}
        assert doc["driver"]["kind"] == "native"
        if platform == PLATFORM_LINUX and action == "verify":
            # Linux's own check runs on the shared backend, and finds no window here.
            assert listed == ["list_apps"]
            assert _steps(doc)["verify"] == setup.STEP_FAILED
            assert doc["problem"]["code"] == setup.PROBLEM_VERIFY_FAILED
            return
        assert listed == []
        # The Linux and macOS check is still to run; this macOS session names no
        # install to check, so its verify records nothing.
        verify = (
            setup.STEP_CURRENT if platform in (PLATFORM_LINUX, PLATFORM_MACOS) else setup.STEP_NA
        )
        assert _steps(doc)["verify"] == verify
        assert doc["problem"] is None

    def test_restart_driver_restarts_it(self, installed) -> None:  # type: ignore[no-untyped-def]
        installed_home, fake = installed
        setup.run_setup_action("restart_driver", installed_home)
        assert fake.restarted == 1
        assert fake.calls == []
        assert setup.load_progress(installed_home)["last_step"] == "verify"

    def test_permission_requests_are_not_an_action(self, tmp_path: Path) -> None:
        # Only the upstream macOS driver asked for grants; it is not offered.
        assert "request_permissions" not in setup.ACTIONS
        doc = setup.run_setup_action("request_permissions", tmp_path)
        assert "unknown setup action" in doc["problem"]["message"]

    def test_reset_is_refused_while_an_install_runs(
        self, installed, monkeypatch: pytest.MonkeyPatch
    ) -> None:  # type: ignore[no-untyped-def]
        # Removing the tree under a running install would fail its final rename
        # and republish an install error over the reset.
        installed_home, _fake = installed
        progress = install_mod.InstallProgress()
        progress.running = True
        monkeypatch.setattr(install_mod, "PROGRESS", progress)
        removed: list[Path] = []
        monkeypatch.setattr(install_mod, "uninstall", lambda root: removed.append(root) or "")
        setup.save_progress(installed_home, {"last_step": "install"})
        doc = setup.run_setup_action("reset", installed_home)
        assert removed == []
        assert "still installing" in doc["problem"]["message"]
        assert setup.load_progress(installed_home) == {"last_step": "install"}

    def test_reset_clears_progress(self, installed) -> None:  # type: ignore[no-untyped-def]
        installed_home, _fake = installed
        setup.save_progress(installed_home, {"last_step": "verify"})
        setup.run_setup_action("reset", installed_home)
        assert setup.load_progress(installed_home) == {}

    def test_unknown_action_is_reported_not_raised(self, tmp_path: Path) -> None:
        doc = setup.run_setup_action("format_disk", tmp_path)
        assert "unknown setup action" in doc["problem"]["message"]
        assert not any("unknown setup action" in line for line in doc["limitations"])

    def test_install_and_reset_rebuild_the_shared_backend(
        self, installed, monkeypatch: pytest.MonkeyPatch
    ) -> None:  # type: ignore[no-untyped-def]
        # Windows ``auto`` switches driver when the upstream one is installed or
        # removed, so the process-wide backend must be rebuilt both times.
        installed_home, _fake = installed
        from kiro_crew.computer_use import backend as backend_mod

        resets: list[int] = []
        monkeypatch.setattr(backend_mod, "reset_shared_backend", lambda: resets.append(1))
        # Like the real install, the fake clears ``running`` when it ends.
        monkeypatch.setattr(
            install_mod, "install", lambda root: setattr(install_mod.PROGRESS, "running", False)
        )
        monkeypatch.setattr(install_mod, "PROGRESS", install_mod.InstallProgress())
        monkeypatch.setattr(setup, "_install_thread", None)
        setup._start_install(installed_home)
        setup._install_thread.join(5)  # type: ignore[union-attr]
        assert resets == [1]
        setup.run_setup_action("reset", installed_home)
        assert resets == [1, 1]

    def test_install_runs_in_the_background(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import threading

        gate = threading.Event()
        seen: list[Path] = []

        def fake_install(root, **_kw):  # type: ignore[no-untyped-def]
            seen.append(root)
            gate.wait(default_timeout())
            raise install_mod.InstallError("verifying", "the download's sha256 does not match")

        monkeypatch.setattr(install_mod, "_install_locked", fake_install)
        monkeypatch.setattr(setup, "_platform", lambda: PLATFORM_LINUX)
        monkeypatch.setattr(setup, "_keystone", lambda: {"driver": "upstream"})
        monkeypatch.setattr(upstream_backend, "detect_session", lambda platform: X11)
        monkeypatch.setattr(setup, "asset_for", lambda os_id: object())
        progress = install_mod.InstallProgress()
        monkeypatch.setattr(install_mod, "PROGRESS", progress)
        try:
            doc = setup.run_setup_action("install", tmp_path)
            assert doc["state"] == setup.INSTALLING
        finally:
            gate.set()
        setup._install_thread.join(5)  # type: ignore[union-attr]
        assert seen == [tmp_path]
        assert "sha256" in progress.snapshot()["error"]

    def test_status_read_as_an_install_finishes_is_not_a_bare_not_configured(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The install writes its record, then clears ``running``. A status read
        # that lands between its disk read and its progress read must still
        # report the install, never "not installed and not installing".
        progress = install_mod.InstallProgress()
        progress.running = True
        monkeypatch.setattr(install_mod, "PROGRESS", progress)
        monkeypatch.setattr(setup, "_platform", lambda: PLATFORM_LINUX)
        monkeypatch.setattr(setup, "_keystone", lambda: {"driver": "upstream"})
        monkeypatch.setattr(upstream_backend, "detect_session", lambda platform: X11)
        monkeypatch.setattr(setup, "asset_for", lambda os_id: TEST_ASSET)
        real_state = install_mod.install_state

        def state_then_finish(home, **kw):  # type: ignore[no-untyped-def]
            state = real_state(home, **kw)
            progress.running = False  # the install thread ends right here
            return state

        monkeypatch.setattr(install_mod, "install_state", state_then_finish)
        doc = setup.get_setup_status(tmp_path)
        assert doc["state"] == setup.INSTALLING, doc

    def test_status_never_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(setup, "_keystone", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        doc = setup.get_setup_status("/nonexistent")
        assert doc["state"] == setup.ERROR and doc["steps"] == []

    def test_set_driver_choice_rejects_unknown(self) -> None:
        with pytest.raises(ValueError):
            setup.set_driver_choice("something")


def test_reset_removes_the_installed_driver(installed) -> None:  # type: ignore[no-untyped-def]
    home, _fake = installed
    assert install_mod.version_dir(home).exists()
    setup.run_setup_action("reset", home)
    assert not install_mod.version_dir(home).exists()
    assert not install_mod.record_path(home).exists()


class TestProgressReadForUpdate:
    """A rewrite of the progress file never starts from an unreadable one."""

    def test_an_unreadable_file_abandons_the_update(self, tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        setup.save_progress(tmp_path, {"last_step": "install"})
        real_read = Path.read_text

        def denied(self: Path, *args: Any, **kwargs: Any) -> str:
            if self.name == setup.PROGRESS_FILE:
                raise PermissionError(13, "denied")
            return real_read(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", denied)
        assert setup.load_progress(tmp_path) == {}
        with pytest.raises(PermissionError):
            setup._update_progress(tmp_path, last_step="session")
        monkeypatch.setattr(Path, "read_text", real_read)
        assert setup.load_progress(tmp_path) == {"last_step": "install"}

    def test_a_missing_file_reads_as_empty_for_an_update(self, tmp_path: Path) -> None:
        assert setup._update_progress(tmp_path, last_step="session") == {"last_step": "session"}


_WIN_SESSION = desktop_session.detect_windows(1)
#: The built-in Linux driver's session names the desktop its check is kept for; the
#: open-source driver reads none of it.
_LINUX_SESSION = dataclasses.replace(X11, check_identity=(("route", "x"), ("display", ":1")))
_SESSION_FOR = {
    PLATFORM_LINUX: _LINUX_SESSION,
    PLATFORM_MACOS: AQUA,
    PLATFORM_WINDOWS: _WIN_SESSION,
}


@pytest.mark.parametrize(
    ("platform", "choice", "kind", "state"),
    [
        # Linux native reports its own session, and waits for its desktop check.
        (PLATFORM_LINUX, "native", "native", setup.NOT_CONFIGURED),
        (PLATFORM_LINUX, "auto", "native", setup.NOT_CONFIGURED),
        (PLATFORM_LINUX, "upstream", "upstream", setup.READY),
        # So does macOS native, whose check names the install that ran it.
        (PLATFORM_MACOS, "native", "native", setup.NOT_CONFIGURED),
        (PLATFORM_MACOS, "auto", "native", setup.NOT_CONFIGURED),
        # The upstream driver is not offered on macOS.
        (PLATFORM_MACOS, "upstream", "upstream", setup.UNSUPPORTED),
        (PLATFORM_WINDOWS, "native", "native", setup.READY),
        (PLATFORM_WINDOWS, "auto", "native", setup.READY),
        (PLATFORM_WINDOWS, "upstream", "upstream", setup.READY),
        ("unknown", "native", "native", setup.UNSUPPORTED),
        ("unknown", "auto", "native", setup.UNSUPPORTED),
    ],
)
def test_every_platform_and_driver_pair_reports_what_the_backend_can_do(
    platform: str, choice: str, kind: str, state: str
) -> None:
    session = _SESSION_FOR.get(platform, X11)
    doc = _status(platform=platform, choice=choice, session=session)
    assert doc["driver"]["kind"] == kind
    assert doc["state"] == state
    if kind == "native" and platform not in (PLATFORM_LINUX, PLATFORM_MACOS):
        # No desktop check runs on the other built-in drivers, so no outcome reports one.
        assert _steps(doc)["verify"] == setup.STEP_NA
    if state == setup.UNSUPPORTED:
        # Nothing claims a usable driver or capability on a refused pair.
        assert doc["driver"]["installed"] is False
        assert not any(doc["capabilities"].values())
        assert doc["user_action"]


@pytest.mark.parametrize(
    ("platform", "os_id"),
    [
        (PLATFORM_LINUX, pin.OS_LINUX),
        (PLATFORM_MACOS, pin.OS_MACOS),
        (PLATFORM_WINDOWS, pin.OS_WINDOWS),
    ],
)
def test_the_driver_asset_is_looked_up_for_the_platform_the_document_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, os_id: str
) -> None:
    # One reading of the OS decides both the platform and the asset, so the
    # installer's own reading of it does not.
    looked_up: list[str] = []
    monkeypatch.setattr(setup, "_platform", lambda: platform)
    monkeypatch.setattr(install_mod, "current_os", lambda: "")
    monkeypatch.setattr(setup, "_session", lambda platform, kind: X11)
    monkeypatch.setattr(setup, "asset_for", lambda os_id: looked_up.append(os_id))
    doc = setup.get_setup_status(tmp_path)
    assert doc["platform"] == platform
    assert looked_up == [os_id]


def test_linux_auto_with_nothing_installed_walks_the_built_in_driver() -> None:
    # The built-in driver is Linux's default: nothing to install, its own check next.
    doc = _status(choice="auto", install_state=MISSING_INSTALL, progress={}, session=_LINUX_SESSION)
    assert doc["driver"]["kind"] == "native" and doc["driver"]["version"] == ""
    assert [(s["id"], s["status"]) for s in doc["steps"]] == [
        ("verify", setup.STEP_CURRENT),
        ("ready", setup.STEP_PENDING),
    ]
    assert doc["state"] == setup.NOT_CONFIGURED
    assert "install" not in doc["user_action"].lower()


def test_linux_native_reports_its_session() -> None:
    wayland = desktop_session.SessionInfo(
        kind=desktop_session.KIND_WAYLAND,
        detail="Wayland session",
        supported=False,
        capabilities=dict(desktop_session.NO_CAPS),
        limitations=("this is a Wayland session",),
    )
    doc = _status(platform=PLATFORM_LINUX, choice="native", session=wayland)
    assert doc["state"] == setup.UNSUPPORTED
    assert doc["problem"]["code"] == setup.PROBLEM_UNSUPPORTED_SESSION
    assert doc["user_action"] == "this is a Wayland session"
    assert _steps(doc) == {"verify": setup.STEP_PENDING, "ready": setup.STEP_FAILED}


# ── the problem field: failure reasons travel there, never in ``limitations`` ──

_FAILURE_CASES = {
    "unknown_native": (
        dict(platform="unknown", choice="native"),
        setup.UNSUPPORTED,
        setup.PROBLEM_NO_NATIVE_DRIVER,
        False,
    ),
    "no_asset": (
        dict(has_asset=False),
        setup.UNSUPPORTED,
        setup.PROBLEM_UNSUPPORTED_PLATFORM,
        False,
    ),
    "session0": (
        dict(platform=PLATFORM_WINDOWS, session=desktop_session.detect_windows(0)),
        setup.TEMPORARILY_UNAVAILABLE,
        setup.PROBLEM_NO_DESKTOP_SESSION,
        True,
    ),
    "wayland_no_x": (
        dict(session=session_mod.detect_linux({"WAYLAND_DISPLAY": "wayland-0"}, uinput=False)),
        setup.UNSUPPORTED,
        setup.PROBLEM_UNSUPPORTED_SESSION,
        False,
    ),
    "install_error": (
        dict(install_state=MISSING_INSTALL, install_progress={"error": "sha256 mismatch"}),
        setup.INSTALL_FAILED,
        setup.PROBLEM_INSTALL_FAILED,
        True,
    ),
    "install_blocked": (
        dict(
            install_state=MISSING_INSTALL,
            install_progress={
                "error": install_mod.blocked_message("signal 9"),
                "blocked": "signal 9",
            },
        ),
        setup.INSTALL_FAILED,
        setup.PROBLEM_INSTALL_BLOCKED,
        True,
    ),
    "launch_blocked": (
        dict(supervisor_status={"blocked": "signal 9"}),
        setup.TEMPORARILY_UNAVAILABLE,
        setup.PROBLEM_LAUNCH_BLOCKED,
        True,
    ),
    "crash_loop": (
        dict(supervisor_status={"state": "crash_loop"}),
        setup.TEMPORARILY_UNAVAILABLE,
        setup.PROBLEM_CRASH_LOOP,
        True,
    ),
    "driver_check": (
        dict(supervisor_status={"state": "unavailable", "last_error": "hash mismatch"}),
        setup.ERROR,
        setup.PROBLEM_DRIVER_CHECK_FAILED,
        True,
    ),
    "verify_failed": (
        dict(
            progress={
                "verify": {"ok": False, "binary_sha256": SHA, "detail": "no on-screen window"}
            }
        ),
        setup.ERROR,
        setup.PROBLEM_VERIFY_FAILED,
        True,
    ),
    "macos_check_waiting": (
        dict(
            platform=PLATFORM_MACOS,
            choice="auto",
            session=AQUA,
            check=dataclasses.replace(CHECKED, passed=False, waiting=True, detail="still waiting"),
        ),
        setup.ERROR,
        setup.PROBLEM_VERIFY_WAITING,
        True,
    ),
    "macos_upstream": (
        dict(platform=PLATFORM_MACOS, choice="upstream", session=AQUA),
        setup.UNSUPPORTED,
        setup.PROBLEM_UNSUPPORTED_PLATFORM,
        False,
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


def test_the_failure_table_covers_every_failure_state() -> None:
    covered = {state for _kw, state, _code, _r in _FAILURE_CASES.values()}
    assert setup.FAILURE_STATES - covered == set()


def test_a_specific_failure_reason_is_the_message_and_user_action_is_the_next_step() -> None:
    doc = _status(install_state=MISSING_INSTALL, install_progress={"error": "sha256 mismatch"})
    assert doc["problem"]["message"] == "sha256 mismatch"
    assert doc["user_action"] == "Try the install again."
    assert "sha256 mismatch" not in doc["limitations"]


def test_a_driver_that_fails_its_checks_names_the_reset_control_the_dialog_offers() -> None:
    # The dialog's error view offers Reset setup and Check again, and no reinstall
    # control, so the next step names the control by its English catalog label.
    kw, _state, _code, _recoverable = _FAILURE_CASES["driver_check"]
    doc = _status(**kw)
    en_json = Path(__file__).resolve().parents[1] / "website/src/i18n/locales/en.json"
    en = json.loads(en_json.read_text(encoding="utf-8"))
    reset_label = en["pages"]["settings"]["computerUseSetup"]["reset_action"]
    assert doc["problem"]["code"] == setup.PROBLEM_DRIVER_CHECK_FAILED
    assert reset_label in doc["user_action"]
    assert "reinstall it" not in doc["user_action"]


@pytest.mark.parametrize(
    "kw",
    [
        dict(),  # ready
        dict(install_state=MISSING_INSTALL),  # not configured
        dict(install_progress={"running": True}),  # installing
        dict(verifying=True),  # validating
        dict(keystone_enabled=False),  # disabled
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
