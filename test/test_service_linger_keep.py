"""An install that predates the install-time linger step gets that step once, never again.

``service.linger_keep.catch_up_once`` runs at gateway start. Every host read (platform,
uid, the process's cgroup, the linger probe, the unit file's age, ``loginctl``) is
replaced here, and the record lives in the test's own temp folder; nothing reaches logind.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import platform_compat_identity
from kiro_crew.service import linger_keep

_SYSTEM = "0::/system.slice/kirocrew.service\n"
_SESSION = "0::/user.slice/user-1001.slice/session-4.scope\n"
_BEFORE = linger_keep.STEP_SHIPPED_AT.timestamp() - 86400
_AFTER = linger_keep.STEP_SHIPPED_AT.timestamp() + 60
_REAL_RECORD_PATH = linger_keep.record_path
_POSIX_ACCOUNTS = pytest.mark.skipif(
    sys.platform == "win32", reason="the password database is POSIX"
)


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """A Linux service account (uid 1001) in the installed unit, linger off, an old unit."""
    from kiro_crew.service import linux as svc_linux

    state: dict[str, Any] = {
        "cgroup": _SYSTEM,
        "linger": False,
        "mtime": _BEFORE,
        "rc": 0,
        "runs": [],
    }
    record = tmp_path / "service-linger-step.json"
    monkeypatch.setattr(linger_keep, "record_path", lambda: record)
    monkeypatch.setattr(linger_keep.sys, "platform", "linux")
    monkeypatch.setattr(linger_keep, "effective_uid", lambda: 1001)
    monkeypatch.setattr(linger_keep, "_self_cgroup", lambda: state["cgroup"])
    monkeypatch.setattr(linger_keep, "_unit_mtime", lambda: state["mtime"])
    state["manager"] = "user@1001.service"
    monkeypatch.setattr(linger_keep, "_user_manager_unit", lambda _uid: state["manager"])
    monkeypatch.setattr(svc_linux, "_linger_enabled", lambda _user: state["linger"])
    monkeypatch.setattr(linger_keep, "trusted_system_bin", lambda name: f"/usr/bin/{name}")

    def _run(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        state["runs"].append(argv)
        if state["rc"] == 0:
            state["linger"] = True
        return subprocess.CompletedProcess(argv, state["rc"], "", "Access denied")

    monkeypatch.setattr(linger_keep.subprocess, "run", _run)
    state["record"] = record
    return state


def _recorded(host: dict[str, Any]) -> str:
    return json.loads(host["record"].read_text(encoding="utf-8"))["outcome"]


def test_an_old_install_gets_linger_once_for_its_own_uid_without_sudo(
    host: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger=linger_keep.__name__):
        assert linger_keep.catch_up_once() == linger_keep.TURNED_ON
    assert host["runs"] == [["/usr/bin/loginctl", "enable-linger", "1001"]]
    assert _recorded(host) == linger_keep.TURNED_ON
    [record] = [r for r in caplog.records if r.name == linger_keep.__name__]
    assert "sudo loginctl disable-linger 1001" in record.getMessage()


def test_linger_turned_off_after_the_catch_up_stays_off(host: dict[str, Any]) -> None:
    assert linger_keep.catch_up_once() == linger_keep.TURNED_ON
    host["linger"] = False  # the person runs `sudo loginctl disable-linger`

    assert linger_keep.catch_up_once() == linger_keep.RECORDED
    assert len(host["runs"]) == 1, "the step never runs a second time"


def test_a_refusal_is_recorded_and_not_retried(host: dict[str, Any]) -> None:
    host["rc"] = 1
    assert linger_keep.catch_up_once() == linger_keep.REFUSED
    assert linger_keep.catch_up_once() == linger_keep.RECORDED
    assert len(host["runs"]) == 1


def test_an_install_that_ran_the_step_is_never_touched(host: dict[str, Any]) -> None:
    linger_keep.note_install_step("turned_on")
    assert linger_keep.catch_up_once() == linger_keep.RECORDED
    assert host["runs"] == []


@pytest.mark.parametrize("mtime", [_AFTER, None])
def test_a_unit_not_older_than_the_step_is_left_alone(
    host: dict[str, Any], mtime: float | None
) -> None:
    """Its installer may have run the step, so linger off may be the person's choice."""
    host["mtime"] = mtime
    assert linger_keep.catch_up_once() == linger_keep.INSTALLED_WITH_STEP
    assert host["runs"] == []
    assert _recorded(host) == linger_keep.INSTALLED_WITH_STEP


def test_a_host_with_no_user_manager_is_skipped_as_the_install_skips_it(
    host: dict[str, Any],
) -> None:
    host["manager"] = None
    assert linger_keep.catch_up_once() == linger_keep.NO_USER_MANAGER
    assert host["runs"] == []


def test_a_record_that_cannot_be_written_leaves_linger_alone(
    host: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(linger_keep, "_write_record", lambda _o, _b: False)
    assert linger_keep.catch_up_once() == linger_keep.CLAIMED
    assert host["runs"] == [], "without a record the step could run twice"


def test_an_install_as_root_writes_no_record_in_roots_home(
    host: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(linger_keep, "effective_uid", lambda: 0)
    linger_keep.note_install_step("turned_on")
    assert not host["record"].exists()


def test_linger_already_on_is_recorded_untouched(host: dict[str, Any]) -> None:
    host["linger"] = True
    assert linger_keep.catch_up_once() == linger_keep.ALREADY_ON
    assert host["runs"] == []


def test_an_account_logind_does_not_track_is_acted_on(host: dict[str, Any]) -> None:
    host["linger"] = None
    assert linger_keep.catch_up_once() == linger_keep.TURNED_ON


def test_a_gateway_in_a_login_session_leaves_linger_alone(host: dict[str, Any]) -> None:
    host["cgroup"] = _SESSION
    assert linger_keep.catch_up_once() == linger_keep.NOT_APPLICABLE
    assert host["runs"] == []
    assert not host["record"].exists()


def test_root_leaves_linger_alone(host: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(linger_keep, "effective_uid", lambda: 0)
    assert linger_keep.catch_up_once() == linger_keep.NOT_APPLICABLE
    assert host["runs"] == []


@_POSIX_ACCOUNTS
def test_the_record_follows_the_account_not_the_data_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import pwd

    account_home = tmp_path / "account"
    monkeypatch.setattr(linger_keep, "_home_for_tests", None)
    monkeypatch.setattr(linger_keep, "effective_uid", lambda: 1001)
    monkeypatch.setattr(linger_keep, "_host_key", lambda: "host-a")
    monkeypatch.setattr(
        pwd, "getpwuid", lambda uid: type("Pw", (), {"pw_dir": str(account_home)})()
    )
    seen = set()
    for data_home in ("first", "second"):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / data_home))
        monkeypatch.setenv("HOME", str(tmp_path / data_home))
        seen.add(linger_keep.record_path())

    state = account_home / ".local" / "state" / "kiro-crew"
    assert seen == {state / "service-linger-step-host-a.json"}


def test_a_home_two_hosts_share_keeps_one_record_per_host(
    host: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    machine_id = tmp_path / "machine-id"
    monkeypatch.setattr(linger_keep, "record_path", _REAL_RECORD_PATH)
    monkeypatch.setattr(platform_compat_identity, "MACHINE_ID_PATH", str(machine_id), raising=False)
    machine_id.write_text("aaaa1111\n")
    assert linger_keep.catch_up_once() == linger_keep.TURNED_ON

    # The second host: same home, its own machine id, an old install, linger off.
    machine_id.write_text("bbbb2222\n")
    host["linger"] = False
    assert linger_keep.catch_up_once() == linger_keep.TURNED_ON, "host a's record must not count"
    assert len(host["runs"]) == 2


@pytest.mark.parametrize("text", ["", "\n"])
def test_a_host_with_no_machine_id_uses_its_host_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str
) -> None:
    import socket

    machine_id = tmp_path / "machine-id"
    machine_id.write_text(text)
    monkeypatch.setattr(platform_compat_identity, "MACHINE_ID_PATH", str(machine_id))
    monkeypatch.setattr(socket, "gethostname", lambda: "box 1/x")
    assert linger_keep._host_key() == "box_1_x"
    monkeypatch.setattr(platform_compat_identity, "MACHINE_ID_PATH", str(tmp_path / "absent"))
    assert linger_keep._host_key() == "box_1_x"


def test_an_install_a_test_drives_writes_the_test_data_home(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.config.paths import config_dir

    monkeypatch.setattr(linger_keep, "effective_uid", lambda: 1001)
    linger_keep.note_install_step("not_needed")

    record = linger_keep.record_path()
    assert record.exists()
    assert config_dir() in record.parents, "the suite floor keeps it off the real home"


@_POSIX_ACCOUNTS
def test_an_account_with_no_password_entry_records_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pwd

    def _missing(uid: int) -> Any:
        raise KeyError(uid)

    monkeypatch.setattr(linger_keep, "_home_for_tests", None)
    monkeypatch.setattr(linger_keep, "effective_uid", lambda: 1001)
    monkeypatch.setattr(pwd, "getpwuid", _missing)

    assert linger_keep._write_record(linger_keep.TURNED_ON, "install") is False


@pytest.mark.parametrize(
    "text, system",
    [
        (_SYSTEM, True),
        ("1:name=systemd:/system.slice/kirocrew.service\n0::/\n", True),
        ("0::/system.slice/other.service\n", False),
        ("0::/system.slice/kirocrew.service.d\n", False),
        (_SESSION, False),
        ("", False),
    ],
)
def test_the_installed_unit_is_read_from_the_cgroup_path(text: str, system: bool) -> None:
    assert linger_keep._run_by_installed_unit(text) is system
