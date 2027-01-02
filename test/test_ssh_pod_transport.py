"""The attach lane's ssh transport (``cloud/ssh_pod_transport.py``), against a fake ``ssh``.

What is pinned: the destination is data (validated, after ``--``, one argv element) and a
port is a number; ``run`` asks for no terminal whatever the owner's configuration says,
forwards nothing to the host and feeds core's script on stdin; an ssh exit of 255 is
named by its stderr; a run past its time is killed and reads ``timed_out``; a shared
connection that stopped answering is closed and the call made once without it; a forward
is the loopback ``-L`` the tunnel manager builds and carries bytes; ``read_config`` says
whether the owner's configuration checks the host key and whether it goes through a
proxy; and nothing here adds an option that weakens host key checking.
"""

from __future__ import annotations

import asyncio
import os
import socket
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from fake_ssh import calls, install
from spawn_test_helpers import unblocked_signals

from kiro_crew.cloud import ssh_pod_transport as st
from kiro_crew.platform.interfaces_pods import PodTransportError
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the attach lane is POSIX")

DEST = "box.example.test"


@pytest.fixture()
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    bin_dir = tmp_path / "bin"
    install(bin_dir)
    log = tmp_path / "ssh.log"
    home = tmp_path / "host-home"
    home.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("FAKE_SSH_LOG", str(log))
    monkeypatch.setenv("FAKE_SSH_HOME", str(home))
    for name in ("FAKE_SSH_FAIL", "FAKE_SSH_FAIL_SHARED", "FAKE_SSH_G"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(st, "control_path", lambda: None)
    return {"log": log, "home": home, "bin": bin_dir}


# ── the destination is data ──


@pytest.mark.parametrize(
    "value",
    [
        "-oProxyCommand=x",
        "a@-o",
        "host;id",
        "a b",
        "x\n",
        "$(id)",
        "--",
        "a" * 256,
        "",
        " box",
        "a@b@c",
        None,
        7,
    ],
)
def test_a_destination_that_could_be_an_option_or_shell_is_refused(value) -> None:
    with pytest.raises(st.DestinationRefused) as caught:
        st.destination(value)
    assert caught.value.code == "invalid_destination"


@pytest.mark.parametrize("value", ["box", "me@box.example.test", "my-alias", "10.0.0.5"])
def test_a_plain_destination_is_kept_as_it_is(value) -> None:
    assert st.destination(value) == value


@pytest.mark.parametrize("value", [True, -1, 65536, "22", 2.5])
def test_a_port_that_is_not_one_is_refused(value) -> None:
    with pytest.raises(st.DestinationRefused) as caught:
        st.port(value)
    assert caught.value.code == "invalid_port"


@pytest.mark.parametrize(
    "host, user",
    [("", "u"), ("h", ""), ("h -oProxyCommand=x", "u"), ("h", "u x"), ("h\nHost *", "u")],
)
def test_a_recorded_account_that_cannot_be_named_is_refused(host, user) -> None:
    with pytest.raises(st.DestinationRefused):
        st.SshPodTransport("box", 22, pinned=(host, user))


def test_a_pinned_account_goes_before_the_dashes_in_every_argv() -> None:
    pinned = st.pin("10.0.0.5", "dev")
    for argv in (
        st.run_argv("box", 2222, None, pinned),
        st.forward_argv("box", 2222, 7001, 7002, pinned),
        st.exit_argv("box", 2222, "/c/%C", pinned),
    ):
        head = argv[: argv.index("--")]
        assert (
            "HostName=10.0.0.5" in head
            and "User=dev" in head
            and argv[-1] in ("box", st.REMOTE_COMMAND)
        )


def test_closing_the_shared_connection_never_opens_one(tmp_path) -> None:
    """An alias that always shares makes ``-O exit`` connect instead of ask: the exit
    argv turns that off and never prompts. Read back with the real ``ssh -G`` when present."""
    import shutil
    import subprocess

    argv = st.exit_argv(DEST, 0, "/run/x/%C")
    head = argv[: argv.index("--")]
    assert "ControlMaster=no" in head and "BatchMode=yes" in head  # wokeignore:rule=master
    if not shutil.which("ssh"):
        return
    config = tmp_path / "config"
    config.write_text(f"Host {DEST}\n  ControlMaster yes\n")  # wokeignore:rule=master
    seen = subprocess.run(
        [argv[0], "-F", str(config), "-G", *argv[1:]],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    ).stdout.splitlines()
    assert "controlmaster false" in seen and "batchmode yes" in seen  # wokeignore:rule=master


def test_no_ssh_child_may_show_a_password_dialog(monkeypatch) -> None:
    """``BatchMode`` does not reach the ssh a ``ProxyJump`` starts; it inherits the env."""
    from kiro_crew.instances import token_mint

    seen: dict[str, Any] = {}

    def spawn(head, env, **_kwargs):
        seen.update(env)
        raise OSError("not started")

    monkeypatch.setenv("SSH_ASKPASS", "/usr/bin/some-askpass")
    monkeypatch.setenv("SSH_ASKPASS_REQUIRE", "force")
    monkeypatch.setattr(token_mint, "popen_one_shot_ssh", spawn)
    with pytest.raises(PodTransportError):
        st._spawn(st.run_argv(DEST, 0, None))
    assert seen["SSH_ASKPASS_REQUIRE"] == "never"


def test_closing_the_shared_connection_names_the_attached_accounts_socket(tmp_path) -> None:
    """An alias repointed at another account during a detach: the exit names the pinned
    account, so ``%C`` is the attached account's socket, never the new account's."""
    import shutil
    import subprocess

    if not shutil.which("ssh"):
        pytest.skip("needs ssh")

    def socket(config: str, pinned: Any) -> str:
        path = tmp_path / "config"
        path.write_text(f"Host {DEST}\n{config}")
        argv = st.exit_argv(DEST, 22, "/c/%C", pinned)
        lines = subprocess.run(
            [argv[0], "-F", str(path), "-G", *argv[1:]],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        ).stdout.splitlines()
        return next(line for line in lines if line.startswith("controlpath "))

    pinned = st.pin("a.example.test", "ua")
    attached = socket("  HostName a.example.test\n  User ua\n", None)
    other = socket("  HostName b.example.test\n  User ub\n", None)
    assert attached != other
    assert socket("  HostName b.example.test\n  User ub\n", pinned) == attached


def test_the_destination_is_one_element_after_dashes_in_every_argv() -> None:
    for argv in (
        st.run_argv(DEST, 2222, None),
        st.run_argv(DEST, 0, "/run/x/%C"),
        st.forward_argv(DEST, 2222, 50001, 6123),
        st.exit_argv(DEST, 0, "/run/x/%C"),
        st.config_argv(DEST, 2222),
    ):
        at = argv.index("--")
        assert argv[at + 1] == DEST and argv.count(DEST) == 1
        if "-p" in argv:
            assert argv[argv.index("-p") + 1] == "2222" and argv.index("-p") < at


def test_run_asks_for_no_terminal_prompts_never_and_forwards_nothing() -> None:
    argv = st.run_argv(DEST, 0, None)
    options = [argv[i + 1] for i, a in enumerate(argv) if a == "-o"]
    assert argv[1] == "-T" and argv[-1] == st.REMOTE_COMMAND
    for wanted in (
        "BatchMode=yes",
        "RequestTTY=no",
        "ForwardAgent=no",
        "ForwardX11=no",
        "ClearAllForwardings=yes",
        "PermitLocalCommand=no",
        f"ConnectTimeout={st.CONNECT_TIMEOUT_SECS}",
        "ControlPath=none",
    ):
        assert wanted in options


def test_no_argv_weakens_host_key_checking() -> None:
    every = [
        *st.run_argv(DEST, 0, None),
        *st.run_argv(DEST, 0, "/run/x/%C"),
        *st.forward_argv(DEST, 0, 50001, 6123),
        *st.exit_argv(DEST, 0, "/run/x/%C"),
        *st.config_argv(DEST, 0),
    ]
    text = " ".join(every).lower()
    assert "stricthostkeychecking" not in text and "userknownhostsfile" not in text


def test_a_shared_connection_is_ours_and_short_lived() -> None:
    argv = st.run_argv(DEST, 0, "/run/x/%C")
    options = [argv[i + 1] for i, a in enumerate(argv) if a == "-o"]
    assert "ControlPath=/run/x/%C" in options
    assert f"ControlPersist={st.CONTROL_PERSIST_SECS}" in options


def test_the_forward_is_the_tunnel_managers_loopback_forward() -> None:
    argv = st.forward_argv(DEST, 0, 50001, 6123)
    assert "-N" in argv and argv[argv.index("-L") + 1] == "127.0.0.1:50001:127.0.0.1:6123"
    options = [argv[i + 1] for i, a in enumerate(argv) if a == "-o"]
    assert "ControlPath=none" in options and "RequestTTY=no" in options
    assert "ClearAllForwardings=yes" not in options


def test_the_forward_reaches_a_host_over_any_address_family_as_the_preflight_does() -> None:
    """An IPv6-only host passes the preflight, so its forward must not be forced to IPv4;
    the listener stays on 127.0.0.1 by the ``-L`` spec alone."""
    argv = st.forward_argv(DEST, 0, 50001, 6123)
    options = [argv[i + 1] for i, a in enumerate(argv) if a == "-o"]
    preflight = st.run_argv(DEST, 0, None)
    assert [o for o in options if o.startswith("AddressFamily=")] == ["AddressFamily=any"]
    assert not any(w.startswith("AddressFamily=") for w in preflight)
    assert argv[argv.index("-L") + 1].startswith("127.0.0.1:")
    assert argv.count("-o") == len(options)


def test_an_ipv6_alias_still_gets_its_loopback_listener(tmp_path) -> None:
    """ssh binds a ``-L`` listener in the alias's address family, and 127.0.0.1 has no
    IPv6 form: the forward takes any family. Read back with the real ``ssh -G``."""
    import shutil
    import subprocess

    if not shutil.which("ssh"):
        pytest.skip("needs ssh")
    config = tmp_path / "config"
    config.write_text(f"Host {DEST}\n  AddressFamily inet6\n")
    argv = st.forward_argv(DEST, 0, 50001, 6123)
    seen = subprocess.run(
        [argv[0], "-F", str(config), "-G", *argv[1:]],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    ).stdout.splitlines()
    assert "addressfamily any" in seen


def test_a_forward_waits_out_the_connect_timeout_a_proxy_may_take(monkeypatch) -> None:
    """The ``-N`` child connects anew with ``ConnectTimeout``: core waits that long for it,
    and at most as long as the host job keeps a handout (``HANDOUT_SECS``)."""
    from kiro_crew.cloud import host_pod_job
    from kiro_crew.cloud import host_pod_transport as tr

    asked: list[float] = []

    class _Forward:
        local_port = 0

        def alive(self) -> bool:
            return True

        def close(self) -> None:
            pass

    def forward(remote_port, *, local_port, ready_secs):
        asked.append(ready_secs)
        made = _Forward()
        made.local_port = local_port
        return made

    transport = st.SshPodTransport(DEST)
    monkeypatch.setattr(transport, "forward", forward)
    opened, _port = tr.open_forward(transport, 6123)
    opened.close()
    assert asked == [st.SshPodTransport.forward_ready_secs]
    assert st.CONNECT_TIMEOUT_SECS < asked[0] < host_pod_job.HANDOUT_SECS


def _resolved(argv: list[str], config: Path) -> list[str]:
    import subprocess

    return subprocess.run(
        [argv[0], "-F", str(config), "-G", *argv[1:]],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    ).stdout.splitlines()


def test_an_aliass_session_settings_do_not_reach_a_run_or_a_forward(tmp_path) -> None:
    """A ``RemoteCommand``, ``StdinNull``, ``SessionType`` or ``ForkAfterAuthentication`` of
    the alias would refuse the run, take its script or detach a forward from core. Read back
    with the real ``ssh -G``."""
    import shutil

    if not shutil.which("ssh") or st.client_version() < (8, 7):
        pytest.skip("needs OpenSSH 8.7 or later")
    config = tmp_path / "config"
    config.write_text(
        f"Host {DEST}\n  RemoteCommand echo other\n  StdinNull yes\n  SessionType none\n"
        "  ForkAfterAuthentication yes\n"
    )
    run = _resolved(st.run_argv(DEST, 0, None), config)
    assert not any(line.startswith("remotecommand ") for line in run)
    assert {"stdinnull no", "sessiontype default", "forkafterauthentication no"} <= set(run)
    forward = _resolved(st.forward_argv(DEST, 0, 50001, 6123), config)
    assert not any(line.startswith("remotecommand ") for line in forward)
    assert {"sessiontype none", "forkafterauthentication no"} <= set(forward)


@pytest.mark.parametrize(
    ("line", "pins"),
    [
        ("OpenSSH_7.4p1, OpenSSL 1.0.2k-fips", []),
        ("OpenSSH_8.2p1 Ubuntu-4ubuntu0.5, OpenSSL 1.1.1f", ["RemoteCommand=none"]),
        (
            "OpenSSH_9.9p1, OpenSSL 3.0.0",
            [
                "RemoteCommand=none",
                "ForkAfterAuthentication=no",
                "StdinNull=no",
                "SessionType=default",
            ],
        ),
        ("not ssh at all", []),
    ],
)
def test_a_session_pin_goes_only_to_a_client_that_knows_it(fake, monkeypatch, line, pins) -> None:
    """An older client refuses an option it does not know, so each pin waits for its version."""
    monkeypatch.setattr(st, "_versions", {})
    monkeypatch.setenv("FAKE_SSH_V", line)
    names = ("RemoteCommand=", "ForkAfterAuthentication=", "StdinNull=", "SessionType=")
    argv = st.run_argv(DEST, 0, None)
    assert [w for w in argv if w.startswith(names)] == pins
    forward = [w for w in st.forward_argv(DEST, 0, 50001, 6123) if w.startswith(names)]
    assert forward == [p for p in pins if not p.startswith(("StdinNull", "SessionType"))]


def test_the_control_socket_is_refused_when_its_path_is_too_long(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / ("x" * 80)))
    assert st.control_path() is None


def test_a_control_socket_folder_with_a_percent_shares_no_connection(monkeypatch) -> None:
    """ssh expands ``%`` in a ControlPath, so a data home with one would fail every call."""
    import shutil

    short = Path("/tmp") / f"kcsp{os.getpid()}%x"  # flake-ok: a socket path must stay short
    monkeypatch.setenv("KIROCREW_HOME", str(short))
    try:
        assert st.control_path() is None
    finally:
        shutil.rmtree(short, ignore_errors=True)


def test_the_control_socket_leaves_room_for_the_temporary_name(monkeypatch) -> None:
    """ssh binds the shared connection at the path plus 17 characters; macOS allows 104 bytes."""
    import shutil

    # control_path() returns the real path, and /tmp is a link to /private/tmp on macOS.
    base = Path("/tmp").resolve() / f"kcsb{os.getpid()}"  # flake-ok: a socket path must stay short
    tail = len("/ssh-attach/") + 40
    try:
        for expanded, usable in ((st.MAX_CONTROL_PATH - 1, True), (st.MAX_CONTROL_PATH, False)):
            home = base / ("h" * (expanded - tail - len(str(base)) - 1))
            monkeypatch.setenv("KIROCREW_HOME", str(home))
            path = st.control_path()
            assert (path is not None) is usable
            if path is not None:
                assert len(path.replace("%C", "0" * 40)) == expanded
        assert st.MAX_CONTROL_PATH + 17 <= 104
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_the_control_socket_folder_is_the_users_alone(monkeypatch) -> None:
    short = Path("/tmp") / f"kcsa{os.getpid()}"  # flake-ok: a socket path must stay short
    monkeypatch.setenv("KIROCREW_HOME", str(short))
    try:
        path = st.control_path()
        if path is None:
            pytest.skip("this machine's config path is too long for a control socket")
        folder = Path(path).parent
        assert path.endswith("/%C") and (folder.stat().st_mode & 0o777) == 0o700
    finally:
        import shutil

        shutil.rmtree(short, ignore_errors=True)


# ── run, against the fake ──


def test_run_feeds_the_script_on_stdin_and_reads_its_exit(fake) -> None:
    transport = st.SshPodTransport(DEST, 2222)
    script = 'echo "KCHP-RESULT {\\"ok\\": true}"; echo "$KCHP_SUDO" >&2; exit 3\n'
    result = transport.run(script, timeout_secs=default_timeout())
    assert result.exit_code == 3 and 'KCHP-RESULT {"ok": true}' in result.stdout
    assert result.stderr.strip() == "no" and not result.timed_out
    (argv,) = calls(fake["log"])
    assert argv[argv.index("--") + 1 :] == [DEST, st.REMOTE_COMMAND]


def test_a_configured_terminal_does_not_reach_the_run(fake, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_SSH_G", "user u\nrequesttty force\n")
    st.SshPodTransport(DEST).run("true\n", timeout_secs=default_timeout())
    (argv,) = calls(fake["log"])
    assert "-T" in argv and "RequestTTY=no" in argv


@pytest.mark.parametrize(
    ("stderr", "code"),
    [
        ("@@@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @@@", st.HOST_KEY_CHANGED),
        (
            "No ED25519 host key is known for box and you have requested strict checking.\n"
            "Host key verification failed.",
            st.HOST_KEY_UNKNOWN,
        ),
        ("me@box: Permission denied (publickey).", st.AUTH_FAILED),
        ("ssh: Could not resolve hostname box: Name or service not known", st.CANNOT_REACH),
        ("ssh: connect to host box port 22: Connection timed out", st.CANNOT_REACH),
        ("/bin/sh: 1: helper: not found\nConnection closed", st.PROXY_TOOL_MISSING),
        ("something else went wrong", st.SSH_FAILED),
    ],
)
def test_an_ssh_failure_is_named_by_its_stderr(fake, monkeypatch, stderr, code) -> None:
    monkeypatch.setenv("FAKE_SSH_FAIL", stderr)
    with pytest.raises(PodTransportError) as caught:
        st.SshPodTransport(DEST).run("true\n", timeout_secs=default_timeout())
    assert str(caught.value).startswith(code + ": ") and stderr not in str(caught.value)


@pytest.mark.parametrize(
    "stderr",
    [
        "zsh:1: command not found: proxy-helper",
        "bash: line 1: proxy-helper: command not found",
        "/bin/sh: 1: proxy-helper: not found",
        "/bin/sh: 1: exec: proxy-helper: not found",
    ],
)
def test_a_proxy_helper_that_is_not_found_is_named(fake, monkeypatch, stderr) -> None:
    """The gateway's ssh child gets the gateway's own PATH; when a helper the proxy command
    runs is not on it, the answer names the helper."""
    monkeypatch.setenv("FAKE_SSH_FAIL", stderr + "\nConnection closed by UNKNOWN port 65535")
    with pytest.raises(PodTransportError) as caught:
        st.SshPodTransport(DEST).run("true\n", timeout_secs=default_timeout())
    text = str(caught.value)
    assert text.startswith(st.PROXY_TOOL_MISSING + ": ") and "could not find proxy-helper" in text
    assert getattr(caught.value, "missing_command") == "proxy-helper"


@pytest.mark.parametrize(
    ("stderr", "code"),
    [
        ("bash: line 1: /opt/tools/proxy-helper: No such file or directory", st.PROXY_TOOL_MISSING),
        ("zsh:1: no such file or directory: /opt/tools/proxy-helper", st.PROXY_TOOL_MISSING),
        ("/bin/bash: /opt/tools/proxy-helper: No such file or directory", st.PROXY_TOOL_MISSING),
        (
            "Warning: Identity file /k not accessible: No such file or directory.\n"
            "ssh: connect to host box port 22: Connection refused",
            st.CANNOT_REACH,
        ),
    ],
)
def test_a_proxy_helper_path_that_does_not_exist_is_named_missing(stderr, code) -> None:
    """A shell names a missing helper given by its path with its own wording; ssh's own
    warning about a file it lacks is not that."""
    assert st.classify(stderr + "\nConnection closed by UNKNOWN port 65535") == code
    assert st.failure(code, stderr).args[0].startswith(code + ": ")


def test_a_proxy_failure_naming_no_program_keeps_the_plain_sentence() -> None:
    assert st.missing_command("posix_spawnp: No such file or directory") == ""
    assert st.proxy_sentence("") == st.SENTENCES[st.PROXY_TOOL_MISSING]
    assert st.missing_command("session-manager-plugin is not installed") == (
        "session-manager-plugin"
    )


def test_the_preflight_names_the_missing_proxy_helper(fake, monkeypatch) -> None:
    from types import SimpleNamespace

    from kiro_crew.apps import hosts_attach as ha
    from kiro_crew.cloud import attach_engine as ae

    monkeypatch.setenv("FAKE_SSH_FAIL", "zsh:1: command not found: proxy-helper")
    job = SimpleNamespace(profile=DEST, attach={}, provider_id=ae.ATTACH_PROVISIONER_ID)
    seen = asyncio.run(asyncio.wait_for(ha.preflight(job), default_timeout()))
    assert seen["code"] == st.PROXY_TOOL_MISSING and seen["missing_command"] == "proxy-helper"
    assert "proxy-helper" in seen["missing"][0]


def test_a_run_past_its_time_is_killed_and_reads_timed_out(fake) -> None:
    result = st.SshPodTransport(DEST).run(
        "sleep 60\n", timeout_secs=1  # flake-ok: the timeout under test is what must fire
    )
    assert result.timed_out and result.exit_code == -1


def test_a_run_that_prints_more_than_core_reads_is_ended_there(fake) -> None:
    """Core reads the first ``OUTPUT_KEPT`` characters of a run: the rest is never held,
    and a run that keeps printing does not wait for its timeout."""
    from kiro_crew.cloud.host_pod_transport import OUTPUT_KEPT

    script = "head -c 3000000 /dev/zero | tr '\\0' x\nexec sleep 600\n"
    result = st.SshPodTransport(DEST).run(script, timeout_secs=default_timeout())
    assert not result.timed_out
    assert OUTPUT_KEPT <= len(result.stdout) <= 4 * OUTPUT_KEPT


def test_a_runs_stderr_is_kept_with_a_bound(fake) -> None:
    script = 'head -c 3000000 /dev/zero | tr "\\0" x >&2\necho "KCHP-RESULT {}"\n'
    result = st.SshPodTransport(DEST).run(script, timeout_secs=default_timeout())
    assert result.exit_code == 0 and "KCHP-RESULT {}" in result.stdout
    assert len(result.stderr) == st.RUN_STDERR_BYTES


def test_a_wedged_shared_connection_is_closed_and_the_run_made_once_without(
    fake, monkeypatch
) -> None:
    monkeypatch.setattr(st, "control_path", lambda: "/run/fake/%C")
    monkeypatch.setenv("FAKE_SSH_FAIL_SHARED", "Control socket connect(/run/fake/x): refused")
    result = st.SshPodTransport(DEST).run('echo "KCHP-RESULT {}"\n', timeout_secs=default_timeout())
    assert result.exit_code == 0
    first, closed, again = calls(fake["log"])
    shared = "ControlMaster=auto"  # wokeignore:rule=master
    assert shared in first and "-O" in closed and "ControlPath=none" in again


def test_no_ssh_client_is_named(tmp_path, monkeypatch) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setattr(st, "control_path", lambda: None)
    with pytest.raises(PodTransportError) as caught:
        st.SshPodTransport(DEST).run("true\n", timeout_secs=default_timeout())
    assert str(caught.value).startswith(st.SSH_MISSING)


# ── forward ──


def _echo_server() -> tuple[int, threading.Event]:
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    stop = threading.Event()

    def serve() -> None:
        srv.settimeout(0.5)
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:
                continue
            with conn:
                conn.sendall(conn.recv(1024))
        srv.close()

    threading.Thread(target=serve, daemon=True).start()
    return int(srv.getsockname()[1]), stop


def test_a_forward_carries_bytes_to_the_hosts_loopback_and_closes(fake) -> None:
    remote, stop = _echo_server()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        local = int(probe.getsockname()[1])
    forward = st.SshPodTransport(DEST).forward(
        remote, local_port=local, ready_secs=default_timeout()
    )
    try:
        assert forward.alive() and forward.local_port == local
        with socket.create_connection(("127.0.0.1", local), timeout=FALLBACK_TIMEOUT_SECS) as c:
            c.sendall(b"hello")
            assert c.recv(5) == b"hello"
    finally:
        forward.close()
        stop.set()
    assert not forward.alive()
    (argv,) = calls(fake["log"])
    assert argv[argv.index("-L") + 1] == f"127.0.0.1:{local}:127.0.0.1:{remote}"


def test_a_forward_whose_port_another_process_holds_is_refused(fake) -> None:
    """A process that binds the forward's loopback port first never becomes the forward:
    ssh cannot bind it and ends, so nothing is sent to the process holding the port."""
    with socket.socket() as squatter:
        squatter.bind(("127.0.0.1", 0))
        squatter.listen(1)
        local = int(squatter.getsockname()[1])
        with pytest.raises(PodTransportError):
            st.SshPodTransport(DEST).forward(6123, local_port=local, ready_secs=default_timeout())
        squatter.settimeout(0.2)
        with pytest.raises(OSError):
            squatter.accept()


def test_a_held_localforward_of_the_alias_leaves_the_forward_working(fake, monkeypatch) -> None:
    """A port the alias's own ``LocalForward`` cannot bind (another session holds it) is a
    warning: the pod forward on its own free port still opens."""
    remote, stop = _echo_server()
    with socket.socket() as held, socket.socket() as probe:
        held.bind(("127.0.0.1", 0))
        held.listen(1)
        probe.bind(("127.0.0.1", 0))
        local = int(probe.getsockname()[1])
        probe.close()
        monkeypatch.setenv("FAKE_SSH_CONFIG_FORWARD", str(held.getsockname()[1]))
        forward = st.SshPodTransport(DEST).forward(
            remote, local_port=local, ready_secs=default_timeout()
        )
        try:
            with socket.create_connection(("127.0.0.1", local), timeout=FALLBACK_TIMEOUT_SECS) as c:
                c.sendall(b"hi")
                assert c.recv(2) == b"hi"
        finally:
            forward.close()
            stop.set()


def test_a_forward_that_fails_says_why(fake, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_SSH_FAIL", "me@box: Permission denied (publickey).")
    with pytest.raises(PodTransportError) as caught:
        st.SshPodTransport(DEST).forward(6123, local_port=50999, ready_secs=default_timeout())
    assert str(caught.value).startswith(st.AUTH_FAILED)


# ── what the owner's configuration says ──


def test_the_configuration_is_read_without_connecting(fake, monkeypatch) -> None:
    monkeypatch.setenv(
        "FAKE_SSH_G",
        "user deploy\nhostname 10.1.2.3\nport 2200\nstricthostkeychecking no\n"
        "userknownhostsfile /dev/null\nproxycommand helper %h\n",
    )
    seen = st.read_config(DEST, 2200)
    assert seen == st.SshConfig("deploy", "10.1.2.3", 2200, False, True, "[10.1.2.3]:2200")
    (argv,) = calls(fake["log"])
    assert argv[:2] == ["-G", "-p"]


@pytest.mark.parametrize(
    ("said", "name"),
    [
        ("hostname Box.Example.Test\nport 22\n", "box.example.test"),
        ("hostname box.example.test\nport 2222\n", "[box.example.test]:2222"),
        ("hostname 10.0.0.5\nport 22\nhostkeyalias inner-box\n", "inner-box"),
        ("hostname 10.0.0.5\nport 22\nhostkeyalias a*b\n", ""),
    ],
)
def test_the_name_the_host_key_is_checked_under_is_read(fake, monkeypatch, said, name) -> None:
    monkeypatch.setenv("FAKE_SSH_G", "user u\n" + said)
    assert st.read_config(DEST).host_key_name == name


def test_an_attachment_checks_the_host_key_under_the_name_it_recorded() -> None:
    """A route or ``HostKeyAlias`` the owner changes later cannot make another machine's
    known key pass for the attached one's."""
    from types import SimpleNamespace

    from kiro_crew.cloud import attach_engine as ae

    seen = {"hostname": "10.0.0.5", "user": "dev", "resolved_port": 2222}
    for recorded, alias in (({"host_key_name": "[10.0.0.5]:2222"}, "[10.0.0.5]:2222"), ({}, "")):
        job = SimpleNamespace(profile="box", attach={**seen, **recorded}, id="")
        transport = ae.AttachEngine(job).pod_transport(
            instance_id="", tag="", profile="box", region=""
        )
        for argv in (
            st.run_argv("box", 2222, None, transport.pinned),
            st.forward_argv("box", 2222, 7001, 7002, transport.pinned),
        ):
            head = argv[: argv.index("--")]
            pins = [w for w in head if w.startswith("HostKeyAlias=")]
            assert pins == ([f"HostKeyAlias={alias}"] if alias else [])
    with pytest.raises(st.DestinationRefused):
        st.pin("10.0.0.5", "dev", "a b")


def test_a_configuration_that_checks_keys_reads_checked(fake) -> None:
    seen = st.read_config(DEST)
    assert seen.user == "fakeuser" and seen.host_key_checked and not seen.via_proxy


def test_the_control_socket_lives_where_no_agent_sandbox_reaches(tmp_path, monkeypatch) -> None:
    """A connect to the shared socket is a shell on the attached machine: never in ``run``."""
    from kiro_crew.sandbox_leaves import _CREW_HIDDEN_LEAVES, _CREW_SANDBOX_VISIBLE_LEAVES
    from kiro_crew.sandbox_precreate import _CREW_PRECREATE_HIDDEN_DIR_LEAVES

    # control_path() returns the real path, and /tmp is a link to /private/tmp on macOS.
    home = Path("/tmp").resolve() / f"kcsh{os.getpid()}"  # flake-ok: a socket path must stay short
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    try:
        path = st.control_path()
        assert path is not None
        leaf = Path(path).parent.relative_to(home).as_posix()
        assert leaf == st.CONTROL_LEAF and leaf in _CREW_HIDDEN_LEAVES
        assert leaf in _CREW_PRECREATE_HIDDEN_DIR_LEAVES
        assert not any(leaf.split("/")[0] == v.split("/")[0] for v in _CREW_SANDBOX_VISIBLE_LEAVES)
    finally:
        import shutil

        shutil.rmtree(home, ignore_errors=True)


_PROXY_STAND_IN = r"""
import os, signal, sys, time
mark = sys.argv[1]
def note(word):
    with open(mark, "a") as fh:
        fh.write(word + "\n")
signal.signal(signal.SIGTERM, lambda *_a: note("term"))
# The end signal only sets a flag: Python can run its handler inside an unfinished TERM
# handler, so "done" is written here, once every handler has returned. A short sleep
# rather than signal.pause(), which a signal handled just before it would leave waiting.
ended = []
signal.signal(signal.SIGWINCH, lambda *_a: ended.append(True))
os.write(1, b"r")
while not ended:
    time.sleep(0.01)
note("done")
"""

_FAKE_CLIENT = r"""
import os, subprocess, sys
mark = os.environ["FAKE_MARK"]
proxy = subprocess.Popen(
    [sys.executable, "-c", os.environ["FAKE_PROXY"], mark],
    stdin=subprocess.DEVNULL,
    stdout=subprocess.PIPE,
    stderr=subprocess.DEVNULL,
)
proxy.stdout.read(1)
with open(mark + ".pid", "w") as fh:
    fh.write(str(proxy.pid))
sys.exit(int(os.environ["FAKE_EXIT"]))
"""


@pytest.mark.parametrize(
    "shared, code, ended",
    [(True, 0, False), (True, 255, True), (False, 0, True)],
)
def test_a_shared_run_leaves_the_proxy_its_connection_keeps(tmp_path, shared, code, ended) -> None:
    """The proxy a shared connection's first client started stays in the leader's group."""
    import signal

    from kiro_crew.instances.token_mint import popen_one_shot_ssh
    from kiro_crew.testing.wait import wait_until

    client = tmp_path / "ssh"
    client.write_text(f"#!{sys.executable}\n{_FAKE_CLIENT}", encoding="utf-8")
    client.chmod(0o755)
    mark = tmp_path / "mark"
    env = {
        **os.environ,
        "FAKE_MARK": str(mark),
        "FAKE_PROXY": _PROXY_STAND_IN,
        "FAKE_EXIT": str(code),
    }
    proc = popen_one_shot_ssh([str(client)], env, shared=shared)
    proc.communicate(timeout=default_timeout())
    assert proc.returncode == code
    pid = int((tmp_path / "mark.pid").read_text(encoding="utf-8"))
    # The leader sent its TERM before it exited, so the stand-in notes it before "done".
    os.kill(pid, signal.SIGWINCH)
    wait_until(lambda: mark.exists() and "done" in mark.read_text(encoding="utf-8"))
    assert ("term" in mark.read_text(encoding="utf-8")) is ended


def test_the_proxy_stand_in_notes_a_term_its_end_signal_lands_inside(tmp_path) -> None:
    """The end signal arriving while the TERM handler runs still leaves "term" before "done"."""
    import signal
    import subprocess

    stand_in = _PROXY_STAND_IN.replace(
        'lambda *_a: note("term")',
        'lambda *_a: (os.kill(os.getpid(), signal.SIGWINCH), note("term"))',
    )
    assert stand_in != _PROXY_STAND_IN
    mark = tmp_path / "mark"
    with unblocked_signals():
        # A session of its own: a terminal resize must not send it the end signal.
        proxy = subprocess.Popen(
            [sys.executable, "-c", stand_in, str(mark)],
            stdout=subprocess.PIPE,
            cwd=tmp_path,
            start_new_session=True,
        )
    try:
        assert proxy.stdout is not None
        proxy.stdout.read(1)
        os.kill(proxy.pid, signal.SIGTERM)
        proxy.communicate(timeout=default_timeout())
    finally:
        if proxy.poll() is None:
            proxy.kill()
            proxy.communicate(timeout=default_timeout())
    assert proxy.returncode == 0
    assert mark.read_text(encoding="utf-8").split() == ["term", "done"]
