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
import logging
import time
import uuid
from typing import Any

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

#: Row states: ``starting`` (the engine is starting), ``waiting`` (the link is out),
#: ``signed_in``, ``failed`` (with a reason), ``expired``.
_row: dict[str, Any] = {}
_row_lock = LoopBoundLock()


def read_config(document: Any) -> dict[str, str] | None:
    """The ``identityProvider`` block of an ``mcp.json`` document, or None when absent.

    ``{"issuer", "clientId", "name"}`` as the engine reads them; a block that is not
    an object, or lacks a string ``issuer`` or ``clientId``, reads as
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
    name = block.get("name")
    return {
        "issuer": issuer,
        "clientId": client_id,
        "name": name[:_TEXT_CAP] if isinstance(name, str) else "",
    }


def validate_setup(issuer: Any, client_id: Any, name: Any) -> str:
    """Why an organization setup cannot be saved, or ``""`` when it can.

    The issuer is checked by the same rule the sign-in's endpoint approval applies
    (``l0_probe._validate_issuer``: ``https``, a non-local host, a valid port, no
    credentials, query or fragment), so setup never saves one every sign-in refuses.
    """
    if not isinstance(issuer, str) or not issuer.strip() or len(issuer) > 2048:
        return "issuer_invalid"
    try:
        _validate_issuer(issuer.strip())
    except ValueError:
        return "issuer_invalid"
    if not isinstance(client_id, str) or not client_id.strip() or len(client_id) > _TEXT_CAP:
        return "client_id_invalid"
    if name is not None and (not isinstance(name, str) or len(name) > _TEXT_CAP):
        return "name_invalid"
    return ""


def session_presence(config: dict[str, str] | None) -> bool | None:
    """Whether the vault holds the organization sign-in of *config*. Blocking.

    None when unknowable (no usable config, or a vault that cannot be read).
    """
    if not config or "issuer" not in config:
        return None
    entries = mcp_grant_kas.stored_entries()
    if entries is None:
        return None
    return mcp_grant_kas.kas_idp_session_entry_name(config["issuer"], config["clientId"]) in entries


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
    try:
        if name not in set(vault.list_names()):
            return False
        vault.delete_sync(name)
    except (OSError, ValueError):
        logger.warning("Organization sign-in could not be removed from the MCP sign-in vault")
        return None
    return True


def _data_home() -> Any:
    from kiro_crew.config.paths import data_home

    return data_home()


def row_view() -> dict[str, str]:
    """The row the dashboard reads: state, and the link while waiting or a reason."""
    view = {"state": str(_row.get("state") or "")}
    if view["state"] == "waiting" and _row.get("oauth_url"):
        view["oauthUrl"] = str(_row["oauth_url"])
    if _row.get("reason"):
        view["reason"] = str(_row["reason"])
    return view


async def start(config: dict[str, str]) -> dict[str, str]:
    """Start the organization sign-in unless one runs; return the row.

    A row still ``starting`` or ``waiting`` is returned as it is: one sign-in per
    gateway. Never raises.
    """
    async with _row_lock:
        if _row.get("state") in ("starting", "waiting"):
            return row_view()
        previous = dict(_row)
        _row.clear()
        token = uuid.uuid4().hex
        _row.update({"state": "starting", "token": token, "started": time.monotonic()})
        # Recorded with the row, so a cancel() before the engine starts ends it too.
        _row["watcher"] = asyncio.get_running_loop().create_task(_run(token, config))
        view = row_view()
    await _mint._dispose_mint(previous)  # type: ignore[arg-type]
    return view


async def cancel() -> None:
    """End the running sign-in, if any, and release its engine."""
    async with _row_lock:
        doomed = dict(_row)
        _row.clear()
    await _mint._dispose_mint(doomed)  # type: ignore[arg-type]


async def _end(token: str, state: str, reason: str = "") -> None:
    """Set this flow's row terminal and release what it holds; a newer row is left alone."""
    async with _row_lock:
        if _row.get("token") != token:
            return
        doomed = dict(_row)
        _row.clear()
        _row.update({"state": state, "token": token, "started": time.monotonic()})
        if reason:
            _row["reason"] = reason
    await _mint._dispose_mint(doomed)  # type: ignore[arg-type]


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
        name, path = await asyncio.to_thread(_mint.write_serverless_mint_spec, SPEC_LABEL)
        holdings.update({"agent": name, "spec_path": path})
        process = await _mint_kas.open_process(name, holdings, identity_provider=True)
        oauth_url = await asyncio.wait_for(
            _link(process), timeout=_mint._MINT_READY_TIMEOUT_SECONDS
        )
        # The gate exempts state and PKCE values only at an approved endpoint; the
        # issuer the owner set up must advertise this one. It never raises.
        await approve_identity_provider_endpoint(config["issuer"], oauth_url, SPEC_LABEL)
        if await asyncio.to_thread(oauth_url_contains_credential, oauth_url, SPEC_LABEL):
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
