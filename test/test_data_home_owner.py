"""A data home another account owns: refused root runs, found leftovers, the explanation."""

from __future__ import annotations

import faulthandler
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import data_home_owner
from kiro_crew.platform_compat import IS_POSIX

pytestmark = pytest.mark.skipif(not IS_POSIX, reason="ownership by uid is POSIX only")


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "crew"
    (home / "members").mkdir(parents=True)
    (home / "config.json").write_text("{}", encoding="utf-8")
    return home


def _found(tmp_path: Path, owner: str = "root") -> data_home_owner.DataHomeAccess:
    return data_home_owner.DataHomeAccess(
        home=str(tmp_path), foreign=(str(tmp_path / "config.json"),), owner=owner
    )


def test_a_home_this_account_owns_is_ok(tmp_path):
    access = data_home_owner.check_data_home(_home(tmp_path))
    assert access.ok
    assert access.foreign == ()
    assert access.owner == ""
    assert access.explain() == ""


def test_missing_entries_are_not_reported(tmp_path):
    home = tmp_path / "crew"
    home.mkdir()
    assert data_home_owner.check_data_home(home).ok


def test_files_another_account_owns_are_reported_with_their_owner(tmp_path, monkeypatch):
    home = _home(tmp_path).resolve()
    real = os.geteuid()
    # Seen from another account, every existing entry belongs to someone else.
    monkeypatch.setattr(data_home_owner.os, "geteuid", lambda: real + 1)
    access = data_home_owner.check_data_home(home)
    assert not access.ok
    assert access.foreign == (str(home), str(home / "config.json"), str(home / "members"))
    assert access.owner == data_home_owner._account_name(real)
    assert access.to_json() == {
        "ok": False,
        "home": str(home),
        "foreign": list(access.foreign),
        "owner": access.owner,
        "read_only_disk": False,
        "help_url": data_home_owner.HELP_URL,
    }


def test_the_explanation_names_folder_owner_cause_and_docs_but_no_command(tmp_path):
    text = _found(tmp_path).explain()
    assert f"Some Kiro Crew files in {tmp_path} belong to root" in text
    assert str(tmp_path / "config.json") in text
    assert "probably started as root once" in text and "Stop running it as root" in text
    assert text.endswith(data_home_owner.HELP_URL)
    # Kiro Crew offers no line that changes owners as root.
    assert "chown" not in text and "sudo " not in text


def test_the_docs_section_the_explanation_links_exists():
    doc = Path(data_home_owner.__file__).parent / "docs" / "troubleshooting.md"
    anchor = data_home_owner.HELP_URL.rsplit("#", 1)[1]
    headings = [
        line.lstrip("#").strip().lower().replace(" ", "-")
        for line in doc.read_text(encoding="utf-8").splitlines()
        if line.startswith("#")
    ]
    assert anchor in headings


def test_files_this_account_owns_but_cannot_use_have_no_other_owner(tmp_path, monkeypatch):
    home = _home(tmp_path).resolve()
    monkeypatch.setattr(
        data_home_owner.os, "access", lambda path, mode: Path(path).name != "config.json"
    )
    access = data_home_owner.check_data_home(home)
    assert access.foreign == (str(home / "config.json"),)
    assert access.owner == ""
    assert "can't be used by this account" in access.explain()


def test_a_read_only_disk_is_said_and_no_owner_is_blamed(tmp_path, monkeypatch):
    home = _home(tmp_path).resolve()
    monkeypatch.setattr(data_home_owner.os, "access", lambda path, mode: not mode & os.W_OK)
    assert not data_home_owner.check_data_home(home).read_only_disk
    monkeypatch.setattr(data_home_owner, "on_read_only_disk", lambda path: path == home)
    access = data_home_owner.check_data_home(home)
    assert not access.ok
    assert access.to_json()["read_only_disk"] is True
    assert access.explain() == (
        f"The disk that holds {home} is read-only, so Kiro Crew can't save anything. "
        "Make the disk writable again."
    )
    # Another account's files stay that, on any disk.
    real = os.geteuid()
    monkeypatch.setattr(data_home_owner.os, "geteuid", lambda: real + 1)
    foreign = data_home_owner.check_data_home(home)
    assert foreign.owner and not foreign.read_only_disk


def test_only_a_read_only_mount_is_a_read_only_disk(tmp_path, monkeypatch):
    assert not data_home_owner.on_read_only_disk(tmp_path / "missing")
    for flag, expected in ((os.ST_RDONLY, True), (0, False)):
        monkeypatch.setattr(
            data_home_owner.os, "statvfs", lambda path, f=flag: SimpleNamespace(f_flag=f)
        )
        assert data_home_owner.on_read_only_disk(tmp_path) is expected


def test_a_linked_home_is_checked_and_reported_at_its_real_folder(tmp_path):
    real = _home(tmp_path).resolve()
    link = tmp_path / "linked"
    link.symlink_to(real)
    access = data_home_owner.check_data_home(link)
    assert access.ok
    assert access.home == str(real)


def test_a_symlinked_config_is_not_reported_or_followed(tmp_path, monkeypatch):
    home = _home(tmp_path)
    (home / "config.json").unlink()
    (home / "config.json").symlink_to(tmp_path / "elsewhere.json")
    (tmp_path / "elsewhere.json").write_text("{}", encoding="utf-8")
    real = os.geteuid()
    monkeypatch.setattr(data_home_owner.os, "geteuid", lambda: real + 1)
    foreign = data_home_owner.check_data_home(home).foreign
    assert str(home.resolve() / "config.json") not in foreign


def test_a_read_only_config_this_account_owns_is_usable(tmp_path):
    home = _home(tmp_path)
    (home / "config.json").chmod(0o400)
    assert data_home_owner.check_data_home(home).ok


@pytest.mark.skipif(IS_POSIX and os.geteuid() == 0, reason="needs a home root does not own")
def test_root_aimed_at_a_persons_home_is_refused(tmp_path, monkeypatch):
    home = tmp_path / "not-yet" / "crew"
    monkeypatch.setattr(data_home_owner.os, "geteuid", lambda: 0)
    refusal = data_home_owner.root_run_refusal(home, "gateway", ["gateway", "--port", "auto"])
    assert "running as root" in refusal
    assert str(home) in refusal
    assert refusal.endswith("Run it without sudo: kirocrew gateway --port auto")


def test_a_normal_account_is_never_refused(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("this host runs the suite as root")
    assert data_home_owner.root_run_refusal(_home(tmp_path), "gateway", ["gateway"]) == ""


def test_root_in_roots_own_home_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(data_home_owner.os, "geteuid", lambda: 0)
    # The closest existing folder is root's. Its owner is stated here, not read off
    # the host's "/", which a user namespace shows as the overflow uid 65534.
    roots_folder = tmp_path / "roots-own"
    roots_folder.mkdir()
    home = roots_folder / "kirocrew-test-absent" / "crew"
    real_stat = Path.stat

    def _stat_owned_by_root(self, *args, **kwargs):
        info = real_stat(self, *args, **kwargs)
        if self == roots_folder:
            fields = list(info)
            fields[4] = 0  # st_uid
            return os.stat_result(tuple(fields))
        return info

    monkeypatch.setattr(Path, "stat", _stat_owned_by_root)
    assert data_home_owner.root_run_refusal(home, "gateway", ["gateway"]) == ""


@pytest.mark.skipif(IS_POSIX and os.geteuid() == 0, reason="needs a home root does not own")
@pytest.mark.parametrize("command", sorted(data_home_owner.ROOT_ALLOWED_COMMANDS))
def test_the_documented_root_commands_are_left_alone(tmp_path, monkeypatch, command):
    monkeypatch.setattr(data_home_owner.os, "geteuid", lambda: 0)
    assert data_home_owner.root_run_refusal(_home(tmp_path), command, [command]) == ""


def _fresh_home(monkeypatch, tmp_path: Path) -> Path:
    """A throwaway ``HOME`` with no data home, caches kept on the real account."""
    real_home = Path.home()
    home = tmp_path / "fresh-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(real_home / ".cache"))
    monkeypatch.setenv("UV_CACHE_DIR", str(real_home / ".cache" / "uv"))
    monkeypatch.setenv("npm_config_cache", str(real_home / ".npm"))
    monkeypatch.delenv("KIROCREW_HOME", raising=False)
    monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
    from kiro_crew.config import paths

    paths._resolved_home = None
    paths._config_dir_memo = None
    paths._override_home_pin = None
    data_home_owner.set_data_home_create_skipped(False)
    return home


def _assert_home_untouched(home: Path) -> None:
    from kiro_crew.config.paths import (
        CONFIG_DIR_LEAF,
        KIRO_BASE_DIR_NAME,
        RECOVERY_BREADCRUMB_NAME,
    )

    assert not (home / KIRO_BASE_DIR_NAME).exists()
    assert not (home / KIRO_BASE_DIR_NAME / CONFIG_DIR_LEAF).exists()
    assert not (home / RECOVERY_BREADCRUMB_NAME).exists()


def _run_cli(monkeypatch, argv: list[str]) -> int:
    from kiro_crew import cli

    monkeypatch.setattr(sys, "argv", ["kirocrew", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def _stub_host_stop(monkeypatch) -> None:
    """Keep ``kirocrew stop`` off the host service manager and listener table."""
    from kiro_crew import cli_server_stop

    monkeypatch.setattr(cli_server_stop.service_controller, "stop_service", lambda: False)
    monkeypatch.setattr(cli_server_stop.service_controller, "service_alias_holder", lambda: None)
    monkeypatch.setattr(
        cli_server_stop.platform_compat, "listening_pid_tool_available", lambda: True
    )
    monkeypatch.setattr(cli_server_stop.platform_compat, "find_listening_pids", lambda port: [])
    monkeypatch.setattr(
        cli_server_stop.platform_compat,
        "_linux_loopback_listener_inodes",
        lambda *args, **kwargs: set(),
    )


@pytest.mark.skipif(IS_POSIX and os.geteuid() == 0, reason="needs a home root does not own")
@pytest.mark.parametrize("argv", [["stop"], ["service", "status"]], ids=["stop", "service-status"])
def test_root_stop_and_service_leave_a_missing_data_home_absent(
    monkeypatch, tmp_path, capsys, argv
):
    home = _fresh_home(monkeypatch, tmp_path)
    monkeypatch.setenv("KIROCREW_PORT", "59991")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(data_home_owner.os, "geteuid", lambda: 0)
    if argv[0] == "stop":
        _stub_host_stop(monkeypatch)
    else:
        from kiro_crew.service import controller as service_controller

        monkeypatch.setattr(service_controller, "service_status", lambda: 1)
    # The suite redirects SEL to a session tmp dir. Point it back at the data
    # home so a trust-root create would show up under this throwaway HOME.
    from kiro_crew import sel as sel_mod
    from kiro_crew.config.paths import peek_data_home

    monkeypatch.setattr(sel_mod, "_default_dir", peek_data_home)
    monkeypatch.setattr(sel_mod.SecurityEventLog, "_instance", None)
    _run_cli(monkeypatch, argv)
    _assert_home_untouched(home)
    assert "running as root" not in capsys.readouterr().err


@pytest.mark.skipif(IS_POSIX and os.geteuid() == 0, reason="needs a home root does not own")
def test_root_gateway_still_refuses_before_creating_the_data_home(monkeypatch, tmp_path, capsys):
    home = _fresh_home(monkeypatch, tmp_path)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(data_home_owner.os, "geteuid", lambda: 0)
    assert _run_cli(monkeypatch, ["gateway"]) == 1
    err = capsys.readouterr().err
    assert "running as root" in err
    assert "Run it without sudo: kirocrew gateway" in err
    _assert_home_untouched(home)


def test_root_service_keeps_writes_blocked_after_the_home_appears(tmp_path, monkeypatch):
    home = tmp_path / "crew"
    data_home_owner.set_data_home_create_skipped(False)
    monkeypatch.setattr(data_home_owner, "_skipped_data_home", None)
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "peek_data_home", lambda: home)
    data_home_owner.set_data_home_create_skipped(True)
    try:
        home.mkdir()
        assert data_home_owner.missing_data_home_blocks_mkdir(home / "trust")
    finally:
        data_home_owner.set_data_home_create_skipped(False)


def test_console_logging_honours_verbose_without_a_file_log(monkeypatch):
    import logging

    from kiro_crew.cli_logging import _setup_cli_console_logging

    logger = logging.getLogger("kiro_crew")
    previous = logger.level
    monkeypatch.setattr(logging.root, "handlers", [])
    try:
        _setup_cli_console_logging(1)
        assert logger.level == logging.INFO
    finally:
        logger.setLevel(previous)


def test_non_root_project_detection_still_runs_for_stop(monkeypatch, tmp_path):
    if not IS_POSIX or os.geteuid() == 0:
        pytest.skip("this host runs the suite as root")
    _fresh_home(monkeypatch, tmp_path)
    monkeypatch.setenv("KIROCREW_PORT", "59991")
    _stub_host_stop(monkeypatch)
    seen: list[bool] = []

    def detect():
        seen.append(True)
        return None

    from kiro_crew import cli

    monkeypatch.setattr(cli, "_detect_project_dir", detect)
    _run_cli(monkeypatch, ["stop"])
    assert seen == [True]


@pytest.mark.parametrize("argv", [["status"], []], ids=["subcommand", "bare"])
def test_the_cli_refuses_before_it_touches_the_data_home(monkeypatch, capsys, argv):
    from kiro_crew import cli

    def touched():
        raise AssertionError("the data home was resolved before the refusal")

    from kiro_crew.platform import tree_liveness

    monkeypatch.setattr(cli, "ensure_data_home", touched)
    # Project detection's saved-path lookup creates the data home.
    monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
    monkeypatch.setattr(cli, "_detect_project_dir", touched)
    # The first step after the refusal for a non-gateway command.
    monkeypatch.setattr(tree_liveness, "hold_running_tree_lock", touched)
    monkeypatch.setattr(
        data_home_owner, "root_run_refusal", lambda home, command, argv: f"refused: {command}"
    )
    monkeypatch.setattr(sys, "argv", ["kirocrew", *argv])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    assert f"refused: {argv[0] if argv else None}" in capsys.readouterr().err


def test_the_gateway_warning_is_the_explanation(monkeypatch, caplog, tmp_path):
    found = _found(tmp_path)
    monkeypatch.setattr(data_home_owner, "check_data_home", lambda home: found)
    with caplog.at_level("WARNING", logger=data_home_owner.__name__):
        data_home_owner.warn_if_data_home_not_owned(tmp_path)
    assert found.explain() in caplog.text


def test_the_gateway_is_quiet_when_this_account_owns_the_home(caplog, tmp_path):
    with caplog.at_level("WARNING", logger=data_home_owner.__name__):
        data_home_owner.warn_if_data_home_not_owned(tmp_path)
    assert [r for r in caplog.records if r.name == data_home_owner.__name__] == []


def _start_gateway(monkeypatch, found: data_home_owner.DataHomeAccess) -> object:
    """Run ``kirocrew gateway`` with *found* as the ownership check; its exit code."""
    from kiro_crew import cli

    monkeypatch.setattr(data_home_owner, "check_data_home", lambda home: found)
    monkeypatch.setattr(cli.sys, "argv", ["kirocrew", "gateway"])
    monkeypatch.setattr(
        cli.platform_compat, "limit_malloc_arenas", cli.platform_compat.MallocArenaCap
    )
    # The gateway path arms faulthandler on the real stderr descriptor.
    monkeypatch.setattr(faulthandler, "enable", lambda *a, **k: None)
    monkeypatch.setattr(cli.asyncio, "run", lambda *a, **k: pytest.fail("the gateway ran"))
    with pytest.raises(SystemExit) as excinfo:
        cli.main()
    return excinfo.value.code


def test_a_refused_gateway_lock_names_who_owns_the_files(monkeypatch, capsys, tmp_path):
    from unittest.mock import MagicMock

    from kiro_crew import cli
    from kiro_crew.gateway_lock import LockFileError

    lock = tmp_path / "gateway.lock"
    lock_cls = MagicMock()
    lock_cls.return_value.acquire.side_effect = LockFileError(
        tmp_path, f"could not open {lock}: Permission denied"
    )
    monkeypatch.setattr(cli, "GatewayLock", lock_cls)
    found = _found(tmp_path)
    assert _start_gateway(monkeypatch, found) == 1
    err = capsys.readouterr().err
    assert found.explain() in err
    assert err.index(f"could not open {lock}") < err.index(found.explain())


@pytest.mark.parametrize("owner", ["root", ""], ids=["another account", "this account"])
def test_a_home_that_cannot_hold_files_names_who_owns_it(monkeypatch, capsys, tmp_path, owner):
    from kiro_crew import cli

    monkeypatch.setattr(
        cli.platform_compat,
        "probe_file_persistence",
        lambda directory: f"cannot create files in {directory}: Permission denied",
    )
    monkeypatch.setattr(cli, "maybe_reexec", lambda argv: pytest.fail("reached maybe_reexec"))
    found = _found(tmp_path, owner)
    assert _start_gateway(monkeypatch, found) == 1
    err = capsys.readouterr().err
    if owner:
        assert found.explain() in err
        assert err.index("❌ Cannot persist state: ") < err.index(found.explain())
    else:
        # This account's own read-only home: the refusal line already names the cause.
        assert found.explain() not in err


def test_doctor_reports_the_files_owner_and_docs(monkeypatch, capsys, tmp_path):
    from kiro_crew.doctor_checks import install

    monkeypatch.setattr(data_home_owner, "check_data_home", lambda home: _found(tmp_path))
    issues: list[str] = []
    install._doctor_data_home_owner(issues)
    out = capsys.readouterr().out
    assert "some files belong to root" in out
    assert str(tmp_path / "config.json") in out
    assert "Stop running it as root" in out and data_home_owner.HELP_URL in out
    assert "chown" not in out
    assert issues == [f"data home files belong to root; see {data_home_owner.HELP_URL}"]


def _main_fail_row(tmp_path: Path, whose: str) -> str:
    """The owner row exactly as main prints it for ``_found(tmp_path)``."""
    return (
        f"  owner:       ❌ some files {whose}, so Kiro Crew can't read them:\n"
        f"               {tmp_path / 'config.json'}\n"
        "               Kiro Crew was probably started as root once (for example with sudo).\n"
        "               Stop running it as root, then give the files back to your account:\n"
        f"               {data_home_owner.HELP_URL}\n"
    )


_UNUSABLE = "can't be used by this account"


def _run_row(monkeypatch, capsys, tmp_path, owner: str, confined) -> tuple[str, list[str]]:
    from kiro_crew.doctor_checks import confinement, install

    monkeypatch.setattr(data_home_owner, "check_data_home", lambda home: _found(tmp_path, owner))
    monkeypatch.setattr(confinement, "_doctor_vantage_confined", confined)
    issues: list[str] = []
    install._doctor_data_home_owner(issues)
    return capsys.readouterr().out, issues


def test_doctor_in_a_confined_shell_skips_entries_this_account_owns(monkeypatch, capsys, tmp_path):
    from kiro_crew.doctor_checks import render

    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    out, issues = _run_row(monkeypatch, capsys, tmp_path, "", lambda: False)
    assert out == _main_fail_row(tmp_path, _UNUSABLE)
    assert issues == [f"data home files {_UNUSABLE}; see {data_home_owner.HELP_URL}"]

    out, issues = _run_row(monkeypatch, capsys, tmp_path, "", lambda: True)
    assert issues == []
    shown = render._safe_display(str(tmp_path / "config.json"))
    assert f"  owner:       ⏭  skipped — {shown} is not readable from this shell\n" in out
    assert "your own terminal" in out and "started as root" not in out


def test_doctor_in_a_confined_shell_fails_an_entry_whose_owner_cannot_be_read(
    monkeypatch, capsys, tmp_path
):
    flagged = tmp_path / "config.json"
    flagged.write_text("{}", encoding="utf-8")
    real_lstat = Path.lstat

    def _refused(self: Path) -> os.stat_result:
        if self == flagged:
            raise PermissionError(13, "Permission denied", str(self))
        return real_lstat(self)

    monkeypatch.setattr(Path, "lstat", _refused)
    out, issues = _run_row(monkeypatch, capsys, tmp_path, "", lambda: True)
    assert out == _main_fail_row(tmp_path, _UNUSABLE)
    assert issues == [f"data home files {_UNUSABLE}; see {data_home_owner.HELP_URL}"]


def test_doctor_fails_as_before_when_the_confinement_probe_raises(monkeypatch, capsys, tmp_path):
    def _broken() -> bool:
        raise RuntimeError("probe broke")

    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    out, issues = _run_row(monkeypatch, capsys, tmp_path, "", _broken)
    assert out == _main_fail_row(tmp_path, _UNUSABLE)
    assert len(issues) == 1


def test_doctor_fails_as_before_on_a_platform_without_uids(monkeypatch, capsys, tmp_path):
    from kiro_crew import platform_compat

    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(platform_compat, "effective_uid", lambda: None)
    out, issues = _run_row(monkeypatch, capsys, tmp_path, "", lambda: True)
    assert out == _main_fail_row(tmp_path, _UNUSABLE)
    assert len(issues) == 1


def test_doctor_in_a_confined_shell_still_fails_files_another_account_owns(
    monkeypatch, capsys, tmp_path
):
    from kiro_crew import platform_compat

    # The file exists and lstats, so the verdict comes from the uid comparison.
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(platform_compat, "effective_uid", lambda: os.geteuid() + 1)
    out, issues = _run_row(monkeypatch, capsys, tmp_path, "root", lambda: True)
    assert out == _main_fail_row(tmp_path, "belong to root")
    assert issues == [f"data home files belong to root; see {data_home_owner.HELP_URL}"]


def test_doctor_is_quiet_when_this_account_owns_the_home(monkeypatch, capsys, tmp_path):
    from kiro_crew.doctor_checks import install

    monkeypatch.setattr(
        data_home_owner, "check_data_home", lambda home: data_home_owner.DataHomeAccess(str(home))
    )
    issues: list[str] = []
    install._doctor_data_home_owner(issues)
    assert issues == []
    assert "✅" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_api_status_carries_the_data_home_check(monkeypatch, tmp_path):
    from test_handlers_system_meminfo_unavailable import _status_body

    from kiro_crew.dashboard import handlers_system

    found = _found(tmp_path)
    seen: list[Path] = []

    def check(home):
        seen.append(home)
        return found

    monkeypatch.setattr(handlers_system, "data_home", lambda: tmp_path)
    monkeypatch.setattr(data_home_owner, "check_data_home", check)
    body = await _status_body(monkeypatch, tmp_path, {"os": "Linux", "arch": "x86_64"})
    assert seen == [tmp_path]
    assert body["data_home_access"] == {
        "ok": False,
        "home": str(tmp_path),
        "foreign": [str(tmp_path / "config.json")],
        "owner": "root",
        "read_only_disk": False,
        "help_url": data_home_owner.HELP_URL,
    }
