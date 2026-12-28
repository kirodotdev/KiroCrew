"""An MCP registry a person added: the v0.1 API at an address they typed.

The built-in registries are fixed addresses. This one is not, so each request goes
through the vet the remote MCP probe uses (``link_unfurl.vet_unfurl_url``): the name is
resolved once, a link-local or cloud metadata address is refused, and the connection is
pinned to what was checked. A private address is allowed, because an organization's own
registry usually has one. Redirects are not followed, so neither the request nor the key
can be sent on to another host.
"""

from __future__ import annotations

import asyncio
import json
import urllib.parse
from collections.abc import Callable
from typing import Any

import aiohttp

from kiro_crew.link_unfurl import (
    UnfurlRejected,
    VettedUrl,
    address_is_not_public,
    pinned_connector,
    vet_unfurl_url,
)
from kiro_crew.mcp_providers.base import ProviderUnavailableError
from kiro_crew.mcp_providers.official import (
    _HTTP_TIMEOUT_SECS,
    _USER_AGENT,
    FIRST_PAGE,
    RegistryApiProvider,
    read_capped,
)


class SourceRefusal(ProviderUnavailableError):
    """Why a registry address does not work, with the code ``/api/mcp/sources`` answers.

    The message is shown to the person who typed the address. It never holds the key.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def vet_source_url(url: str) -> VettedUrl:
    """*url* vetted for fetching. Blocking (one ``getaddrinfo``).

    ``http`` is accepted only for a private address, where a certificate is often
    missing; over the open network it would show the catalog and the key to anyone.
    """
    try:
        vetted = vet_unfurl_url(url, allow_any_port=True, allow_private=True)
    except UnfurlRejected as exc:
        if exc.code == "invalid_url":
            raise SourceRefusal("invalid_url", "This is not a valid web address.") from None
        raise SourceRefusal(
            "unreachable", "This address cannot be found, or Kiro Crew may not connect to it."
        ) from None
    if vetted.scheme == "http" and not all(address_is_not_public(a) for a in vetted.addresses):
        raise SourceRefusal("invalid_url", "Use an https:// address.")
    return vetted


async def fetch_source_json(url: str, key: str = "") -> Any | None:
    """The parsed document at *url*, ``None`` on 404, else :class:`SourceRefusal`."""
    timeout = aiohttp.ClientTimeout(total=_HTTP_TIMEOUT_SECS)
    headers = {"User-Agent": _USER_AGENT, "Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        vetted = await asyncio.wait_for(asyncio.to_thread(vet_source_url, url), _HTTP_TIMEOUT_SECS)
        async with aiohttp.ClientSession(
            timeout=timeout, connector=pinned_connector(vetted)
        ) as session:
            async with session.get(vetted.url, headers=headers, allow_redirects=False) as resp:
                if resp.status == 404:
                    return None
                if resp.status in (401, 403):
                    raise SourceRefusal(
                        "needs_key",
                        (
                            "This source did not accept the key."
                            if key
                            else "This source needs a key."
                        ),
                    )
                if 300 <= resp.status < 400:
                    raise SourceRefusal("not_a_registry", _moved_text(url, resp))
                if resp.status != 200:
                    raise SourceRefusal("unreachable", f"The source answered HTTP {resp.status}.")
                body = await read_capped(resp)
    except SourceRefusal:
        raise
    except ProviderUnavailableError as exc:
        raise SourceRefusal("not_a_registry", f"This is not an MCP registry: {exc}.") from exc
    except asyncio.TimeoutError:
        raise SourceRefusal("unreachable", "The source did not answer in time.") from None
    except (aiohttp.ClientError, OSError, ValueError) as exc:
        raise SourceRefusal(
            "unreachable", f"Kiro Crew cannot connect to this source ({type(exc).__name__})."
        ) from exc
    try:
        return json.loads(body.decode("utf-8"))
    except ValueError:  # JSONDecodeError and UnicodeDecodeError
        raise SourceRefusal(
            "not_a_registry", "This address answered, but not as an MCP registry."
        ) from None


def _moved_text(url: str, resp: aiohttp.ClientResponse) -> str:
    """Where a redirect points: the host only, since a path or query can hold a token."""
    try:
        to = urllib.parse.urlsplit(urllib.parse.urljoin(url, resp.headers.get("Location", "")))
        target = f"{to.scheme}://{to.hostname}" if to.hostname else ""
    except ValueError:
        target = ""
    where = f" to {target}" if target else ""
    return f"This address redirects{where}. Enter the registry's own address."


class CustomRegistryProvider(RegistryApiProvider):
    """A registry source a person added, read with its key when it has one."""

    def __init__(
        self, name: str, display_name: str, api_base: str, read_key: Callable[[], str]
    ) -> None:
        super().__init__(name, display_name, api_base)
        self._read_key = read_key

    async def _fetch(self, url: str) -> Any | None:
        return await fetch_source_json(url, await asyncio.to_thread(self._read_key))


async def check_registry(api_base: str, key: str = "") -> None:
    """Raise :class:`SourceRefusal` unless *api_base* answers as a v0.1 registry.

    An empty catalog counts: a new registry of one's own starts with no servers.
    """
    refuse_non_registry(await fetch_source_json(api_base + FIRST_PAGE, key))


async def check_builtin_registry(provider: RegistryApiProvider) -> None:
    """:func:`check_registry` over the way *provider*'s own searches go, its proxy included."""
    refuse_non_registry(await provider._fetch(provider.api_base + FIRST_PAGE))


def refuse_non_registry(page: Any) -> None:
    """Raise :class:`SourceRefusal` unless *page* is a v0.1 registry's list of servers."""
    if not isinstance(page, dict) or not isinstance(page.get("servers"), list):
        raise SourceRefusal("not_a_registry", "This address answered, but not as an MCP registry.")
