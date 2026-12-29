"""The remote-dashboard rung asks the remote's own 127.0.0.1, never a proxy.

Rung 2 of the failure-diagnosis ladder runs ``curl`` on the remote host against
``http://127.0.0.1:<port>/api/status`` (``_status_curl``). ``curl`` reads
``http_proxy``, and ``no_proxy=localhost`` does not cover ``127.0.0.1``, so on a
remote whose environment sets a proxy the probe graded the proxy's answer: a
proxy that refuses loopback with a 403 page made a stopped gateway read as up,
and an unreachable proxy made a running one read as down. Kiro Crew's own
loopback calls turn proxies off (``loopback_http.loopback_urlopen``); this probe
is the copy that did not.

The "remote" here is a local POSIX shell standing in for ``ssh <host>`` and for the SSM
command runner, so the real snippet runs through the real ``curl``.
"""

from __future__ import annotations

import asyncio
import http.server
import os
import shutil
import socket
import subprocess
import threading
from types import SimpleNamespace

import pytest
from loopback_servers import LoopbackThreadingHTTPServer

from kiro_crew.instances import diagnostics
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(
    shutil.which("curl") is None, reason="runs the real remote snippet with curl"
)

_PROXY_VARS = frozenset({"http_proxy", "https_proxy", "all_proxy", "no_proxy"})


class _Dashboard(http.server.BaseHTTPRequestHandler):
    """A running gateway: /api/status answers its auth gate."""

    def do_GET(self):  # noqa: N802
        self.send_response(401)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        return None


class _RefusingProxy(_Dashboard):
    """A forward proxy that refuses to fetch loopback targets (a 403 error page)."""

    hits: list[str]

    def do_GET(self):  # noqa: N802
        type(self).hits.append(self.path)
        body = b"<html><body>Access Denied</body></html>"
        self.send_response(403)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def serve():
    started = []

    def _start(handler):
        httpd = LoopbackThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        started.append(httpd)
        return httpd.server_address[1]

    yield _start
    for httpd in started:
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture
def closed_port():
    """A loopback port nothing listens on, held bound so no other test can take it.

    A host whose endpoint agent answers every loopback port breaks this (see
    testing-conventions, "A port nothing listens on"); CI runners do not.
    """
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        yield s.getsockname()[1]


@pytest.fixture
def remote_env(tmp_path):
    """The remote shell's environment: a throwaway HOME and a proxy, as a profile sets."""

    def _set(proxy_url: str | None) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k.lower() not in _PROXY_VARS}
        for name in ("KIROCREW_HOME", "CURL_HOME", "XDG_CONFIG_HOME"):
            env.pop(name, None)
        env["HOME"] = str(tmp_path)
        if proxy_url:
            env.update(http_proxy=proxy_url, HTTP_PROXY=proxy_url, no_proxy="localhost")
        return env

    return _set


def _ssh_stand_in(monkeypatch, shell: str, env: dict[str, str]) -> None:
    """``ssh <host> <cmd>`` becomes ``<shell> -c <cmd>`` in *env*."""
    monkeypatch.setattr(
        diagnostics,
        "_build_ssh_argv",
        lambda host, cmd, connect_timeout_secs=0: [shell, "-c", cmd],
    )

    async def _run_stdout(argv, timeout):
        done = await asyncio.to_thread(
            subprocess.run,
            argv,
            env=env,
            capture_output=True,
            text=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        return done.stdout if done.returncode == 0 else None

    monkeypatch.setattr(diagnostics, "_run_stdout", _run_stdout)


def _ssm_stand_in(monkeypatch, shell: str, env: dict[str, str]) -> None:
    async def _send(target, cmd, profile, region, run_as, timeout):
        done = await asyncio.to_thread(
            subprocess.run,
            [shell, "-c", cmd],
            env=env,
            capture_output=True,
            text=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        return SimpleNamespace(stdout=done.stdout, stderr=done.stderr, ok=done.returncode == 0)

    monkeypatch.setattr(diagnostics, "_send_over_ssm", _send)


@pytest.mark.asyncio
async def test_a_stopped_gateway_is_not_read_as_up_through_a_refusing_proxy(
    monkeypatch, serve, remote_env, closed_port, posix_test_shell
):
    hits: list[str] = []
    proxy_handler = type("_Proxy", (_RefusingProxy,), {"hits": hits})
    proxy = f"http://127.0.0.1:{serve(proxy_handler)}"
    _ssh_stand_in(monkeypatch, posix_test_shell, remote_env(proxy))

    assert await diagnostics._probe_remote_dashboard("box", closed_port) is False
    assert hits == []


@pytest.mark.asyncio
async def test_a_running_gateway_is_read_as_up_with_an_unreachable_proxy(
    monkeypatch, serve, remote_env, closed_port, posix_test_shell
):
    dashboard = serve(_Dashboard)
    _ssh_stand_in(monkeypatch, posix_test_shell, remote_env(f"http://127.0.0.1:{closed_port}"))

    assert await diagnostics._probe_remote_dashboard("box", dashboard) is True


@pytest.mark.asyncio
async def test_ssm_rung_reads_a_running_gateway_as_up_with_an_unreachable_proxy(
    monkeypatch, serve, remote_env, closed_port, posix_test_shell
):
    dashboard = serve(_Dashboard)
    _ssm_stand_in(monkeypatch, posix_test_shell, remote_env(f"http://127.0.0.1:{closed_port}"))

    code, _reason = await diagnostics._probe_remote_dashboard_ssm("i-0123456789abcdef0", dashboard)
    assert code == diagnostics.OK


@pytest.mark.asyncio
async def test_without_a_proxy_up_and_down_read_as_before(
    monkeypatch, serve, remote_env, closed_port, posix_test_shell
):
    _ssh_stand_in(monkeypatch, posix_test_shell, remote_env(None))

    assert await diagnostics._probe_remote_dashboard("box", serve(_Dashboard)) is True
    assert await diagnostics._probe_remote_dashboard("box", closed_port) is False
