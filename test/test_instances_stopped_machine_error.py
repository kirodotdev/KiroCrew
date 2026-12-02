"""A ProxyCommand that says its machine is stopped: what Connect reports."""

from __future__ import annotations

import pytest

from kiro_crew.instances.ssh_tunnel_manager import _SshTunnel
from kiro_crew.instances.ssh_tunnel_manager_child_text import _SSH_TRANSPORT_DROP_SIGNALS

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
