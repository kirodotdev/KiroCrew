"""A ProxyCommand says its machine is stopped or why it failed: what Connect and Diagnose say."""

from __future__ import annotations

import asyncio
import os
import sys

import pytest

from kiro_crew.instances import diagnostics
from kiro_crew.instances.ssh_tunnel_manager import _SshTunnel
from kiro_crew.instances.ssh_tunnel_manager_child_text import _SSH_TRANSPORT_DROP_SIGNALS
from kiro_crew.managed_env import mint_and_attach
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_STOPPED = "the remote machine is stopped (start it, then Connect): "
_PROXY_LINE = "Error: machine is not running (status: STOPPED)"
# What ssh adds after the proxy's line, by OpenSSH age: the first two match a
# transport-drop signal, the last matches none.
_SSH_TAILS = (
    "ssh_exchange_identification: Connection closed by remote host\r\n",
    "kex_exchange_identification: Connection closed by remote host\r\n",
    "Connection closed by UNKNOWN port 65535\r\n",
)


def _tunnel(stderr: str) -> _SshTunnel:
    tunnel = _SshTunnel("crew-1", "host-alias", 1, 2)
    tunnel._stderr_buf = stderr
    return tunnel


@pytest.mark.parametrize(
    "ssh_tail", _SSH_TAILS, ids=("ssh_exchange", "kex_exchange", "closed_by_unknown")
)
@pytest.mark.parametrize("first_connect", [True, False])
def test_a_stopped_machine_names_the_next_step_and_not_ssh_host(ssh_tail, first_connect):
    error = _tunnel(f"{_PROXY_LINE}\n{ssh_tail}")._exit_error(255, first_connect=first_connect)

    assert error.startswith(_STOPPED)
    assert _PROXY_LINE in error
    assert "ssh_host" not in error
    assert "transport drop" not in error


def test_a_stopped_line_from_a_child_that_did_not_exit_255_is_not_reclassified():
    error = _tunnel(f"{_PROXY_LINE}\n{_SSH_TAILS[0]}")._exit_error(1, first_connect=True)

    assert error.startswith("ssh tunnel transport drop (")
    assert "ssh_host" in error


def test_another_machine_status_keeps_the_ssh_host_hint():
    stderr = f"Error: machine is not running (status: STARTING)\n{_SSH_TAILS[0]}"

    error = _tunnel(stderr)._exit_error(255, first_connect=True)

    assert error.startswith("ssh tunnel transport drop (")
    assert "ssh_host" in error


@pytest.mark.parametrize("signal", _SSH_TRANSPORT_DROP_SIGNALS)
def test_every_other_first_connect_drop_keeps_the_ssh_host_hint(signal):
    error = _tunnel(f"ssh: {signal}\n")._exit_error(255, first_connect=True)

    assert error.startswith("ssh tunnel transport drop (")
    assert "ssh_host" in error


def test_an_auth_failure_outranks_a_stopped_line():
    stderr = f"{_PROXY_LINE}\nhost-alias: Permission denied (publickey).\n"

    error = _tunnel(stderr)._exit_error(255, first_connect=True)

    assert error.startswith("ssh auth failed")


@pytest.mark.parametrize(
    "ssh_tail", _SSH_TAILS, ids=("ssh_exchange", "kex_exchange", "closed_by_unknown")
)
@pytest.mark.parametrize(
    "reason",
    [
        mint_and_attach.TEXT_STOPPED,
        mint_and_attach.TEXT_SIGN_IN,
        # What the proxy says for the dashboard route's 404: it holds ": not found".
        "StartSshSession failed (HTTP 404: not found)",
    ],
)
def test_the_managed_environment_proxy_line_shows_without_the_ssh_host_hint(
    capsys, reason, ssh_tail
):
    with pytest.raises(SystemExit) as exited:
        mint_and_attach._fail(reason)
    proxy_line = capsys.readouterr().err

    error = _tunnel(proxy_line + ssh_tail)._exit_error(exited.value.code, first_connect=True)

    assert error.startswith(f"ssh exited 255: {proxy_line.strip()}")
    assert "ssh_host" not in error
    assert "transport drop" not in error


def _ssh_stand_in(monkeypatch: pytest.MonkeyPatch, stderr: str, status: int) -> None:
    """Diagnose's one-shot ssh is a real child that writes *stderr* and exits *status*."""
    argv = [sys.executable, "-c", f"import sys; sys.stderr.write({stderr!r}); sys.exit({status})"]
    monkeypatch.setattr(diagnostics, "ssh_spawn_argv_env", lambda _argv: (argv, dict(os.environ)))
    monkeypatch.setattr(diagnostics, "refused_plugin_message", lambda: "")
    monkeypatch.setattr(diagnostics, "left_off_plugin_message", lambda: "")


def _ssh_fake(monkeypatch: pytest.MonkeyPatch, stderr: str, status: int) -> None:
    """The same ssh as :func:`_ssh_stand_in`, already exited, so no child starts."""

    class _Exited:
        returncode = status

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"", stderr.encode()

    async def _spawn(*_args, **_kwargs) -> _Exited:
        return _Exited()

    _ssh_stand_in(monkeypatch, stderr, status)
    monkeypatch.setattr(diagnostics, "spawn_one_shot_ssh", _spawn)


def _diagnose() -> diagnostics.DiagnosisResult:
    return asyncio.run(
        diagnostics.diagnose_instance(
            "host-alias", 7777, 7778, connect_timeout_secs=FALLBACK_TIMEOUT_SECS
        )
    )


def test_diagnose_says_a_stopped_machine_needs_starting(monkeypatch):
    _ssh_stand_in(monkeypatch, f"{_PROXY_LINE}\n{_SSH_TAILS[0]}", 255)

    result = _diagnose()

    assert result.code == diagnostics.SSH_UNREACHABLE
    assert "remote machine is stopped" in result.reason
    assert "Start it, then Connect" in result.reason
    assert "host alias" not in result.reason
    assert result.probes == [{"name": "ssh", "ok": False}]


@pytest.mark.parametrize(
    ("stderr", "status"),
    [(f"ssh: {_SSH_TAILS[0]}", 255), (f"{_PROXY_LINE}\n", 1)],
    ids=("another_ssh_failure", "stopped_line_without_exit_255"),
)
def test_diagnose_keeps_the_host_alias_wording_for_any_other_ssh_failure(
    monkeypatch, stderr, status
):
    _ssh_fake(monkeypatch, stderr, status)

    result = _diagnose()

    assert result.code == diagnostics.SSH_UNREACHABLE
    assert result.reason == "Can't SSH to the host (check SSH access or the host alias)."
