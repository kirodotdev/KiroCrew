"""A refused or held OAuth callback bind logs the OS errno; the reason stays the same.

``TCPSite.start`` is replaced to raise the errors Windows gives, so no real port
is refused; the free-port case binds a real ephemeral loopback port.
"""

from __future__ import annotations

import asyncio
import logging

import pytest
from aiohttp import web

from kiro_crew.connections import crew_oauth, crew_oauth_dcr
from kiro_crew.connections.crew_oauth import CrewOAuthError

# 10013: WSAEACCES, a bind in a Windows excluded port range; 13: EACCES;
# 10048: WSAEADDRINUSE, a held port.
_ERRNOS = (10013, 13, 10048)


def _refuse(monkeypatch, errno):
    async def _start(self):
        raise OSError(errno, "bind refused")

    monkeypatch.setattr(web.TCPSite, "start", _start)


def _bind_records(caplog):
    return [r.getMessage() for r in caplog.records if "loopback bind refused" in r.getMessage()]


@pytest.mark.parametrize("errno", _ERRNOS)
def test_sign_in_bind_logs_the_port_and_errno(monkeypatch, caplog, errno):
    _refuse(monkeypatch, errno)

    async def _run():
        sign_in = crew_oauth.SignIn("github")
        try:
            await sign_in._bind(49680, "/callback")
        finally:
            await sign_in.shutdown()

    with caplog.at_level(logging.WARNING, logger=crew_oauth.__name__):
        with pytest.raises(CrewOAuthError) as err:
            asyncio.run(_run())
    assert err.value.code == "callback_port_busy"
    assert getattr(err.value, "port", None) == 49680
    assert _bind_records(caplog) == [
        f"Crew OAuth loopback bind refused for github: port 49680, errno={errno}"
    ]


@pytest.mark.parametrize("errno", _ERRNOS)
def test_shared_listener_bind_logs_the_port_and_errno(monkeypatch, caplog, errno):
    _refuse(monkeypatch, errno)

    async def _handler(request):
        return None

    with caplog.at_level(logging.WARNING, logger=crew_oauth_dcr.__name__):
        with pytest.raises(CrewOAuthError) as err:
            asyncio.run(crew_oauth_dcr.listen("state", _handler, slug="stripe"))
    assert err.value.code == "callback_port_busy"
    assert getattr(err.value, "port", None) == crew_oauth_dcr.DCR_CALLBACK_PORT
    assert _bind_records(caplog) == [
        f"Crew OAuth loopback bind refused for stripe: port "
        f"{crew_oauth_dcr.DCR_CALLBACK_PORT}, errno={errno}"
    ]
    assert "runner" not in crew_oauth_dcr._listener


def test_a_free_port_binds_and_logs_nothing(caplog):
    async def _run():
        sign_in = crew_oauth.SignIn("github")
        try:
            await sign_in._bind(0, "/callback")
            return sign_in.bound_port
        finally:
            await sign_in.shutdown()

    with caplog.at_level(logging.WARNING):
        port = asyncio.run(_run())
    assert port > 0
    assert _bind_records(caplog) == []
