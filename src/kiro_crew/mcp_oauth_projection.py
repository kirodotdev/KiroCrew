"""A remote MCP server's ``oauth`` block on the KAS projection.

KAS engines before 0.66.104 drop the block a ``customAgents`` entry carries, so a
pre-registered client cannot sign in there; 0.66.104 keeps it. :mod:`kiro_crew.acp.kas_agents`
sends it to every engine (``kas_engine_features.carry_oauth``), narrowed by
:func:`wire_oauth`, and the session-start notice names the loss where Crew knows
the engine is older, and on any engine for a block :func:`oauth_withheld` says
sends nothing. ``mode`` and ``issuer`` go only to an engine whose version has
them (:data:`OAUTH_MODES_ENTERPRISE`, :data:`OAUTH_CLIENT_CREDENTIALS`). This
leaf holds the pieces both read.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from kiro_crew.mcp_cleanup import (
    KIROCREW_BIN_MCP_SERVERS,
    mcp_entry_is_muted,
    mcp_entry_is_registry_governed,
)

#: How a server's discarded ``oauth`` block is named in the lost-keys list, and
#: how the session notice reads the server name back out of it.
MCP_OAUTH_KEY_PREFIX = "mcpServers."
MCP_OAUTH_KEY_SUFFIX = ".oauth"

_MANAGED = frozenset(KIROCREW_BIN_MCP_SERVERS)

#: The ``oauth`` keys Crew sends over ACP. ``clientSecret`` is not one, and neither
#: is ``clientMetadataUrl``: without a ``clientId`` it changes the engine's grant key.
OAUTH_WIRE_KEYS = ("clientId", "redirectUri")
OAUTH_SCOPES_KEY = "oauthScopes"
#: A confidential client's secret. Never in the block Crew sends; an engine that
#: takes it gets it through ``_kiro/mcp/oauth/setClientSecret``.
CLIENT_SECRET_KEY = "clientSecret"
#: How the engine gets a token (``browser``, ``enterprise``, ``auto``,
#: ``client-credentials``), and the authorization server a client belongs to.
OAUTH_MODE_KEY = "mode"
OAUTH_ISSUER_KEY = "issuer"

#: Wire features no engine announces: Crew knows them from the engine's version
#: (``kas_engine_features.version_features``). The engine's ``oauth.mode`` is a
#: closed enum, so a value it does not know fails the server's config; each value
#: is sent only to an engine that has it, and otherwise the block goes out as it
#: did before the key was sent.
#: ``enterprise``, ``auto`` and ``browser`` (KAS 0.66.109).
OAUTH_MODES_ENTERPRISE = "crew.oauthModesEnterprise"
#: ``client-credentials`` and ``issuer`` (KAS 0.66.149).
OAUTH_CLIENT_CREDENTIALS = "crew.oauthClientCredentials"

#: The ``oauth.mode`` of a server that signs in as its own pre-registered client,
#: which always needs a client secret.
MODE_CLIENT_CREDENTIALS = "client-credentials"

_MODES_BY_FEATURE = {
    OAUTH_MODES_ENTERPRISE: ("browser", "enterprise", "auto"),
    OAUTH_CLIENT_CREDENTIALS: (MODE_CLIENT_CREDENTIALS,),
}


def wire_modes(features: Iterable[str]) -> frozenset[str]:
    """The ``oauth.mode`` values an engine with *features* accepts."""
    return frozenset(m for f in features for m in _MODES_BY_FEATURE.get(f, ()))


def registry_withheld(name: str, entry: dict[str, Any], registry_mode: bool) -> bool:
    """Whether the KAS projection withholds *entry* for the registry filter."""
    return name not in _MANAGED and (registry_mode or mcp_entry_is_registry_governed(entry))


def names_client_secret(oauth: Any) -> bool:
    """Whether an ``oauth`` block names a ``clientSecret``, so KAS never receives it."""
    return isinstance(oauth, Mapping) and bool(oauth.get(CLIENT_SECRET_KEY))


def uses_client_credentials(oauth: Any) -> bool:
    """Whether an ``oauth`` block's ``mode`` is ``client-credentials``."""
    return isinstance(oauth, Mapping) and oauth.get(OAUTH_MODE_KEY) == MODE_CLIENT_CREDENTIALS


def oauth_issuer(oauth: Any) -> str:
    """An ``oauth`` block's ``issuer`` when it is a non-empty string, else ``""``."""
    issuer = oauth.get(OAUTH_ISSUER_KEY) if isinstance(oauth, Mapping) else None
    return issuer if isinstance(issuer, str) and issuer else ""


def wire_scopes(value: Any) -> list[str] | None:
    """*value* as an ``oauthScopes`` list Crew sends, else None."""
    if isinstance(value, list) and all(isinstance(s, str) for s in value):
        return list(value)
    return None


def wire_oauth(oauth: Any, features: Iterable[str] = ()) -> tuple[dict[str, str], list[str] | None]:
    """What Crew sends over ACP for an ``oauth`` block: the narrowed block and the
    nested ``oauthScopes`` it moves to the entry.

    The block keeps :data:`OAUTH_WIRE_KEYS` with non-empty string values. With
    *features* (the engine's, :data:`OAUTH_MODES_ENTERPRISE` and
    :data:`OAUTH_CLIENT_CREDENTIALS`) it also keeps a ``mode`` the engine accepts
    (:func:`wire_modes`) and, with :data:`OAUTH_CLIENT_CREDENTIALS`, a string
    ``issuer``; the engine checks the issuer's URL itself. A non-object block, or
    one that names a ``clientSecret``, sends nothing: ``({}, None)``.
    """
    if not isinstance(oauth, Mapping) or names_client_secret(oauth):
        return {}, None
    kept = {k: oauth[k] for k in OAUTH_WIRE_KEYS if isinstance(oauth.get(k), str) and oauth[k]}
    features = frozenset(features)
    mode = oauth.get(OAUTH_MODE_KEY)
    if isinstance(mode, str) and mode in wire_modes(features):
        kept[OAUTH_MODE_KEY] = mode
    issuer = oauth.get(OAUTH_ISSUER_KEY)
    if OAUTH_CLIENT_CREDENTIALS in features and isinstance(issuer, str) and issuer:
        kept[OAUTH_ISSUER_KEY] = issuer
    return kept, wire_scopes(oauth.get(OAUTH_SCOPES_KEY))


def sends_with_secret(oauth: Any, features: Iterable[str] = ()) -> bool:
    """Whether a confidential *oauth* block can reach an engine that takes its
    secret through ``setClientSecret``: the secret is a string and the block keeps
    a ``clientId`` without it (the engine keys the secret by url and client id).
    *features* is handed to :func:`wire_oauth`."""
    if not names_client_secret(oauth) or not isinstance(oauth[CLIENT_SECRET_KEY], str):
        return False
    public = {k: v for k, v in oauth.items() if k != CLIENT_SECRET_KEY}
    return bool(wire_oauth(public, features)[0].get("clientId"))


def oauth_withheld(oauth: Any, *, sends_secret: bool = False, features: Iterable[str] = ()) -> bool:
    """Whether a set ``oauth`` block reaches no engine: :func:`wire_oauth` sends
    nothing from it (a ``clientSecret``, only a ``clientMetadataUrl``, only
    unknown keys, or only a ``mode`` the engine's *features* do not take).

    With *sends_secret* (an engine that takes the secret through
    ``setClientSecret``), a confidential block that keeps a ``clientId`` is sent
    without its secret, so it is not withheld.
    """
    if sends_secret and names_client_secret(oauth):
        return not sends_with_secret(oauth, features)
    return bool(oauth) and wire_oauth(oauth, features) == ({}, None)


def servers_with_discarded_oauth(
    spec: dict[str, Any],
    registry_governed: Callable[[], bool],
    *,
    withheld_only: bool = False,
    sends_secret: bool = False,
    features: Iterable[str] = (),
) -> list[str]:
    """Names of *spec*'s declared MCP servers whose ``oauth`` block KAS discards.

    With *withheld_only*, only the blocks :func:`oauth_withheld` names count: the
    projection sends nothing from those on any engine, while an engine that keeps
    the block receives the others. *sends_secret* and *features* are handed to
    :func:`oauth_withheld`.

    An entry the projection never declares (muted, or withheld by the registry
    filter) is skipped: it does not run at all, so naming its sign-in would
    mislead. *registry_governed* is read only when some entry sets ``oauth``.
    """
    servers = spec.get("mcpServers")
    if not isinstance(servers, dict):
        return []
    with_oauth = [
        (name, entry)
        for name, entry in servers.items()
        if isinstance(name, str)
        and name
        and isinstance(entry, dict)
        and entry.get("oauth")
        and (
            not withheld_only
            or oauth_withheld(entry["oauth"], sends_secret=sends_secret, features=features)
        )
        and not mcp_entry_is_muted(entry)
    ]
    if not with_oauth:
        return []
    mode = registry_governed()
    return [name for name, entry in with_oauth if not registry_withheld(name, entry, mode)]


def oauth_lost_keys(names: Iterable[str]) -> list[str]:
    """The lost-keys entries for *names*: ``mcpServers.<name>.oauth``."""
    return [f"{MCP_OAUTH_KEY_PREFIX}{name}{MCP_OAUTH_KEY_SUFFIX}" for name in names]


def oauth_servers_in(keys: Iterable[str]) -> list[str]:
    """The server names read back out of the ``mcpServers.<name>.oauth`` *keys*."""
    pre, suf = MCP_OAUTH_KEY_PREFIX, MCP_OAUTH_KEY_SUFFIX
    return [
        k[len(pre) : -len(suf)]
        for k in keys
        if k.startswith(pre) and k.endswith(suf) and len(k) > len(pre) + len(suf)
    ]
