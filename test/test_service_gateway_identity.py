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


@pytest.fixture(autouse=True)
def _no_pid_is_the_toolbox_launcher(_floor_monkeypatch):
    """The pids here are made up, so the host's own processes must not be read."""
    compat = gateway_identity.platform_compat
    _floor_monkeypatch.setattr(compat, "process_executable_path", lambda _pid: "/bin/sh")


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


def test_a_unit_whose_wrapper_stays_the_parent_is_the_service(monkeypatch):
    """Whatever the wrapper is: only Make live is stricter (``is_this_gateway``), as one
    wrapper can start two gateways."""
    wrapper = _shown("4241") | {"ActiveState": ["active"]}
    _systemd(monkeypatch, {False: wrapper, True: {}})
    monkeypatch.setattr(gateway_identity.os, "getppid", lambda: 4241)
    assert gateway_identity.service_identity() == "service"
    assert gateway_identity.restart_hits_another_gateway() is True


@pytest.mark.parametrize(
    ("system", "hits_other"),
    [
        (_shown("4242") | {"ActiveState": ["active"]}, False),
        (_shown("4242", load="masked") | {"ActiveState": ["active"]}, False),
        (_shown("999") | {"ActiveState": ["active"]}, True),
        (_shown("0") | {"ActiveState": ["active"]}, True),  # a forking unit, main pid unknown
        (_shown("0", load="not-found") | {"ActiveState": ["activating"]}, True),
        (_shown("0") | {"ActiveState": ["inactive"]}, False),
        (_shown("999", unit="other-app.service") | {"ActiveState": ["active"]}, False),
        (subprocess.TimeoutExpired(["systemctl"], 3.0), True),
        (gateway_restart._Inconclusive("no systemctl"), True),
    ],
)
def test_a_selected_unit_not_shown_to_be_this_gateway_is_anothers(monkeypatch, system, hits_other):
    """``kirocrew restart`` selects a unit by its state, whatever its main pid says."""
    absent = _shown("0", load="not-found") | {"ActiveState": ["inactive"]}
    _systemd(monkeypatch, {False: system, True: absent})
    assert gateway_identity.restart_hits_another_gateway() is hits_other


@pytest.mark.parametrize(
    ("system_state", "sudo_shell", "managers", "hits_other"),
    [
        ("inactive", False, {"system", "7/systemd"}, True),
        ("active", False, {"system", "7/systemd"}, True),  # ours, but the restart does both
        ("active", True, {"system"}, True),  # root cannot see the owner's user scope
        ("active", False, {"system"}, False),  # no user manager runs, so no user unit
        (None, False, {"system"}, True),
        (None, False, set(), False),  # a container without systemd
    ],
)
def test_an_unreachable_scope_may_hold_another_gateway(
    monkeypatch, tmp_path, system_state, sudo_shell, managers, hits_other
):
    """A failed ``systemctl show`` prints no property: it does not say "no unit"."""
    for name in managers:
        (tmp_path / name).mkdir(parents=True)
    system = _shown("4242") | {"ActiveState": [system_state]} if system_state else {}
    _systemd(monkeypatch, {False: system, True: {}}, user_reachable=not sudo_shell)
    monkeypatch.setattr(linux, "_SYSTEMD_BOOTED_DIR", tmp_path / "system")
    monkeypatch.setattr(gateway_identity, "_USER_RUNTIME_ROOT", tmp_path)
    monkeypatch.setattr(gateway_identity.platform_compat, "effective_uid", lambda: 7)
    assert gateway_identity.restart_hits_another_gateway() is hits_other
    assert gateway_identity.service_identity() == ("service" if system_state else "unknown")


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


@pytest.mark.parametrize(
    ("gui", "hits_other"),
    [
        (_printed("4242"), False),
        (_printed(None), True),  # loaded, no process: the restart still kickstarts it
        (_printed(None, 5), True),
        (subprocess.TimeoutExpired(["launchctl"], 3.0), True),
        (_printed(None, 113), False),
    ],
)
def test_an_agent_not_shown_to_be_this_gateway_is_anothers(monkeypatch, tmp_path, gui, hits_other):
    _launchd(monkeypatch, {"gui": gui, "user": _printed(None, 113)}, tmp_path)
    assert gateway_identity.restart_hits_another_gateway() is hits_other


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


@pytest.mark.parametrize(
    ("unit_pids", "ppid", "proven"),
    [
        ([4242], 1, True),  # the unit runs this pid
        ([4241], 4241, True),  # the unit runs its launcher
        ([999], 1, False),  # the unit runs another process: another data home
        ([], 1, False),  # nothing read proves nothing
    ],
)
def test_service_runs_pid(monkeypatch, unit_pids, ppid, proven):
    monkeypatch.setattr(common, "current_platform", lambda: common.Platform.SYSTEMD)
    monkeypatch.setattr(gateway_identity, "_systemd_main_pids", lambda selected: unit_pids)
    monkeypatch.setattr(gateway_identity.platform_compat, "get_ppid", lambda pid: ppid)
    assert gateway_identity.service_runs_pid(4242) is proven


@pytest.mark.parametrize(
    ("gui", "user", "proven"),
    [
        # SSH install, then a desktop login: a pid-less gui copy beside the gateway.
        (_printed(None), _printed("4242"), True),
        (_printed(None), _printed("999"), False),
        (_printed("4242"), _printed("999"), False),  # disable stops both domains
        (_printed(None, 125), _printed("4242"), True),
        (_printed(None, 5), _printed("4242"), False),  # an unreadable domain fails closed
    ],
)
def test_the_disable_proof_reads_every_launchd_domain(monkeypatch, tmp_path, gui, user, proven):
    _launchd(monkeypatch, {"gui": gui, "user": user}, tmp_path)
    monkeypatch.setattr(gateway_identity.platform_compat, "get_ppid", lambda pid: 1)
    assert gateway_identity.service_runs_pid(4242) is proven
