"""``kirocrew stop --port N --expect-pid P`` stops P only while it is provably this home's gateway.

Every seam the stop reads is faked: the listener lookup, the argv identity check,
the gateway-lock oracle, the pidfd and the signal itself. A refusal must send no signal at all, and the plain ``--port`` path must
not consult any of the new checks.
"""

import errno
import os
import signal
from pathlib import Path

import pytest

from kiro_crew import _process_group_supervisor, cli, cli_server, platform_compat
from kiro_crew.gateway_lock import LockHolder, LockProbeError


class _SelRecorder:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def log_api_access(self, **kw) -> None:
        self.calls.append(kw)


@pytest.fixture
def sel_rec(monkeypatch):
    rec = _SelRecorder()
    monkeypatch.setattr(cli_server, "sel", lambda: rec)
    return rec


@pytest.fixture
def host(monkeypatch):
    """A host without pidfd whose port 5476 is held by pid 4242, this home's lock holder."""
    state = {
        "listeners": [4242],
        "lock": LockHolder(pid=4242, alive=True, source="flock_owner"),
        "kirocrew": True,
        "signals": [],
        "kill_error": None,
        "closed": [],
    }

    def kill(pid, sig):
        if state["kill_error"] is not None:
            raise state["kill_error"]
        state["signals"].append(("pid", pid, sig))

    def holder(home):
        if isinstance(state["lock"], Exception):
            raise state["lock"]
        return state["lock"]

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(cli_server, "resolve_client_port", lambda p: p)
    monkeypatch.setattr(
        platform_compat, "find_listening_pids", lambda port: list(state["listeners"])
    )
    monkeypatch.setattr(cli_server, "_is_kirocrew_process", lambda pid: state["kirocrew"])
    monkeypatch.setattr(cli_server, "lock_holder", holder)
    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    monkeypatch.setattr(os, "kill", kill)
    monkeypatch.setattr(cli_server, "_pid_exited", lambda pid: True)
    monkeypatch.setattr(cli_server, "_stop_mcp_gateway_daemon", lambda: None)
    monkeypatch.setattr("time.sleep", lambda s: None)
    return state


@pytest.fixture
def pidfd_host(host, monkeypatch):
    """The same host with Linux pidfd support."""

    def pidfd_open(pid):
        return 900 + pid

    def pidfd_send_signal(fd, sig):
        if host["kill_error"] is not None:
            raise host["kill_error"]
        host["signals"].append(("pidfd", fd, sig))

    real_close = os.close

    def close(fd):
        if fd >= 900:
            host["closed"].append(fd)
            return
        real_close(fd)

    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(os, "pidfd_open", pidfd_open, raising=False)
    monkeypatch.setattr(signal, "pidfd_send_signal", pidfd_send_signal, raising=False)
    monkeypatch.setattr(os, "close", close)
    return host


def _assert_refused(host, sel_rec, capsys, reason):
    with pytest.raises(SystemExit) as exc:
        cli_server._stop(5476, expect_pid=4242)
    assert exc.value.code == 1
    assert host["signals"] == [], "a refusal sends no signal"
    assert "Not signalling anything" in capsys.readouterr().out
    assert sel_rec.calls[-1]["outcome"] == "denied"
    assert f"reason={reason}" in sel_rec.calls[-1]["resources"]


def test_matching_pid_is_sent_sigterm_through_the_pidfd(pidfd_host, sel_rec, capsys) -> None:
    cli_server._stop(5476, expect_pid=4242)
    assert pidfd_host["signals"] == [("pidfd", 900 + 4242, signal.SIGTERM)]
    assert pidfd_host["closed"] == [900 + 4242]
    assert "Sent SIGTERM to gateway (pid 4242)" in capsys.readouterr().out
    assert sel_rec.calls[-1]["outcome"] == "allowed"
    assert "via=expect_pid" in sel_rec.calls[-1]["resources"]


def test_with_pidfd_a_refusal_still_closes_the_handle(pidfd_host, sel_rec, capsys) -> None:
    pidfd_host["listeners"] = [5151]
    _assert_refused(pidfd_host, sel_rec, capsys, "listener_mismatch")
    assert pidfd_host["closed"] == [900 + 4242]


def test_without_pidfd_it_refuses(host, sel_rec, capsys) -> None:
    _assert_refused(host, sel_rec, capsys, "unpinnable_platform")


@pytest.fixture
def raw_calls(pidfd_host, monkeypatch):
    """A Python built without the pidfd wrappers; the raw syscalls it makes are recorded."""
    calls = []
    monkeypatch.delattr(os, "pidfd_open", raising=False)
    monkeypatch.delattr(signal, "pidfd_send_signal", raising=False)
    monkeypatch.setattr(
        _process_group_supervisor, "_syscall", lambda *args: calls.append(args) or 950
    )
    return calls


def test_a_python_without_the_pidfd_wrappers_stops_through_the_raw_syscalls(
    pidfd_host, raw_calls, sel_rec, capsys
) -> None:
    cli_server._stop(5476, expect_pid=4242)
    assert raw_calls == [(434, 4242, 0), (424, 950, signal.SIGTERM, None, 0)]
    assert pidfd_host["signals"] == [], "nothing is signalled by number"
    assert "Sent SIGTERM to gateway (pid 4242)" in capsys.readouterr().out


def test_a_full_file_table_is_named_not_blamed_on_the_platform(
    pidfd_host, sel_rec, capsys, monkeypatch
) -> None:
    def full(pid):
        raise OSError(errno.ENFILE, "file table overflow")

    monkeypatch.setattr(os, "pidfd_open", full, raising=False)
    with pytest.raises(SystemExit) as exc:
        cli_server._stop(5476, expect_pid=4242)
    assert exc.value.code == 1
    assert "file table overflow" in capsys.readouterr().out
    assert "reason=identity_unavailable" in sel_rec.calls[-1]["resources"]


@pytest.mark.parametrize(
    ("code", "reason"),
    [(errno.ENOSYS, "signal_unavailable"), (errno.EPERM, "permission_denied")],
)
def test_a_refused_pidfd_send_is_a_refusal(pidfd_host, sel_rec, capsys, code, reason) -> None:
    pidfd_host["kill_error"] = OSError(code, "refused")
    _assert_refused(pidfd_host, sel_rec, capsys, reason)
    assert pidfd_host["closed"] == [900 + 4242]


def test_windows_is_refused(pidfd_host, sel_rec, capsys, monkeypatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    _assert_refused(pidfd_host, sel_rec, capsys, "unpinnable_platform")


def test_a_different_listener_is_refused(pidfd_host, sel_rec, capsys) -> None:
    pidfd_host["listeners"] = [5151]
    _assert_refused(pidfd_host, sel_rec, capsys, "listener_mismatch")


def test_an_exited_pid_with_a_free_port_is_refused(pidfd_host, sel_rec, capsys) -> None:
    pidfd_host["listeners"] = []
    _assert_refused(pidfd_host, sel_rec, capsys, "listener_mismatch")


def test_a_listener_that_does_not_hold_this_homes_lock_is_refused(
    pidfd_host, sel_rec, capsys
) -> None:
    pidfd_host["lock"] = LockHolder(pid=7777, alive=True, source="flock_owner")
    _assert_refused(pidfd_host, sel_rec, capsys, "lock_holder_mismatch")


def test_a_free_lock_is_refused(pidfd_host, sel_rec, capsys) -> None:
    pidfd_host["lock"] = LockHolder(pid=None, alive=False, source="none")
    _assert_refused(pidfd_host, sel_rec, capsys, "lock_holder_mismatch")


def test_an_indeterminate_lock_probe_is_refused(pidfd_host, sel_rec, capsys) -> None:
    pidfd_host["lock"] = LockProbeError(Path("gateway.lock"), OSError("probe failed"))
    _assert_refused(pidfd_host, sel_rec, capsys, "lock_probe_indeterminate")


def test_a_non_kirocrew_process_is_refused(pidfd_host, sel_rec, capsys) -> None:
    pidfd_host["kirocrew"] = False
    _assert_refused(pidfd_host, sel_rec, capsys, "not_kirocrew")


def test_a_pid_that_exits_before_the_signal_is_reported_not_stopped(
    pidfd_host, sel_rec, capsys
) -> None:
    pidfd_host["kill_error"] = ProcessLookupError()
    _assert_refused(pidfd_host, sel_rec, capsys, "process_already_exited")


def test_an_oversized_pid_is_refused_not_a_traceback(
    pidfd_host, raw_calls, sel_rec, capsys
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli_server._stop(5476, expect_pid=2**32 + 4242)
    assert exc.value.code == 1
    assert pidfd_host["signals"] == []
    assert raw_calls == [], "a C int would cut the number to pid 4242"
    assert "reason=invalid_pid" in sel_rec.calls[-1]["resources"]


@pytest.mark.parametrize("pid", [0, -1])
def test_a_non_positive_pid_is_refused(pidfd_host, sel_rec, capsys, pid) -> None:
    with pytest.raises(SystemExit) as exc:
        cli_server._stop(5476, expect_pid=pid)
    assert exc.value.code == 1
    assert pidfd_host["signals"] == []
    assert pidfd_host["closed"] == [], "no pidfd is opened for a non-positive pid"
    assert "reason=invalid_pid" in sel_rec.calls[-1]["resources"]


def test_expect_pid_without_port_is_a_usage_error(host, sel_rec, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        cli_server._stop(None, expect_pid=4242)
    assert exc.value.code == 2
    assert host["signals"] == []


def test_plain_port_stop_never_consults_the_lock(host, sel_rec, capsys, monkeypatch) -> None:
    def unexpected(home):
        raise AssertionError("plain --port must keep its own path")

    monkeypatch.setattr(cli_server, "lock_holder", unexpected)
    # The desktop-app check is the one lock read; the port stop itself makes none.
    monkeypatch.setattr(cli_server, "_config_dir_owner", lambda port=None: None)
    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda pid: "1")
    cli_server._stop(5476)
    # A Windows host has no SIGCONT.
    signals = [signal.SIGTERM, *([signal.SIGCONT] if platform_compat.IS_POSIX else [])]
    assert host["signals"] == [("pid", 4242, sig) for sig in signals]


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        (["--expect-pid", "4242"], {"expect_pid": 4242, "keeps_grants": False}),
        (["--expect-pid", "4242", "--keeps-grants"], {"expect_pid": 4242, "keeps_grants": True}),
        (["--keeps-grants"], {"expect_pid": None, "keeps_grants": True}),
    ],
)
def test_the_cli_passes_expect_pid_and_keeps_grants_through(monkeypatch, extra, expected) -> None:
    seen = {}
    monkeypatch.setattr(
        cli_server,
        "_stop",
        lambda port, expect_pid=None, keeps_grants=False: seen.update(
            port=port, expect_pid=expect_pid, keeps_grants=keeps_grants
        ),
    )
    monkeypatch.setattr("sys.argv", ["kirocrew", "stop", "--port", "5476", *extra])
    cli.main()
    assert seen == {"port": 5476, **expected}


# ``--expect-pid`` with ``--keeps-grants``: the desktop app's Stop and restart of
# an older gateway on Linux. It keeps the port stop's refusals, and where no
# pidfd pins the signal it ends the pid through the authenticated shutdown.


@pytest.fixture
def pair(host, monkeypatch):
    """No desktop app and no held-off work; the shutdown the stop asks for is recorded."""
    host["supervisor"] = None
    host["held_off"] = None
    host["shutdowns"] = []
    host["shutdown_ok"] = True

    def held_off(port):
        host.setdefault("held_off_asks", []).append(port)
        if host["held_off"] is not None:
            raise SystemExit(cli_server.EXIT_HELD_OFF)

    def request(port, *, expect_pid=None):
        host["shutdowns"].append((port, expect_pid))
        return host["shutdown_ok"]

    monkeypatch.setattr(
        cli_server, "desktop_app_supervisor", lambda port, *, explicit_port: host["supervisor"]
    )
    monkeypatch.setattr(cli_server, "_refuse_if_held_off", held_off)
    monkeypatch.setattr(cli_server, "_request_gateway_shutdown", request)
    return host


def _pair_stop():
    cli_server._stop(5476, expect_pid=4242, keeps_grants=True)


def _assert_pair_refused(host, sel_rec, capsys, reason, code=1):
    with pytest.raises(SystemExit) as exc:
        _pair_stop()
    assert exc.value.code == code
    assert host["signals"] == [], "a refusal sends no signal"
    assert host["shutdowns"] == [], "a refusal asks for no shutdown"
    assert sel_rec.calls[-1]["outcome"] == "denied"
    assert f"reason={reason}" in sel_rec.calls[-1]["resources"]


def test_the_pair_refuses_a_gateway_another_desktop_app_supervises(pair, sel_rec, capsys) -> None:
    pair["supervisor"] = (4242, 900)
    _assert_pair_refused(pair, sel_rec, capsys, "desktop_app_supervised")
    assert "Quit the app to stop the gateway" in capsys.readouterr().out


def test_the_pair_is_held_off_by_a_removal_or_a_cutover(pidfd_host, pair, sel_rec) -> None:
    pair["held_off"] = "removal_in_progress"
    with pytest.raises(SystemExit) as exc:
        _pair_stop()
    assert exc.value.code == cli_server.EXIT_HELD_OFF
    assert pair["signals"] == [] and pair["shutdowns"] == []


def test_the_pair_with_a_pidfd_signals_through_it(pidfd_host, pair, sel_rec, capsys) -> None:
    _pair_stop()
    assert pair["signals"] == [("pidfd", 900 + 4242, signal.SIGTERM)]
    assert pair["shutdowns"] == []
    assert pair["held_off_asks"] == [5476]
    assert "via=expect_pid" in sel_rec.calls[-1]["resources"]


def _assert_ended_by_shutdown(host, sel_rec, capsys, reason):
    _pair_stop()
    assert host["signals"] == [], "no signal: the gateway is asked to stop itself"
    assert host["shutdowns"] == [(5476, 4242)], "the shutdown is pinned to the checked pid"
    assert "Requested graceful shutdown" in capsys.readouterr().out
    allowed = sel_rec.calls[-1]
    assert allowed["outcome"] == "allowed"
    assert f"via=api reason={reason} expect_pid=4242" in allowed["resources"]


def test_the_pair_without_a_pidfd_ends_the_pid_through_the_shutdown(pair, sel_rec, capsys) -> None:
    _assert_ended_by_shutdown(pair, sel_rec, capsys, "expect_pid_no_pidfd")


@pytest.mark.parametrize("error", [OSError(38, "ENOSYS"), PermissionError(1, "EPERM"), OSError()])
def test_the_pair_whose_pidfd_cannot_open_ends_the_pid_through_the_shutdown(
    pidfd_host, pair, sel_rec, capsys, monkeypatch, error
) -> None:
    def refuse_open(pid):
        raise error

    monkeypatch.setattr(os, "pidfd_open", refuse_open, raising=False)
    _assert_ended_by_shutdown(pair, sel_rec, capsys, "expect_pid_no_pidfd")


@pytest.mark.parametrize("code", [errno.ENOSYS, errno.EPERM])
def test_the_pair_whose_pidfd_cannot_signal_ends_the_pid_through_the_shutdown(
    pidfd_host, pair, sel_rec, capsys, code
) -> None:
    pair["kill_error"] = OSError(code, "refused")
    _assert_ended_by_shutdown(pair, sel_rec, capsys, "expect_pid_no_pidfd")
    assert pair["closed"] == [900 + 4242]


def test_the_pair_with_an_unrecognised_command_line_ends_the_pid_through_the_shutdown(
    pidfd_host, pair, sel_rec, capsys
) -> None:
    pair["kirocrew"] = False
    _assert_ended_by_shutdown(pair, sel_rec, capsys, "expect_pid_not_kirocrew")
    assert pair["closed"] == [900 + 4242]


def test_the_pair_without_a_pidfd_refuses_a_listener_that_replaced_the_pid(
    pair, sel_rec, capsys
) -> None:
    pair["listeners"] = [5151]
    _assert_pair_refused(pair, sel_rec, capsys, "listener_mismatch")


def test_the_pair_without_a_pidfd_refuses_a_pid_that_does_not_hold_the_lock(
    pair, sel_rec, capsys
) -> None:
    pair["lock"] = LockHolder(pid=5151, alive=True, source="flock_owner")
    _assert_pair_refused(pair, sel_rec, capsys, "lock_holder_mismatch")


def test_a_shutdown_the_gateway_does_not_accept_is_a_refusal(pair, sel_rec, capsys) -> None:
    pair["shutdown_ok"] = False
    with pytest.raises(SystemExit) as exc:
        _pair_stop()
    assert exc.value.code == 1
    assert pair["signals"] == []
    assert pair["shutdowns"] == [(5476, 4242)]
    assert "reason=shutdown_refused" in sel_rec.calls[-1]["resources"]
    assert "Not signalling anything" in capsys.readouterr().out


def test_expect_pid_alone_keeps_its_refusals_and_asks_nothing_else(pair, sel_rec, capsys) -> None:
    pair["supervisor"] = (4242, 900)
    _assert_refused(pair, sel_rec, capsys, "unpinnable_platform")
    assert "held_off_asks" not in pair
    assert pair["shutdowns"] == []


# The pinned shutdown's peer check: the connection that carries the secret must
# reach the checked pid, not only the gateway recorded for the port, so a
# gateway that replaced it and wrote its own record in between is refused.


class _Resp:
    status = 200

    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self, _n: int = -1) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        return None


class _ConnectedTcp:
    def getsockname(self):
        return ("127.0.0.1", 40000)

    def getpeername(self):
        return ("127.0.0.1", 5476)


@pytest.fixture
def replaced_gateway(monkeypatch, tmp_path, sel_rec):
    """Pid 5151 replaced 4242 on port 5476 and recorded itself; every send is recorded."""
    from kiro_crew import cli_server_peer
    from kiro_crew.mcp_gateway.socketsec import PeerCredResult

    sent: list[str] = []
    monkeypatch.setattr(cli_server, "read_local_secret", lambda _port, **_kw: "s3cr3t")
    monkeypatch.setattr(cli_server, "_recorded_gateway_pid", lambda _port: 5151)
    monkeypatch.setattr(cli_server, "check_peer_is_self", lambda _s: PeerCredResult.MATCH)
    monkeypatch.setattr(cli_server, "get_peer_pid", lambda _s: 5151)
    monkeypatch.setattr(cli_server_peer, "_connected_tcp_peer_pid", lambda _s: 5151)
    # The owner of the made-up pid is this account on every OS: the uid on POSIX,
    # the access-token owner SID on Windows. The platform flag is left alone.
    monkeypatch.setattr(platform_compat, "process_owner_uid", lambda _pid: os.getuid())
    monkeypatch.setattr(platform_compat, "current_user_sid", lambda: "S-1-5-21-me")
    monkeypatch.setattr(platform_compat, "process_owner_sid", lambda _pid: "S-1-5-21-me")

    def unix(req, timeout, *, socket_path, verify_peer):
        verify_peer(object())
        sent.append("unix")
        return _Resp(b'{"ok": true, "shutting_down": true}')

    def tcp(req, timeout, *, verify_peer):
        verify_peer(_ConnectedTcp())
        sent.append("tcp")
        return _Resp(b'{"ok": true, "shutting_down": true}')

    monkeypatch.setattr(cli_server, "unix_socket_urlopen", unix)
    monkeypatch.setattr(cli_server, "tcp_verified_urlopen", tcp)

    def use_socket(present: bool) -> None:
        sock_file = tmp_path / "gw.sock"
        if present:
            sock_file.write_bytes(b"")
        monkeypatch.setattr(cli_server, "dashboard_socket_path", lambda _p: sock_file)

    return sent, use_socket


@pytest.mark.skipif(
    not hasattr(__import__("socket"), "AF_UNIX"), reason="drives the AF_UNIX peer-verified send"
)
def test_the_pinned_shutdown_over_the_socket_refuses_a_peer_that_is_not_the_pid(
    replaced_gateway, sel_rec
) -> None:
    sent, use_socket = replaced_gateway
    use_socket(True)
    assert cli_server._request_gateway_shutdown(5476, expect_pid=4242) is False
    assert sent == [], "the secret never reaches the replacement"
    assert sel_rec.calls[-1]["outcome"] == "denied"
    assert cli_server._request_gateway_shutdown(5476, expect_pid=5151) is True
    assert sent == ["unix"]


def test_the_pinned_shutdown_over_tcp_refuses_a_peer_that_is_not_the_pid(
    replaced_gateway, sel_rec
) -> None:
    sent, use_socket = replaced_gateway
    use_socket(False)
    assert cli_server._request_gateway_shutdown(5476, expect_pid=4242) is False
    assert sent == [], "the secret never reaches the replacement"
    assert sel_rec.calls[-1]["outcome"] == "denied"
    assert cli_server._request_gateway_shutdown(5476, expect_pid=5151) is True
    assert sent == ["tcp"]
