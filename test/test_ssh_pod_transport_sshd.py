"""The ssh pod transport against a real ``sshd``, opt-in (``KIROCREW_TEST_SSHD=1``).

What is pinned: the argv the attach lane builds runs a script on a real OpenSSH server,
the host key check holds (a known host answers, a host key that is not known is refused
``host_key_unknown``), ``ssh -G`` resolves the remote user, and a forward carries a
loopback port. Everything lives under the test's temp folder: a throwaway host key and
client key, an ``authorized_keys``, a ``known_hosts``, an ``sshd`` config and an ssh
config the ``ssh`` on ``PATH`` is pointed at. Nothing reads or writes ``~/.ssh``; the
server listens on ``127.0.0.1`` only, as this user, and is stopped at the end.
"""

from __future__ import annotations

import getpass
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterator

import pytest
from spawn_test_helpers import unblocked_signals
from tmpdir_helpers import SHORT_TMP_PREFIX

from kiro_crew.cloud import ssh_pod_transport as st
from kiro_crew.platform.interfaces_pods import PodTransportError
from kiro_crew.testing.wait import default_timeout

SSHD = shutil.which("sshd") or "/usr/sbin/sshd"

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="the attach lane runs on POSIX"),
    pytest.mark.skipif(
        os.environ.get("KIROCREW_TEST_SSHD") != "1", reason="opt-in: KIROCREW_TEST_SSHD=1"
    ),
    pytest.mark.skipif(
        not (os.path.exists(SSHD) and shutil.which("ssh") and shutil.which("ssh-keygen")),
        reason="needs sshd, ssh and ssh-keygen",
    ),
]

ALIAS = "attach-sshd-test"
UNKNOWN = "attach-sshd-unknown"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _keygen(path: Path) -> str:
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)],
        check=True,
        capture_output=True,
        timeout=default_timeout(),
    )
    return path.with_suffix(".pub").read_text(encoding="utf-8").strip()


def _answers(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=default_timeout()):
            return True
    except OSError:
        return False


@pytest.fixture()
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    root = tmp_path / "s"
    root.mkdir(mode=0o700)
    host_pub = _keygen(root / "host_key")
    client_pub = _keygen(root / "client_key")
    (root / "authorized_keys").write_text(client_pub + "\n", encoding="utf-8")
    port = _free_port()
    (root / "known_hosts").write_text(f"[127.0.0.1]:{port} {host_pub}\n", encoding="utf-8")
    (root / "empty_known_hosts").write_text("", encoding="utf-8")
    (root / "sshd_config").write_text(
        "\n".join(
            [
                f"Port {port}",
                "ListenAddress 127.0.0.1",
                f"HostKey {root / 'host_key'}",
                f"AuthorizedKeysFile {root / 'authorized_keys'}",
                f"PidFile {root / 'sshd.pid'}",
                f"AllowUsers {getpass.getuser()}",
                "StrictModes no",
                "UsePAM no",
                "PasswordAuthentication no",
                "KbdInteractiveAuthentication no",
                "AllowTcpForwarding local",
                "",
            ]
        ),
        encoding="utf-8",
    )
    common = [
        "  HostName 127.0.0.1",
        f"  Port {port}",
        f"  User {getpass.getuser()}",
        f"  IdentityFile {root / 'client_key'}",
        "  IdentitiesOnly yes",
        "  StrictHostKeyChecking yes",
    ]
    (root / "ssh_config").write_text(
        "\n".join(
            [f"Host {ALIAS}", *common, f"  UserKnownHostsFile {root / 'known_hosts'}"]
            + [f"Host {UNKNOWN}", *common, f"  UserKnownHostsFile {root / 'empty_known_hosts'}"]
            + [""]
        ),
        encoding="utf-8",
    )
    # The ssh on PATH reads this config, never the user's own (``-F``).
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    wrapper = bin_dir / "ssh"
    wrapper.write_text(
        f'#!/bin/sh\nexec {shlex.quote(str(shutil.which("ssh")))} '
        f'-F {shlex.quote(str(root / "ssh_config"))} "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    # The product's own control socket under a short data home, so the path ssh binds
    # (with the 17 characters it adds to the shared connection's temporary name) fits.
    # In /tmp itself, not this run's short root: the socket path must stay short.
    # nosemgrep: semgrep.kirocrew.test-shared-tmp-dir - a unique mkdtemp folder; the socket path must stay short
    short_home = tempfile.mkdtemp(prefix=SHORT_TMP_PREFIX, dir="/tmp")
    monkeypatch.setattr("kiro_crew.config.paths.config_dir", lambda: Path(short_home))
    assert st.control_path() is not None
    # Started with no signal ignored, so the teardown's terminate reaches it under nohup too.
    with unblocked_signals():
        proc = subprocess.Popen(
            [SSHD, "-D", "-e", "-f", str(root / "sshd_config")],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=open(root / "sshd.log", "wb"),  # noqa: SIM115 - closed with the server
        )
    try:
        deadline = time.monotonic() + 20
        while not _answers(port):
            if proc.poll() is not None or time.monotonic() > deadline:
                pytest.skip("sshd did not start: " + (root / "sshd.log").read_text()[-400:])
            time.sleep(0.1)  # flake-ok: polling a local server's listen with a deadline
        yield root
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=default_timeout())
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(short_home, ignore_errors=True)


def test_a_script_runs_on_a_real_sshd_with_the_host_key_checked(server) -> None:
    transport = st.SshPodTransport(ALIAS)
    try:
        done = transport.run(
            'echo "sudo=$KCHP_SUDO user=$(id -un)"\n', timeout_secs=default_timeout()
        )
    finally:
        transport.close_shared()
    assert done.exit_code == 0, done.stderr
    assert done.stdout.strip() == f"sudo=no user={getpass.getuser()}"


def test_a_data_home_too_long_for_a_shared_socket_runs_unshared(server, monkeypatch) -> None:
    """ssh binds the shared connection at the path plus 17 characters; macOS allows 104 bytes."""
    import kiro_crew.config.paths as paths

    base = Path(paths.config_dir())
    tail = "/run/ssh-attach/" + "0" * 40
    pad = 95 - len(str(base)) - len(tail) - 1
    long_home = base / ("d" * pad)
    monkeypatch.setattr(paths, "config_dir", lambda: long_home)
    assert len(str(long_home) + tail) == 95
    assert st.control_path() is None
    done = st.SshPodTransport(ALIAS).run("echo unshared\n", timeout_secs=default_timeout())
    assert done.exit_code == 0 and done.stdout.strip() == "unshared", done.stderr


def test_a_host_key_that_is_not_known_is_refused(server) -> None:
    transport = st.SshPodTransport(UNKNOWN, share=False)
    with pytest.raises(PodTransportError) as refused:
        transport.run("echo never\n", timeout_secs=default_timeout())
    assert str(refused.value).startswith("host_key_unknown:")


def test_ssh_g_resolves_the_remote_user(server) -> None:
    seen = st.read_config(ALIAS)
    assert seen.user == getpass.getuser() and seen.hostname == "127.0.0.1"
    assert seen.host_key_checked is True and seen.via_proxy is False


def test_a_forward_carries_a_loopback_port(server) -> None:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    remote = int(listener.getsockname()[1])

    def answer() -> None:
        # Each connection the test makes gets one answer.
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            with conn:
                conn.sendall(b"pong")

    threading.Thread(target=answer, daemon=True).start()
    forward = st.SshPodTransport(ALIAS).forward(
        remote, local_port=_free_port(), ready_secs=default_timeout()
    )
    try:
        with socket.create_connection(
            ("127.0.0.1", forward.local_port), timeout=default_timeout()
        ) as conn:
            assert conn.recv(4) == b"pong"
    finally:
        forward.close()
        listener.close()


def test_a_forward_never_takes_a_port_another_process_bound_first(server) -> None:
    """A real ssh whose listener port is already held ends, so the process holding the
    port never becomes the forward's listener."""
    with socket.socket() as squatter:
        squatter.bind(("127.0.0.1", 0))
        squatter.listen(1)
        held = int(squatter.getsockname()[1])
        with pytest.raises(PodTransportError):
            st.SshPodTransport(ALIAS).forward(6123, local_port=held, ready_secs=default_timeout())
