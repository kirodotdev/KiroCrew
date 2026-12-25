"""A sign-in whose redirect names ``localhost`` holds both loopback addresses.

A client may try ``[::1]`` first for ``localhost``, so a ``127.0.0.1``-only
listener would leave the other address to any local process. Real
ephemeral loopback ports are bound; the no-IPv6 case replaces ``TCPSite.start``
for ``::1`` only.
"""

from __future__ import annotations

import asyncio
import errno
import socket
from types import SimpleNamespace

import pytest

from kiro_crew.connections import crew_oauth
from kiro_crew.connections.crew_oauth import CrewOAuthError


def _has_v6_loopback() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
            sock.bind(("::1", 0))
    except OSError:
        return False
    return True


needs_v6 = pytest.mark.skipif(not _has_v6_loopback(), reason="no IPv6 loopback here")


def _v6_socket() -> socket.socket:
    sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    return sock


def _v6_bind_error(port: int) -> int | None:
    """The errno a fresh ``[::1]:<port>`` bind gets, ``None`` when it binds."""
    with _v6_socket() as sock:
        try:
            sock.bind(("::1", port))
        except OSError as exc:
            return exc.errno
    return None


def _v4_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


@needs_v6
def test_a_localhost_sign_in_holds_the_v6_loopback_too():
    async def _run():
        sign_in = crew_oauth.SignIn("slack")
        try:
            await sign_in._bind(0, "/callback", localhost=True)
            port = sign_in.bound_port
            return port, _v6_bind_error(port)
        finally:
            await sign_in.shutdown()

    port, err = asyncio.run(_run())
    assert port > 0
    assert err == errno.EADDRINUSE


@needs_v6
def test_a_held_v6_loopback_refuses_and_frees_the_v4_port():
    holder = _v6_socket()
    try:
        holder.bind(("::1", 0))
        holder.listen()
        port = holder.getsockname()[1]

        async def _run():
            sign_in = crew_oauth.SignIn("slack")
            try:
                await sign_in._bind(port, "/callback", localhost=True)
            finally:
                await sign_in.shutdown()

        with pytest.raises(CrewOAuthError) as err:
            asyncio.run(_run())
        assert err.value.code == "callback_port_busy"
        assert _v4_free(port)
    finally:
        holder.close()


def test_a_refused_v6_bind_names_the_port(monkeypatch):
    real_bind = socket.socket.bind
    tried: list[int] = []

    def _bind(self, address):
        if address[0] == "::1":
            tried.append(address[1])
            raise OSError(errno.EADDRINUSE, "address in use")
        return real_bind(self, address)

    # At the socket, so this runs on a host with no IPv6 loopback as well.
    monkeypatch.setattr(socket.socket, "bind", _bind)

    async def _run():
        sign_in = crew_oauth.SignIn("slack")
        try:
            await sign_in._bind(0, "/callback", localhost=True)
        finally:
            await sign_in.shutdown()

    with pytest.raises(CrewOAuthError) as err:
        asyncio.run(_run())
    assert err.value.code == "callback_port_busy"
    assert len(tried) == 1
    assert getattr(err.value, "port", None) == tried[0]


@pytest.mark.parametrize("code", [errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT])
def test_no_v6_loopback_keeps_the_v4_listener(monkeypatch, code):
    real_bind = socket.socket.bind

    def _bind(self, address):
        if address[0] == "::1":
            raise OSError(code, "no IPv6 loopback")
        return real_bind(self, address)

    # At the socket, as a host without IPv6 loopback answers: asyncio's own
    # create_server swallows EADDRNOTAVAIL, so a patch above it proves nothing.
    monkeypatch.setattr(socket.socket, "bind", _bind)

    async def _run():
        sign_in = crew_oauth.SignIn("slack")
        try:
            await sign_in._bind(0, "/callback", localhost=True)
            return sign_in.bound_port, list(sign_in._runner.addresses)
        finally:
            await sign_in.shutdown()

    port, addresses = asyncio.run(_run())
    assert port > 0
    assert [a[0] for a in addresses] == ["127.0.0.1"]


@needs_v6
def test_a_127_redirect_binds_v4_only():
    async def _run():
        sign_in = crew_oauth.SignIn("github")
        try:
            await sign_in._bind(0, "/callback")
            port = sign_in.bound_port
            return _v6_bind_error(port), list(sign_in._runner.addresses)
        finally:
            await sign_in.shutdown()

    err, addresses = asyncio.run(_run())
    assert err is None
    assert [a[0] for a in addresses] == ["127.0.0.1"]


@pytest.mark.parametrize(("host", "localhost"), [("localhost", True), ("127.0.0.1", False)])
def test_start_passes_the_registered_host(monkeypatch, host, localhost):
    from kiro_crew.connections import registry

    real = registry.get_provider("slack")
    assert real is not None
    provider = {**real, "auth": {**real["auth"], "redirect_host": host}}
    monkeypatch.setattr(registry, "get_provider", lambda slug: provider)
    monkeypatch.setattr(crew_oauth, "_client", lambda slug: SimpleNamespace(client_id="cid"))
    monkeypatch.setattr(crew_oauth, "authorize_url", lambda *a: "https://vendor/auth")
    calls = []

    async def _bind(self, port, path, *, localhost=False):
        calls.append((port, path, localhost))

    monkeypatch.setattr(crew_oauth.SignIn, "_bind", _bind)

    async def _run():
        return await crew_oauth.SignIn("slack").start()

    asyncio.run(_run())
    assert calls == [(48106, registry.CALLBACK_PATH, localhost)]
