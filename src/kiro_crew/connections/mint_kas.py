"""A Settings or Connections sign-in run on the KAS engine, for chats that run on KAS.

A chat on KAS (the default backend) reads a remote MCP server's OAuth tokens from
Kiro Crew's gateway-wide grant vault, through the engine's ``_kiro/secret/*``
requests (``acp/kas_secret_storage.py``). The cold mint
(:mod:`kiro_crew.connections.mint`) runs kiro-cli, whose grant lands in kiro-cli's
own cache, and no KAS chat reads that cache. So while chats run on KAS, the
sign-in for a server the engine is sent as its bare url runs here instead, on a
KAS engine process of its own (:func:`kas_connect_entry`):

1. The one-server mint spec is written exactly as the kiro-cli mint writes it,
   and a KAS engine process starts with it. With ``agent.kas_persist_mcp_sign_in``
   on, its handshake declares Crew's secret storage, so whatever the engine
   stores lands in the vault every KAS chat reads. With it off the handshake
   declares none and the engine keeps the sign-in in its own memory: this flow
   then neither reads nor writes the vault.
2. The session reports the server. Connected means the vault already holds a
   working sign-in, or the server needs none: the row is ``granted``.
3. A server that needs authorization is sent ``_kiro/mcp/resetServer`` with
   ``startOAuth``, and so is one whose saved tokens failed. A server with saved
   tokens that reports no state within ``_SAVED_SIGN_IN_SETTLE_SECONDS`` signs in
   on a second engine, because the first one's sign-in would wait on the connect
   that may still be refreshing them. The first engine is kept for the refresh
   it may have sent, until it reports a state or the mint's deadline passes, and
   from then on writes only over the entries it read. The saved sign-in is not
   removed: the second engine keeps the url's sign-in entries apart from the
   vault, so it reads none and its reset deletes none of the vault's, and its
   completed sign-in is written to the vault, replacing the old one only then.
   A row cancelled or replaced by then ends before its link is shown, and a
   sign-in left unfinished leaves the saved one as it was. The consent URL
   arrives as ``_kiro/openExternalUrl`` and runs the discovery step and
   credential gate a kiro-cli URL runs before the row shows it.
4. The process is held while the user consents: the engine's callback listener
   and its PKCE verifier live in it. The row turns ``granted`` once the vault holds
   the server's ``tokens`` entry from this sign-in (a sign-in that is not saved:
   once the session reports the server ready, and the row says ``not_saved``),
   and ``expired`` when the engine ends the sign-in without one or the TTL passes.

An entry with an ``oauth`` block (an operator's pre-registered client, which only
kiro-cli reads) or with headers keeps the kiro-cli mint, and so does every sign-in
while chats run on another backend. On a host with no kiro-cli such a Connect
fails, and its card names no kiro-cli step (``mint_kiro_cli_missing``).

The row, its holdings and their release are the cold mint's (``MintState``,
``_dispose_mint``), read through that module at call time, so a test that swaps
its table reaches this flow too. No filesystem call runs on the event loop: each
one goes through ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Mapping

from kiro_crew import mcp_grant_kas, platform_compat
from kiro_crew.config.paths import data_home
from kiro_crew.connections import mint as _mint
from kiro_crew.connections import status as _status
from kiro_crew.connections.mint import MintState
from kiro_crew.connections.registry import Provider, get_provider, is_preregistered
from kiro_crew.mcp_oauth_discovery import approve_discovered_oauth_endpoint
from kiro_crew.mcp_utils import mcp_server_alias
from kiro_crew.security import (
    oauth_url_contains_credential,
    sanitized_oauth_endpoint_display,
)
from kiro_crew.start_priority import person_priority

logger = logging.getLogger(__name__)

#: How long one drain of the mint session's queue waits for a frame.
_SETTLE_SECONDS = 0.5
#: How long the session may take to be torn down before the process is killed.
_SESSION_DESTROY_TIMEOUT_SECONDS = 3.0
#: The report buckets that end the wait for the server's first state.
_REPORTED_STATES = ("ready", "awaiting_auth", "failed")
#: How long a server with saved tokens may report none of ``_REPORTED_STATES``
#: before the sign-in starts anyway: a refresh the token endpoint never answers
#: holds it connecting for minutes, past the row's wait for an approval link.
_SAVED_SIGN_IN_SETTLE_SECONDS = 20.0
#: ``kasChatSignIn`` on an MCP Servers row (:func:`kas_sign_in_routes`): a sign-in
#: made from the row is not saved where a KAS chat reads it (it runs on kiro-cli,
#: or on a KAS engine that keeps it in memory), so a KAS chat signs in from the chat.
KAS_CHAT_SIGN_IN_CHAT = "chat"
#: ``kasChatSignIn``: the row's sign-in would be saved for KAS chats, but the grant
#: it holds now only kiro-cli's cache has, so signing in again is what reaches them.
KAS_CHAT_SIGN_IN_AGAIN = "again"


#: How the engine reports a vendor's authorization error response on a server.
_ENGINE_REFUSAL = "OAuth authorization failed: "


class _KasMintFailed(Exception):
    """A KAS sign-in that cannot continue; ``reason`` is the row's coarse code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _acp_runtime_factory() -> Any:
    """The agent-runtime class, through the session manager's loader (see ``warm``).

    Application code does not import ``kiro_crew.acp``
    (``scripts/check_agent_sdk_boundary.py``), and this is the sanctioned accessor
    the warm mint uses too. It is also what a test substitutes a fake runtime for.
    """
    from kiro_crew.session import _load_bg_runtime_types

    return _load_bg_runtime_types()[0]


def kas_signs_in(entry: Mapping[str, Any] | None = None) -> bool:
    """Whether a sign-in for *entry* is saved where a KAS chat reads it. Blocking (reads config).

    True while ordinary chats run on KAS and sign-in persistence is on, for an
    entry the engine is sent as its bare url: no ``oauth`` block and no headers,
    and an ASCII url the vault's entry name can be derived from. With persistence
    off such a Connect still runs on the KAS engine (:func:`kas_connect_entry`),
    but nothing keeps the sign-in, so this is False. ``None`` skips the entry
    half, for a caller that has no entry in hand.
    """
    if entry is not None and not _sent_bare(entry):
        return False
    return _status.chat_backend_is_kas() and mcp_grant_kas.persistence_enabled()


def _sent_bare(entry: Mapping[str, Any]) -> bool:
    """Whether the engine is sent *entry* as its bare url, the entry half of :func:`kas_signs_in`."""
    from kiro_crew.mcp_gateway.remote_sign_in import helper_argv

    url = entry.get("url")
    # A runnable headersHelper is bridged like headers (the projection's own parser):
    # the engine gets a local bridge, never the bare url, so no grant is read for it.
    if entry.get("oauth") or entry.get("headers") or helper_argv(entry.get("headersHelper")):
        return False
    return isinstance(url, str) and url.isascii()


def kiro_cli_sign_in_providers(providers: list[Provider]) -> list[Provider]:
    """The *providers* whose Connect still signs in on kiro-cli. Blocking (reads config).

    The premint asks before the click, so each provider is judged by the entry its
    Connect will mount (:func:`kas_connect_entry`), whether or not sign-ins are
    saved: a pre-registered provider, and one whose main-spec entry the engine is
    not sent bare, keep kiro-cli. A provider the spec does not hold yet gets the
    registry's url, sent bare, written by its Connect before the mint starts, so it
    signs in on the KAS engine.
    """
    if not _status.chat_backend_is_kas():
        return list(providers)
    servers = _configured_servers()
    kept: list[Provider] = []
    for provider in providers:
        entry = servers.get(mcp_server_alias(str(provider["slug"])))
        if is_preregistered(provider) or (isinstance(entry, dict) and not _sent_bare(entry)):
            kept.append(provider)
    return kept


def kas_chat_sign_in_urls(providers: list[Provider]) -> dict[str, str | None]:
    """The url a KAS chat reads each provider's saved sign-in at, by slug. Blocking.

    The entry a KAS chat mounts is the main spec's, from one read, or while the
    spec holds none the registry's url, which Connect writes bare (as
    :func:`kiro_cli_sign_in_providers` reasons). ``None`` for an entry the engine
    is not sent bare (:func:`_sent_bare`): one with headers reaches it through
    Crew's stdio bridge, which forwards those headers and never reads the vault.
    """
    servers = _configured_servers()
    urls: dict[str, str | None] = {}
    for provider in providers:
        slug = str(provider["slug"])
        entry = servers.get(mcp_server_alias(slug))
        if not isinstance(entry, dict):
            urls[slug] = str(provider["mcp_url"])
        else:
            urls[slug] = str(entry["url"]) if _sent_bare(entry) else None
    return urls


def _configured_servers() -> dict[str, Any]:
    """The main agent spec's ``mcpServers``, through the hardened reader. Blocking."""
    from kiro_crew import agent as _agent
    from kiro_crew.agent_discovery import _read_agent_spec
    from kiro_crew.agent_files import AGENT_FILENAME

    spec = _read_agent_spec(
        _agent.kiro_agents_dir_path() / AGENT_FILENAME,
        operation="connections_mint",
        source="dashboard",
    )
    servers = spec.get("mcpServers") if isinstance(spec, dict) else None
    return servers if isinstance(servers, dict) else {}


def _configured_entry(slug: str) -> dict[str, Any] | None:
    """*slug*'s entry in the main agent spec. Blocking."""
    entry = _configured_servers().get(mcp_server_alias(slug))
    return dict(entry) if isinstance(entry, dict) else None


def kas_sign_in_routes(names: list[str]) -> dict[str, bool] | None:
    """Whether a sign-in for each MCP server in *names* is saved for KAS chats. Blocking.

    The answer :func:`kas_sign_in_entry` gives for one server, for every row of the
    MCP Servers table from one read of the main agent spec: a pre-registered
    provider, a name the spec does not hold, and an entry the engine is not sent
    bare keep the kiro-cli mint. With sign-in persistence off no name's sign-in is
    saved.
    ``None`` while ordinary chats do not run on KAS, or the config cannot be read:
    then no KAS chat is there to read a sign-in.
    """
    if not _status.chat_backend_is_kas():
        return None
    if not mcp_grant_kas.persistence_enabled():
        return dict.fromkeys(names, False)
    servers = _configured_servers()
    return {name: _kas_sign_in_server(name, servers.get(mcp_server_alias(name))) for name in names}


def _kas_sign_in_server(name: str, entry: object) -> bool:
    """Whether a KAS chat signs in to the server *name* with *entry* through the vault."""
    provider = get_provider(name)
    return (
        (provider is None or not is_preregistered(provider))
        and isinstance(entry, dict)
        and _sent_bare(entry)
    )


def kas_sign_in_servers() -> dict[str, str] | None:
    """The url of every main-spec MCP server a KAS chat signs in to through the vault. Blocking.

    By server name: the servers whose sign-in is saved for KAS chats
    (:func:`kas_sign_in_routes`), from one read of the main agent spec. ``None``
    while ordinary chats do not run on KAS, ``{}`` with sign-in persistence off: no
    KAS chat reads a saved sign-in then.
    """
    if not _status.chat_backend_is_kas():
        return None
    if not mcp_grant_kas.persistence_enabled():
        return {}
    return kas_sign_in_urls(_configured_servers())


def kas_sign_in_urls(servers: Mapping[str, Any]) -> dict[str, str]:
    """The url of each entry of *servers* a KAS chat signs in to through the vault, by name.

    The entry half of :func:`kas_sign_in_servers` for an ``mcpServers`` map read
    from anywhere; the caller has already asked whether chats run on KAS with
    persistence on.
    """
    return {
        str(name): str(entry["url"])
        for name, entry in servers.items()
        if _kas_sign_in_server(str(name), entry)
    }


def kas_connect_entry(slug: str, pinned: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The entry a Connect for *slug* mounts on the KAS engine, or ``None`` for kiro-cli.

    While ordinary chats run on KAS, for an entry the engine is sent bare
    (:func:`_sent_bare`) that is not a pre-registered registry provider's, whether
    or not sign-in persistence is on: off, the engine keeps the sign-in in memory.
    *pinned* is the validated entry of an owner-added server; a registry provider's
    entry is read from the main agent spec. Blocking (reads the spec and config).
    """
    entry = _candidate_entry(slug, pinned)
    if entry is None or not _sent_bare(entry) or not _status.chat_backend_is_kas():
        return None
    return entry


def _candidate_entry(slug: str, pinned: dict[str, Any] | None) -> dict[str, Any] | None:
    """The entry a KAS sign-in for *slug* would mount, before the entry and backend checks.

    ``None`` for a pre-registered provider and for a slug the spec does not hold.
    Blocking (reads the spec).
    """
    if pinned is None:
        provider = get_provider(slug)
        if provider is not None and is_preregistered(provider):
            return None
    return dict(pinned) if pinned is not None else _configured_entry(slug)


def kas_sign_in_entry(slug: str, pinned: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The entry of a KAS sign-in for *slug* that is saved for KAS chats, else ``None``.

    :func:`kas_connect_entry` while sign-in persistence is on: such a Connect
    leaves the sign-in in the grant vault a KAS chat reads. Blocking.
    """
    entry = kas_connect_entry(slug, pinned)
    if entry is None or not mcp_grant_kas.persistence_enabled():
        return None
    return entry


def forget_kas_sign_in(mcp_url: str) -> bool | None:
    """Delete the engine's saved sign-in for *mcp_url* from the grant vault. Blocking.

    Removes the ``tokens`` and client registration entries, as a kiro-cli Disconnect unlinks
    its token and registration pair. ``True``: entries were removed and no
    ``tokens`` entry is left. ``False``: none was stored. ``None``: one may still be
    there, because a vault directory is a link (refused, as the engine's store
    refuses it), the vault cannot be read, or the write failed. Entry names are
    compared; no value is read or logged.
    """
    if not mcp_url.isascii():
        return None
    root = mcp_grant_kas.grant_store_root(data_home())
    for path in (root.parent, root, root / ".vault"):
        if platform_compat.is_link_or_junction(path):
            return None
    # A stat, not ``exists()``: from Python 3.14 that answers "no store" for any
    # OSError, and an unreadable vault must not read as nothing stored.
    try:
        (root / ".vault" / "secrets.enc").stat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return None
    from kiro_crew.secrets import SecretVault

    vault = SecretVault(root)
    try:
        names = set(vault.list_names())
        stored = [name for name in mcp_grant_kas.kas_saved_sign_in_names(mcp_url) if name in names]
        for name in stored:
            vault.delete_sync(name)
    except (OSError, ValueError):
        logger.warning("KAS saved sign-in could not be removed from the grant vault")
        return None
    if mcp_grant_kas.kas_grant_presence(mcp_url, store_root=root) is not False:
        return None
    return bool(stored)


class _KasMintProcess:
    """One KAS engine process and the one session a sign-in holds on it.

    Shaped like the kiro-cli client the cold mint holds (``_pid``,
    ``is_process_alive``, ``shutdown``), so the row's PID claim, liveness check and
    release treat both the same. ``pid`` is what the kill gate's tenancy reads.
    """

    def __init__(self, runtime: Any) -> None:
        self.runtime = runtime
        self.handle: Any = None

    @property
    def pid(self) -> int | None:
        pid = getattr(self.runtime, "pid", None)
        return pid if isinstance(pid, int) and pid > 0 else None

    @property
    def _pid(self) -> int:
        return self.pid or 0

    @property
    def secret_server(self) -> Any:
        """The runtime's secret storage server, or ``None`` with sign-in saving off.

        Reached through the attribute: application code does not import ``kiro_crew.acp``.
        """
        return getattr(self.runtime, "_mcp_secret_server", None)

    def is_process_alive(self) -> bool:  # pid-owner-ok: the mint owns this engine
        try:
            return bool(self.runtime.is_alive())
        except Exception:  # noqa: BLE001 -- liveness must never raise into a serve
            logger.debug("KAS mint liveness check failed", exc_info=True)
            return False

    async def open(
        self, agent: str, kept_apart: tuple[str, ...] = (), *, session: bool = True
    ) -> None:
        """Start the engine with *agent* and, unless *session* is False, open the
        session that mounts its server.

        *kept_apart*: vault entry names this process keeps apart from the vault
        (``SecretStorageServer.keep_apart``). A process spawned with no secret
        server, as once sign-in saving was turned off, fails the start then: its
        sign-in would not be saved, and the old tokens would read as its proof.
        """
        priority = person_priority(True)
        await self.runtime.spawn(start_priority=priority)
        # The engine reads the saved sign-in as the session mounts the server, so
        # the names are kept apart before the session opens.
        if kept_apart:
            server = self.secret_server
            if server is None:
                raise _KasMintFailed("mint_server_failed")
            server.keep_apart(kept_apart)
        if not session:
            return
        # An explicit empty array: the mint spec's one server is all this session
        # mounts, never the gateway's pooled servers.
        self.handle = await self.runtime.create_session(
            agent=agent, mcp_servers=[], start_priority=priority
        )

    async def settle(self) -> None:
        """Fold the frames waiting on the session's queue into its report."""
        await self.handle.drain_init(
            duration=_SETTLE_SECONDS, idle_exit=_SETTLE_SECONDS, no_report_ceiling=_SETTLE_SECONDS
        )

    def server_state(self, alias: str) -> str:
        """The bucket the session's report has *alias* in, or ``""``."""
        payload = self.handle.mcp_session_report().payload() or {}
        for state in _REPORTED_STATES:
            if alias in (payload.get(state) or ()):
                return state
        return ""

    def sign_in_refused(self, alias: str) -> bool:
        """Whether *alias* failed because the vendor answered the sign-in with an error.

        The engine writes this sentence for one case only: its callback received an
        authorization error response. Which one it was is ``mint.consent_declined``'s.
        """
        payload = self.handle.mcp_session_report().payload() or {}
        failure = (payload.get("failures") or {}).get(alias)
        return isinstance(failure, str) and _ENGINE_REFUSAL in failure

    def sign_in_in_flight(self, alias: str) -> bool:
        """Whether the engine has not yet answered this server's sign-in."""
        return bool(self.runtime.mcp_sign_in_holds(self.handle.session_id, alias))

    async def shutdown(self) -> None:
        handle, self.handle = self.handle, None
        if handle is not None:
            try:
                await asyncio.wait_for(handle.destroy(), timeout=_SESSION_DESTROY_TIMEOUT_SECONDS)
            except Exception:  # noqa: BLE001 -- the kill below frees the session too
                logger.debug("KAS mint session teardown failed", exc_info=True)
        await self.runtime.kill(expected=True, reason="connections mint teardown")


async def _start_process(
    slug: str, entry: dict[str, Any], holdings: MintState, kept_apart: tuple[str, ...] = ()
) -> _KasMintProcess:
    """Write the mint spec, start the engine on it and open its session.

    *kept_apart* goes to :meth:`_KasMintProcess.open`. Every holding is recorded on
    *holdings* as soon as it exists, so the caller's release covers a start that
    fails or is cancelled part way. The PID claim races the start for the reason
    the kiro-cli mint gives (``_claim_mint_pid``).
    """
    agent_name, spec_path = await asyncio.to_thread(_mint._write_mint_agent_spec, slug, entry)
    holdings["agent"] = agent_name
    holdings["spec_path"] = spec_path
    return await open_process(agent_name, holdings, kept_apart=kept_apart)


async def open_process(
    agent_name: str,
    holdings: MintState,
    *,
    identity_provider: bool = False,
    kept_apart: tuple[str, ...] = (),
) -> _KasMintProcess:
    """Start a KAS engine on the written spec *agent_name* and open its one session.

    The second half of :func:`_start_process`, shared with the organization
    sign-in (:mod:`kiro_crew.connections.mint_kas_idp`), which writes a spec of
    its own. The process is recorded on *holdings* before it starts. With
    *identity_provider* the engine keeps MCP on though the spec mounts nothing
    (``AcpRuntime.keep_mcp_on_for_identity_provider``) and no session opens, so
    the engine starts no MCP server.
    """
    work_dir = await asyncio.to_thread(data_home)
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    process = _KasMintProcess(
        _acp_runtime_factory()(
            work_dir=work_dir / "connections" / "mint",
            agent=agent_name,
            sandbox_mode="auto",
            acp_backend=ACP_BACKEND_KAS,
        )
    )
    if identity_provider:
        process.runtime.keep_mcp_on_for_identity_provider()
    holdings["client"] = process
    claim = asyncio.get_running_loop().create_task(
        _mint._claim_mint_pid_when_spawned(process, holdings)
    )
    try:
        await asyncio.wait_for(
            process.open(agent_name, kept_apart, session=not identity_provider),
            timeout=_mint._MINT_READY_TIMEOUT_SECONDS,
        )
    finally:
        claim.cancel()
        _mint._claim_mint_pid(process, holdings)
    return process


async def _first_server_state(process: _KasMintProcess, alias: str) -> str:
    """Drain the session until its report places *alias* in a bucket."""
    while True:
        state = process.server_state(alias)
        if state:
            return state
        if not process.is_process_alive():  # pid-owner-ok: the mint owns this engine
            raise _KasMintFailed("mint_process_gone")
        await process.settle()


async def _settled_state(process: _KasMintProcess, alias: str, saved: bool) -> str:
    """*alias*'s first state, or ``""`` when *saved* and it reports none in the bound.

    *saved*: the vault held its tokens as the engine started. Without them, a
    server that never settles raises at the mint's deadline.
    """
    deadline = _mint._MINT_READY_TIMEOUT_SECONDS
    try:
        return await asyncio.wait_for(
            _first_server_state(process, alias),
            timeout=min(deadline, _SAVED_SIGN_IN_SETTLE_SECONDS) if saved else deadline,
        )
    except TimeoutError:
        if not saved:
            raise
        return ""


#: The releases :func:`_release_after_refresh` started, held so the loop keeps them.
_refresh_releases: set[asyncio.Task[None]] = set()


async def _release_after_refresh(
    process: _KasMintProcess, holdings: MintState, alias: str, started: float
) -> None:
    """Hand *process* and its *holdings* to a release that waits for its refresh.

    A refresh token the server takes once is spent by a refresh it answers late, so
    the process is kept until it reports a state or the mint's deadline, counted
    from *started*, passes. Its vault writes land only over the entries it last read
    or wrote, so a sign-in completed meanwhile is never replaced.
    """
    server = process.secret_server
    if server is None:
        # Its writes never reach the vault, so there is no refresh to keep.
        await _mint._dispose_mint(holdings)
        return
    server.write_over_seen_only()

    async def _release() -> None:
        try:
            await asyncio.wait_for(
                _first_server_state(process, alias),
                timeout=max(0.0, started + _mint._MINT_READY_TIMEOUT_SECONDS - time.monotonic()),
            )
        except Exception:  # noqa: BLE001 -- a release that cannot wait still releases
            logger.debug("KAS mint wait for a pending refresh ended", exc_info=True)
        finally:
            await _mint._dispose_mint(holdings)

    task = asyncio.get_running_loop().create_task(_release())
    _refresh_releases.add(task)
    task.add_done_callback(_refresh_releases.discard)


async def _consent_url(process: _KasMintProcess, alias: str) -> str:
    """Start the engine's sign-in for *alias* and return the consent URL it opens.

    Whether the sign-in still runs is read before each drain, so a URL the engine
    queued before it ended the attempt is still found.
    """
    if not process.runtime.begin_mcp_sign_in(process.handle.session_id, alias):
        raise _KasMintFailed("mint_sign_in_refused")
    while True:
        ended = not process.sign_in_in_flight(alias)
        alive = process.is_process_alive()  # pid-owner-ok: the mint owns this engine
        await process.settle()
        for request in process.handle.pop_pending_oauth_requests():
            if request.get("serverName") == alias and request.get("oauthUrl"):
                return str(request["oauthUrl"])
        if not alive:
            raise _KasMintFailed("mint_process_gone")
        if ended:
            raise _KasMintFailed("mint_sign_in_ended")


def _mounted_url(entry: dict[str, Any], fallback: str) -> str:
    """The url the engine keys this entry's vault grant by: the entry's own, else *fallback*."""
    url = entry.get("url")
    return url if isinstance(url, str) and url else fallback


async def _signed_in(
    process: _KasMintProcess, alias: str, mcp_url: str, tokens_before: bool | None
) -> bool:
    """Whether this sign-in left the server's tokens in the vault.

    The vault must hold a ``tokens`` entry. When none was there as the sign-in
    began, its appearing is the proof. When one was (tokens the engine could not
    use), presence proves nothing, so the session must also report the server
    connected, which it does only after the new sign-in.
    """
    if await asyncio.to_thread(mcp_grant_kas.kas_grant_presence, mcp_url) is not True:
        return False
    return tokens_before is False or process.server_state(alias) == "ready"


async def _end_row(
    slug: str,
    token: str,
    state: str,
    not_saved: bool = False,
    reason: str = "",
    declined: bool = False,
) -> None:
    """Set this flow's row terminal and release what it holds; a newer row is left alone."""
    doomed: MintState | None = None
    async with _mint._mints_lock:
        row = _mint._mints.get(slug)
        if row is not None and row.get("token") == token and row.get("state") == "waiting":
            row["state"] = state
            if not_saved:
                row["not_saved"] = True
            if reason:
                row["reason"] = reason
            if declined:
                row["declined"] = True
            doomed = row
    if doomed is not None:
        await _mint._dispose_mint(doomed)


async def _kas_mint_watcher(
    slug: str,
    mcp_url: str,
    token: str,
    process: _KasMintProcess,
    alias: str,
    tokens_before: bool | None,
    saved: bool = True,
) -> None:
    """Hold the process until the sign-in stores its tokens, ends, or the TTL passes.

    A sign-in that is not *saved* stores nothing, so the vault is never read: the
    session reporting the server ready, after this sign-in began, is the proof.

    Whether the engine still holds the sign-in is read BEFORE the drain: the
    server's status is queued before the engine answers the reset, so a sign-in
    seen ended is judged on every frame it sent. The engine answers the reset at
    most 60 s in while the connect, and its callback listener, run on to the
    server's ``timeout``, so an answered sign-in has ended only once the server
    reports ``failed``; the consent URL's own frame keeps it ``awaiting_auth``.
    """
    try:
        deadline = time.monotonic() + _mint._MINT_TTL_SECONDS
        while time.monotonic() < deadline:
            await asyncio.sleep(_mint._MINT_GRANT_POLL_SECONDS)
            alive = process.is_process_alive()  # pid-owner-ok: the mint owns this engine
            answered = not process.sign_in_in_flight(alias)
            await process.settle()
            if not saved and process.server_state(alias) == "ready":
                await _end_row(slug, token, "granted", not_saved=True)
                logger.info("OAuth mint for %r completed on KAS (sign-in not saved)", slug)
                return
            if saved and await _signed_in(process, alias, mcp_url, tokens_before):
                await _end_row(slug, token, "granted")
                logger.info("OAuth mint for %r completed on KAS (sign-in saved)", slug)
                return
            failed = answered and process.server_state(alias) == "failed"
            if alive and failed and process.sign_in_refused(alias):
                # The reason the kiro-cli mint gives for the same end.
                await _end_row(
                    slug,
                    token,
                    "failed",
                    reason="mint_sign_in_rejected",
                    declined=_mint.consent_declined(process.handle.mcp_session_report(), slug),
                )
                logger.info("OAuth mint for %r failed: the vendor refused the sign-in", slug)
                return
            if not alive or failed:
                # The engine closed its callback listener with the attempt, so
                # nothing can redeem the URL the row shows. No reason: the card
                # reads a reasonless expiry as the sign-in window running out.
                await _end_row(slug, token, "expired")
                logger.info("OAuth mint for %r ended on KAS without a saved sign-in", slug)
                return
        await _end_row(slug, token, "expired")
        logger.info("OAuth mint for %r expired after %.0fs", slug, _mint._MINT_TTL_SECONDS)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 -- watcher must never take the gateway down
        logger.debug("KAS OAuth mint watcher failed [%s]", slug, exc_info=True)


async def _set_terminal(
    slug: str, token: str, state: str, reason: str = "", rejected_endpoint: str | None = None
) -> bool:
    """Replace this flow's row with a terminal one; False when a newer mint owns the slug."""
    row: MintState = {"state": state, "started": time.monotonic(), "token": token}
    if reason:
        row["reason"] = reason
    if rejected_endpoint is not None:
        row["rejected_endpoint"] = rejected_endpoint
    async with _mint._mints_lock:
        if _mint._mints.get(slug, {}).get("token") != token:
            return False
        _mint._mints[slug] = row
    return True


async def mint_on_kas(slug: str, mcp_url: str, token: str, entry: dict[str, Any]) -> None:
    """Run *slug*'s sign-in on a KAS engine process, as ``start_oauth_mint`` would on kiro-cli.

    Called by ``start_oauth_mint`` once the row *token* names is reserved and its
    predecessor released. Never raises: every outcome is the row's state and an SEL
    record. A URL the credential gate rejects gets one fresh process before the
    rejection is final, as on the kiro-cli path.

    Whether the sign-in is saved is read once, fail-closed, as the engine's
    handshake reads it. One that is not saved never touches the grant vault: no
    saved tokens are looked up, and the row's proof is the server's ``ready``.
    """
    alias = mcp_server_alias(slug)
    holdings: MintState = {}
    saved = await asyncio.to_thread(mcp_grant_kas.persistence_enabled)
    route = "route=kas" if saved else "route=kas saved=False"
    # The engine stores tokens under the MOUNTED entry's url; the registry url can
    # differ by a trailing slash, which is a distinct vault key.
    grant_url = _mounted_url(entry, mcp_url)
    try:
        oauth_url = ""
        tokens_before: bool | None = None
        process: _KasMintProcess | None = None
        # The url's sign-in entries an engine keeps apart from the vault, once saved
        # tokens were found to hang: a retry after a rejected URL starts that way too.
        kept_apart: tuple[str, ...] = ()
        for attempt in range(_mint._MINT_URL_REJECTION_ATTEMPTS):
            oauth_url = ""
            # Whether this engine starts on tokens the vault holds for the url.
            on_saved_tokens = (
                saved
                and not kept_apart
                and (await asyncio.to_thread(mcp_grant_kas.kas_grant_presence, grant_url)) is True
            )
            process = await _start_process(slug, entry, holdings, kept_apart)
            started = time.monotonic()
            state = await _settled_state(process, alias, on_saved_tokens)
            if not state:
                # The engine's sign-in would join the connect still waiting on the
                # saved tokens' refresh, so a second process signs in instead, and
                # the first is kept for that refresh (:func:`_release_after_refresh`).
                await _release_after_refresh(process, holdings, alias, started)
                holdings = {}
                # The saved sign-in is every KAS chat's and stays in the vault. The
                # second process keeps its entries apart: it reads none, its reset
                # deletes none of the vault's, and only its completed sign-in is
                # written there, replacing the old one.
                kept_apart = mcp_grant_kas.kas_saved_sign_in_names(grant_url)
                process = await _start_process(slug, entry, holdings, kept_apart)
                state = await asyncio.wait_for(
                    _first_server_state(process, alias),
                    timeout=_mint._MINT_READY_TIMEOUT_SECONDS,
                )
            if state == "ready":
                break
            if kept_apart:
                # This engine read no saved tokens, so the vault's entry proves
                # nothing about it, and only its own "ready" grants the row.
                tokens_before = True
            elif saved:
                tokens_before = await asyncio.to_thread(mcp_grant_kas.kas_grant_presence, grant_url)
            else:
                tokens_before = False
            if state == "failed" and tokens_before is not True:
                raise _KasMintFailed("mint_server_failed")
            # A failed server with saved tokens is one whose refresh the vendor
            # refused with an error the engine does not read as a lost grant: it
            # keeps the dead tokens and asks for no sign-in. An explicit Connect
            # replaces them, since the sign-in below resets every credential first.
            # A kept-apart engine's failed start goes the same way.
            oauth_url = await asyncio.wait_for(
                _consent_url(process, alias), timeout=_mint._MINT_READY_TIMEOUT_SECONDS
            )
            # The discovery step the kiro-cli mint and the chat banner run, so a
            # configured server's own advertised authorization endpoint is not
            # refused for its PKCE values. It never raises.
            await approve_discovered_oauth_endpoint(alias, oauth_url)
            if not await asyncio.to_thread(oauth_url_contains_credential, oauth_url, alias):
                break
            # The same refusal the kiro-cli mint applies; the value is never logged.
            logger.warning("OAuth mint for %r produced a URL with a credential pattern", slug)
            await _mint._dispose_mint(holdings)
            holdings = {}
            if attempt + 1 < _mint._MINT_URL_REJECTION_ATTEMPTS:
                continue
            rejected = await asyncio.to_thread(sanitized_oauth_endpoint_display, oauth_url)
            await _set_terminal(slug, token, "failed", "mint_url_rejected", rejected)
            await asyncio.to_thread(
                _mint._log_mint_outcome, slug, "error", f"reason=mint_url_rejected {route}"
            )
            return

        if not oauth_url:
            # Connected at once: the vault already held a working sign-in, or the
            # server asks for none.
            await _mint._dispose_mint(holdings)
            holdings = {}
            if await _set_terminal(slug, token, "granted"):
                await asyncio.to_thread(
                    _mint._log_mint_outcome, slug, "ok", f"url_minted=False {route}"
                )
            else:
                await asyncio.to_thread(_mint._log_mint_outcome, slug, "ok", "reason=superseded")
            return

        if process is None:
            raise _KasMintFailed("mint_process_gone")
        superseded = True
        async with _mint._mints_lock:
            row = _mint._mints.get(slug)
            if row is not None and row.get("token") == token:
                row.update(holdings)
                row.update(
                    {
                        "state": "waiting",
                        "oauth_url": oauth_url,
                        "watcher": asyncio.get_running_loop().create_task(
                            _kas_mint_watcher(
                                slug, grant_url, token, process, alias, tokens_before, saved
                            )
                        ),
                    }
                )
                holdings = {}
                superseded = False
        if superseded:
            await _mint._dispose_mint(holdings)
            holdings = {}
            await asyncio.to_thread(_mint._log_mint_outcome, slug, "ok", "reason=superseded")
            return
        await asyncio.to_thread(_mint._log_mint_outcome, slug, "ok", f"url_minted=True {route}")
    except Exception as exc:  # noqa: BLE001 -- background task; record, never raise
        reason = (
            exc.reason
            if isinstance(exc, _KasMintFailed)
            else "mint_" + type(exc).__name__.lower()[:32]
        )
        logger.warning("OAuth mint for %r on KAS failed: %s", slug, reason)
        await _mint._dispose_mint(holdings)
        holdings = {}
        await _set_terminal(slug, token, "failed", reason)
        await asyncio.to_thread(_mint._log_mint_outcome, slug, "error", f"reason={reason} {route}")
    finally:
        # A cancellation skips the handler above while the process, its PID claim
        # and the spec are still held.
        if holdings:
            await _mint._dispose_mint(holdings)
