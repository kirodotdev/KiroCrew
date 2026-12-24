"""The calls this gateway makes to a Kiro Crew Server.

Each call is made the way the relay viewer's control plane calls are
(:mod:`kiro_crew.relay_viewer.cps`): no credential from the environment
(``trust_env=False``), a proxy only when the environment names one, no
redirect followed, at most :data:`CALL_TIMEOUT_SECONDS`, an answer read to
:data:`ANSWER_MAX_BYTES`, host names resolved on the relay viewer's executor.
Nothing logged carries the token, a code or a body.

Every failure is a :class:`ServerRefused` with a typed code, so the dashboard
says a plain reason without reading the server's own words:

* ``UNREACHABLE``: no answer (DNS, connection, timeout, a redirect).
* ``NOT_A_SERVER``: an answer that is not a Kiro Crew Server ``/info``.
* ``SIGNED_OUT``: the server refused the token (revoked, expired, the person
  disabled): connect again.
* ``SERVER_ERROR``: a 5xx, or an answer that is not the JSON it should be.
* any other code is the server's own error code (``invalid_grant``,
  ``not_found``, ``token_limit``...), with its HTTP status.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any, Callable, Optional
from urllib.parse import quote, urlsplit

import aiohttp

from kiro_crew.executor_resolver import executor_connector
from kiro_crew.executors import relay_viewer_executor
from kiro_crew.relay_client.proxy_env import env_proxy_for
from kiro_crew.stream_capped_read import read_capped

logger = logging.getLogger(__name__)

CALL_TIMEOUT_SECONDS = 15.0
ANSWER_MAX_BYTES = 512 * 1024
API_PREFIX = "/api/v1"
USER_AGENT = "kiro-crew-connected-servers/1"

UNREACHABLE = "UNREACHABLE"
NOT_A_SERVER = "NOT_A_SERVER"
SIGNED_OUT = "SIGNED_OUT"
SERVER_ERROR = "SERVER_ERROR"


class ServerRefused(Exception):
    """A call that did not give a usable answer. The message never holds a credential."""

    def __init__(self, code: str, why: str, *, status: Optional[int] = None) -> None:
        super().__init__(why)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class ServerInfo:
    """What ``/api/v1/info`` says about a server, cosmetic fields only."""

    url: str
    product_name: str
    providers: tuple[str, ...]

    def to_public(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "productName": self.product_name,
            "providers": list(self.providers),
        }


async def _request(
    method: str,
    url: str,
    *,
    token: str = "",
    body: Optional[dict[str, Any]] = None,
    timeout: float = CALL_TIMEOUT_SECONDS,
    headers: Optional[dict[str, str]] = None,
) -> tuple[int, Any]:
    headers = {**(headers or {}), "Accept": "application/json", "User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    status, raw = await _fetch(method, url, headers, data, ANSWER_MAX_BYTES, timeout=timeout)
    try:
        payload = json.loads(raw) if raw else None
    except (ValueError, RecursionError):
        payload = None
    return status, payload


#: The most pages one list walks: a server answers up to 500 rows a page.
MAX_PAGES = 20


async def _all_pages(
    url: str,
    token: str,
    key: str,
    refuse: Callable[[int, Any], ServerRefused],
) -> list[dict[str, Any]]:
    """Every row of a paged ``/api/v1`` list: follows ``next_cursor`` until it is null.

    ``url`` is the list's full address, with any filters already in its query.
    """
    rows: list[dict[str, Any]] = []
    cursor: Optional[str] = None
    for _ in range(MAX_PAGES):
        joiner = "&" if "?" in url else "?"
        page = url + (joiner + "cursor=" + quote(cursor, safe="") if cursor else "")
        status, payload = await _request("GET", page, token=token)
        if status != 200:
            raise refuse(status, payload)
        found = payload.get(key) if isinstance(payload, dict) else None
        if not isinstance(found, list):
            raise ServerRefused(SERVER_ERROR, f"the {key} answer is not a list", status=status)
        rows.extend(r for r in found if isinstance(r, dict))
        cursor = payload.get("next_cursor")
        if not isinstance(cursor, str) or not cursor:
            break
    return rows


async def _fetch(
    method: str,
    url: str,
    headers: dict[str, str],
    data: Optional[bytes],
    cap: int,
    *,
    timeout: float = CALL_TIMEOUT_SECONDS,
) -> tuple[int, bytes]:
    try:
        connector = executor_connector(relay_viewer_executor())
        async with aiohttp.ClientSession(trust_env=False, connector=connector) as session:
            async with session.request(
                method,
                url,
                data=data,
                headers=headers,
                allow_redirects=False,
                proxy=env_proxy_for(url),
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as response:
                status = response.status
                raw = await _read_capped(response.content, cap)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
        raise ServerRefused(
            UNREACHABLE, f"the server could not be reached ({type(exc).__name__})"
        ) from None
    if 300 <= status < 400:
        raise ServerRefused(UNREACHABLE, "the server answered with a redirect", status=status)
    return status, raw


async def _read_capped(stream: aiohttp.StreamReader, cap: int) -> bytes:
    raw = await read_capped(stream, cap)
    if len(raw) > cap:
        raise ServerRefused(SERVER_ERROR, "the server's answer is too large")
    return raw


def _refused(status: int, payload: Any, operation: str) -> ServerRefused:
    error = payload.get("error") if isinstance(payload, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    if status == 401:
        return ServerRefused(SIGNED_OUT, f"{operation}: the server refused the sign-in", status=401)
    if status == 403 and code == "member_disabled":
        return ServerRefused(SIGNED_OUT, f"{operation}: the account is disabled", status=403)
    if status >= 500 or not isinstance(code, str) or not code.isascii() or len(code) > 64:
        return ServerRefused(SERVER_ERROR, f"{operation} failed (HTTP {status})", status=status)
    return ServerRefused(code, f"{operation} refused ({code})", status=status)


async def fetch_info(url: str) -> ServerInfo:
    """``GET <url>/api/v1/info``: is this a Kiro Crew Server, and what is it called."""
    status, answer = await _request("GET", url + API_PREFIX + "/info")
    payload = answer.get("server") if isinstance(answer, dict) else None
    if status != 200 or not isinstance(payload, dict) or payload.get("api_version") != 1:
        raise ServerRefused(NOT_A_SERVER, "not a Kiro Crew Server", status=status)
    name = payload.get("product_name")
    if not isinstance(name, str) or not name.strip():
        name = urlsplit(url).hostname or url
    providers = payload.get("providers")
    return ServerInfo(
        url=url,
        product_name=name.strip()[:64],
        providers=tuple(
            str(p.get("name"))[:64]
            for p in (providers if isinstance(providers, list) else [])[:20]
            if isinstance(p, dict) and isinstance(p.get("name"), str)
        ),
    )


@dataclass(frozen=True)
class ConnectedToken:
    secret: str
    token_id: str
    member_name: str
    member_email: str

    def __repr__(self) -> str:
        return f"ConnectedToken(token_id={self.token_id!r})"


async def exchange_code(url: str, code: str, verifier: str, redirect_uri: str) -> ConnectedToken:
    """``POST /api/v1/connect/token``: the approved code and its verifier for a member token."""
    status, payload = await _request(
        "POST",
        url + API_PREFIX + "/connect/token",
        body={"code": code, "code_verifier": verifier, "redirect_uri": redirect_uri},
    )
    if status != 200:
        raise _refused(status, payload, "connect")
    token = payload.get("token") if isinstance(payload, dict) else None
    member = payload.get("member") if isinstance(payload, dict) else None
    secret = payload.get("secret") if isinstance(payload, dict) else None
    if (
        not isinstance(secret, str)
        or not secret.startswith("pcs_pat_")
        or not isinstance(token, dict)
        or not isinstance(token.get("id"), str)
    ):
        raise ServerRefused(SERVER_ERROR, "the connect answer is missing a field", status=status)
    member = member if isinstance(member, dict) else {}
    return ConnectedToken(
        secret=secret,
        token_id=token["id"],
        member_name=str(member.get("name") or "")[:128],
        member_email=str(member.get("email") or "")[:254],
    )


async def revoke_token(url: str, token: str, token_id: str) -> None:
    """``DELETE /api/v1/me/tokens/{id}``: the token revokes itself. Raises on failure."""
    status, payload = await _request(
        "DELETE", url + API_PREFIX + f"/me/tokens/{quote(token_id, safe='')}", token=token
    )
    if status not in (204, 404):
        raise _refused(status, payload, "revoke")
