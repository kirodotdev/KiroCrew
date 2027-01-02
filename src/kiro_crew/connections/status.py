"""Authorization-axis status for Connections providers.

This reports the one fact the card is otherwise blind to: whether kiro-cli holds
an OAuth grant for a provider. It is deliberately NOT a reachability probe. The
dashboard already learns whether an endpoint answers from ``/api/mcp`` (a real
kiro-cli handshake), and an unauthenticated 401 challenge there is
indistinguishable from a healthy-but-unauthorized server -- which is exactly how
a provider a user authorized OUTSIDE the dashboard came to render as
``needs_auth``. Grant presence resolves that ambiguity, so this module answers
"is there a grant?" and leaves "does the endpoint answer?" to the existing probe.

Grant presence is a local, network-free stat of kiro-cli's OAuth artifact
directory (never a token read), so no HTTP request is made here and no warm
runtime is involved: the intermediate mint tiers that need one live in a seam
that is not present on this runtime. A Connect made while chats run on KAS, with
sign-ins saved, keeps its sign-in in Crew's grant vault instead
(``connections.mint_kas``), so while both hold that vault answers too, by entry name only
(``mcp_grant_kas``), and either store holding the grant is a grant. On any other
chat backend the verdict is kiro-cli's alone: those chats never read the vault,
so a grant only the vault holds is not one they can use. The MCP Servers table's
probe counts both stores whatever the backend, so off KAS a card and its row can
differ about a grant only the vault holds.

``connectedSince`` is a persisted first-authorization timestamp, not a value
invented at render time. It is stamped once when a provider is first observed to
hold a grant, kept in a small sidecar, and forgotten the moment the grant is
gone -- so it self-heals whichever route removed the connection (card Disconnect,
the MCP Servers table, a hand edit) and a reconnect starts a fresh clock.
``accountLabel`` is deliberately absent: Kiro Crew never sees a provider
credential, so there is no truthful identity to report without runtime support
the installed kiro-cli does not expose.

INVARIANT: no filesystem operation here runs on the event loop. The grant stats
and the sidecar read/write both go through ``asyncio.to_thread`` -- either can
sit on a network mount, where a stat is unbounded rather than sub-millisecond,
and a stall on the loop takes every other request with it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, TypedDict

from kiro_crew import mcp_grant, mcp_grant_kas
from kiro_crew.config.loader import data_home
from kiro_crew.connections.registry import (
    REDIRECT_HOSTS,
    Provider,
    get_visible_providers,
    is_preregistered,
)

logger = logging.getLogger(__name__)

# kiro-cli holds a grant for this provider. Authorization only: the card still
# gates its green badge on the endpoint answering (``/api/mcp`` server status).
STATUS_CONNECTED = "connected"
# No grant, but a mint is in flight -- the user is partway through consent.
STATUS_AWAITING_CONSENT = "awaiting_consent"
# No grant and nothing pending.
STATUS_NOT_CONNECTED = "not_connected"

_STATUS_SCHEMA_VERSION = 1

#: SEL read-id for the acted-on grant observation (first-connect stamping).
#: Distinct from the mint engine's id so the trail says which surface looked.
_GRANT_PRESENCE_READ_ID = "connections_status.oauth_grant_presence"
_STATE_FILE_NAME = "connected-since.json"

# Opt-in override for tests; None means the live data home. Resolved per call so
# an override set after import is honoured and pod isolation is preserved.
_CONNECTION_STATE_PATH: Path | None = None

#: Serializes every reconcile's load-modify-write over the connected-since
#: record. A ``threading.Lock`` (not asyncio's): the reconcile runs in
#: ``asyncio.to_thread`` worker threads, and overlapping polls from separate
#: dashboard tabs are exactly the writers that must queue.
_RECONCILE_LOCK = threading.Lock()

#: The honest record computed by the most recent reconcile whose sidecar write
#: FAILED -- what the file *should* say but does not. While set, IT (never the
#: stale file) is the baseline the next reconcile reads, so an entry that a
#: confirmed absence removed cannot be resurrected from the file it could not
#: be pruned from: a re-authorization starts the fresh clock the module's
#: contract promises instead of re-serving the pre-revocation date. Cleared on
#: the first successful save, which rewrites the whole record and cures every
#: divergence at once. Guarded by ``_RECONCILE_LOCK``. Process-local by design
#: (the reviewer-accepted boundary): across a restart the memory is gone and a
#: still-unwritable file wins again -- no second persistence channel exists to
#: do better, and the window needs the sidecar to STAY unwritable from the
#: revocation until the restart.
_UNPERSISTED_RECORD: dict[str, str] | None = None


class SignInRedirect(TypedDict, total=False):
    """Where a provider's sign-in returns, for an org admin's redirect allowlist.

    ``exact`` is the one redirect Crew's own sign-in registers. ``anyPort`` lists
    loopback origins instead when Kiro CLI or the KAS engine runs the sign-in:
    that runtime picks the port per sign-in, so only a host on any port can be
    allowed.
    """

    exact: str
    anyPort: list[str]


class ConnectionStatus(TypedDict, total=False):
    """One visible provider's authorization verdict as served to the dashboard.

    ``accountLabel`` is absent by design -- see the module docstring.
    """

    slug: str
    status: str
    reason: str
    grantPresent: bool
    #: True when the grant lookup itself failed, so ``grantPresent: False`` means
    #: "could not look" rather than "absent". Reported so a card never upgrades an
    #: unreadable state into a claim, and so the recorded timestamp is preserved.
    grantIndeterminate: bool
    connectedSince: str
    #: True for a pre-registered provider (registry ``auth.mode``) whose operator has
    #: not yet entered a usable OAuth client. Present only when true. The card renders
    #: an instruction instead of Connect: a mint would fail at the vendor with a
    #: registration error no user can act on, so the row says what the missing step
    #: is and where it lives (Settings → Connections & MCP).
    needsClientConfig: bool
    #: True for a provider whose client never leaves the vault
    #: (``oauth_clients.keeps_user_client``, Slack) while Crew's own sign-in is not
    #: serving chats: the preview is off, or chats run on a backend it does not
    #: bridge. Present only when true and never alongside a held grant. The card
    #: renders an instruction with a link to the setting instead of Connect,
    #: because no other sign-in can present that client.
    needsCrewSignIn: bool
    #: True for such a provider while Crew's sign-in is on but does not serve its
    #: configured entry (``crew_oauth.owns`` is False: the entry sends its own
    #: credential header or points at another url). Present only when true and
    #: never alongside a held grant. The card hides Connect, which the mint would
    #: refuse, and shows no step to turn on a sign-in that is already on.
    crewSignInNotOwned: bool
    #: Why the mint refuses this provider (409 ``crew_sign_in_required``), whether
    #: or not a grant is held: ``"sign_in_off"`` (the case behind
    #: ``needsCrewSignIn``) or ``"not_owned"`` (behind ``crewSignInNotOwned``).
    #: Present only when the mint refuses. The card offers no action that mints
    #: (Connect, Reconnect) and keeps Connected and Disconnect for a held grant.
    crewMintRefused: Literal["sign_in_off", "not_owned"]
    #: True on a connected row while chats run on KAS (and the row has no
    #: ``backendLacksOauth``) whose grant no KAS chat reads from the vault: a
    #: kiro-cli mint wrote it, or the entry is one the engine is not sent bare. It is
    #: real for Kiro CLI chats only; a KAS chat signs in once when the user names the
    #: server. Present only when true.
    signInInChat: bool
    #: Other configured MCP entries that are backed by the SAME OAuth grant
    #: artifacts as this provider (``grant_key`` equality). Present and non-empty
    #: only for a provider whose grant is present AND shared. It lets the card
    #: show, proactively, that a connection is shared (and that a local
    #: disconnect/reconnect keeps the underlying token) without the user having to
    #: attempt a Disconnect. Names only, never a credential: the census reads
    #: config URLs, not tokens.
    grantSharedWith: list[str]
    #: True when the shared-grant census could not read every source (an unreadable
    #: file, or a URL it could not safely compare), so an EMPTY ``grantSharedWith``
    #: means "could not confirm sole ownership" rather than "definitely not shared".
    #: Present only when true and the grant is present. Lets the card soften its copy
    #: instead of asserting the grant is unshared on a partial read -- the same
    #: fail-closed stance the Disconnect path takes.
    grantSharedUnconfirmed: bool
    #: True for every pre-registered provider while the backend dashboard chats
    #: run on (``agent.acp_backend``) drops a remote MCP entry's ``oauth`` block
    #: (every backend outside ``ACP_BACKENDS_REMOTE_MCP_OAUTH``), and for every DCR card
    #: while that backend is not KAS. Never on a card Crew's own sign-in serves.
    #: Present only when true. A caveat the card shows beside Connect and on a
    #: connected row; it never blocks the mint, which runs on kiro-cli and writes
    #: a grant kiro-cli chats use.
    backendLacksOauth: bool
    #: True on a ``backendLacksOauth`` row that turning MCP sign-in by Kiro Crew on
    #: would serve: its preview is off, this build lets the owner turn it on, and
    #: ordinary chats run on a backend that reaches it through the gateway bridge.
    #: Present only when true. A card names that switch only on such a row.
    crewSignInOffered: bool
    #: True while Crew holds this Connection's sign-in:
    #: ``dashboard.feature_previews.crew_oauth`` on KAS, or a Connect that signs in
    #: on the KAS engine and saves it in Crew's grant vault (``connections.mint_kas``).
    #: Present only when true. Test runs on kiro-cli's grant and is refused for such
    #: a row, so the card does not offer it.
    crewHeld: bool
    #: Where this provider's sign-in returns (:class:`SignInRedirect`). Present
    #: only for a registry entry with an ``org_admin_guide``.
    signInRedirect: SignInRedirect
    #: How this card is connected, or would be: ``"token"`` while its entry uses a
    #: stored access token (:mod:`kiro_crew.connections.access_token`), else ``"oauth"``.
    #: On every row. A token row carries none of the sign-in fields here.
    authKind: Literal["oauth", "token"]
    #: Whether this card may be connected with an access token. On every row.
    accessTokenSupported: bool
    #: Why the provider's last mint ended: the mint row's ``reason``, else its state
    #: (``failed`` / ``expired``). Present while the mint table holds a failed or
    #: expired row that is not an unclaimed premint, whoever started it (a card, a
    #: chat Connect card, a KAS sign-in), grant files on disk or not: a failed check
    #: (``mint_grant_unproven``) leaves the disproved files in place. Absent after a
    #: first Connect the provider refused, whose entry was taken out again
    #: (:mod:`kiro_crew.connections.connect_rollback`). A tab that
    #: reloaded during the Connect has no wait of its own, so it reads the reason here.
    mintFailure: str
    #: The mint row's ``port``, beside ``mintFailure`` ``crew_oauth_callback_port_busy``.
    mintFailurePort: int
    #: Its ``config_file``, beside ``mintFailure`` ``crew_oauth_config_unreadable``.
    mintFailureFile: str
    #: True while the provider's mint row is ``minting`` or ``waiting`` and is not an
    #: unclaimed premint, whatever ``status`` says: over grant files already on disk
    #: the row reads ``connected`` while that mint runs. Present only when true.
    mintInFlight: bool
    #: True while the provider's mint row is ``granted``, saved, and not an unclaimed
    #: premint: a Connect (any tab, a chat Connect card, a KAS sign-in) proved a new
    #: grant. The Connections page ends a failed check's fence on it, read only from
    #: an answer fetched after that failure. Present only when true.
    mintGranted: bool
    #: True instead of ``mintGranted`` when that row carries ``not_saved``: the KAS
    #: engine kept the sign-in in memory only, so no stored grant was proven. A tab
    #: that reloaded during that Connect reads it here to say the sign-in was not
    #: saved. Present only when true.
    mintNotSaved: bool


def _sign_in_redirects(
    providers: list[Provider], crew_managed: frozenset[str]
) -> dict[str, SignInRedirect]:
    """slug -> :class:`SignInRedirect` for each provider with an ``org_admin_guide``. Blocking.

    A Crew-held card's Connect registers :func:`crew_oauth_dcr.redirect_uri`, the
    call :func:`crew_oauth_dcr.prepare` makes, so the address shown is the one the
    vendor sees. *crew_managed* is the same ``crew_oauth.owns`` answer Connect reads.
    """
    out: dict[str, SignInRedirect] = {}
    exact = ""
    for provider in providers:
        if not provider.get("org_admin_guide"):
            continue
        slug = str(provider["slug"])
        if slug not in crew_managed:
            out[slug] = {"anyPort": [f"http://{host}" for host in REDIRECT_HOSTS]}
            continue
        if not exact:
            from kiro_crew.connections.crew_oauth_dcr import redirect_uri

            exact = redirect_uri()
        out[slug] = {"exact": exact}
    return out


def _client_config_map(providers: list[Provider]) -> dict[str, bool]:
    """slug -> whether a usable operator client exists, for pre-registered providers.

    One vault name listing for the whole page rather than a decryption per provider;
    the view function never sees a secret VALUE, so nothing here can leak into the
    status payload by construction. Worker-thread only (file reads).
    """
    from kiro_crew.config import config_dir
    from kiro_crew.config.loader import read_config_for_update
    from kiro_crew.connections.oauth_clients import oauth_client_view
    from kiro_crew.secrets import SecretVault

    pending = [p for p in providers if is_preregistered(p)]
    if not pending:
        return {}
    try:
        config = read_config_for_update()
    except Exception:  # noqa: BLE001 -- unreadable config reads as "not configured"
        config = {}
    try:
        names = set(SecretVault(config_dir()).list_names())
    except Exception:  # noqa: BLE001 -- an unreadable vault must not take the page down
        names = set()
    return {
        str(p["slug"]): bool(
            oauth_client_view(p, config=config, vault_names=names).get("configured")
        )
        for p in pending
    }


def chat_backend_honors_preregistered_oauth() -> bool:
    """Whether the chat backend carries a pre-registered OAuth provider's client.

    What the status feed's ``backendLacksOauth`` caveat reads. Reads the resolved
    ``agent.acp_backend`` and answers from that backend's own capability record,
    never from a backend name. Worker-thread only (reads config).

    An unreadable config answers True: the flag is a claim about the backend, and
    a config that cannot be read proves nothing about it, so the card keeps the
    behaviour it had before the flag existed.
    """
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.config import KiroCrewConfig

    try:
        # Ordinary chats only. ``member_acp_backend`` is what Crew bots run on
        # (often KAS) whether or not Crew bots exist, so reading it would put the
        # caveat on rows that say nothing about the operator's own chats.
        backend = KiroCrewConfig.load().agent.acp_backend
    except Exception:  # noqa: BLE001 -- see the docstring: no proof, no claim
        return True
    return capabilities_for(backend).honors_remote_mcp_oauth


def _lacks_oauth_candidate(provider: Provider, kas_chats: bool) -> bool:
    """Whether *provider*'s card carries ``backendLacksOauth`` on a backend without the capability.

    Every pre-registered provider, on KAS too: its Connect runs on kiro-cli. A
    DCR card (``crew_oauth.DCR_SLUGS``) only off KAS: on KAS its card keeps the
    notes it has (``signInInChat``).
    """
    from kiro_crew.connections.crew_oauth import DCR_SLUGS

    if is_preregistered(provider):
        return True
    return not kas_chats and str(provider["slug"]) in DCR_SLUGS


def chat_backend_is_kas() -> bool:
    """Whether ordinary chats run on KAS: what ``signInInChat`` and the KAS sign-in read.

    While they do, a Connect signs in on the KAS engine
    (``connections.mint_kas.kas_connect_entry``), a grant only kiro-cli's cache holds
    is one a KAS chat does not read, and, while sign-ins are saved, the card's
    verdict counts Crew's grant vault (:func:`_grant_presence_maps`). Worker-thread
    only (reads config). An unreadable config answers False: no proof, no caveat,
    no vault, and the kiro-cli mint.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.config import KiroCrewConfig

    try:
        return KiroCrewConfig.load().agent.acp_backend == ACP_BACKEND_KAS
    except Exception:  # noqa: BLE001 -- see the docstring: no proof, no claim
        return False


def _connection_state_path() -> Path:
    """Where first-authorization timestamps live: our own state dir."""
    if _CONNECTION_STATE_PATH is not None:
        return _CONNECTION_STATE_PATH
    return data_home() / "connections" / _STATE_FILE_NAME


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_connected_since() -> dict[str, str] | None:
    """Read persisted first-connect timestamps; ``None`` when unknowable.

    Tri-state, mirroring ``mcp_grant.artifact_presence``: a MISSING file is an answer
    (nothing was ever written -> empty), a DAMAGED file is the documented
    self-heal (unparseable content is replaceable -> empty), but any other
    ``OSError`` (EACCES/EIO/stalled mount) means the record could not be READ
    -- and "could not look" must never be flattened into "empty", because the
    caller rebuilds the record from this baseline and a successful atomic
    replace would then permanently overwrite every persisted timestamp.
    """
    try:
        raw = json.loads(_connection_state_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, RecursionError):
        return {}
    except OSError:
        return None
    providers = raw.get("providers") if isinstance(raw, dict) else None
    if not isinstance(providers, dict):
        return {}
    recorded: dict[str, str] = {}
    for slug, entry in providers.items():
        if not isinstance(slug, str) or not isinstance(entry, dict):
            continue
        since = entry.get("connected_since")
        if isinstance(since, str) and since:
            recorded[slug] = since
    return recorded


def _save_connected_since(recorded: dict[str, str]) -> bool:
    """Persist the record; ``False`` when the write failed (e.g. read-only home).

    The caller uses the verdict to keep its published output reproducible: a
    timestamp that never reached disk must not be reported, or every poll on a
    read-only home would re-date the connection to that poll's own clock.
    """
    from kiro_crew.agent import _atomic_json_write  # circular import at module scope

    path = _connection_state_path()
    payload = {
        "schema_version": _STATUS_SCHEMA_VERSION,
        "providers": {slug: {"connected_since": since} for slug, since in recorded.items()},
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_json_write(path, payload)
    except OSError:
        # A read-only home must not fail the status read; the timestamp is
        # supplementary, so the card simply omits connected-since.
        logger.debug("Could not persist connection state %s", path, exc_info=True)
        return False
    return True


def reconcile_connected_since(statuses: list[ConnectionStatus], now: str) -> dict[str, str]:
    """Stamp first-connect times and forget providers whose grant is truly gone.

    Pruning here rather than in a disconnect path keeps the record self-healing:
    once a provider's grant is gone, its timestamp stops being reported on the
    next status read, and a later re-authorization starts a fresh clock. Note the
    condition is the GRANT being gone, not a card action: a local-only Disconnect
    removes the MCP entry while kiro-cli keeps the grant, so the stored timestamp
    survives and reconnecting continues the original clock. The clock only
    restarts once the grant itself has been revoked at the provider or removed
    locally -- which is exactly what the card's Disconnect copy tells the user it
    does not do for them.

    Stamping the first observation (rather than reading kiro-cli's artifact mtime,
    which a token refresh rewrites) is the honest lifecycle answer: it records
    when this connection first became usable.

    An INDETERMINATE grant lookup preserves whatever is stored and stamps nothing
    new. "I could not look" is not evidence of absence, and pruning on it would
    destroy a real timestamp that no later read can reconstruct.

    The whole load-modify-write runs under a module lock. Each status poll calls
    this off-loop via ``asyncio.to_thread``, so two overlapping polls (multiple
    dashboard tabs) otherwise interleave: both load the same record, one stamps
    ``now``, and the other -- loaded before that stamp landed -- writes the record
    back WITHOUT it, re-dating the first connect on the next read. Serializing
    here rather than at the call sites covers every caller, and the atomic file
    write below is no substitute: it makes each write all-or-nothing but does
    nothing about a stale read feeding the second write.

    One invariant governs every failed-write branch: the reconcile's baseline is
    the last HONEST record -- the file when it reflects the last computation,
    the in-memory ``_UNPERSISTED_RECORD`` when the save that would have made it
    so failed. Unpersisted fresh stamps are never published, and a timestamp a
    confirmed absence removed is never re-served from the file the prune could
    not reach. The read side completes the same invariant: an UNREADABLE record
    is unknowable, not empty -- with no baseline the reconcile reports nothing
    and writes nothing, so an I/O error can never launder into an overwrite of
    persisted truth.
    """
    with _RECONCILE_LOCK:
        return _reconcile_connected_since_locked(statuses, now)


def _reconcile_connected_since_locked(statuses: list[ConnectionStatus], now: str) -> dict[str, str]:
    global _UNPERSISTED_RECORD

    on_disk = _load_connected_since()
    if on_disk is None:
        # The record exists but could not be READ. No baseline can be
        # established, so nothing honest can be computed: proceeding with an
        # assumed-empty baseline would re-stamp every connected provider and --
        # since an unreadable file can sit in a perfectly writable directory --
        # OVERWRITE the persisted truth on the save. No output, no write, no
        # stamp, no audit; the next readable poll serves the intact record.
        return {}
    # THE BASELINE INVARIANT -- one rule closing the whole failed-write class
    # rather than one branch of it: the baseline is always the last HONEST
    # record. That is the file when it reflects the last computation, and the
    # in-memory record from the failed save when it does not. Reading the stale
    # file directly is what resurrected a revoked grant's timestamp: the prune
    # never landed, so a later re-authorization found the pre-revocation date
    # and re-served it instead of starting the fresh clock this module's
    # contract promises.
    stored = on_disk if _UNPERSISTED_RECORD is None else _UNPERSISTED_RECORD
    recorded: dict[str, str] = {}
    fresh: set[str] = set()
    for entry in statuses:
        slug = entry["slug"]
        if entry.get("grantIndeterminate"):
            # Carry the existing record untouched; never stamp on a non-observation.
            since = stored.get(slug)
            if since is not None:
                recorded[slug] = since
            continue
        if not entry.get("grantPresent"):
            continue
        since = stored.get(slug)
        if since is None:
            fresh.add(slug)
        recorded[slug] = since or now
    # Dirty-check against the FILE, not the baseline: while the file lags the
    # last honest computation every reconcile keeps retrying the write, which is
    # both the prune retry and what lets the memory baseline retire itself.
    if recorded != on_disk:
        if _save_connected_since(recorded):
            # The save rewrites the entire record, so the file now carries the
            # honest state and every remembered divergence is cured.
            _UNPERSISTED_RECORD = None
        else:
            # The write failed (read-only home). A fresh stamp exists only in
            # this process's memory, so publishing it would hand the card a time
            # no later read can reproduce -- each poll would re-date the
            # connection to its own clock. Baseline-carried entries are honest
            # and stay reportable.
            for slug in fresh:
                recorded.pop(slug, None)
            fresh.clear()
            _UNPERSISTED_RECORD = dict(recorded)
    if fresh:
        # The credential-store observation this module ACTS on: a first-observed
        # grant became a persisted timestamp and a Connected badge. Mirrors the
        # shared ``mcp_grant.grant_observed`` convention -- audited on the acted-on
        # observation only (this module polls, so not once per sweep), best-effort
        # rather than
        # fail-closed because nothing sensitive crosses this boundary (the
        # artifacts are stat-ed, never opened); an SEL outage must not turn the
        # status read into an error, but it does leave a warning behind.
        from kiro_crew import hooks as _hooks  # circular import at module scope

        if not _hooks.emit_internal_read_audit(_GRANT_PRESENCE_READ_ID, "success"):
            logger.warning(
                "grant-presence audit for the status read could not be recorded; "
                "proceeding unaudited"
            )
    return recorded


def _classify(granted: bool | None, mint_state: str, *, shared: bool = False) -> tuple[str, str]:
    """The authorization verdict for one provider, from local facts only.

    ``shared`` marks an UNCLAIMED premint -- a row the warm table minted ahead of any
    click (:mod:`kiro_crew.connections.warm`), holding a URL nobody has asked for. It
    must not read as consent in flight: the page folds every ``awaiting_consent`` slug
    into its waiting set, so one premint sweep flipped EVERY mintable card to the
    in-flight-consent rendering with no user action at all.

    An unclaimed row therefore falls THROUGH to the grant branches rather than
    reporting a status of its own. That is deliberate: the honest verdict for a URL
    nobody claimed is the verdict the card would get with no row at all, and a fourth
    status would be one the frontend has no rendering for. The row is not lost -- it is
    what a Connect ADOPTS (``warm.adopt_shared_mint``), and adoption clears ``shared``,
    at which point the same row reads as awaiting consent because now it truly is.
    """
    if granted:
        return STATUS_CONNECTED, "grant_present"
    if mint_state in ("minting", "waiting") and not shared:
        return STATUS_AWAITING_CONSENT, "mint_in_flight"
    if granted is None:
        # Not a claim that nothing is connected -- a statement that the grant
        # could not be read. The card keeps whatever its reachability probe says
        # rather than being told there is no authorization.
        return STATUS_NOT_CONNECTED, "grant_unreadable"
    return STATUS_NOT_CONNECTED, "no_grant"


def _provider_grant_presence(mcp_url: str) -> bool | None:
    """Tri-state grant presence, resolved by the shared leaf module.

    The derivation lives in :func:`mcp_grant.grant_presence` rather than here
    because the remote probe renders the same three answers, and two spellings of
    "present, absent, or unknowable" over the same artifacts is how one of them
    silently loses the middle one. Here the middle answer is what keeps a
    persisted timestamp that nothing could reconstruct.
    """
    return mcp_grant.grant_presence(mcp_url)


def _kas_vault_presence(mcp_url: str) -> bool | None:
    """Whether Crew's grant vault holds the KAS engine's tokens for *mcp_url*.

    Entry names only (:func:`mcp_grant_kas.kas_grant_presence`): nothing is
    decrypted. Tri-state like the kiro-cli lookup. Blocking.
    """
    return mcp_grant_kas.kas_grant_presence(mcp_url)


def _either_store(native: bool | None, saved: bool | None) -> bool | None:
    """One verdict over both stores: either holding the grant is a grant.

    ``False`` needs both to say definitively absent; anything else unknown is
    ``None``. ``mcp_discovery_remote._runtime_grant_present`` combines a server
    row's two stores the same way, but it reads the vault whatever the chat
    backend, while :func:`_grant_presence_maps` passes ``saved=False`` off KAS, so
    this returns kiro-cli's own verdict there. Off KAS a grant only the vault
    holds therefore reads Signed in on the row and not connected on the card.
    """
    if native is True or saved is True:
        return True
    if native is False and saved is False:
        return False
    return None


def grant_presence_map(providers: list[Provider]) -> dict[str, bool | None]:
    """Each provider's grant verdict for the chat backend; see :func:`_grant_presence_maps`.

    Reads the chat backend itself (:func:`chat_backend_is_kas`). Blocking.
    """
    return _grant_presence_maps(providers, chat_backend_is_kas())[0]


def _grant_presence_maps(
    providers: list[Provider], kas_chats: bool
) -> tuple[dict[str, bool | None], dict[str, bool | None]]:
    """Each provider's grant verdict, and the KAS vault's own answer. Runs off the loop.

    While ordinary chats run on KAS (*kas_chats*, :func:`chat_backend_is_kas`) the
    verdict joins kiro-cli's artifacts (below) with Crew's grant vault, where a
    Connect made then saves its sign-in (:func:`_either_store`). The vault is read
    at the url a KAS chat reads it at, and not at all for an entry the engine is
    not sent bare (``mint_kas.kas_chat_sign_in_urls``), whose chats never read it.
    The vault's own answer is returned beside it, because only it says whether a
    KAS chat can use the grant. On any other chat backend, or with
    ``agent.kas_persist_mcp_sign_in`` off, the vault is not read and answers
    ``False`` for every provider, so the verdict is kiro-cli's own: a chat off KAS
    declares no secret storage and never reads the vault, and with persistence off
    entries left there are not grants any chat uses.

    Tri-state, because "no grant" and "could not look" are different answers and
    only the first one may prune a recorded timestamp:

    * ``True``  -- both paired artifacts are present, or the vault, while read,
      holds the tokens.
    * ``False`` -- every store read says genuinely absent.
    * ``None``  -- a lookup failed (EACCES, EIO, a stalled mount), so nothing is
      knowable about this provider right now.

    ``grant_present`` is left exactly as it is -- it is shared with the mint
    engine, where a bool is the right and only answer -- so the indeterminacy is
    resolved HERE by :func:`_provider_grant_presence`, against the same paired
    artifacts via the layout's single source (``grant_artifact_paths``).

    Stats and entry names only; no artifact is ever opened and no vault entry is
    decrypted, so token bytes cannot reach here.
    """
    from kiro_crew.connections import crew_oauth

    # Function-local: ``mint_kas`` imports this module.
    from kiro_crew.connections.mint_kas import kas_chat_sign_in_urls

    crew = _crew_managed_slugs(providers)
    reads_vault = kas_chats and mcp_grant_kas.persistence_enabled()
    vault_urls = kas_chat_sign_in_urls(providers) if reads_vault else {}
    verdicts: dict[str, bool | None] = {}
    saved: dict[str, bool | None] = {}
    for provider in providers:
        slug = provider["slug"]
        if slug in crew:
            verdicts[slug] = crew_oauth.holds_grant(slug)
            continue
        vault_url = vault_urls.get(slug)
        saved[slug] = _kas_vault_presence(vault_url) if vault_url is not None else False
        verdicts[slug] = _either_store(
            _provider_grant_presence(str(provider["mcp_url"])), saved[slug]
        )
    return verdicts, saved


def _crew_managed_slugs(providers: list[Provider]) -> frozenset[str]:
    """The slugs whose OAuth Crew owns (``dashboard.feature_previews.crew_oauth``). Blocking.

    Same check as routing: a configured entry that keeps its own credential
    header stays on its native grant, so the card matches the bridge.
    """
    from kiro_crew.connections import crew_oauth

    slugs = {str(p["slug"]) for p in providers} & crew_oauth.SUPPORTED_SLUGS
    return frozenset(s for s in slugs if crew_oauth.owns(s))


def _crew_sign_in_off_slugs(providers: list[Provider]) -> frozenset[str]:
    """The vault-only providers Crew's own sign-in is not serving right now. Blocking."""
    from kiro_crew.connections import crew_oauth
    from kiro_crew.connections.oauth_clients import keeps_user_client

    slugs = {str(p["slug"]) for p in providers}
    return frozenset(s for s in slugs if keeps_user_client(s) and not crew_oauth.manages(s))


def _crew_sign_in_offered_slugs(providers: list[Provider]) -> frozenset[str]:
    """The providers turning MCP sign-in by Kiro Crew on would serve. Blocking.

    Its preview is off, this build lets the owner turn it on, ordinary chats run on
    a backend that reaches it through the gateway bridge, Crew's sign-in holds the
    provider's kind of grant, and the provider's configured entry, when there is
    one, is one the bridge would serve (``crew_oauth.bridge_serves_entry``: no
    credential header of its own, the registry's url).
    """
    from kiro_crew.connections import crew_oauth
    from kiro_crew.connections.oauth_clients import provider_for_server
    from kiro_crew.edition_locks import local_enable_locked
    from kiro_crew.mcp_discovery import list_servers

    if (
        crew_oauth.enabled()
        or local_enable_locked("feature_previews")
        or not crew_oauth._chat_backend_bridged()
    ):
        return frozenset()
    entries = {
        server.name: crew_oauth.discovered_entry(
            server.url, server.headers, runs_helper=server.runs_headers_helper
        )
        for server in list_servers()
        if server.url
    }
    offered = set()
    for provider in providers:
        slug = str(provider["slug"])
        if not crew_oauth._held_key(slug):
            continue
        entry = entries.get(slug)
        if entry is None or crew_oauth.bridge_serves_entry(slug, entry, provider_for_server):
            offered.add(slug)
    return frozenset(offered)


def card_url(value: str) -> str:
    """*value* as the Connections card compares it (``normalizedUrl`` in registry.ts)."""
    return value.strip().rstrip("/").lower()


def _keeps_own_sign_in(provider: Provider) -> bool:
    """Whether *provider*'s configured entry signs in by itself, not through the card. Blocking.

    It sends its own credential header, or its url is not the registry url even
    after the card's normalisation. A trailing-slash or letter-case variant is the
    card's: its Connect writes the registry url onto the entry before minting.
    """
    from kiro_crew.connections import crew_oauth
    from kiro_crew.mcp_discovery import list_servers

    for server in list_servers():
        if server.name == provider["slug"] and server.url:
            entry = crew_oauth.discovered_entry(
                server.url, server.headers, runs_helper=server.runs_headers_helper
            )
            return crew_oauth.signs_in_itself(entry) or card_url(server.url) != card_url(
                str(provider["mcp_url"])
            )
    return False


def _crew_sign_in_not_owned_slugs(providers: list[Provider]) -> frozenset[str]:
    """The vault-only providers whose configured entry Crew's sign-in does not serve. Blocking.

    Crew's sign-in is on (``manages``) but ``owns`` is False, the check the mint
    refuses on (``crew_sign_in_required``), and the card's Connect cannot fix that
    (:func:`_keeps_own_sign_in`).
    """
    from kiro_crew.connections import crew_oauth
    from kiro_crew.connections.oauth_clients import keeps_user_client

    return frozenset(
        str(p["slug"])
        for p in providers
        if keeps_user_client(str(p["slug"]))
        and crew_oauth.manages(str(p["slug"]))
        and not crew_oauth.owns(str(p["slug"]))
        and _keeps_own_sign_in(p)
    )


def _owner_yielded_slugs(providers: list[Provider]) -> frozenset[str]:
    """The providers whose card yields its exact url to the owner's own entry. Blocking.

    The mint refuses such an entry (``owns`` is False through
    ``crew_oauth._left_to_owner``), and Connect does not change that: writing the
    registry url leaves the entry the owner's. Saving an OAuth app does, so the
    row keeps its setup steps and only its Connect and Reconnect go.
    """
    from kiro_crew.connections import crew_oauth
    from kiro_crew.mcp_discovery import list_servers

    yielded = {
        str(p["slug"])
        for p in providers
        if crew_oauth.manages(str(p["slug"])) and not crew_oauth.owns(str(p["slug"]))
    }
    if not yielded:
        return frozenset()
    urls = {str(p["slug"]): str(p["mcp_url"]) for p in providers}
    return frozenset(
        s.name
        for s in list_servers()
        if s.name in yielded
        and s.url == urls[s.name]
        and crew_oauth._left_to_owner(s.name, {"url": s.url})
    )


def _kas_sign_in_slugs(providers: list[Provider]) -> frozenset[str]:
    """The slugs whose Connect saves its sign-in for KAS chats (``connections.mint_kas``). Blocking.

    The saved rule the mint applies, over one read of the main agent spec. Such a
    Connect saves the sign-in in Crew's grant vault and writes no kiro-cli grant,
    so Test, which enumerates through kiro-cli's grant, has nothing to run on.
    Function-local import: ``mint_kas`` imports this module.
    """
    from kiro_crew.connections.mint_kas import kas_sign_in_routes

    routes = kas_sign_in_routes([str(p["slug"]) for p in providers]) or {}
    return frozenset(slug for slug, on_kas in routes.items() if on_kas)


def _token_status(slug: str, stored: bool | None) -> ConnectionStatus:
    """The row of a card whose entry uses a stored access token.

    Whether the provider still takes the token is the server's own answer
    (``/api/mcp``), as it is for a sign-in. *stored* is ``False`` once the token was
    removed from the vault under the entry, and ``None`` while the vault cannot be read.
    """
    row: ConnectionStatus = {
        "slug": slug,
        "status": STATUS_CONNECTED if stored else STATUS_NOT_CONNECTED,
        "reason": "access_token" if stored else "access_token_missing",
        "grantPresent": stored is True,
        "authKind": "token",
        "accessTokenSupported": True,
    }
    if stored is None:
        row["grantIndeterminate"] = True
    return row


async def collect_connection_statuses(
    project_dirs: tuple[Path, ...] = (),
) -> list[ConnectionStatus]:
    """Authorization verdict + first-connect time for every visible provider.

    Reachability is intentionally not probed here -- see the module docstring.

    ``project_dirs`` are the open checkouts whose ``<project>/.kiro/agents`` specs
    the shared-grant census must reach, exactly as the Disconnect path reads them:
    a project-local spec can be the OTHER entry sharing a provider's grant, and
    omitting it would under-report sharing for a user who has one. The default of
    no projects is honest absence (a caller with no dashboard slot state has no
    open checkout), not a shortcut.
    """
    from kiro_crew.connections.access_token import supports_access_token, token_connections
    from kiro_crew.connections.connect_rollback import undone as connect_undone
    from kiro_crew.connections.mint import MintState, pending_mint_for

    providers = get_visible_providers()
    now = _utc_now()
    if not providers:
        # Still reconcile: a provider removed since the last read must have its
        # stale timestamp pruned even when nothing is visible now.
        await asyncio.to_thread(reconcile_connected_since, [], now)
        return []

    # Read on the loop: the mint table is guarded by an asyncio lock, so it must
    # not be touched from a worker thread.
    mint_states: dict[str, str] = {}
    #: Slugs whose row is an UNCLAIMED premint. Carried alongside the state rather
    #: than folded into it, because the row's state is genuinely ``waiting`` -- what
    #: differs is whose wait it is, and only the classifier needs that distinction.
    unclaimed: set[str] = set()
    not_saved: set[str] = set()
    mint_failures: dict[str, MintState] = {}
    for provider in providers:
        view = pending_mint_for(provider["slug"])
        mint_states[provider["slug"]] = str(view.get("state") or "") if view else ""
        if view and view.get("shared"):
            unclaimed.add(str(provider["slug"]))
        elif (
            view
            and view.get("state") in ("failed", "expired")
            and not connect_undone(str(provider["slug"]), str(view.get("token") or ""))
        ):
            mint_failures[provider["slug"]] = view
        if view and view.get("not_saved"):
            not_saved.add(str(provider["slug"]))

    kas_chats = await asyncio.to_thread(chat_backend_is_kas)
    # The vault counts toward a verdict only while chats run on KAS, the one
    # backend whose chats read it.
    grants, saved = await asyncio.to_thread(_grant_presence_maps, providers, kas_chats)
    # Crew holds these grants itself, so the KAS caveat does not apply to them.
    crew_managed = await asyncio.to_thread(_crew_managed_slugs, providers)
    redirects = await asyncio.to_thread(_sign_in_redirects, providers, crew_managed)
    crew_sign_in_off = await asyncio.to_thread(_crew_sign_in_off_slugs, providers)
    crew_not_owned = await asyncio.to_thread(_crew_sign_in_not_owned_slugs, providers)
    owner_yielded = await asyncio.to_thread(_owner_yielded_slugs, providers)
    crew_sign_in_offered = await asyncio.to_thread(_crew_sign_in_offered_slugs, providers)
    client_configured = await asyncio.to_thread(_client_config_map, providers)
    by_token = await asyncio.to_thread(token_connections)
    backend_oauth = (
        await asyncio.to_thread(chat_backend_honors_preregistered_oauth)
        if any(_lacks_oauth_candidate(p, kas_chats) for p in providers)
        else True
    )
    kas_sign_ins: frozenset[str] = (
        await asyncio.to_thread(_kas_sign_in_slugs, providers) if kas_chats else frozenset()
    )

    statuses: list[ConnectionStatus] = []
    for provider in providers:
        slug = provider["slug"]
        if slug in by_token:
            statuses.append(_token_status(slug, by_token[slug]))
            continue
        granted = grants.get(slug, False)
        status, reason = _classify(granted, mint_states[slug], shared=slug in unclaimed)
        entry: ConnectionStatus = {
            "slug": slug,
            "status": status,
            "reason": reason,
            # Never None on the wire: the card reads a boolean, and an
            # indeterminate lookup must not read as authorized. The flag below is
            # what distinguishes it from a confirmed absence.
            "grantPresent": granted is True,
            "authKind": "oauth",
            "accessTokenSupported": supports_access_token(provider),
        }
        if granted is None:
            entry["grantIndeterminate"] = True
        if slug in mint_failures:
            failed = mint_failures[slug]
            entry["mintFailure"] = str(failed.get("reason") or failed["state"])
            if failed.get("port"):
                entry["mintFailurePort"] = failed["port"]
            if failed.get("config_file"):
                entry["mintFailureFile"] = failed["config_file"]
        if mint_states[slug] in ("minting", "waiting") and slug not in unclaimed:
            entry["mintInFlight"] = True
        if mint_states[slug] == "granted" and slug not in unclaimed:
            if slug in not_saved:
                entry["mintNotSaved"] = True
            else:
                entry["mintGranted"] = True
        if slug in crew_managed or slug in kas_sign_ins:
            entry["crewHeld"] = True
        if slug in redirects:
            entry["signInRedirect"] = redirects[slug]
        # The mint's own refusal (409 ``crew_sign_in_required``), held or not: a
        # held grant hides the wording below, but Reconnect would still mint.
        if slug in crew_sign_in_off:
            entry["crewMintRefused"] = "sign_in_off"
        elif slug in crew_not_owned or slug in owner_yielded:
            entry["crewMintRefused"] = "not_owned"
        if slug in crew_sign_in_off:
            # Nothing to caveat: Connect is not offered until Crew's sign-in serves chats.
            if granted is not True and status != STATUS_AWAITING_CONSENT:
                entry["needsCrewSignIn"] = True
        elif slug in crew_not_owned and granted is not True and status != STATUS_AWAITING_CONSENT:
            # The mint refuses this entry, so no Connect and no caveat beside one.
            entry["crewSignInNotOwned"] = True
        elif (
            not backend_oauth
            and _lacks_oauth_candidate(provider, kas_chats)
            and slug not in crew_managed
        ):
            # A caveat, not a refusal: the mint runs on kiro-cli, so the grant it
            # writes is real for kiro-cli chats. Whether a KAS chat can use a
            # pre-registered one is not established, and a chat on another
            # backend without the capability never reads it, so the flag rides
            # every such row, connected or not, and blocks nothing.
            entry["backendLacksOauth"] = True
            if slug in crew_sign_in_offered:
                entry["crewSignInOffered"] = True
        elif (
            kas_chats
            and status == STATUS_CONNECTED
            and slug not in crew_managed
            and saved.get(slug) is not True
        ):
            # A grant no KAS chat reads: kiro-cli's cache holds it, and the vault
            # does not, or the entry is one the engine is not sent bare.
            entry["signInInChat"] = True
        if (
            slug in client_configured
            and not client_configured[slug]
            and "needsCrewSignIn" not in entry
            and "crewSignInNotOwned" not in entry
            and granted is not True
            and status != STATUS_AWAITING_CONSENT
        ):
            # An existing grant outranks the flag: a client the operator later
            # removed does not un-authorize a session kiro-cli still holds a token
            # for, and the card must not tell a connected user to go configure.
            # A consent already in flight outranks it too -- a mint could not have
            # started without a client, so the row keeps saying what it is doing.
            entry["needsClientConfig"] = True
            if reason == "no_grant":
                # Only a CONFIRMED absence is renamed: an unreadable grant lookup
                # keeps ``grant_unreadable`` so the "could not look" signal survives
                # next to the flag rather than being overwritten by it.
                entry["reason"] = "client_not_configured"
        statuses.append(entry)

    # The shared-grant axis: for a provider whose grant is PRESENT, say whether the
    # same OAuth grant artifacts are also configured by another entry. Only for a
    # present grant -- "shared" is a fact about a grant that exists, and a provider
    # with no grant has nothing to share. One census read answers every such
    # provider (grant_sharers_map), reusing the exact ownership judgement a later
    # Disconnect would make, so the card can show the connection is shared without
    # the user clicking Disconnect first.
    # A Crew-held grant is always revoked on Disconnect (option B): never "shared".
    present = [
        (str(p["slug"]), str(p["mcp_url"]))
        for p in providers
        if grants.get(p["slug"]) is True
        and p["slug"] not in crew_managed
        and p["slug"] not in by_token
    ]
    if present:
        from kiro_crew.connections.ownership import grant_sharers_map

        # Fail-soft, never fail-closed: the shared-grant axis is an ADDITIVE hint
        # on an already-computed verdict. If the census read raises (a stalled
        # mount, an unreadable config), the authorization verdict the card
        # actually gates on is already in `statuses` -- dropping the hint is
        # strictly better than letting one optional field turn the whole feed
        # into a 500 and blank every card. The omission reads as "not known to be
        # shared", the same honest default as a provider never asked about.
        try:
            sharing = await grant_sharers_map(present, project_dirs)
        except Exception as exc:  # noqa: BLE001 -- an optional hint must not fail the feed
            # Log the exception TYPE only, never a traceback: the census reads MCP
            # config URLs, some of which carry tokens in their query string, and a
            # traceback (exc_info) can echo those URLs into the log.
            logger.warning(
                "shared-grant census failed (%s); status served without it",
                type(exc).__name__,
            )
            sharing = {}
        by_slug = {e["slug"]: e for e in statuses}
        for slug, result in sharing.items():
            shared_entry = by_slug.get(slug)
            if shared_entry is None:
                continue
            if result.shared_with:
                shared_entry["grantSharedWith"] = list(result.shared_with)
            elif result.census_incomplete:
                # No sharer found, but a source could not be read: say "could not
                # confirm sole ownership" rather than let an empty list read as
                # proven-unshared. Only when NOT already shared -- a named sharer is
                # the stronger, certain fact and needs no hedge.
                shared_entry["grantSharedUnconfirmed"] = True

    recorded = await asyncio.to_thread(reconcile_connected_since, statuses, now)
    for entry in statuses:
        since = recorded.get(entry["slug"])
        if since:
            entry["connectedSince"] = since
    return statuses
