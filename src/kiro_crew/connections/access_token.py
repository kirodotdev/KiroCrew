"""A personal access token in place of the sign-in, for a provider that takes one.

A registry entry with ``access_token_supported`` names a provider whose MCP server
accepts ``Authorization: Bearer <token>`` for a token the user made on the
provider's own site. Its card can then offer a token instead of the OAuth sign-in,
which is the only way in while no OAuth app is set up for it.

Where the token lives
---------------------
In the secret vault, under :func:`access_token_name`, and nowhere Kiro Crew edits.
The ``mcp.json`` entry holds a REFERENCE to it (:func:`token_headers`)::

    "Authorization": "Bearer secret://CONNECTIONS_GITHUB_ACCESS_TOKEN"

A ``secret://`` reference in a remote server's headers is not resolved in general.
This one is, by :func:`resolve_headers`, under three conditions that must all hold:
the server is named for the provider, its url is the registry's own url, and the
value is exactly the reference above. An entry an agent writes can therefore
neither send the token to another address nor name another secret.

Three readers resolve it: the rebuild that writes the agent spec, on the footing the
OAuth client secret already has there (:mod:`kiro_crew.connections.oauth_clients`:
the vault is the source of truth and the spec is a projection of it); a session that
Kiro Crew hands its servers to, whose own agent file holds a copy of the entry; and the
dashboard's probe of the server. The agent-config route reads that spec, so it puts the
reference back first (:func:`mask_spec`) and fills it in again on a save
(:func:`fill_spec`). No route returns the token and no log line, audit row or error text
carries it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal

from kiro_crew.connections.registry import (
    Provider,
    get_all_registry_providers,
    get_provider,
    is_visible,
)
from kiro_crew.loop_lock import LoopBoundLock

if TYPE_CHECKING:
    from kiro_crew.secrets import SecretVault

logger = logging.getLogger(__name__)

#: One save or removal of a token at a time: each is a vault write and a config write
#: (or read) that must agree.
MUTATION = LoopBoundLock()

_NAME_PREFIX = "CONNECTIONS_"
_NAME_SUFFIX = "_ACCESS_TOKEN"
_HEADER = "Authorization"
#: RFC 6750 ``b64token``, the only shape a Bearer value may have. It keeps a pasted
#: URL, a line break or a placeholder out of the header.
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9\-._~+/]{1,4096}=*")
_CHECK_TIMEOUT_SECS = 20.0
#: The two OAuth hint spellings an entry can carry (``mcp_utils``). A token entry
#: asks for no sign-in, so it carries none of them.
_SIGN_IN_KEYS = frozenset({"scopes", "clientId", "oauth", "oauthScopes"})

CheckResult = Literal["ok", "invalid_token", "unreachable"]


def supports_access_token(provider: Provider) -> bool:
    """Whether *provider*'s card may offer a personal access token."""
    return provider.get("access_token_supported") is True


def access_token_name(slug: str) -> str:
    """Vault entry name for *slug*'s access token; also what the Secrets panel shows."""
    return f"{_NAME_PREFIX}{slug.upper().replace('-', '_')}{_NAME_SUFFIX}"


def managed_access_token_names() -> dict[str, str]:
    """Vault name -> slug for every provider that takes an access token."""
    return {
        access_token_name(p["slug"]): str(p["slug"])
        for p in get_all_registry_providers()
        if supports_access_token(p)
    }


def validate_access_token(value: object) -> str | None:
    """The token without surrounding whitespace, or ``None`` when it cannot be one."""
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    return candidate if _TOKEN_PATTERN.fullmatch(candidate) else None


def _reference(slug: str) -> str:
    return f"Bearer secret://{access_token_name(slug)}"


def token_headers(slug: str) -> dict[str, str]:
    """The headers a token entry is written with: a reference, never the token."""
    return {_HEADER: _reference(slug)}


def _token_provider(name: object, url: object) -> Provider | None:
    """The token-capable provider this server IS, by exact slug and registry url."""
    if not isinstance(name, str):
        return None
    provider = get_provider(name)
    if provider is None or not supports_access_token(provider) or url != provider["mcp_url"]:
        return None
    return provider


def _carries_reference(slug: str, headers: object) -> bool:
    if not isinstance(headers, Mapping):
        return False
    return any(_is_reference(slug, key, value) for key, value in headers.items())


def _is_reference(slug: str, key: object, value: object) -> bool:
    return isinstance(key, str) and key.lower() == "authorization" and value == _reference(slug)


def uses_access_token(name: object, entry: object) -> bool:
    """Whether *entry* is a provider's own server signed in with the stored token."""
    if not isinstance(entry, Mapping) or _token_provider(name, entry.get("url")) is None:
        return False
    return _carries_reference(str(name), entry.get("headers"))


def open_vault() -> SecretVault:
    """The secret vault the tokens live in. Blocking."""
    from kiro_crew.config import config_dir
    from kiro_crew.secrets import SecretVault

    return SecretVault(config_dir())


def _stored_token(slug: str) -> str | None:
    """The token in the vault, or ``None``; an unreadable vault reads as none. Blocking."""
    try:
        held = open_vault().get(access_token_name(slug))
    except Exception:  # noqa: BLE001 -- the server then answers "not authorized" by itself
        logger.warning("the stored PAT for %s could not be read", slug)
        return None
    return validate_access_token(held.reveal()) if held is not None else None


def resolve_headers(name: object, url: object, headers: Any) -> tuple[Any, list[str]]:
    """*headers* with this provider's own token reference filled in, and the token. Blocking.

    Everything else comes back as given, with an empty list: another server, another
    url, another reference, or a token the vault does not hold. The caller adds the
    returned token to whatever it keeps out of error text.
    """
    provider = _token_provider(name, url)
    if provider is None or not _carries_reference(str(provider["slug"]), headers):
        return headers, []
    slug = str(provider["slug"])
    token = _stored_token(slug)
    if token is None:
        return headers, []
    # That one header only: a reference copied into another stays the reference, so the
    # token is never where a reader does not mask it.
    filled = {k: f"Bearer {token}" if _is_reference(slug, k, v) else v for k, v in headers.items()}
    return filled, [token]


def project_entry(name: str, entry: Any) -> Any:
    """*entry* as the agent spec carries it: the reference filled in. Blocking."""
    if not isinstance(entry, dict):
        return entry
    headers, tokens = resolve_headers(name, entry.get("url"), entry.get("headers"))
    return {**entry, "headers": headers} if tokens else entry


def unproject_entry(name: str, entry: dict[str, Any]) -> dict[str, Any]:
    """A copy taken from the agent spec, with the token put back to its reference. Blocking.

    The inverse of :func:`project_entry`, for a caller that copies a rendered entry
    into a config file: the token must not get a second home that Disconnect cannot
    reach.
    """
    provider = _token_provider(name, entry.get("url"))
    headers = entry.get("headers")
    if provider is None or not isinstance(headers, Mapping):
        return entry
    slug = str(provider["slug"])
    token = _stored_token(slug)
    if token is None or f"Bearer {token}" not in headers.values():
        return entry
    literal, reference = f"Bearer {token}", _reference(slug)
    return {**entry, "headers": {k: reference if v == literal else v for k, v in headers.items()}}


def mask_spec(spec: Any) -> Any:
    """A rendered agent *spec* with each stored token put back to its reference. Blocking.

    By the value the vault holds, and also by what the store says: the header of a card
    set to use its token is the token, even one the vault does not have.
    """
    servers = spec.get("mcpServers") if isinstance(spec, dict) else None
    if not isinstance(servers, dict):
        return spec
    named = {n for n, e in servers.items() if _is_token_server(n, e)}
    store = _store_servers() if named else {}
    masked = dict(servers)
    for name in named:
        masked[name] = unproject_entry(name, servers[name])
        if uses_access_token(name, store.get(name)):
            masked[name] = {
                **masked[name],
                "headers": {
                    k: _reference(name) if k.lower() == "authorization" else v
                    for k, v in masked[name]["headers"].items()
                },
            }
    return {**spec, "mcpServers": masked}


def _is_token_server(name: object, entry: object) -> bool:
    return (
        isinstance(entry, dict)
        and isinstance(entry.get("headers"), dict)
        and _token_provider(name, entry.get("url")) is not None
    )


def fill_spec(spec: dict[str, Any]) -> None:
    """Undo :func:`mask_spec` on a *spec* about to be written, in place. Blocking."""
    servers = spec.get("mcpServers")
    if not isinstance(servers, dict):
        return
    for name, entry in list(servers.items()):
        if isinstance(entry, dict):
            servers[name] = project_entry(name, entry)


def token_entry(provider: Provider, existing: Mapping[str, Any] | None) -> dict[str, Any]:
    """The ``mcp.json`` entry for *provider* signed in with its token.

    Built on *existing*, so the user's own keys (per-tool switches, other headers)
    survive; the sign-in hints and an off switch do not, since saving a token is the
    choice to connect with it.
    """
    entry = {
        k: v for k, v in (existing or {}).items() if k not in _SIGN_IN_KEYS and k != "disabled"
    }
    kept = entry.get("headers")
    headers = {
        k: v
        for k, v in (kept.items() if isinstance(kept, Mapping) else ())
        if not (isinstance(k, str) and k.lower() == "authorization")
    }
    entry["url"] = provider["mcp_url"]
    entry["headers"] = {**headers, **token_headers(str(provider["slug"]))}
    return entry


def _read_store_servers() -> Mapping[str, Any]:
    """The servers in Kiro Crew's own ``mcp.json``; none for a missing file. Blocking.

    Raises ``OSError`` or ``ValueError`` when the file is there and cannot be read.
    """
    from kiro_crew.config.paths import data_home
    from kiro_crew.mcp_file_save import read_mcp_text
    from kiro_crew.user_json import loads_user_jsonc

    try:
        data = loads_user_jsonc(read_mcp_text(data_home() / "mcp.json"))
    except FileNotFoundError:
        return {}
    servers = data.get("mcpServers", {}) if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        raise ValueError("mcp.json holds no server list")
    return servers


def _store_servers() -> Mapping[str, Any]:
    """:func:`_read_store_servers` for a reader that only shows: unreadable is none."""
    try:
        return _read_store_servers()
    except (OSError, ValueError):
        return {}


def token_connections() -> dict[str, bool | None]:
    """slug -> whether its token is stored, for each visible card set to use one. Blocking.

    ``None`` when the vault could not be read. A card is set to use a token by its entry,
    not by the vault: a token left behind by an entry that is gone connects nothing.
    """
    offered = [p for p in get_all_registry_providers() if supports_access_token(p)]
    servers = _store_servers() if offered else {}
    using = [
        str(p["slug"])
        for p in offered
        if is_visible(p) and uses_access_token(p["slug"], servers.get(p["slug"]))
    ]
    if not using:
        return {}
    try:
        names = set(open_vault().list_names())
    except Exception:  # noqa: BLE001 -- an unreadable vault must not take the page down
        return dict.fromkeys(using)
    return {slug: access_token_name(slug) in names for slug in using}


async def forget_access_token(slug: str) -> bool:
    """Remove *slug*'s stored token; ``True`` when there was one. Raises when it stays."""
    provider = get_provider(slug)
    if provider is None or not supports_access_token(provider):
        return False
    vault = await asyncio.to_thread(open_vault)
    name = access_token_name(slug)
    if name not in await asyncio.to_thread(vault.list_names):
        return False
    await vault.delete(name)
    return True


async def forget_unused_tokens(names: list[str]) -> None:
    """After *names* were uninstalled: drop the token of each card that has no entry left.

    Best effort, like the owner record beside it: the uninstall already landed. A store
    that cannot be read proves no entry gone, so its token stays.
    """
    for name in names:
        provider = get_provider(name)
        if provider is None or not supports_access_token(provider):
            continue
        try:
            async with MUTATION:
                if name not in await asyncio.to_thread(_read_store_servers):
                    await forget_access_token(name)
        except Exception as exc:  # noqa: BLE001 -- see the docstring
            logger.warning("could not remove the PAT for %s (%s)", name, type(exc).__name__)


def _refuses_token(status: int, challenge: str) -> bool:
    """Whether this answer is the provider's verdict on the token, not on the request.

    GitHub answers a well-formed token it does not know with 401 and a malformed one
    with 400, each naming ``error="invalid_token"`` in the challenge. A 403 is a token
    it knows and does not let in (an organization's own rule, a missing permission).
    """
    return status in (401, 403) or 'error="invalid_token"' in challenge


async def check_access_token(provider: Provider, token: str) -> CheckResult:
    """Ask *provider* whether it accepts *token*, with the first call a session makes.

    An MCP ``initialize`` at the registry's own url, so what is proven is what a chat
    needs. A redirect is not followed, because it would take the token to an address
    the registry does not name. Only the status and the challenge decide; no answer
    text is kept, logged or returned.
    """
    import aiohttp

    from kiro_crew.http_proxy import ProxyUnavailable, resolve_proxy
    from kiro_crew.mcp_discovery_probe_state import MCP_CLIENT_PROTOCOL_VERSION

    url = str(provider["mcp_url"])
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": MCP_CLIENT_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "kirocrew-connections", "version": "1.0.0"},
        },
    }
    headers = {
        _HEADER: f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    try:
        proxy = await asyncio.to_thread(resolve_proxy, url)
        timeout = aiohttp.ClientTimeout(total=_CHECK_TIMEOUT_SECS)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                url, data=json.dumps(body), headers=headers, allow_redirects=False, proxy=proxy
            ) as resp:
                status = resp.status
                challenge = resp.headers.get("WWW-Authenticate", "")
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ProxyUnavailable) as exc:
        # The type only: a client error can repeat the request it failed on.
        logger.info("PAT check for %s failed: %s", provider["slug"], type(exc).__name__)
        return "unreachable"
    if status == 200:
        return "ok"
    if _refuses_token(status, challenge):
        return "invalid_token"
    logger.info("PAT check for %s answered HTTP %d", provider["slug"], status)
    return "unreachable"
