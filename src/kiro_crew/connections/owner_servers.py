"""Which remote MCP servers the owner added, recorded where an agent cannot write.

The dashboard sign-in mints an approval URL for a remote server the owner
configured. The server's entry in the agent spec cannot be that proof on its
own: the spec is rebuilt from ``~/.kiro/crew/mcp.json`` and the shared Kiro
``mcp.json``, and a sandboxed process can append an entry to the first, or point
an existing name at a different URL. A sign-in offered on such an entry would
hand the owner a consent screen for a server an agent chose.

So the owner's add is recorded separately, in ``config.json`` under
``connections.owner_mcp_servers``: ``{name: {"url": url}}``. ``config.json`` is
sealed read-only for every sandboxed process, and the only writers of this key
are owner-only dashboard routes: the ones that add, edit and remove a custom
server, and the owner's confirmation (``handlers/mcp_owner_sign_in.py``). A
server is eligible for the dashboard sign-in only while its spec entry's URL
equals the URL recorded for its name. A server added any other way (a Power, a
session, a hand edit, an agent) has no record until the owner confirms it from
the MCP Servers table, which shows its URL first and records only that URL.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

#: ``config.json`` root shared with the operator OAuth client records.
CONFIG_ROOT_KEY = "connections"
#: The owner-added remote servers, keyed by exact server name.
CONFIG_SERVERS_KEY = "owner_mcp_servers"

#: Upper bound on recorded servers, so a corrupted record cannot grow unbounded.
MAX_RECORDS = 512
#: Upper bound on a recorded URL, in UTF-8 bytes. A longer URL is not recorded,
#: so that server keeps the chat guidance instead of growing ``config.json``.
MAX_URL_BYTES = 2048


def remote_url(entry: object) -> str | None:
    """The http(s) ``url`` of a remote MCP entry, or None for anything else.

    None as well for a URL that does not parse or is over :data:`MAX_URL_BYTES`.
    """
    if not isinstance(entry, Mapping):
        return None
    url = entry.get("url")
    if not isinstance(url, str) or len(url.encode("utf-8", "surrogatepass")) > MAX_URL_BYTES:
        return None
    try:
        scheme = urlsplit(url).scheme
    except ValueError:
        return None
    return url if scheme in ("http", "https") else None


def recorded_url(config: object, name: str) -> str | None:
    """The URL the owner recorded for ``name``, or None when there is no record."""
    if not isinstance(config, Mapping):
        return None
    root = config.get(CONFIG_ROOT_KEY)
    if not isinstance(root, Mapping):
        return None
    servers = root.get(CONFIG_SERVERS_KEY)
    if not isinstance(servers, Mapping):
        return None
    return remote_url(servers.get(name))


def main_spec_urls() -> dict[str, str]:
    """Each remote server the main agent spec starts, by name, with its url. Blocking.

    Empty when the spec is unreadable, so the MCP Servers table offers no row
    the owner's confirmation (``handlers/mcp_owner_sign_in.py``).
    """
    from kiro_crew import agent as _agent
    from kiro_crew.agent_discovery import _read_agent_spec
    from kiro_crew.agent_files import AGENT_FILENAME

    try:
        spec = _read_agent_spec(
            _agent.kiro_agents_dir_path() / AGENT_FILENAME,
            operation="mcp_owner_confirmable",
            source="dashboard",
        )
    except Exception:  # noqa: BLE001 -- an unreadable spec offers nothing
        return {}
    servers = spec.get("mcpServers") if isinstance(spec, dict) else None
    if not isinstance(servers, dict):
        return {}
    return {
        name: url
        for name, entry in servers.items()
        if isinstance(name, str) and (url := remote_url(entry)) is not None
    }


def card_yields(provider: Mapping[str, Any]) -> bool:
    """Whether a Connections card leaves its slug and URL to an owner-added server. Blocking.

    Only for a provider whose source entries hold the user's own client
    (``oauth_clients.keeps_user_client``, Slack), and only while its card can do
    nothing: no OAuth Apps record resolves and Crew holds no grant under the
    slug. The owner's server then signs in and is routed exactly as it was
    before the card existed. Once an app is saved, or a grant is held under the
    slug, the card owns the slug and the URL again. Anything unreadable reads as
    "the card owns it".
    """
    from kiro_crew.config import config_dir
    from kiro_crew.config.loader import read_config_for_update
    from kiro_crew.connections import crew_oauth
    from kiro_crew.connections.oauth_clients import keeps_user_client, oauth_client_view
    from kiro_crew.connections.registry import is_preregistered
    from kiro_crew.secrets import SecretVault

    slug = str(provider["slug"])
    if not is_preregistered(provider) or not keeps_user_client(slug):  # type: ignore[arg-type]
        return False
    try:
        config = read_config_for_update()
        names = set(SecretVault(config_dir()).list_names())
    except Exception:  # noqa: BLE001 -- an unreadable record proves nothing
        return False
    view = oauth_client_view(provider, config=config, vault_names=names)  # type: ignore[arg-type]
    return not view.get("configured") and crew_oauth.holds_grant(slug) is False


def is_signable_name(name: object, entry: object = None) -> bool:
    """Whether ``name`` can carry an owner-added server's dashboard sign-in.

    A name that is also a registry slug, in any letter case, is refused, so the
    registry path and this one never share a mint row under different URLs. Two
    exceptions: a slug whose card leaves it to the owner (:func:`card_yields`),
    because that card cannot start a mint; and a letter-case variant of a slug
    whose card keeps the user's own client
    (``oauth_clients.keeps_user_client``, Slack) that the sealed owner record
    names at the card's own URL, because that card routes the exact slug only.
    A name that ``mcp_server_alias`` would rewrite (one with a ``/``, say) is
    refused, because the mint matches the engine's challenge by the spec key.
    The row flag and the mint both apply this, with the same *entry*, so the
    table never offers a sign-in the mint would refuse.
    """
    from kiro_crew.connections.registry import get_provider
    from kiro_crew.mcp_utils import mcp_server_alias

    if not isinstance(name, str) or not name or mcp_server_alias(name) != name:
        return False
    provider = get_provider(name.lower())
    return provider is None or card_yields(provider) or _owners_case_variant(name, provider, entry)


def _owners_case_variant(name: str, provider: Mapping[str, Any], entry: object) -> bool:
    """Whether *entry* is the owner's server at *provider*'s URL under a case variant. Blocking."""
    from kiro_crew.config.loader import read_config_for_update
    from kiro_crew.connections.oauth_clients import keeps_user_client

    slug = str(provider["slug"])
    url = remote_url(entry)
    if name == slug or not keeps_user_client(slug) or url is None:
        return False
    if url.rstrip("/") != str(provider["mcp_url"]).rstrip("/"):
        return False
    try:
        config = read_config_for_update()
    except Exception:  # noqa: BLE001 -- an unreadable record proves nothing
        return False
    return is_owner_server(config, name, entry)


def is_owner_server(config: object, name: str, entry: object) -> bool:
    """Whether ``entry`` is the remote server the owner recorded under ``name``."""
    url = remote_url(entry)
    return url is not None and recorded_url(config, name) == url


def replaced_urls(config: object, entries: Mapping[str, object]) -> dict[str, str]:
    """The recorded URLs that recording ``entries`` moves or drops, by name.

    ``None`` as an entry stands for a removed server. The grant Crew holds under
    such a name and URL (``crew_oauth.custom_key``) has no reader left.
    """
    return {
        name: url
        for name, entry in entries.items()
        if (url := recorded_url(config, name)) is not None and url != remote_url(entry)
    }


def taken_by_card(slug: str) -> dict[str, str]:
    """The recorded servers ``slug``'s card has taken over from the owner, by name. Blocking.

    A server named for the slug, in any letter case, keeps its own sign-in only
    while :func:`is_signable_name` holds; once the card stops yielding
    (:func:`card_yields`), the grant Crew holds for it has no reader left.
    Anything unreadable reads as none.
    """
    from kiro_crew.config.loader import read_config_for_update

    try:
        config = read_config_for_update()
    except Exception:  # noqa: BLE001 -- an unreadable record proves nothing
        return {}
    root = config.get(CONFIG_ROOT_KEY) if isinstance(config, Mapping) else None
    servers = root.get(CONFIG_SERVERS_KEY) if isinstance(root, Mapping) else None
    if not isinstance(servers, Mapping):
        return {}
    return {
        name: url
        for name, rec in servers.items()
        if name.lower() == slug
        and (url := remote_url(rec)) is not None
        and not is_signable_name(name, {"url": url})
    }


def _servers(cfg: dict[str, Any]) -> dict[str, Any]:
    root = cfg.get(CONFIG_ROOT_KEY)
    if not isinstance(root, dict):
        root = {}
        cfg[CONFIG_ROOT_KEY] = root
    servers = root.get(CONFIG_SERVERS_KEY)
    if not isinstance(servers, dict):
        servers = {}
        root[CONFIG_SERVERS_KEY] = servers
    return servers


def record(cfg: dict[str, Any], entries: Mapping[str, object]) -> dict[str, Any] | None:
    """``update_config_locked`` mutator: record the remote entries in ``entries``.

    A non-remote entry under a recorded name drops that name's record, so an
    owner edit that turns a server local leaves no stale grant behind. A server
    that cannot be recorded (an over-long URL, or the record already at
    :data:`MAX_RECORDS`) is logged and left out. Returns None, which writes
    nothing, when the record would not change.
    """
    servers = _servers(cfg)
    changed = False
    for name, entry in entries.items():
        url = remote_url(entry)
        if url is None:
            if isinstance(entry, Mapping) and isinstance(entry.get("url"), str):
                logger.warning("MCP server %r not recorded for sign-in: unusable url", name)
            changed = servers.pop(name, None) is not None or changed
            continue
        if remote_url(servers.get(name)) == url:
            continue
        if name not in servers and len(servers) >= MAX_RECORDS:
            logger.warning(
                "MCP server %r not recorded for sign-in: %d servers already recorded",
                name,
                MAX_RECORDS,
            )
            continue
        servers[name] = {"url": url}
        changed = True
    return cfg if changed else None


def forget(cfg: dict[str, Any], names: list[str]) -> dict[str, Any] | None:
    """``update_config_locked`` mutator: drop the records for ``names``."""
    root = cfg.get(CONFIG_ROOT_KEY)
    servers = root.get(CONFIG_SERVERS_KEY) if isinstance(root, dict) else None
    if not isinstance(servers, dict):
        return None
    changed = False
    for name in names:
        changed = servers.pop(name, None) is not None or changed
    return cfg if changed else None
