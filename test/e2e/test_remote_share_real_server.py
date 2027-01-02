"""Opt-in E2E: many agent runtimes list a real remote MCP server's tools over ONE session.

The unit suite (``test/test_remote_share.py``) runs the share against a loopback
server. This module runs it against a real hosted Streamable HTTP MCP server, with no
fake on the server's side: one gateway share (``mcp_gateway.remote_share``, its
production aiohttp client pinned to the vetted url) behind the share route, and
:data:`RUNTIMES_ENV` (default 13) runtime bridges (``kas_share_bridge.ShareBridge``),
each in a process of its own as each KAS engine is, that initialize and list tools.
Every one must get the server's tool list, and the share must have opened exactly one
upstream session. A server that caps sessions per person (8 is a real cap) would
refuse the runtimes past its cap if each opened its own.

Dark unless :data:`URL_ENV` and :data:`HELPER_ENV` are set:

* ``KIROCREW_E2E_REMOTE_MCP_URL``: the server's MCP url.
* ``KIROCREW_E2E_REMOTE_MCP_HELPER``: a JSON argv list run once per bearer, printing
  ``{"Authorization": "Bearer <token>"}`` as a ``headersHelper`` does; run with
  ``KIROCREW_MCP_TARGET_URL`` set to the url. Its output is never printed.

The upstream session is ended (DELETE) when the test ends.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import secrets
import subprocess
import sys
import threading

import pytest

from kiro_crew.mcp_gateway import remote_share
from kiro_crew.mcp_gateway.remote_sign_in import HELPER_TARGET_ENV
from kiro_crew.testing.wait import default_timeout

URL_ENV = "KIROCREW_E2E_REMOTE_MCP_URL"
HELPER_ENV = "KIROCREW_E2E_REMOTE_MCP_HELPER"
RUNTIMES_ENV = "KIROCREW_E2E_REMOTE_MCP_RUNTIMES"

pytestmark = pytest.mark.skipif(
    not (os.environ.get(URL_ENV) and os.environ.get(HELPER_ENV)),
    reason=f"Real remote MCP E2E. Set {URL_ENV} and {HELPER_ENV} to run.",
)

#: One runtime: its own process and its own bridge, initialize then tools/list.
_RUNTIME = r"""
import io, json, os, sys
from kiro_crew.kas_share_bridge import ShareBridge
out = io.BytesIO()
headers = {"X-Crew-Share-Token": os.environ.pop("KIROCREW_E2E_SHARE_TOKEN")}
bridge = ShareBridge(sys.argv[1], headers, server="remote", out=out, err=sys.stderr)
bridge.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {},
    "clientInfo": {"name": "kirocrew-e2e-runtime", "version": "1"}}}).encode())
bridge.send(b'{"jsonrpc":"2.0","method":"notifications/initialized"}')
bridge.send(b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}')
bridge.close()
sys.stdout.write(out.getvalue().decode())
"""


class _HelperTokens:
    """Bearers from the helper argv, kept as the production reader keeps them (one run
    serves every send) until ``refused`` makes the next read run it again."""

    def __init__(self, url: str, argv: list[str], cwd: str) -> None:
        self._url, self._argv, self._cwd = url, argv, cwd
        self.runs = 0
        self._kept: object = None
        self._lock: "asyncio.Lock | None" = None

    async def __call__(self):
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if self._kept is None:
                self._kept = await self._run()
            return self._kept

    async def _run(self):
        self.runs += 1
        done = await asyncio.to_thread(
            subprocess.run,
            self._argv,
            env={**os.environ, HELPER_TARGET_ENV: self._url},
            cwd=self._cwd,
            capture_output=True,
            timeout=default_timeout(),
            check=False,
        )
        try:
            value = json.loads(done.stdout).get("Authorization", "")
        except (ValueError, AttributeError):
            value = ""
        scheme, _, token = value.partition(" ")
        if done.returncode != 0 or scheme.lower() != "bearer" or not token:
            pytest.fail(f"the helper gave no bearer (exit {done.returncode})")
        return type("T", (), {"access_token": token.strip(), "revision": f"run-{self.runs}"})()

    def refused(self, revision: str) -> None:
        if getattr(self._kept, "revision", None) == revision:
            self._kept = None


def test_every_runtime_lists_the_real_servers_tools_over_one_session(tmp_path):
    from aiohttp import web

    url = os.environ[URL_ENV]
    argv = json.loads(os.environ[HELPER_ENV])
    runtimes = int(os.environ.get(RUNTIMES_ENV) or 13)
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    share = remote_share.SharedRemoteSession(
        url, "remote", _HelperTokens(url, argv, str(tmp_path)), remote_share._client_factory(url)
    )

    # The loopback listener stands in for the owner-only route: it serves only this run's
    # runtimes, which get a per-run token in their environment, so no other local
    # process can use the operator's sign-in through it.
    run_token = secrets.token_urlsafe(32)

    async def route(request):
        if not hmac.compare_digest(request.headers.get("X-Crew-Share-Token", ""), run_token):
            return web.Response(status=403)
        return await remote_share.serve(share, request)

    async def start():
        app = web.Application()
        app.router.add_post("/share", route)
        app.router.add_delete("/share", route)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        return runner, f"http://127.0.0.1:{port}/share"

    runner, share_url = asyncio.run_coroutine_threadsafe(start(), loop).result(default_timeout())
    # The runtimes run in tmp_path, so they find this checkout's package by absolute path.
    import kiro_crew

    src = os.path.dirname(os.path.dirname(os.path.abspath(kiro_crew.__file__)))
    procs: list[subprocess.Popen] = []
    try:
        for _ in range(runtimes):
            # Tracked as soon as each starts, so the finally below reaps every one.
            procs.append(
                subprocess.Popen(
                    [sys.executable, "-c", _RUNTIME, share_url],
                    env={**os.environ, "KIROCREW_E2E_SHARE_TOKEN": run_token, "PYTHONPATH": src},
                    cwd=str(tmp_path),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    encoding="utf-8",
                )
            )
        results = [p.communicate(timeout=default_timeout()) for p in procs]
        listed = []
        for (stdout, stderr), proc in zip(results, procs):
            lines = [json.loads(line) for line in stdout.splitlines() if line.strip()]
            answer = next((m for m in lines if m.get("id") == 2), None)
            assert proc.returncode == 0 and answer is not None, (stdout, stderr[-2000:])
            assert "result" in answer, lines
            listed.append(sorted(t["name"] for t in answer["result"]["tools"]))
        assert all(names and names == listed[0] for names in listed), listed
        assert share.sessions_started == 1, "one upstream session for every runtime"
        print(
            f"{runtimes} runtimes listed {len(listed[0])} tools over "
            f"{share.sessions_started} upstream session"
        )
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
            proc.communicate()

        async def stop():
            await share.close()
            await runner.cleanup()

        asyncio.run_coroutine_threadsafe(stop(), loop).result(default_timeout())
        loop.call_soon_threadsafe(loop.stop)
        thread.join(default_timeout())
        loop.close()
