"""The sign-in callback guard covers ``[::1]`` as well as ``127.0.0.1`` (#52290).

The callback URL says ``localhost``, which a client may send to ``[::1]`` first,
while the SSM tunnel binds IPv4 only. These tests use real loopback sockets on
ports the OS picks, and no AWS.
"""

from __future__ import annotations

import errno
import socket

import pytest

from kiro_crew.cloud import login, ssm


def _ipv6_loopback() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
            sock.bind(("::1", 0))
    except OSError:
        return False
    return True


needs_ipv6 = pytest.mark.skipif(not _ipv6_loopback(), reason="no IPv6 loopback on this host")


def _v6_listener() -> socket.socket:
    sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    sock.bind(("::1", 0))
    sock.listen()
    return sock


def _free_v6_port() -> int:
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
        sock.bind(("::1", 0))
        return sock.getsockname()[1]


class _Proc:
    def poll(self):
        return None


def _fake_login(monkeypatch, port: int) -> list[object]:
    """Script kiro-cli's output to name *port*; record port forwards opened."""
    monkeypatch.setattr(login, "is_logged_in", lambda *a, **k: False)
    forwards: list[object] = []

    def fake_run_command(_instance_id, command, *_args, **_kwargs):
        if login._LOGIN_PROCESS_PATTERN in command and "nohup" in command:
            return ssm.CommandResult("Success", "device flow unavailable", "", 0)
        if "mkfifo" in command:
            return ssm.CommandResult(
                "Success", f"Forward http://localhost:{port}/callback, then press Enter", "", 0
            )
        if "exec 4<>" in command:
            return ssm.CommandResult("Success", "Open https://auth.example.com/start?s=1", "", 0)
        raise AssertionError(command)

    def fake_open(*args, **_kwargs):
        forwards.append(args)
        return _Proc()

    monkeypatch.setattr(ssm, "run_command", fake_run_command)
    monkeypatch.setattr(ssm, "open_port_forward", fake_open)
    monkeypatch.setattr(ssm, "wait_for_local_port", lambda *_a, **_k: True)
    monkeypatch.setattr(ssm, "kill_port_forward", lambda _p: None)
    monkeypatch.setattr(login, "_open_browser", lambda _url: True)
    return forwards


def _bind_v6(port: int) -> None:
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.bind(("::1", port))


@needs_ipv6
def test_port_is_free_sees_a_listener_on_ipv6_loopback():
    with _v6_listener() as listener:
        port = listener.getsockname()[1]
        assert ssm.port_is_free(port, host="::1") is False


@needs_ipv6
def test_callback_refuses_a_port_held_only_on_ipv6_loopback(monkeypatch):
    with _v6_listener() as listener:
        port = listener.getsockname()[1]
        forwards = _fake_login(monkeypatch, port)

        prompt = login.start_device_login("i-0abc", "dev", "us-west-2", open_browser=False)

    assert "already in use" in prompt.error
    assert forwards == []
    assert prompt.port_forward is None


@needs_ipv6
def test_callback_holds_ipv6_loopback_until_close(monkeypatch):
    port = _free_v6_port()
    monkeypatch.setattr(ssm, "port_is_free", lambda *_a, **_k: True)
    forwards = _fake_login(monkeypatch, port)

    prompt = login.start_device_login("i-0abc", "dev", "us-west-2", open_browser=False)
    try:
        assert prompt.url == "https://auth.example.com/start?s=1"
        assert len(forwards) == 1
        with pytest.raises(OSError):
            _bind_v6(port)
    finally:
        prompt.close()
    _bind_v6(port)


def test_callback_proceeds_when_host_has_no_ipv6_loopback(monkeypatch):
    real_socket = socket.socket

    class _NoV6Sock:
        def __init__(self, *_a, **_k):
            pass

        def setsockopt(self, *_a):
            pass

        def bind(self, _addr):
            raise OSError(errno.EADDRNOTAVAIL, "Cannot assign requested address")

        def close(self):
            pass

    def factory(family=socket.AF_INET, *args, **kwargs):
        if family == socket.AF_INET6:
            return _NoV6Sock()
        return real_socket(family, *args, **kwargs)

    monkeypatch.setattr(ssm.socket, "socket", factory)
    monkeypatch.setattr(ssm, "port_is_free", lambda *_a, **_k: True)
    forwards = _fake_login(monkeypatch, 49153)

    prompt = login.start_device_login("i-0abc", "dev", "us-west-2", open_browser=False)

    assert prompt.error == ""
    assert prompt.url == "https://auth.example.com/start?s=1"
    assert len(forwards) == 1
    assert prompt.v6_hold is None
