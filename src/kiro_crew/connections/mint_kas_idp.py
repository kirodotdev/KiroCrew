"""The organization (identity provider) sign-in the MCP Servers page starts, on KAS.

KAS's Enterprise-Managed Authorization signs the user in to their organization once,
with the top-level ``identityProvider`` block (``issuer``, ``clientId``, optional
``name``) of the user-level ``mcp.json``, and then gets every server's token from that
sign-in. The engine keeps the sign-in in Crew's MCP sign-in vault under
``kiro.mcp.idp.<sha256(issuer|clientId)>.session``
(:func:`kiro_crew.mcp_grant_kas.kas_idp_session_entry_name`), so one sign-in serves
every KAS engine the gateway starts: one organization sign-in per gateway.

A sign-in runs on a KAS engine process of its own, as a server's sign-in from the
row does (:mod:`kiro_crew.connections.mint_kas`): a spec that mounts no server, MCP
kept on so the engine reads the ``identityProvider`` block, no session (so the engine
starts none of the user's MCP servers), ``_kiro/mcp/identityProvider/signIn``, and the
IdP link the engine opens, held on the runtime. The process is held while the user
signs in, because the engine's callback listener and PKCE verifier live in it, and
released when the engine answers the sign-in, its process ends, or the TTL passes.

The one row here is the gateway's; its holdings are a mint's (``MintState``) and
are released by the mint's ``_dispose_mint``. No filesystem call runs on the event
loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from typing import Any
from urllib.parse import urlsplit

from kiro_crew import mcp_grant_kas
from kiro_crew.connections import mint as _mint
from kiro_crew.connections import mint_kas as _mint_kas
from kiro_crew.connections.l0_probe import _validate_issuer
from kiro_crew.connections.mint import MintState
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.mcp_oauth_discovery import approve_identity_provider_endpoint
from kiro_crew.security import oauth_url_contains_credential

logger = logging.getLogger(__name__)

#: The spec label of the sign-in's engine (``kirocrew-mint-<label>-<pid>-<hex>``).
SPEC_LABEL = "organization-sign-in"
_TEXT_CAP = 200
#: Longest issuer URL setup accepts.
_ISSUER_CAP = 2048

#: Row states: ``starting`` (the engine is starting), ``waiting`` (the link is out),
#: ``signed_in``, ``failed`` (with a reason), ``expired``.
_row: dict[str, Any] = {}
_row_lock = LoopBoundLock()


def _check_issuer(issuer: str) -> None:
    """Raise ValueError for an issuer no sign-in can use.

    ``l0_probe._validate_issuer`` (``https``, a non-local host, a valid port, no
    credentials, query or fragment), and port 443: the endpoint approval reads the
    issuer's metadata only there (``mcp_oauth_discovery._vet_discovery_url``).
    """
    _validate_issuer(issuer)
    if urlsplit(issuer).port not in (None, 443):
        raise ValueError("the issuer must be on port 443")


def read_config(document: Any) -> dict[str, str] | None:
    """The ``identityProvider`` block of an ``mcp.json`` document, or None when absent.

    ``{"issuer", "clientId", "name"}`` as the engine reads them; a block that is not
    an object, lacks a string ``issuer`` or ``clientId``, or names an issuer setup
    would refuse (:func:`_check_issuer`, which a hand-edited file can still
    hold, such as an unclosed ``https://[::1`` or another port), reads as
    ``{"invalid": "true"}`` so the row can say the setup needs fixing.
    """
    block = document.get("identityProvider") if isinstance(document, dict) else None
    if block is None:
        return None
    if not isinstance(block, dict):
        return {"invalid": "true"}
    issuer, client_id = block.get("issuer"), block.get("clientId")
    if not (isinstance(issuer, str) and issuer and isinstance(client_id, str) and client_id):
        return {"invalid": "true"}
    # Setup's own limits: a longer hand-edited value could not be sent back by
    # the row's actions, so it is a setup to fix.
    if len(issuer) > _ISSUER_CAP or len(client_id) > _TEXT_CAP:
        return {"invalid": "true"}
    # The vault key hashes the UTF-8 bytes, which an unpaired surrogate (a JSON
    # "\ud800" escape) has none of.
    if not (_encodable(issuer) and _encodable(client_id)):
        return {"invalid": "true"}
    try:
        _check_issuer(issuer)
    except ValueError:
        return {"invalid": "true"}
    name = block.get("name")
    return {
        "issuer": issuer,
        "clientId": client_id,
        "name": name[:_TEXT_CAP] if isinstance(name, str) and _encodable(name) else "",
    }


def _encodable(text: str) -> bool:
    """Whether *text* has a UTF-8 encoding (no unpaired surrogate)."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def validate_setup(issuer: Any, client_id: Any, name: Any) -> str:
    """Why an organization setup cannot be saved, or ``""`` when it can.

    The issuer is checked by the rule the sign-in's endpoint approval applies
    (:func:`_check_issuer`), so setup never saves one every sign-in refuses.
    """
    if (
        not isinstance(issuer, str)
        or not issuer.strip()
        or len(issuer) > _ISSUER_CAP
        or not _encodable(issuer)
    ):
        return "issuer_invalid"
    try:
        _check_issuer(issuer.strip())
    except ValueError:
        return "issuer_invalid"
    if (
        not isinstance(client_id, str)
        or not client_id.strip()
        or len(client_id) > _TEXT_CAP
        or not _encodable(client_id)
    ):
        return "client_id_invalid"
    if name is not None and (
        not isinstance(name, str) or len(name) > _TEXT_CAP or not _encodable(name)
    ):
        return "name_invalid"
    return ""


def session_presence(config: dict[str, str] | None) -> bool | None:
    """Whether the vault holds a live organization sign-in of *config*. Blocking.

    None when unknowable (no usable config, or a vault that cannot be read).
    """
    state = session_state(config)
    return None if state is None else state == "signed_in"


def session_state(config: dict[str, str] | None) -> str | None:
    """``"signed_in"``, ``"expired"`` or ``"none"`` for *config*'s saved sign-in. Blocking.

    Read as the engine reads it (``parseStoredSession`` in KAS's identity-provider
    connection): a record for this issuer and client ID holding an ``idToken`` is
    a session, one holding ``expiredAs`` is the expiry the engine stores under the
    same key when it cannot renew, and anything else is no sign-in. None when
    unknowable (no usable config, or a vault that cannot be read).
    """
    if not config or "issuer" not in config:
        return None
    entries = mcp_grant_kas.stored_entries()
    if entries is None:
        return None
    name = mcp_grant_kas.kas_idp_session_entry_name(config["issuer"], config["clientId"])
    if name not in entries:
        return "none"
    from cryptography.exceptions import InvalidTag

    from kiro_crew.secrets import SecretVault

    try:
        found = SecretVault(mcp_grant_kas.grant_store_root(_data_home())).get(name)
    except (OSError, ValueError, InvalidTag):
        # InvalidTag: an entry its key cannot open (the key file replaced since).
        return None
    if found is None:
        return "none"
    try:
        record = json.loads(found.reveal())
    except (ValueError, RecursionError):
        return "none"
    if not isinstance(record, dict) or (record.get("issuer"), record.get("clientId")) != (
        config["issuer"],
        config["clientId"],
    ):
        return "none"
    if isinstance(record.get("idToken"), str):
        return "signed_in"
    if isinstance(record.get("expiredAs"), str):
        return "expired"
    return "none"


def forget_session(config: dict[str, str]) -> bool | None:
    """Delete the organization sign-in of *config* from the vault. Blocking.

    ``True`` removed, ``False`` none stored, ``None`` unknowable or the write failed.
    shortcut: an engine already running keeps the sign-in it holds in memory until
    it restarts; send ``_kiro/mcp/identityProvider/signOut`` to each live KAS engine
    when the pool can be walked from here.
    """
    if mcp_grant_kas.stored_entries() is None:
        return None
    name = mcp_grant_kas.kas_idp_session_entry_name(config["issuer"], config["clientId"])
    from kiro_crew.secrets import SecretVault

    vault = SecretVault(mcp_grant_kas.grant_store_root(_data_home()))
    marker = mcp_grant_kas.kas_idp_signed_out_marker_name(name)
    try:
        # The marker first, so a store another engine has on its way (a chat
        # renewing the sign-in it read) is refused or taken back, not kept.
        vault.set_sync(marker, mcp_grant_kas.IDP_SIGNED_OUT)
        if name not in set(vault.list_names()):
            return False
        vault.delete_sync(name)
    except (OSError, ValueError):
        logger.warning("Organization sign-in could not be removed from the MCP sign-in vault")
        # The sign-in is still saved and its row still reads signed in, so the
        # marker goes again: left standing, every chat engine would refuse to
        # save a renewal of a sign-in the owner sees as current.
        try:
            vault.delete_sync(marker)
        except (OSError, ValueError):
            logger.warning(
                "Organization sign-out marker could not be removed after a failed sign-out"
            )
        return None
    return True


def _data_home() -> Any:
    from kiro_crew.config.paths import data_home

    return data_home()


def _for(config: dict[str, str]) -> tuple[str, str]:
    """What a row is bound to: the issuer and client ID it signs in to."""
    return (config["issuer"], config["clientId"])


def approval_scope(config: dict[str, str]) -> str:
    """The banner-gate scope of *config*'s consent endpoint.

    Per issuer and client ID, so an endpoint approved for one organization is
    never taken as approved for the next one set up.
    """
    digest = mcp_grant_kas.kas_idp_session_entry_name(config["issuer"], config["clientId"])
    return f"{SPEC_LABEL}:{digest.removeprefix('kiro.mcp.idp.').removesuffix('.session')[:16]}"


def row_snapshot() -> dict[str, Any]:
    """A copy of the row, taken on the event loop, which is where it changes.

    A caller that reads the row from a worker thread takes this first and passes
    it to :func:`row_view`, so a sign-in ending meanwhile cannot clear the row
    between two of that read's lookups.
    """
    return dict(_row)


def row_view(
    config: dict[str, str] | None = None, row: dict[str, Any] | None = None
) -> dict[str, str]:
    """The row the dashboard reads: state, and the link while waiting or a reason.

    With *config*, a row started for another issuer or client ID (the block was
    edited by hand meanwhile) reads as no row, so its link and reason are never
    shown under the current organization's name. With *row*, that snapshot (see
    :func:`row_snapshot`) is read instead of the live row.
    """
    row = dict(_row) if row is None else row
    if config is not None and row.get("for") not in (None, _for(config)):
        return {"state": ""}
    view = {"state": str(row.get("state") or "")}
    if view["state"] == "waiting" and row.get("oauth_url"):
        view["oauthUrl"] = str(row["oauth_url"])
    if row.get("reason"):
        view["reason"] = str(row["reason"])
    return view


async def start(config: dict[str, str]) -> dict[str, str]:
    """Start the organization sign-in unless one runs; return the row.

    A row still ``starting`` or ``waiting`` for the same issuer and client ID is
    returned as it is: one sign-in per gateway. One running for another is ended
    first. Never raises.
    """
    async with _row_lock:
        running = _row.get("state") in ("starting", "waiting")
        if running and _row.get("for") == _for(config):
            return row_view()
        previous = dict(_row)
        _row.clear()
        token = uuid.uuid4().hex
        _row.update(
            {"state": "starting", "token": token, "started": time.monotonic(), "for": _for(config)}
        )
        # Recorded with the row, so a cancel() before the engine starts ends it too.
        _row["watcher"] = asyncio.get_running_loop().create_task(_run(token, config))
        view = row_view()
        future = _begin_release()
    # A sign-in still running for an edited block ends as a cancel() does.
    await _release(previous, future)
    return view


#: How long a cancel waits for a secret write the engine already asked for.
_DRAIN_SECONDS = 10.0
#: Secret writes a cancel stopped waiting on: each later cancel waits on them
#: first, so a retried sign-out cannot report done while one may still land.
_unsettled: set[asyncio.Future[Any]] = set()
#: Cancels waiting on their engine's secret writes now: until each finishes, the
#: row it cleared may still be saved, so it reads as settling too.
_draining = 0


def writes_settling() -> bool:
    """Whether a secret write a cancel gave up on may still land.

    While one may, whether the sign-in is saved is not known yet. Event-loop only:
    :func:`_settle` changes the set there.
    """
    return _draining > 0 or any(not task.done() for task in _unsettled)


async def _settle(pending: set[asyncio.Future[Any]]) -> bool:
    """Wait on *pending* and the writes earlier cancels left; True when none is left."""
    _unsettled.update(pending)
    waiting = [task for task in _unsettled if not task.done()]
    if waiting:
        await asyncio.wait(waiting, timeout=_DRAIN_SECONDS)
    for task in [task for task in _unsettled if task.done()]:
        _unsettled.discard(task)
    return not _unsettled


#: One future per release still running, set to its result when it ends. A row
#: leaves ``_row`` before its release finishes, so a cancel that finds no engine
#: there joins these instead: a flow that already ended may still be draining a
#: store that would restore what the cancel's caller removes next.
_releases: set[asyncio.Future[bool]] = set()


def _begin_release() -> asyncio.Future[bool]:
    """Record a release about to run. Call it under ``_row_lock``, as the row is cleared."""
    future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
    _releases.add(future)
    return future


#: Releases running as their own tasks, held so none is collected mid-teardown.
_release_tasks: set[asyncio.Task[bool]] = set()


async def _release(doomed: dict[str, Any], future: asyncio.Future[bool]) -> bool:
    """:func:`_release_now` in a task of its own, its result published on *future*.

    The caller awaits it shielded: a caller cancelled meanwhile (a request the
    gateway drops at shutdown) leaves the drain and the engine's teardown to
    finish, rather than stranding the engine half released. The calling
    watcher is not handed to it, so the teardown never cancels its own caller.
    """
    if doomed.get("watcher") is asyncio.current_task():
        doomed.pop("watcher")
    task = asyncio.ensure_future(_release_now(doomed))
    _release_tasks.add(task)

    def published(done: asyncio.Task[bool]) -> None:
        _release_tasks.discard(done)
        _releases.discard(future)
        if not future.done():
            ok = not done.cancelled() and done.exception() is None and done.result()
            future.set_result(bool(ok))

    task.add_done_callback(published)
    return await asyncio.shield(task)


async def _join_releases(earlier: list[asyncio.Future[bool]]) -> bool:
    """Wait for releases that were already running; True when each drained."""
    results = await asyncio.gather(*earlier)
    return all(results)


async def _release_now(doomed: dict[str, Any]) -> bool:
    """Release a sign-in's holdings once its engine's pending secret writes are done.

    A store the engine asked for just before the cancel would otherwise land after
    the caller removed the saved sign-in (``forget_session``) and restore it.
    False when one was still running after the wait: it may yet land.
    """
    runtime = getattr(doomed.get("client"), "runtime", None)
    drain = getattr(runtime, "drain_secret_requests", None)
    global _draining
    _draining += 1
    try:
        still = set() if drain is None else await drain(_DRAIN_SECONDS)
        drained = await _settle(still)
    finally:
        _draining -= 1
    if not drained:
        logger.warning("Organization sign-in: a secret write was still running at cancel")
    await _mint._dispose_mint(doomed)  # type: ignore[arg-type]
    return drained


async def cancel() -> bool:
    """End the running sign-in, if any, and release its engine.

    Returns once the engine's pending secret writes have finished, so a removal
    that follows (sign-out) is not undone by one of them. False when one was still
    running after the wait; a removal must not follow then. A release already
    running for a flow that ended (its row already cleared) is waited for too.
    """
    async with _row_lock:
        doomed = dict(_row)
        _row.clear()
        earlier = [future for future in _releases if not future.done()]
        future = _begin_release()
    drained = await _release(doomed, future)
    if earlier:
        drained = await _join_releases(earlier) and drained
    return drained


async def _end(token: str, state: str, reason: str = "") -> None:
    """Set this flow's row terminal and release what it holds; a newer row is left alone."""
    async with _row_lock:
        if _row.get("token") != token:
            return
        doomed = dict(_row)
        _row.clear()
        _row.update(
            {"state": state, "token": token, "started": time.monotonic(), "for": doomed.get("for")}
        )
        if reason:
            _row["reason"] = reason
        future = _begin_release()
    await _release(doomed, future)


#: How often the flow reads the runtime's link and outcome; each read is an attribute.
_POLL_SECONDS = 0.25


async def _link(process: Any) -> str:
    """Start the engine's organization sign-in and return the link it opens."""
    runtime = process.runtime
    if not runtime.begin_identity_provider_sign_in():
        raise _mint_kas._KasMintFailed("sign_in_refused")
    while True:
        link = runtime.identity_provider_link()
        if link:
            return str(link)
        if not process.is_process_alive():  # pid-owner-ok: this flow owns its engine
            raise _mint_kas._KasMintFailed("mint_process_gone")
        if not runtime.identity_provider_sign_in_holds():
            raise _mint_kas._KasMintFailed("mint_sign_in_ended")
        await asyncio.sleep(_POLL_SECONDS)


async def _run(token: str, config: dict[str, str]) -> None:
    """Run the sign-in for row *token*. Never raises: the outcome is the row's state."""
    holdings: MintState = {}
    try:
        # The specs an earlier attempt left when the gateway exited, as every mint does.
        await asyncio.to_thread(_mint._sweep_mint_specs)
        write = asyncio.ensure_future(
            asyncio.to_thread(_mint.write_serverless_mint_spec, SPEC_LABEL)
        )
        try:
            name, path = await asyncio.shield(write)
        except asyncio.CancelledError:
            # The thread writes the spec whatever happens here: record it, so the
            # release below removes it rather than leaving a selectable agent.
            with contextlib.suppress(Exception):
                name, path = await write
                holdings.update({"agent": name, "spec_path": path})
            raise
        holdings.update({"agent": name, "spec_path": path})
        process = await _mint_kas.open_process(name, holdings, identity_provider=True)
        oauth_url = await asyncio.wait_for(
            _link(process), timeout=_mint._MINT_READY_TIMEOUT_SECONDS
        )
        # The gate exempts state and PKCE values only at an approved endpoint; the
        # issuer the owner set up must advertise this one. It never raises.
        scope = approval_scope(config)
        await approve_identity_provider_endpoint(config["issuer"], oauth_url, scope)
        if await asyncio.to_thread(oauth_url_contains_credential, oauth_url, scope):
            # The value is never logged.
            logger.warning("Organization sign-in produced a URL with a credential pattern")
            raise _mint_kas._KasMintFailed("mint_url_rejected")
        async with _row_lock:
            if _row.get("token") != token:
                return
            _row.update(holdings)
            _row.update({"state": "waiting", "oauth_url": oauth_url})
            holdings = {}
        logger.info("Organization sign-in link is ready for the MCP Servers page")
        await _hold(token, process)
    except asyncio.CancelledError:
        # Cancelled with nobody ending the row (the gateway shutting down): what
        # the row took over from this flow (its engine, its mint spec) is released
        # here, or the spec stays in the agents directory as a selectable agent.
        async with _row_lock:
            if _row.get("token") == token and _row.get("client") is not None:
                doomed = dict(_row)
                _row.clear()
                _row.update({"state": "expired", "token": token, "started": time.monotonic()})
                future = _begin_release()
            else:
                doomed, future = {}, None
        if future is not None:
            await asyncio.shield(_release(doomed, future))
        raise
    except Exception as exc:  # noqa: BLE001 -- background task; the row reports it
        reason = (
            exc.reason
            if isinstance(exc, _mint_kas._KasMintFailed)
            else "mint_" + type(exc).__name__.lower()[:32]
        )
        logger.warning("Organization sign-in on KAS failed: %s", reason)
        await _end(token, "failed", reason)
    finally:
        if holdings:
            await _mint._dispose_mint(holdings)


async def _hold(token: str, process: Any) -> None:
    """Hold the engine until it answers the sign-in, its process ends, or the TTL passes.

    The engine answers ``success`` only after it stored the sign-in, so that answer
    is the row's signed-in state.
    """
    runtime = process.runtime
    deadline = time.monotonic() + _mint._MINT_TTL_SECONDS
    while time.monotonic() < deadline:
        result = runtime.identity_provider_result()
        if result is True:
            logger.info("Organization sign-in for MCP completed")
            await _end(token, "signed_in")
            return
        if result is False or not process.is_process_alive():  # pid-owner-ok
            await _end(token, "expired")
            return
        await asyncio.sleep(_POLL_SECONDS)
    await _end(token, "expired")
