"""The one remote-session answer, and the surfaces that act on it."""

from __future__ import annotations

import pytest

from kiro_crew import cli_doctor, platform_compat
from kiro_crew.auth.shape import InstallShape, detect_shape
from kiro_crew.dashboard import urls
from kiro_crew.doctor_checks import services


@pytest.fixture
def local(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """A local desktop: no SSH variables, no Session Manager ancestor."""
    for name in ("SSH_CONNECTION", "SSH_CLIENT", "KIRO_AUTH_INSTALL_SHAPE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(urls, "is_ssm_session", lambda: False)
    monkeypatch.setattr(cli_doctor, "machine_hostname", lambda: "ip-box-own-name")
    return monkeypatch


def _process_table(monkeypatch: pytest.MonkeyPatch, chain: dict[int, tuple[str, int]]) -> None:
    """Fake ``/proc``: pid -> (comm, parent pid); this process is pid 500."""
    monkeypatch.setattr(urls.os, "getpid", lambda: 500)
    monkeypatch.setattr(
        platform_compat, "linux_process_name", lambda pid: chain.get(pid, (None, 0))[0]
    )
    monkeypatch.setattr(platform_compat, "parent_pid", lambda pid: chain.get(pid, (None, None))[1])


def test_only_the_detector_reads_the_ssh_variables() -> None:
    """Every remote-session decision goes through ``dashboard.urls``' detector."""
    import pathlib
    import re

    src = pathlib.Path(urls.__file__).resolve().parents[2]
    spelling = re.compile(r"os\.environ\.get\(\s*[\"']SSH_(CONNECTION|CLIENT)[\"']\s*\)")
    hits = [
        f"{path.relative_to(src).as_posix()}:{n}"
        for path in sorted(src.rglob("*.py"))
        if "_vendor" not in path.parts
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if spelling.search(line)
    ]
    assert [hit.rsplit(":", 1)[0] for hit in hits] == ["kiro_crew/dashboard/urls.py"], hits


def test_the_walk_stops_at_pid_1_and_never_reads_its_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # init (pid 1) is never a Session Manager worker; the walk stops before it.
    _process_table(
        monkeypatch, {500: ("python3", 400), 400: ("bash", 1), 1: ("ssm-session-wor", 0)}
    )
    assert urls.is_ssm_session() is False


def test_the_ancestry_walk_runs_once_per_process(monkeypatch: pytest.MonkeyPatch) -> None:
    _process_table(monkeypatch, {500: ("python3", 200), 200: ("ssm-session-wor", 1)})
    reads: list[int] = []
    read_name = platform_compat.linux_process_name
    monkeypatch.setattr(
        platform_compat, "linux_process_name", lambda pid: reads.append(pid) or read_name(pid)
    )
    assert urls.is_ssm_session() is True
    first = len(reads)
    assert urls.is_ssm_session() is True
    assert len(reads) == first == 2


def test_a_session_manager_shell_gets_the_remote_login_shape(local: pytest.MonkeyPatch) -> None:
    assert detect_shape() is not InstallShape.REMOTE
    local.setattr(urls, "is_ssm_session", lambda: True)
    assert detect_shape() is InstallShape.REMOTE


def test_a_local_desktop_gets_no_remote_access_hint(
    local: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    services._doctor_remote_access_hint(9999)
    assert capsys.readouterr().out == ""


def test_a_session_manager_shell_gets_a_hint_with_both_ways_to_forward(
    local: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    local.setattr(urls, "is_ssm_session", lambda: True)
    services._doctor_remote_access_hint(9999)
    out = capsys.readouterr().out
    assert "ssh -NL 9999:localhost:9999 <the host you reach this box on>" in out
    assert "(this machine calls itself ip-box-own-name)" in out
    assert "AWS-StartPortForwardingSession (localPortNumber=9999, portNumber=9999)" in out
    assert "kirocrew token" in out


def test_ssh_to_a_public_address_names_that_address_not_the_box_name(
    local: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    local.setenv("SSH_CONNECTION", "10.0.0.1 50000 8.8.4.4 22")
    services._doctor_remote_access_hint(9999)
    out = capsys.readouterr().out
    assert "ssh -NL 9999:localhost:9999 8.8.4.4\n" in out
    assert "ip-box-own-name" not in out
    assert "Session Manager" not in out


def test_ssh_to_a_private_address_names_a_placeholder_with_the_box_name_beside_it(
    local: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    local.setenv("SSH_CONNECTION", "10.0.0.1 50000 10.0.0.2 22")
    services._doctor_remote_access_hint(9999)
    out = capsys.readouterr().out
    assert "ssh -NL 9999:localhost:9999 <the host you ssh to>\n" in out
    assert "(this machine calls itself ip-box-own-name)" in out
    assert "Session Manager" not in out


@pytest.mark.parametrize(
    ("connection", "session_manager"),
    [(None, True), ("10.0.0.1 50000 10.0.0.2 22", False)],
    ids=["session-manager", "ssh-private-address"],
)
def test_doctor_prints_the_same_tunnel_lines_as_the_dashboard_boot_line(
    local: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    connection: str | None,
    session_manager: bool,
) -> None:
    if connection is None:
        local.setattr(urls, "is_ssm_session", lambda: True)
    else:
        local.setenv("SSH_CONNECTION", connection)
    services._doctor_remote_access_hint(9999)
    printed = capsys.readouterr().out.splitlines()
    expected = urls.remote_tunnel_lines(
        9999, server=None, hostname="ip-box-own-name", session_manager=session_manager
    )
    assert printed[2 : 2 + len(expected)] == [f"     {line}" for line in expected]
