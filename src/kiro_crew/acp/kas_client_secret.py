"""A confidential MCP client's secret, handed to a KAS engine that takes it.

KAS 0.66.135 announces ``_meta.kiro.mcpOAuthClientSecret`` to a client that
declared ``secretStorage`` and serves ``_kiro/mcp/oauth/setClientSecret``
(kiro-agent ``mcp/oauth/client-secret-requests.ts``). It strips
``oauth.clientSecret`` from any config on purpose, so the secret has no other
way in. The projection then sends the session's own agent each confidential
block without its secret (``kas_engine_features.carry_oauth``), and this module
sends each secret after ``session/new`` or ``session/load``, naming the server
by ``sessionId`` and ``serverName``. The engine stores it in Crew's secret store
(``kiro.mcp.client-secret.<hash>``), keyed by the server's url and client id, and
reconnects the servers that use it.

The secret never reaches a log line, an error string or a notice: a failure is
logged by server name and error class or JSON-RPC code only.
"""

from __future__ import annotations

import dataclasses
import hashlib
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kiro_crew.acp import kas_engine_features
from kiro_crew.acp.mcp_session_report import NAME_CAP, sanitize_sink_text
from kiro_crew.mcp_oauth_projection import uses_client_credentials

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

logger = logging.getLogger(__name__)

METHOD_KAS_MCP_SET_CLIENT_SECRET = "_kiro/mcp/oauth/setClientSecret"

#: How long one ``setClientSecret`` may hold a session start. The engine answers
#: once the servers it reconnects settle or its own reset limit passes.
SET_CLIENT_SECRET_TIMEOUT_SECS = 30.0


@dataclass(frozen=True)
class PreregClient:
    """One server's secret and the client it belongs to. ``repr`` omits the secret."""

    value: str = field(repr=False)
    url: str
    client_id: str
    #: The ``oauth.issuer`` the secret is bound to: the one the server's entry
    #: sends, else its MCP Servers row's (``row_issuer``), or ``""``. A changed
    #: issuer moves the secret's pin on the engine, so the same secret is sent again.
    issuer: str = ""
    #: The secret came from the MCP sign-in vault (entered on the server's row),
    #: not from the server's config, so the owner can remove it at any time.
    stored: bool = False
    #: A settings-file server the engine loads itself (``includeMcpJson``), not one
    #: this session's entry carries: it is named to the engine by its client, not
    #: its name, since the file may point the name elsewhere by then.
    inherited: bool = False

    def digest(self) -> str:
        """Which secret this is for this client and issuer, without the secret itself."""
        material = "\0".join((self.url, self.client_id, self.issuer, self.value))
        return hashlib.sha256(material.encode("utf-8")).hexdigest()


def client_credentials_names(custom_agents: Any, agent: str) -> tuple[str, ...]:
    """The servers *agent*'s entry in *custom_agents* sends with ``oauth.mode``
    ``client-credentials``: they always need a client secret. Reads the entry the
    session sent, never a file."""
    entry = (
        next(
            (a for a in custom_agents if isinstance(a, dict) and a.get("id") == agent),
            None,
        )
        if isinstance(custom_agents, list)
        else None
    )
    servers = entry.get("mcpServers") if isinstance(entry, dict) else None
    return tuple(
        name
        for name, spec in (servers.items() if isinstance(servers, dict) else ())
        if isinstance(name, str)
        and isinstance(spec, dict)
        and uses_client_credentials(spec.get("oauth"))
    )


def declared_clients(
    custom_agents: Any,
    agent: str,
    collected: Mapping[str, str],
    stored: Callable[[str, str, str], str | None] | None = None,
    inherited: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
    issuer_of: Callable[[str, str, str], str] | None = None,
) -> dict[str, PreregClient]:
    """The secrets to send for the servers *agent*'s entry in *custom_agents* still
    declares with an ``oauth.clientId`` and a url: the ones the engine can name.

    A server's own ``oauth.clientSecret`` (*collected*, by server name) wins. With
    *stored* (an engine that takes secrets), every other such server gets the
    secret the person entered on its MCP Servers row, ``stored(url, client_id, issuer)``
    (:mod:`kiro_crew.mcp_client_secret_store`); a server with neither sends none.
    A later step of the projection may drop a server the first pass kept (a
    switched-off server, a parent's limit); its secret is not sent. Blocking when
    *stored* reads the vault. *inherited*, given the entry, returns the settings-file
    servers the engine starts for it beside its own (``kas_settings_mcp.inherited_servers``);
    such an entry's own ``oauth.clientSecret`` wins over the row-saved one, as for the
    agent's own servers. *issuer_of* (:func:`row_issuer`), given the server's name,
    url and client id, names the issuer a row-saved secret is read under when the
    entry sent carries none; the target keeps that issuer for the delivery re-reads.
    """
    if not isinstance(custom_agents, list) or (not collected and stored is None):
        return {}
    entry = next((a for a in custom_agents if isinstance(a, dict) and a.get("id") == agent), None)
    own = entry.get("mcpServers") if isinstance(entry, dict) else None
    own = own if isinstance(own, dict) else {}
    # A server the agent reaches only through the settings files (``includeMcpJson``)
    # gets a row-saved secret too: *inherited* names those the engine starts.
    files = inherited(entry) if stored is not None and inherited and isinstance(entry, dict) else {}
    servers = {**{n: e for n, e in files.items() if n not in own}, **own}
    out: dict[str, PreregClient] = {}
    for name, server in servers.items():
        oauth = server.get("oauth") if isinstance(server, dict) else None
        client_id = oauth.get("clientId") if isinstance(oauth, dict) else None
        url = server.get("url") if isinstance(server, dict) else None
        if not (isinstance(client_id, str) and client_id and isinstance(url, str) and url):
            continue
        issuer = oauth.get("issuer") if isinstance(oauth, dict) else None
        issuer = issuer if isinstance(issuer, str) else ""
        if name in own:
            value = collected.get(name)
        else:
            # An inherited entry is read by the engine itself, so its own secret,
            # if it names one, is taken from the entry here.
            config = oauth.get("clientSecret") if isinstance(oauth, dict) else None
            value = config if isinstance(config, str) and config else None
        from_vault = False
        if value is None and stored is not None:
            if not issuer and issuer_of is not None:
                issuer = issuer_of(name, url, client_id)
            value = stored(url, client_id, issuer)
            from_vault = True
        if not value:
            continue
        out[name] = PreregClient(
            value=value,
            url=url,
            client_id=client_id,
            issuer=issuer,
            stored=from_vault,
            inherited=name not in own,
        )
    return out


def stored_secret_reader(
    engine_features: Iterable[str],
) -> Callable[[str, str, str], str | None] | None:
    """``(url, client_id, issuer) -> secret`` over the MCP sign-in vault, failing soft, or
    None for an engine that does not announce ``mcpOAuthClientSecret``: the vault
    is read only for an engine that takes secrets.

    A vault that cannot be read sends no stored secret: the server then reports
    that it needs one, as it would with none stored. Logged by error class only.
    """
    if kas_engine_features.MCP_OAUTH_CLIENT_SECRET not in engine_features:
        return None

    def read(url: str, client_id: str, issuer: str) -> str | None:
        try:
            return _load_stored(url, client_id, issuer)
        except Exception as exc:  # noqa: BLE001 - one server's secret, never the session
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure - logs the error class only, never the secret value
            logger.warning("stored MCP client secret could not be read (%s)", type(exc).__name__)
            return None

    return read


def _load_stored(url: str, client_id: str, issuer: str) -> str | None:
    """The row-saved secret for exactly this client and *issuer*. Blocking.

    Session start and the delivery-time re-reads use this one rule, so they always
    agree on which secret is meant.
    """
    from kiro_crew import mcp_client_secret_store

    return mcp_client_secret_store.load(url, client_id, issuer)


def row_issuer(name: str, url: str, client_id: str) -> str:
    """The ``oauth.issuer`` of the MCP Servers row *name* for this client, or ``""``. Blocking.

    An engine too old for ``oauth.issuer`` gets an entry without it, while the row
    saved its secret under the issuer its own config names: that row, matched by
    name, url and client id, gives the issuer to read under. Never another entry's:
    a secret bound to one issuer is not sent for an entry that names none.
    """
    from kiro_crew.mcp_discovery import list_servers

    for s in list_servers():
        if s.name == name and s.url == url and s.client_id == client_id:
            return getattr(s, "oauth_issuer", "") or ""
    return ""


async def deliver_prereg_clients(
    runtime: AcpRuntime, session_id: str, collected: Mapping[str, PreregClient]
) -> None:
    """Send each of *collected* to the engine for *session_id*, awaited in turn.

    A client (url and client id) whose LAST secret this engine process took is the
    same one, under the same ``oauth.issuer``, is not sent again: the engine keeps
    it in the store, and each send reconnects the servers that use it. Only the
    latest secret per client is remembered, so a secret restored after a change is
    sent again. A refused or failed send is logged and the session goes on; its
    server then asks for a sign-in that cannot finish, as it did before the engine
    took secrets.

    A secret the owner saved on the server's row (``stored``) can be replaced or
    removed while a session starts, so its sends are serialized per process
    (``runtime._mcp_prereg_lock``) and each sends the vault's value at that moment,
    not the one the session read. It counts as already sent only while the
    engine's own copy is still in the vault (a removal deletes it). If it was
    replaced or removed during the send, the engine's fresh copy is deleted when it
    is still the value sent, and the next session sends the current one.
    """
    for name, target in collected.items():
        label = sanitize_sink_text(name, NAME_CAP)
        if not target.stored:
            # The server's own config names this value: a row removal of the same
            # value must not keep the engine from saving it.
            await _lift_removed(target, label)
            await _deliver(runtime, session_id, name, label, target)
            continue
        async with runtime._mcp_prereg_lock:
            read, current = await _current_stored(target, label)
            if not read or current is None:
                continue
            target = dataclasses.replace(target, value=current)
            if not await _deliver(runtime, session_id, name, label, target):
                continue
            # A failed re-read proves no change, so the engine keeps what it took.
            read, now = await _current_stored(target, label)
            if read and now != current:
                runtime._mcp_prereg_sent.pop((target.url, target.client_id), None)
                await _forget_engine_copy(target, label)


async def _deliver(
    runtime: AcpRuntime,
    session_id: str,
    name: str,
    label: str,
    target: PreregClient,
) -> bool:
    """Send *target* unless this engine already took it. True when it was sent now."""
    sent: dict[tuple[str, str], str] = runtime._mcp_prereg_sent
    client, digest = (target.url, target.client_id), target.digest()
    # Skipped only while the engine's copy is still this secret: a row removal, or
    # another engine process, may have changed it since this engine took it.
    if sent.get(client) == digest and await _engine_holds(target):
        return False
    try:
        await runtime._send_and_await(
            METHOD_KAS_MCP_SET_CLIENT_SECRET,
            _set_params(session_id, name, target),
            timeout=SET_CLIENT_SECRET_TIMEOUT_SECS,
            # No mode id to translate; the params go out exactly as built.
            translate=False,
        )
    except Exception as exc:  # noqa: BLE001 -- one server's sign-in, never the session
        # Class and code only: an engine's message is not ours to trust with a value.
        rpc_error = getattr(exc, "rpc_error", None)
        code = rpc_error.get("code") if isinstance(rpc_error, dict) else None
        logger.warning(
            "MCP server %s: the engine refused its confidential OAuth client (%s%s)",
            label,
            type(exc).__name__,
            f", code {code}" if isinstance(code, int) else "",
        )
        return False
    sent[client] = digest
    logger.info("MCP server %s: confidential OAuth client set up on the engine", label)
    return True


def _set_params(session_id: str, name: str, target: PreregClient) -> dict[str, str]:
    """The ``setClientSecret`` params for *target*.

    A server this session's entry carries is named by session and name: the engine
    runs exactly that entry. An inherited one is read from the settings files twice,
    by Crew and then by the engine, and an edit in between could point its name at
    another server, so it is named by the url and client id Crew read: a server whose
    client differs never uses it. A secret saved on the row, or read from a settings
    file, goes with the issuer it is bound to as ``authorizationServer``, also when
    that issuer came from the row rather than the entry (``row_issuer``): the engine
    refuses to store it for another authorization server, and pins it to that one
    when the entry names none. The agent's own config secret goes exactly as before,
    with no ``authorizationServer``, since the engine reads that entry's issuer itself.
    """
    params = (
        {"url": target.url, "clientId": target.client_id, "clientSecret": target.value}
        if target.inherited
        else {"sessionId": session_id, "serverName": name, "clientSecret": target.value}
    )
    if target.issuer and (target.stored or target.inherited):
        params["authorizationServer"] = target.issuer
    return params


async def _current_stored(target: PreregClient, label: str) -> tuple[bool, str | None]:
    """Whether the vault could be read, and the secret it holds for *target*'s client
    now (``None`` for none): the owner may have replaced or removed it on the
    server's row since the session read it."""
    import asyncio

    try:
        return True, await asyncio.to_thread(
            _load_stored, target.url, target.client_id, target.issuer
        )
    except Exception as exc:  # noqa: BLE001 -- the caller decides what an unread vault means
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure - logs the server name and error class only, never the secret value
        logger.warning(
            "MCP server %s: stored client secret not re-read (%s)", label, type(exc).__name__
        )
        return False, None


async def _engine_holds(target: PreregClient) -> bool:
    """Whether the engine's own copy for *target*'s client is still *target*'s secret.
    A removal deletes it and another engine process may have stored a different one,
    so a secret this engine took before must then be sent again."""
    import asyncio

    from kiro_crew import mcp_client_secret_store

    try:
        return await asyncio.to_thread(
            mcp_client_secret_store.engine_copy_is, target.url, target.client_id, target.value
        )
    except Exception:  # noqa: BLE001 -- unknown: sending again is the safe side
        return False


async def _lift_removed(target: PreregClient, label: str) -> None:
    from kiro_crew import mcp_client_secret_store

    try:
        await mcp_client_secret_store.lift_removed(target.url, target.client_id, target.value)
    except Exception as exc:  # noqa: BLE001 -- the hand-off still goes; logged
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure - logs the server name and error class only, never the secret value
        logger.warning("MCP server %s: removal marker not lifted (%s)", label, type(exc).__name__)


async def _forget_engine_copy(target: PreregClient, label: str) -> None:
    from kiro_crew import mcp_client_secret_store

    try:
        await mcp_client_secret_store.forget_engine_copy(
            target.url, target.client_id, only_if=target.value
        )
    except Exception as exc:  # noqa: BLE001 -- one server's sign-in, never the session
        # shortcut: a vault error here leaves the engine's copy of a secret removed
        # mid-send in place, logged only; saving and removing the secret again
        # clears it. Upgrade to one gateway-wide per-client lock shared with
        # ``mcp_client_secret_store.clear`` if this is seen in practice.
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure - logs the server name and error class only, never the secret value
        logger.warning(
            "MCP server %s: changed client secret not taken back (%s)", label, type(exc).__name__
        )
        return
    logger.info("MCP server %s: client secret changed while it was handed over; taken back", label)
