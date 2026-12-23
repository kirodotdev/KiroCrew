"""Whether the running kirocrew service is this gateway, from the service manager's answer.

A unit installed before the managed-service marker existed has no marker, so
the restart idle check reads the main pid of each running unit a service restart
reaches instead (``kiro_crew.service.gateway_identity``). Any of them that is not
this gateway refuses; nothing read at all is unknown.
"""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from kiro_crew import gateway_restart
from kiro_crew.pod import launchd as pod_launchd
from kiro_crew.service import common, gateway_identity, linux, macos

MINE = {4242, 4241}


@pytest.mark.parametrize(
    ("pids", "verdict"),
    [
        ([4242], "service"),
        ([4241], "service"),  # the launcher that exec-ed or spawned it
        ([999], "other"),
        ([4242, 999], "other"),  # the restart would also stop an unchecked gateway
        ([], "unknown"),
    ],
)
def test_the_verdict(pids, verdict):
    assert gateway_identity.judge(pids, MINE) == verdict


def _systemd(monkeypatch, answers: dict[bool, object], *, user_reachable: bool = True):
    monkeypatch.setattr(common, "current_platform", lambda: common.Platform.SYSTEMD)
    monkeypatch.setattr(
        linux, "_user_scope_unreachable_reason", lambda: None if user_reachable else "no bus"
    )
    monkeypatch.setattr(gateway_identity.os, "getpid", lambda: 4242)
    monkeypatch.setattr(gateway_identity.os, "getppid", lambda: 1)
    asked: list[bool] = []

    def _show(user):
        asked.append(user)
        answer = answers[user]
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(gateway_restart, "_systemd_show", _show)
    return asked


def _shown(pid: str, *, unit: str = "kirocrew.service", load: str = "loaded") -> dict:
    return {"Id": [unit], "LoadState": [load], "MainPID": [pid]}


def test_a_system_unit_whose_main_pid_is_this_gateway_is_the_service(monkeypatch):
    _systemd(monkeypatch, {False: _shown("4242"), True: _shown("0", load="not-found")})
    assert gateway_identity.service_identity() == "service"


def test_a_unit_running_another_process_is_other(monkeypatch):
    _systemd(monkeypatch, {False: _shown("999"), True: _shown("0", load="not-found")})
    assert gateway_identity.service_identity() == "other"


def test_another_running_scope_makes_a_match_other(monkeypatch):
    """The service restart restarts both scopes; one of them is not this gateway."""
    _systemd(monkeypatch, {False: _shown("999"), True: _shown("4242")})
    assert gateway_identity.service_identity() == "other"


def test_an_unreachable_user_scope_is_skipped_as_the_restart_skips_it(monkeypatch):
    """Another gateway answering beside a busy system unit is still caught."""
    asked = _systemd(monkeypatch, {False: _shown("999")}, user_reachable=False)
    assert gateway_identity.service_identity() == "other"
    assert asked == [False]


def test_an_alias_is_not_the_service(monkeypatch):
    """``show kirocrew.service`` on an alias answers for another unit, which restart never selects."""
    _systemd(
        monkeypatch,
        {False: _shown("4242", unit="other-app.service"), True: _shown("999")},
    )
    assert gateway_identity.service_identity() == "other"


def test_an_alias_alone_is_unknown(monkeypatch):
    _systemd(
        monkeypatch,
        {False: _shown("4242", unit="other-app.service"), True: _shown("0", load="not-found")},
    )
    assert gateway_identity.service_identity() == "unknown"


def test_no_trusted_systemctl_is_unknown(monkeypatch):
    _systemd(
        monkeypatch,
        {False: gateway_restart._Inconclusive("no systemctl"), True: _shown("999")},
    )
    assert gateway_identity.service_identity() == "unknown"


def test_a_timed_out_scope_adds_nothing(monkeypatch):
    _systemd(
        monkeypatch,
        {False: subprocess.TimeoutExpired(["systemctl"], 3.0), True: _shown("0", load="not-found")},
    )
    assert gateway_identity.service_identity() == "unknown"


@pytest.mark.parametrize(
    "failure", [subprocess.TimeoutExpired(["systemctl"], 3.0), OSError("gone")]
)
def test_a_later_scope_failure_keeps_the_mismatch_already_read(monkeypatch, failure):
    """A busy system unit's other pid still refuses when the user scope then fails."""
    _systemd(monkeypatch, {False: _shown("999"), True: failure})
    assert gateway_identity.service_identity() == "other"


def test_an_earlier_scope_failure_still_reads_the_next_scope(monkeypatch):
    _systemd(
        monkeypatch,
        {False: subprocess.TimeoutExpired(["systemctl"], 3.0), True: _shown("999")},
    )
    assert gateway_identity.service_identity() == "other"


def test_the_shared_reader_asks_for_the_canonical_id():
    """One ``systemctl show`` reader for this unit, and it reads the alias guard's ``Id``."""
    import inspect

    assert '"Id"' in inspect.getsource(gateway_restart._systemd_show)


def _launchd(monkeypatch, answers: dict[str, SimpleNamespace], tmp_path):
    plist = tmp_path / "agent.plist"
    plist.write_text("<plist/>", encoding="utf-8")
    monkeypatch.setattr(common, "current_platform", lambda: common.Platform.LAUNCHD)
    monkeypatch.setattr(macos, "PLIST_PATH", plist)
    monkeypatch.setattr(macos, "_legacy_domains", lambda: ("gui/501", "user/501"))
    monkeypatch.setattr(
        gateway_identity.platform_compat, "trusted_system_bin", lambda name: f"/bin/{name}"
    )
    argvs: list[list[str]] = []

    def _run(argv, **_kwargs):
        argvs.append(list(argv))
        answer = answers[argv[2].split("/")[0]]
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(gateway_identity.subprocess, "run", _run)
    monkeypatch.setattr(pod_launchd, "_service_absent", lambda res: res.returncode == 113)
    monkeypatch.setattr(macos, "_domain_unavailable", lambda res: res.returncode == 125)
    monkeypatch.setattr(gateway_identity.os, "getpid", lambda: 4242)
    monkeypatch.setattr(gateway_identity.os, "getppid", lambda: 1)
    return argvs


def _printed(pid: str | None, rc: int = 0) -> SimpleNamespace:
    body = "state = running\n" + (f"\tpid = {pid}\n" if pid is not None else "")
    return SimpleNamespace(returncode=rc, stdout=body)


def test_a_launchd_agent_whose_pid_is_this_gateway_is_the_service(monkeypatch, tmp_path):
    _launchd(monkeypatch, {"gui": _printed("4242"), "user": _printed(None, 113)}, tmp_path)
    assert gateway_identity.service_identity() == "service"


def test_a_launchd_agent_running_another_process_is_other(monkeypatch, tmp_path):
    _launchd(monkeypatch, {"gui": _printed("999"), "user": _printed(None, 113)}, tmp_path)
    assert gateway_identity.service_identity() == "other"


def test_only_the_domain_the_restart_kickstarts_counts(monkeypatch, tmp_path):
    """Jobs in both domains: ``macos.restart()`` kickstarts gui/<uid> only, so user/<uid> is not read."""
    _launchd(monkeypatch, {"gui": _printed("4242"), "user": _printed("999")}, tmp_path)
    assert gateway_identity.service_identity() == "service"


def test_a_missing_first_domain_falls_through_to_the_next(monkeypatch, tmp_path):
    _launchd(monkeypatch, {"gui": _printed(None, 125), "user": _printed("999")}, tmp_path)
    assert gateway_identity.service_identity() == "other"


def test_an_absent_first_domain_falls_through_to_the_next(monkeypatch, tmp_path):
    """113 (no such job) in gui/<uid> moves on to user/<uid>, as ``macos.restart()`` does."""
    _launchd(monkeypatch, {"gui": _printed(None, 113), "user": _printed("999")}, tmp_path)
    assert gateway_identity.service_identity() == "other"


def test_a_launchd_print_that_fails_reads_nothing(monkeypatch, tmp_path):
    """``restart()`` stops at that domain too, so the next one is not judged."""
    _launchd(monkeypatch, {"gui": _printed(None, 5), "user": _printed("999")}, tmp_path)
    assert gateway_identity.service_identity() == "unknown"


def test_a_launchd_domain_that_times_out_reads_nothing(monkeypatch, tmp_path):
    _launchd(
        monkeypatch,
        {"gui": subprocess.TimeoutExpired(["launchctl"], 3.0), "user": _printed("999")},
        tmp_path,
    )
    assert gateway_identity.service_identity() == "unknown"


def test_launchctl_runs_from_its_trusted_absolute_path(monkeypatch, tmp_path):
    """The gateway's PATH can lead with an agent-writable directory; a bare name is never run."""
    argvs = _launchd(monkeypatch, {"gui": _printed("4242")}, tmp_path)
    assert gateway_identity.service_identity() == "service"
    assert argvs == [["/bin/launchctl", "print", f"gui/501/{macos.LAUNCHD_LABEL}"]]


def test_no_trusted_launchctl_is_unknown_and_runs_nothing(monkeypatch, tmp_path):
    argvs = _launchd(monkeypatch, {"gui": _printed("999")}, tmp_path)
    monkeypatch.setattr(gateway_identity.platform_compat, "trusted_system_bin", lambda name: None)
    assert gateway_identity.service_identity() == "unknown"
    assert argvs == []


def test_a_platform_without_a_service_manager_is_unknown(monkeypatch):
    monkeypatch.setattr(common, "current_platform", lambda: common.Platform.UNSUPPORTED)
    assert gateway_identity.service_identity() == "unknown"


def _selected(monkeypatch, tmp_path, states, shows=None, *, booted=True, sudo=False, files=()):
    """systemd as ``linux.stop()`` sees it: one ``_UnitState`` per scope, ``show`` for MainPID."""
    from kiro_crew.service import linux_systemctl

    monkeypatch.setattr(common, "current_platform", lambda: common.Platform.SYSTEMD)
    booted_dir = tmp_path / "run-systemd-system"
    if booted:
        booted_dir.mkdir()
    monkeypatch.setattr(linux, "_SYSTEMD_BOOTED_DIR", booted_dir)
    monkeypatch.setattr(linux, "_user_scope_unreachable_reason", lambda: "sudo" if sudo else None)
    unit_files = {name: tmp_path / f"{name}.service" for name in ("system", "user")}
    for name in files:
        unit_files[name].write_text("[Unit]\n", encoding="utf-8")
    monkeypatch.setattr(linux, "UNIT_PATH", unit_files["system"])
    monkeypatch.setattr(linux, "user_unit_file_path", lambda: unit_files["user"])

    def _state(*, user):
        scope = "user" if user else "system"
        load, active = states[scope]
        return linux_systemctl._UnitState(scope, load, active=active, unit_id="kirocrew.service")

    monkeypatch.setattr(linux, "_unit_state", _state)
    monkeypatch.setattr(gateway_restart, "_systemd_show", lambda user: (shows or {})[user])


_NONE = ("not-found", "inactive")
_GONE = (None, "")  # the scope did not answer


class TestServiceMainPids:
    """The strict reader ``kirocrew stop`` / ``restart`` use in a shell naming a gateway."""

    def test_the_main_pid_of_each_selected_unit(self, monkeypatch, tmp_path):
        _selected(
            monkeypatch,
            tmp_path,
            {"system": ("loaded", "active"), "user": ("loaded", "active")},
            {False: _shown("999"), True: _shown("4242")},
        )
        assert gateway_identity.service_main_pids() == [999, 4242]

    def test_no_running_unit_is_empty(self, monkeypatch, tmp_path):
        _selected(monkeypatch, tmp_path, {"system": ("loaded", "inactive"), "user": _NONE})
        assert gateway_identity.service_main_pids() == []

    def test_a_masked_unit_that_still_runs_is_selected(self, monkeypatch, tmp_path):
        """``linux.stop()`` selects it by its active state, whatever the load state."""
        _selected(
            monkeypatch,
            tmp_path,
            {"system": ("masked", "active"), "user": _NONE},
            {False: _shown("999", load="masked")},
        )
        assert gateway_identity.service_main_pids() == [999]

    def test_a_selected_unit_with_no_main_pid_is_none(self, monkeypatch, tmp_path):
        """``activating (auto-restart)``: no pid now, and a restart still selects it."""
        _selected(
            monkeypatch,
            tmp_path,
            {"system": ("loaded", "activating"), "user": _NONE},
            {False: _shown("0")},
        )
        assert gateway_identity.service_main_pids() is None

    def test_a_host_systemd_did_not_boot_is_empty(self, monkeypatch, tmp_path):
        """A container with ``systemctl`` installed but no manager runs no unit."""
        _selected(monkeypatch, tmp_path, {"system": _GONE, "user": _GONE}, booted=False)
        assert gateway_identity.service_main_pids() == []

    def test_an_unanswered_scope_with_no_unit_file_adds_nothing(self, monkeypatch, tmp_path):
        _selected(monkeypatch, tmp_path, {"system": _NONE, "user": _GONE})
        assert gateway_identity.service_main_pids() == []

    @pytest.mark.parametrize("scope", ["system", "user"])
    def test_an_unanswered_scope_with_a_unit_file_is_none(self, monkeypatch, tmp_path, scope):
        states = {"system": _NONE, "user": _NONE, scope: _GONE}
        _selected(monkeypatch, tmp_path, states, files=(scope,))
        assert gateway_identity.service_main_pids() is None

    def test_a_sudo_shell_that_cannot_see_the_user_scope_is_none(self, monkeypatch, tmp_path):
        _selected(monkeypatch, tmp_path, {"system": _NONE, "user": _GONE}, sudo=True)
        assert gateway_identity.service_main_pids() is None

    def test_no_trusted_systemctl_for_the_pid_is_none(self, monkeypatch, tmp_path):
        _selected(monkeypatch, tmp_path, {"system": ("loaded", "active"), "user": _NONE})

        def _no_systemctl(user):
            raise gateway_restart._Inconclusive("no systemctl")

        monkeypatch.setattr(gateway_restart, "_systemd_show", _no_systemctl)
        assert gateway_identity.service_main_pids() is None

    def test_a_systemctl_that_fails_to_run_is_none(self, monkeypatch, tmp_path):
        _selected(monkeypatch, tmp_path, {"system": _NONE, "user": _NONE})

        def _fails(*, user):
            raise OSError("gone")

        monkeypatch.setattr(linux, "_unit_state", _fails)
        assert gateway_identity.service_main_pids() is None

    def test_a_launchd_agent(self, monkeypatch, tmp_path):
        _launchd(monkeypatch, {"gui": _printed("999"), "user": _printed(None, 113)}, tmp_path)
        assert gateway_identity.service_main_pids() == [999]

    def test_no_launchd_job_loaded_is_empty(self, monkeypatch, tmp_path):
        _launchd(monkeypatch, {"gui": _printed(None, 113), "user": _printed(None, 113)}, tmp_path)
        assert gateway_identity.service_main_pids() == []

    @pytest.mark.parametrize("answer", [_printed(None), _printed(None, 5)])
    def test_a_launchd_job_with_no_pid_or_a_failed_print_is_none(
        self, monkeypatch, tmp_path, answer
    ):
        _launchd(monkeypatch, {"gui": answer}, tmp_path)
        assert gateway_identity.service_main_pids() is None

    def test_no_trusted_launchctl_is_none(self, monkeypatch, tmp_path):
        _launchd(monkeypatch, {"gui": _printed("999")}, tmp_path)
        monkeypatch.setattr(gateway_identity.platform_compat, "trusted_system_bin", lambda n: None)
        assert gateway_identity.service_main_pids() is None

    def test_a_platform_without_a_service_manager_is_empty(self, monkeypatch):
        monkeypatch.setattr(common, "current_platform", lambda: common.Platform.UNSUPPORTED)
        assert gateway_identity.service_main_pids() == []
