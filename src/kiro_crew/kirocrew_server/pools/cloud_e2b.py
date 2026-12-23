"""The E2B sandbox API, as cloud sandbox pools use it (:mod:`.cloud_runners`).

Two surfaces, both over HTTPS with the pool's API key or the sandbox's own token
(or HTTP to a self-hosted service on this machine, through :func:`provider_session`):

* the platform API (``https://api.e2b.app`` or an E2B-compatible service's):
  ``POST /sandboxes`` starts one from a template with a timeout and metadata,
  ``GET /v2/sandboxes?metadata=...`` lists the pool's, ``POST
  /sandboxes/{id}/timeout`` extends one, ``GET /sandboxes/{id}`` says how to reach
  one, ``POST /sandboxes/{id}/fork`` copies one, ``POST /sandboxes/{id}/pause``
  suspends one, ``POST /sandboxes/{id}/connect`` brings it back and ``DELETE
  /sandboxes/{id}`` kills it, each with ``X-API-Key``;
* the sandbox's own daemon (envd, ``<scheme>://49983-<id>.<domain>``, the
  domain carrying a port when the setting gives one), whose
  ``process.Process/Start`` runs a command: a Connect server stream, sent as one
  JSON envelope and read back until the command ends, with ``X-Access-Token``.

Errors are :class:`ProviderError`, whose message never holds the key or a token.
No call follows a redirect, so the key goes only to the address the setting names.
"""

from __future__ import annotations

import base64
import json
import logging
import socket
import struct
from datetime import datetime
from typing import Any, Mapping, Optional
from urllib.parse import quote, urlencode, urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult

from kiro_crew.kirocrew_server.pools.cloud_sandboxes import CloudSettings, Sandbox

logger = logging.getLogger(__name__)

ENVD_PORT = 49983
_TIMEOUT = aiohttp.ClientTimeout(total=30)
_START_TIMEOUT = aiohttp.ClientTimeout(total=60)
#: A service that copies a sandbox's disk answers once it has: SPACE holds the
#: call up to 245 s.
_FORK_TIMEOUT = aiohttp.ClientTimeout(total=270)
#: The most sandboxes one list reads, page by page.
MAX_LISTED = 2000
_PAGE = 100
#: The user commands run as: E2B's default unprivileged one.
SANDBOX_USER = "user"


class ProviderError(Exception):
    """A provider call that failed; ``status`` is its HTTP status, 0 for none."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def _when(value: object) -> float:
    if not isinstance(value, str) or not value:
        return 0.0
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _what(status: int) -> str:
    if status == 401:
        return "the provider refused the API key"
    if status == 403:
        return "the API key may not do this"
    if status == 404:
        return "the provider has no such template or sandbox"
    if status == 429:
        return "the provider is limiting requests or concurrent sandboxes"
    return f"the provider answered {status}"


async def _fail(resp: aiohttp.ClientResponse, doing: str) -> ProviderError:
    detail = ""
    try:
        body = await resp.json(content_type=None)
        if isinstance(body, dict) and isinstance(body.get("message"), str):
            detail = ": " + body["message"][:200]
    except (ValueError, aiohttp.ClientError):
        pass
    return ProviderError(f"{doing}: {_what(resp.status)}{detail}", resp.status)


def _host(domain: str) -> str:
    """A sandbox domain without its port."""
    return urlsplit("//" + domain).hostname or domain


class PinnedResolver(AbstractResolver):
    """Answers the pool's own names with one loopback address and refuses every other.

    DNS is never asked, so no answer that changes later can move a clear-text
    connection, and a name the setting does not hold (a provider-supplied domain,
    say) never connects at all.
    """

    def __init__(self, address: str, names: tuple[str, ...], domain: str) -> None:
        self.address = address
        self.family = socket.AF_INET6 if ":" in address else socket.AF_INET
        self.names = frozenset(n.lower() for n in names if n)
        self.suffix = "." + domain.lower() if domain else ""

    def allows(self, host: str) -> bool:
        host = host.lower().rstrip(".")
        return host in self.names or bool(self.suffix and host.endswith(self.suffix))

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
    ) -> list[ResolveResult]:
        if not self.allows(host):
            raise OSError(f"{host} is not one of this pool's pinned names")
        return [
            ResolveResult(
                hostname=host,
                host=self.address,
                port=port,
                family=self.family,
                proto=0,
                flags=socket.AI_NUMERICHOST,
            )
        ]

    async def close(self) -> None:
        return None


def pin_key(settings: CloudSettings) -> tuple[str, str, str]:
    """What a pinned session is shared by; empty first item for an unpinned setting."""
    if not settings.pin:
        return ("", "", "")
    return (settings.pin, urlsplit(settings.api_url).hostname or "", _host(settings.domain))


def provider_session(settings: CloudSettings) -> aiohttp.ClientSession:
    """A client session for the setting's provider; a pinned one connects only to its ``pin``.

    Every call connects anew. The cloud loop calls more often than a kept connection
    times out, so one that a proxy in front of a restarted service had tied to
    something else would answer for that service until this server restarted.
    """
    address, api_host, domain = pin_key(settings)
    if not address:
        return aiohttp.ClientSession(connector=aiohttp.TCPConnector(force_close=True))
    resolver = PinnedResolver(address, (api_host, domain), domain)
    connector = aiohttp.TCPConnector(resolver=resolver, use_dns_cache=False, force_close=True)
    return aiohttp.ClientSession(connector=connector, trust_env=False)


def _envelope(message: Mapping[str, Any]) -> bytes:
    data = json.dumps(message).encode("utf-8")
    return struct.pack(">BI", 0, len(data)) + data


def _frames(buffer: bytes) -> tuple[list[tuple[int, Any]], bytes]:
    """The whole Connect envelopes at the head of ``buffer`` and what is left."""
    out: list[tuple[int, Any]] = []
    while len(buffer) >= 5:
        flags, size = struct.unpack(">BI", buffer[:5])
        if len(buffer) < 5 + size:
            break
        raw = buffer[5 : 5 + size]
        buffer = buffer[5 + size :]
        try:
            out.append((flags, json.loads(raw.decode("utf-8")) if raw else {}))
        except ValueError:
            out.append((flags, {}))
    return out, buffer


class E2BProvider:
    """One pool's view of E2B, with its key; ``http`` is the server's client session."""

    def __init__(self, http: aiohttp.ClientSession, settings: CloudSettings, api_key: str) -> None:
        self.http = http
        self.settings = settings
        self._headers = {"X-API-Key": api_key, "Content-Type": "application/json"}

    def __repr__(self) -> str:
        return f"<E2BProvider {self.settings.api_url}>"

    def envd_url(self, sandbox_id: str, domain: str) -> str:
        """Where the sandbox's own daemon answers."""
        return f"{self.settings.scheme}://{ENVD_PORT}-{sandbox_id}.{domain}"

    def _url(self, path: str) -> str:
        return self.settings.api_url.rstrip("/") + path

    async def list(self, metadata: Mapping[str, str]) -> list[Sandbox]:
        """The running or paused sandboxes carrying all of ``metadata``."""
        query = {
            "metadata": urlencode({quote(k): quote(v) for k, v in metadata.items()}),
            "state": "running,paused",
            "limit": str(_PAGE),
        }
        out: list[Sandbox] = []
        while len(out) < MAX_LISTED:
            async with self.http.get(
                self._url("/v2/sandboxes"),
                params=query,
                headers=self._headers,
                timeout=_TIMEOUT,
                allow_redirects=False,
            ) as resp:
                if resp.status == 404:
                    # The call names no sandbox, so this is not the service's answer.
                    raise ProviderError(
                        "listing sandboxes: what answers at the API address is not the"
                        " sandbox service (404)",
                        404,
                    )
                if resp.status >= 300:
                    raise await _fail(resp, "listing sandboxes")
                try:
                    body = await resp.json(content_type=None)
                except ValueError:
                    body = None
                next_token = resp.headers.get("x-next-token", "")
            if not isinstance(body, list):
                # Read as an empty list, it would say every sandbox is gone.
                raise ProviderError("listing sandboxes: the provider's answer is malformed")
            for item in body:
                if not isinstance(item, dict) or not isinstance(item.get("sandboxID"), str):
                    continue
                out.append(
                    Sandbox(
                        id=item["sandboxID"],
                        started_at=_when(item.get("startedAt")),
                        end_at=_when(item.get("endAt")),
                        paused=item.get("state") == "paused",
                    )
                )
            if not next_token:
                break
            query["nextToken"] = next_token
        return out

    async def create(
        self, metadata: Mapping[str, str], timeout_seconds: int, now: float
    ) -> tuple[Sandbox, str, str]:
        """Start a sandbox from the template; it, its domain and its daemon's access token."""
        body: dict[str, Any] = {
            "templateID": self.settings.template,
            "timeout": int(timeout_seconds),
            "autoPause": False,
            "allow_internet_access": True,
            "metadata": dict(metadata),
        }
        if self.settings.cpu_count:
            body["cpuCount"] = self.settings.cpu_count
        if self.settings.memory_mb:
            body["memoryMB"] = self.settings.memory_mb
        async with self.http.post(
            self._url("/sandboxes"),
            json=body,
            headers=self._headers,
            timeout=_START_TIMEOUT,
            allow_redirects=False,
        ) as resp:
            if resp.status >= 300:
                raise await _fail(resp, "starting a sandbox")
            answer = await resp.json(content_type=None)
        if not isinstance(answer, dict) or not isinstance(answer.get("sandboxID"), str):
            raise ProviderError("starting a sandbox: the provider's answer is malformed")
        box = Sandbox(id=answer["sandboxID"], started_at=now, end_at=now + timeout_seconds)
        return (box, *self._reached(answer))

    async def access(self, sandbox_id: str) -> tuple[str, str]:
        """A running sandbox's domain and its daemon's access token."""
        async with self.http.get(
            self._url(f"/sandboxes/{quote(sandbox_id, safe='')}"),
            headers=self._headers,
            timeout=_TIMEOUT,
            allow_redirects=False,
        ) as resp:
            if resp.status >= 300:
                raise await _fail(resp, "reading a sandbox")
            answer = await resp.json(content_type=None)
        if not isinstance(answer, dict):
            raise ProviderError("reading a sandbox: the provider's answer is malformed")
        return self._reached(answer)

    async def fork(self, sandbox_id: str, timeout_seconds: int, request_key: str) -> str:
        """Copy a running sandbox into one new one; the copy's id.

        Asking again with the same ``request_key`` answers the same copy. A service
        that copies disks may take minutes. ``ProviderError.status`` is 0 when the
        service answered that it could not make this copy, and the answer's own (2xx)
        when it may have made one but the answer does not say which.
        """
        async with self.http.post(
            self._url(f"/sandboxes/{quote(sandbox_id, safe='')}/fork"),
            json={"timeout": int(timeout_seconds), "count": 1},
            headers={**self._headers, "Idempotency-Key": request_key},
            timeout=_FORK_TIMEOUT,
            allow_redirects=False,
        ) as resp:
            if resp.status >= 300:
                raise await _fail(resp, "copying the sandbox")
            status = resp.status
            try:
                answer = await resp.json(content_type=None)
            except ValueError:
                answer = None
        result = answer[0] if isinstance(answer, list) and answer else None
        if isinstance(result, dict):
            # E2B wraps each copy (``{"sandbox": ...}`` or ``{"error": ...}``); SPACE
            # lists the sandboxes themselves.
            made = result.get("sandbox", result)
            if isinstance(made, dict) and isinstance(made.get("sandboxID"), str):
                return str(made["sandboxID"])
            error = result.get("error")
            if isinstance(error, dict):
                text = str(error.get("message") or "")[:200]
                raise ProviderError("copying the sandbox: " + (text or "the provider made no copy"))
        raise ProviderError("copying the sandbox: the provider's answer is malformed", status)

    def _reached(self, answer: Mapping[str, Any]) -> tuple[str, str]:
        """Where a sandbox the provider described answers, and its daemon's access token."""
        # A domain the setting names wins: the provider's answer carries no port
        # and, for a self-hosted service, may name what this machine cannot reach.
        domain = answer.get("domain") if isinstance(answer.get("domain"), str) else ""
        token = answer.get("envdAccessToken")
        if self.settings.sandbox_domain or not domain:
            domain = self.settings.domain
        return str(domain), token if isinstance(token, str) else ""

    async def extend(self, sandbox_id: str, seconds: int) -> None:
        await self._ask(sandbox_id, "timeout", {"timeout": int(seconds)}, "extending a sandbox")

    async def _ask(
        self, sandbox_id: str, what: str, body: Mapping[str, Any], doing: str, method: str = "POST"
    ) -> None:
        async with self.http.request(
            method,
            self._url(f"/sandboxes/{quote(sandbox_id, safe='')}/{what}"),
            json=dict(body),
            headers=self._headers,
            timeout=_START_TIMEOUT,
            allow_redirects=False,
        ) as resp:
            if resp.status >= 300:
                raise await _fail(resp, doing)

    async def pause(self, sandbox_id: str) -> None:
        """Suspend a sandbox, keeping its disk and memory."""
        await self._ask(sandbox_id, "pause", {}, "suspending a sandbox")

    async def keep_paused(self, sandbox_id: str, seconds: int) -> None:
        """Have the provider keep a paused sandbox for ``seconds`` from now.

        A service without E2B's paused retention applies the sandbox's timeout to
        a paused one instead, so that is what it is asked to set.
        """
        try:
            await self._ask(
                sandbox_id,
                "paused-retention",
                {"pausedRetentionSeconds": int(seconds)},
                "keeping a suspended sandbox",
                "PUT",
            )
        except ProviderError as exc:
            if exc.status not in (404, 405, 501):
                raise
            await self.extend(sandbox_id, seconds)

    async def connect(self, sandbox_id: str, seconds: int) -> None:
        """Bring a paused sandbox back; one that runs is left running."""
        await self._ask(sandbox_id, "connect", {"timeout": int(seconds)}, "bringing a sandbox back")

    async def exists(self, sandbox_id: str) -> bool:
        async with self.http.get(
            self._url(f"/sandboxes/{quote(sandbox_id, safe='')}"),
            headers=self._headers,
            timeout=_TIMEOUT,
            allow_redirects=False,
        ) as resp:
            if resp.status == 404:
                return False
            if resp.status >= 300:
                raise await _fail(resp, "reading a sandbox")
            return True

    async def kill(self, sandbox_id: str) -> None:
        """Kill a sandbox; one already gone is not an error."""
        async with self.http.delete(
            self._url(f"/sandboxes/{quote(sandbox_id, safe='')}"),
            headers=self._headers,
            timeout=_TIMEOUT,
            allow_redirects=False,
        ) as resp:
            if resp.status >= 300 and resp.status != 404:
                raise await _fail(resp, "stopping a sandbox")

    async def run(
        self,
        sandbox_id: str,
        domain: str,
        access_token: str,
        command: str,
        env: Mapping[str, str],
    ) -> int:
        """Run ``command`` under ``bash -lc`` in the sandbox; its exit code.

        ``env`` goes into the command's environment only, never its argument list.
        """
        url = self.envd_url(sandbox_id, domain) + "/process.Process/Start"
        headers = {
            "Content-Type": "application/connect+json",
            "Connect-Protocol-Version": "1",
            "Authorization": "Basic "
            + base64.b64encode(f"{SANDBOX_USER}:".encode("utf-8")).decode("ascii"),
        }
        if access_token:
            headers["X-Access-Token"] = access_token
        request = {
            "process": {"cmd": "/bin/bash", "args": ["-l", "-c", command], "envs": dict(env)},
            "stdin": False,
        }
        buffer = b""
        exit_code: Optional[int] = None
        async with self.http.post(
            url,
            data=_envelope(request),
            headers=headers,
            timeout=_START_TIMEOUT,
            allow_redirects=False,
        ) as resp:
            if resp.status >= 300:
                raise await _fail(resp, "starting the runner in the sandbox")
            async for chunk in resp.content.iter_any():
                buffer += chunk
                frames, buffer = _frames(buffer)
                for flags, message in frames:
                    if flags & 0x02:
                        error = message.get("error") if isinstance(message, dict) else None
                        if error:
                            text = str(error.get("message", ""))[:200]
                            raise ProviderError(f"starting the runner in the sandbox: {text}")
                        continue
                    event = message.get("event") if isinstance(message, dict) else None
                    end = event.get("end") if isinstance(event, dict) else None
                    if isinstance(end, dict):
                        code = end.get("exitCode", end.get("exit_code", 0))
                        exit_code = code if isinstance(code, int) else 0
        if exit_code is None:
            raise ProviderError("starting the runner in the sandbox: the command did not finish")
        return exit_code
