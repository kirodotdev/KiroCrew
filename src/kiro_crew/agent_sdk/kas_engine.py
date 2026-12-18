"""What Crew knows about a KAS session's engine, for code outside the ACP layer.

The rules live in :mod:`kiro_crew.acp.kas_engine_features`; the one ACP-layer
read happens when a function here is called, so importing this module costs
only the stdlib.
"""

from __future__ import annotations


def _field(provider: object, name: str) -> str:
    """*provider*'s str field *name*, or its ``client``'s, else ``""``."""
    value = getattr(provider, name, None)
    if not isinstance(value, str):
        value = getattr(getattr(provider, "client", None), name, None)
    return value if isinstance(value, str) else ""


def discards_mcp_oauth(provider: object) -> bool:
    """Whether *provider*'s engine is KNOWN to drop a remote MCP server's ``oauth``.

    Known on Crew's own bundle route from the engine version Crew installed, and
    on the relay from the engine kiro-cli unpacked, read at spawn. The bundle
    version wins when set. *provider* carries the versions itself, or its
    ``client`` does.
    """
    from kiro_crew.acp.kas_engine_features import engine_discards_oauth

    engine = _field(provider, "kas_bundle_engine_version") or _field(
        provider, "kas_relay_engine_version"
    )
    return engine_discards_oauth(engine)


def oauth_version_features(provider: object) -> frozenset[str]:
    """The ``oauth`` wire features *provider*'s engine has by its version alone
    (``kas_engine_features.version_features``): which ``oauth.mode`` values and
    whether ``oauth.issuer`` reach it. Empty when the version is unknown. Read the
    way :func:`discards_mcp_oauth` reads the version.
    """
    from kiro_crew.acp.kas_engine_features import version_features

    engine = _field(provider, "kas_bundle_engine_version") or _field(
        provider, "kas_relay_engine_version"
    )
    return version_features(engine)


def sends_mcp_client_secret(provider: object) -> bool:
    """Whether *provider*'s engine announced ``mcpOAuthClientSecret``, so Crew sends a
    confidential MCP client's block without its secret and the secret through
    ``_kiro/mcp/oauth/setClientSecret``. *provider* is a session handle, or carries
    one as ``client``.
    """
    from kiro_crew.acp.kas_engine_features import MCP_OAUTH_CLIENT_SECRET, advertised_by

    if MCP_OAUTH_CLIENT_SECRET in advertised_by(provider):
        return True
    client = getattr(provider, "client", None)
    return client is not None and MCP_OAUTH_CLIENT_SECRET in advertised_by(client)


def engine_speaks_mcp_events(version: str | None) -> bool:
    """Whether a KAS engine at *version* is KNOWN to serve MCP events (unknown: False)."""
    from kiro_crew.acp.kas_engine_features import engine_speaks_mcp_events as speaks

    return speaks(version)


def mcp_events_floor() -> str:
    """The first engine release with MCP events, as ``major.minor.patch``."""
    from kiro_crew.acp.kas_engine_features import MCP_EVENTS_MIN_ENGINE_VERSION

    return ".".join(str(n) for n in MCP_EVENTS_MIN_ENGINE_VERSION)


def bundle_engine_version() -> str:
    """The engine Crew's own bundle route runs (the installed pinned bundle's record),
    ``""`` when it is not installed. Blocking: it reads the install record."""
    from kiro_crew.acp.chat_runtime_sharing import _bundle_engine_version

    return _bundle_engine_version() or ""


def relay_engine_version() -> str:
    """The engine kiro-cli's relay runs (its extract's ``@kiro/agent``), ``""`` when unknown.

    Blocking: it reads the extract's manifest.
    """
    from kiro_crew.acp.chat_runtime_sharing import relay_engine_version as read

    return read() or ""
