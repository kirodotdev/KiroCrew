"""Scenario b: a remote MCP server behind OAuth signs in with the client the user declared.

The user's ``mcp.json`` declares one remote server, ``e2e-oauth``, on the loopback
:class:`oauth_fake.OAuthFake`, with ``oauth.clientId``, ``oauth.redirectUri`` and
``oauthScopes``. The server answers ``401`` until it sees the token its own
authorization server issued. The driver starts Crew's sign-in for that server
(``begin_mcp_sign_in``), takes the consent URL Crew hands the session, and plays the
browser: one GET of the URL, then one GET of the redirect it answers with, which lands
on the engine's own callback listener. So:

- the authorize request carries the declared client id, scope and redirect URI, and
  an S256 code challenge;
- the engine exchanges the code (the fake checks the PKCE verifier) and lists the
  server's tools with the issued token;
- Crew's grant store holds the sign-in afterwards.
"""

from __future__ import annotations

import asyncio
import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

SERVER = "e2e-oauth"
CLIENT_ID = "crew-e2e-client"
SCOPE = "e2e.read"
#: Bounds on the consent URL's arrival and on the signed-in ``tools/list``; with the
#: driver's spawn, session and kill bounds they stay under its process deadline.
WAIT_S = 45.0


def free_loopback_port() -> int:
    """A port the kernel just handed out on 127.0.0.1, for the declared redirect URI."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def redirect_uri(port: int) -> str:
    return f"http://127.0.0.1:{port}/oauth/callback"


def write_config(kiro_home: Path, origin: str, redirect: str) -> Path:
    """The user's ``settings/mcp.json`` under ``KIRO_HOME``, where Crew reads it."""
    server = {
        "url": origin + "/mcp",
        "oauth": {"clientId": CLIENT_ID, "redirectUri": redirect},
        "oauthScopes": [SCOPE],
    }
    settings = kiro_home / "settings"
    settings.mkdir(parents=True, exist_ok=True)
    path = settings / "mcp.json"
    path.write_text(json.dumps({"mcpServers": {SERVER: server}}), encoding="utf-8")
    return path


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _get(url: str) -> tuple[int, str]:
    """One GET with no proxy and no redirect followed: the status and ``Location``."""
    host = urllib.parse.urlsplit(url).hostname
    if host not in ("127.0.0.1", "localhost"):
        raise RuntimeError(f"refusing a browser step outside loopback ({host})")
    try:
        with _OPENER.open(url, timeout=30) as reply:  # flake-ok: bounds a loopback GET
            return reply.status, reply.headers.get("Location", "")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Location", "")


def play_browser(consent_url: str) -> dict[str, Any]:
    """The user's browser: open the consent URL, follow its one redirect."""
    status, location = _get(consent_url)
    out: dict[str, Any] = {"authorize_status": status}
    if status == 302 and location:
        out["callback_status"] = _get(location)[0]
    return out


#: A reserved example host (RFC 2606) the consent URL's https form is given.
HTTPS_HOST = "auth.example.com"


def https_form(url: str, origin: str) -> str | None:
    """*url* on https at :data:`HTTPS_HOST` with no port, same path and query; None
    when *url* is not on *origin*."""
    if not url.startswith(origin + "/"):
        return None
    return f"https://{HTTPS_HOST}" + url[len(origin) :]


class GateStandIn:
    """Crew's consent-link gate for one run, standing in only for its discovery fetch.

    Crew approves a consent endpoint by fetching the server's OAuth metadata over
    https on the default port, which a loopback fake cannot serve. For a URL on the
    fake's *origin* and its advertised authorization path alone, this asks the real gate about the URL's https form: once
    without an approval (recorded), then after recording the approval with Crew's
    own ``record_discovered_oauth_endpoint``, and returns that second answer. It
    also records the real gate's answer for the raw loopback URL. Any other URL
    goes to the real gate unchanged. ``close()`` removes the approval.
    """

    def __init__(self, origin: str, authorize_path: str) -> None:
        from kiro_crew.acp import runtime_host_requests

        self.origin = origin
        self.authorize_path = authorize_path
        self.answers: dict[str, bool] = {}
        self._module = runtime_host_requests
        self._real = runtime_host_requests._banner_gate_refuses
        self._key: tuple[str, str, str] | None = None

    async def __call__(self, server_name: str, url: str) -> bool:
        from kiro_crew.security.exfil_oauth import record_discovered_oauth_endpoint

        swapped = https_form(url, self.origin)
        path = urllib.parse.urlsplit(swapped).path if swapped is not None else None
        if swapped is None or path != self.authorize_path:
            return await self._real(server_name, url)
        if self._key is None:
            # The first link alone shows the gate before and after the approval.
            self.answers["raw_refused"] = await self._real(server_name, url)
            self.answers["https_refused_unapproved"] = await self._real(server_name, swapped)
            self.answers["approval_recorded"] = record_discovered_oauth_endpoint(
                HTTPS_HOST, path, mcp_url=self.origin + "/mcp", server_name=server_name
            )
            self._key = (HTTPS_HOST, path, server_name)
        refused = await self._real(server_name, swapped)
        self.answers.setdefault("https_refused_approved", refused)
        return refused

    def install(self) -> None:
        self._module._banner_gate_refuses = self

    def close(self) -> None:
        from kiro_crew.security import exfil_oauth

        self._module._banner_gate_refuses = self._real
        if self._key is not None:
            exfil_oauth._OAUTH_DISCOVERED_ENDPOINTS.pop(self._key, None)


async def sign_in(runtime, session_id: str, fake) -> dict[str, Any]:
    """Crew's explicit sign-in for :data:`SERVER`, through to a signed-in ``tools/list``."""
    authorize = urllib.parse.urlsplit(fake.metadata()["authorization_endpoint"]).path
    gate = GateStandIn(fake.origin, authorize)
    gate.install()
    try:
        seen = await _sign_in(runtime, session_id, fake)
    finally:
        gate.close()
    seen["gate"] = gate.answers
    return seen


async def _sign_in(runtime, session_id: str, fake) -> dict[str, Any]:
    from kiro_crew.testing.wait import async_wait_until

    seen: dict[str, Any] = {}
    urls: list[str] = []

    def hook(frame) -> bool:
        params = frame.params if isinstance(frame.params, dict) else {}
        if isinstance(params.get("oauthUrl"), str):
            urls.append(params["oauthUrl"])
        return True

    runtime.set_mcp_consent_hook(session_id, hook)
    seen["sign_in_started"] = runtime.begin_mcp_sign_in(session_id, SERVER)
    if not seen["sign_in_started"]:
        return seen
    try:
        await async_wait_until(
            lambda: bool(urls), timeout=WAIT_S  # flake-ok: bounds a real engine step
        )
    except AssertionError:
        seen["consent_url"] = None
        return seen
    seen["consent_url"] = urls[0]
    seen.update(await asyncio.to_thread(play_browser, urls[0]))

    def listed() -> bool:
        return any(c.get("rpc") == "tools/list" and c["bearer_ok"] for c in fake.calls)

    try:
        await async_wait_until(
            listed, timeout=WAIT_S, off_loop=True  # flake-ok: bounds a real engine step
        )
        seen["signed_in_list"] = True
    except AssertionError:
        seen["signed_in_list"] = False
    return seen


def _grant_files(crew_home: Path) -> list[str]:
    vault = crew_home / "kas" / "mcp-grants"
    if not vault.is_dir():
        return []
    files = (p for p in vault.rglob("*") if p.is_file() and p.suffix != ".lock")
    return sorted(p.relative_to(crew_home).as_posix() for p in files)


def findings(fake, redirect: str, crew_home: Path) -> dict[str, Any]:
    """What the fake and Crew's grant store show after the run."""
    asks = [c["query"] for c in fake.calls if c["path"] == "/authorize"]
    first = asks[0] if asks else {}
    tokens = [c for c in fake.calls if c["path"] == "/token"]
    return {
        "authorize_requests": len(asks),
        "authorize_client_id": first.get("client_id"),
        "authorize_scope": first.get("scope"),
        "authorize_redirect_uri": first.get("redirect_uri"),
        "authorize_redirect_as_declared": first.get("redirect_uri") == redirect,
        "authorize_challenge_method": first.get("code_challenge_method"),
        "authorize_has_state": bool(first.get("state")),
        "authorize_has_challenge": bool(first.get("code_challenge")),
        "token_statuses": [c["status"] for c in tokens],
        "token_client_ids": [c["form"].get("client_id") for c in tokens],
        "unauthorized_mcp": sum(c["path"] == "/mcp" and c["status"] == 401 for c in fake.calls),
        "signed_in_rpcs": [
            c.get("rpc") for c in fake.calls if c["path"] == "/mcp" and c["bearer_ok"]
        ],
        "grant_files": _grant_files(crew_home),
        "oauth_paths": sorted({c["path"] for c in fake.calls}),
    }
