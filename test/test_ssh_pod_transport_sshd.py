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


def _write_port_files(root: Path, port: int, host_pub: str) -> None:
    """The sshd and ssh configs and the known host line, all naming *port*."""
    (root / "known_hosts").write_text(f"[127.0.0.1]:{port} {host_pub}\n", encoding="utf-8")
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


def _stop(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=default_timeout())
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=default_timeout())


def _start_sshd(root: Path, host_pub: str) -> subprocess.Popen:
    """A listening sshd, on a port its config names.

    sshd needs its port in its config before it can listen, so the number is picked,
    released and written down (sshd refuses ``Port 0``). Another process can take it
    meanwhile, and sshd then exits on the bind: that is a lost race, not the subject, so
    a fresh port is picked (D9). Any other failure to start skips, as it always did.
    """
    log = root / "sshd.log"
    for _ in range(5):
        port = _free_port()
        _write_port_files(root, port, host_pub)
        # Started with no signal ignored, so the teardown's terminate reaches it under nohup too.
        with unblocked_signals(), open(log, "wb") as err:
            proc = subprocess.Popen(
                [SSHD, "-D", "-e", "-f", str(root / "sshd_config")],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=err,
            )
        # Ready on sshd's own word, not on a connect: a process that took the port first
        # answers a connect too.
        listening = f"Server listening on 127.0.0.1 port {port}."
        deadline = time.monotonic() + 20
        try:
            while listening not in log.read_text(errors="replace"):
                if proc.poll() is not None or time.monotonic() > deadline:
                    said = log.read_text(errors="replace")
                    if "Address already in use" in said:
                        break
                    pytest.skip("sshd did not start: " + said[-400:])
                time.sleep(0.1)  # flake-ok: polling a local server's listen with a deadline
            else:
                return proc
        except BaseException:
            _stop(proc)
            raise
        _stop(proc)
    raise AssertionError("five picked ports in a row were taken by other processes")


@pytest.fixture()
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    root = tmp_path / "s"
    root.mkdir(mode=0o700)
    host_pub = _keygen(root / "host_key")
    client_pub = _keygen(root / "client_key")
    (root / "authorized_keys").write_text(client_pub + "\n", encoding="utf-8")
    (root / "empty_known_hosts").write_text("", encoding="utf-8")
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
    try:
        assert st.control_path() is not None
        proc = _start_sshd(root, host_pub)
        try:
            yield root
        finally:
            _stop(proc)
    finally:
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


def _alias_like(root: Path, name: str, *extra: str) -> str:
    """Add alias *name* to the test's ssh config: :data:`ALIAS`'s lines, each that *extra*
    sets replaced by it."""
    config = root / "ssh_config"
    block = config.read_text(encoding="utf-8").split(f"Host {UNKNOWN}")[0]
    lines = block.replace(f"Host {ALIAS}", f"Host {name}").rstrip("\n").split("\n")
    replaced = {line.split()[0].lower() for line in extra}
    lines = [line for line in lines if line.split()[0].lower() not in replaced]
    with config.open("a", encoding="utf-8") as out:
        out.write("\n".join([*lines, *(f"  {line}" for line in extra), ""]))
    return name


def test_an_aliass_own_session_settings_leave_the_script_run(server) -> None:
    if st.client_version() < (8, 7):
        pytest.skip("needs OpenSSH 8.7 or later")
    alias = _alias_like(server, "attach-sshd-session", "RemoteCommand echo other", "StdinNull yes")
    done = st.SshPodTransport(alias, share=False).run(
        "echo from-script\n", timeout_secs=default_timeout()
    )
    assert done.exit_code == 0 and done.stdout.strip() == "from-script", done.stderr


def test_a_changed_host_key_alias_does_not_pass_another_known_key(server) -> None:
    """The owner points the alias at a name whose known key is the machine it now reaches:
    the attachment still checks the key under the name it recorded, which that machine's
    key is not known under."""
    recorded = st.read_config(ALIAS)
    assert recorded.host_key_name == f"[127.0.0.1]:{recorded.port}"
    pinned = st.pin(recorded.hostname, recorded.user, recorded.host_key_name)
    done = st.SshPodTransport(ALIAS, share=False, pinned=pinned).run(
        "echo same\n", timeout_secs=default_timeout()
    )
    assert done.exit_code == 0 and done.stdout.strip() == "same", done.stderr
    host_key = " ".join((server / "host_key.pub").read_text().split()[:2])
    (server / "other_known_hosts").write_text(f"other-box {host_key}\n", encoding="utf-8")
    moved = _alias_like(
        server,
        "attach-sshd-moved",
        "HostKeyAlias other-box",
        f"UserKnownHostsFile {server / 'other_known_hosts'}",
    )
    reached = st.SshPodTransport(moved, share=False).run(
        "echo other\n", timeout_secs=default_timeout()
    )
    assert reached.exit_code == 0, reached.stderr
    with pytest.raises(PodTransportError) as refused:
        st.SshPodTransport(moved, share=False, pinned=pinned).run(
            "echo never\n", timeout_secs=default_timeout()
        )
    assert str(refused.value).startswith("host_key_unknown:")


def test_ssh_g_resolves_the_remote_user(server) -> None:
    seen = st.read_config(ALIAS)
    assert seen.user == getpass.getuser() and seen.hostname == "127.0.0.1"
    assert seen.host_key_checked is True and seen.via_proxy is False


#: How ``forward`` refuses a local port another process bound first.
_HELD = "the forward's local port is held by another process"


def _forward_on_a_picked_port(remote: int, monkeypatch: pytest.MonkeyPatch) -> st.SshPodForward:
    """A forward to *remote* on a picked local port.

    ssh needs the local port's number before it binds it, so the number is picked and
    released; another process can take it meanwhile, and the forward then refuses it.
    That is a lost race, not the subject, so a fresh port is picked (D9). Only the
    forward's refusal, or the refusal ssh reports on stderr before it exits, triggers a
    retry. Any other failure is raised.
    """
    real_drain = st._drain
    refused_by_port: dict[int, Any] = {}

    def _record_refusal(stream, local_port, bound, refused, kept) -> None:
        refused_by_port[local_port] = refused
        real_drain(stream, local_port, bound, refused, kept)

    monkeypatch.setattr(st, "_drain", _record_refusal)
    for attempt in range(5):
        local = _free_port()
        try:
            return st.SshPodTransport(ALIAS).forward(
                remote, local_port=local, ready_secs=default_timeout()
            )
        except PodTransportError as err:
            refused = refused_by_port.get(local)
            retryable = _HELD in str(err) or (refused is not None and refused.is_set())
            if not retryable or attempt == 4:
                raise
    raise AssertionError("unreachable")


def test_a_forward_carries_a_loopback_port(server, monkeypatch) -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(default_timeout())
        remote = int(listener.getsockname()[1])
        forward = _forward_on_a_picked_port(remote, monkeypatch)
        try:
            with socket.create_connection(
                ("127.0.0.1", forward.local_port), timeout=default_timeout()
            ) as conn:
                peer, _ = listener.accept()
                with peer:
                    peer.sendall(b"pong")
                assert conn.recv(4) == b"pong"
        finally:
            forward.close()


def test_a_forward_never_takes_a_port_another_process_bound_first(server) -> None:
    """A real ssh whose listener port is already held ends, so the process holding the
    port never becomes the forward's listener."""
    with socket.socket() as squatter:
        squatter.bind(("127.0.0.1", 0))
        squatter.listen(1)
        held = int(squatter.getsockname()[1])
        with pytest.raises(PodTransportError):
            st.SshPodTransport(ALIAS).forward(6123, local_port=held, ready_secs=default_timeout())
