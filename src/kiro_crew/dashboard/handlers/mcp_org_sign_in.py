"""The organization sign-in row at the top of MCP Servers (KAS Enterprise-Managed Authorization).

* ``GET /api/mcp/org-sign-in``: the row. ``state`` is one of ``not_configured``,
  ``invalid_config``, ``signed_out``, ``signing_in`` (with ``oauthUrl`` once the
  link is ready), ``signed_in``, ``unavailable`` (MCP sign-in saving is off, so no
  engine would keep the sign-in); plus the ``issuer``, its ``host``, the ``name``,
  the ``clientId`` and, after a sign-in that did not finish, ``reason``.
* ``POST /api/mcp/org-sign-in/start``: start the sign-in on an engine of its own
  (:mod:`kiro_crew.connections.mint_kas_idp`); one per gateway.
* ``POST /api/mcp/org-sign-in/sign-out``: end a running sign-in and remove the
  saved one from the MCP sign-in vault.
* ``POST /api/mcp/org-sign-in/setup`` ``{issuer, clientId, name?}``: write the
  top-level ``identityProvider`` block of the Kiro-global ``mcp.json``, the file
  the engine reads it from, keeping the block's other fields while the issuer is
  unchanged. A changed issuer or client id is a different sign-in key, so the old
  sign-in is not reused.

All four are the owner's alone. Nothing here is secret: the issuer and client id
are public configuration, and the sign-in's tokens never leave the vault.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import read_bounded_json
from kiro_crew.loop_lock import LoopBoundLock

logger = logging.getLogger(__name__)


def _read_config() -> dict[str, str] | None | str:
    """The configured organization, None when absent, or ``"unreadable"``. Blocking."""
    from kiro_crew.connections.mint_kas_idp import read_config
    from kiro_crew.dashboard.handlers.mcp import _global_mcp_json, _load_config_or_reason

    loaded = _load_config_or_reason(_global_mcp_json())
    if isinstance(loaded, str):
        return "unreadable"
    return read_config(loaded)


def _kas_selectable() -> bool:
    """Whether Kiro Agent may run here: the registry the backend policy narrowed.

    Any chat may run on it (a Bot by default, or one pinned with
    ``agents.<name>.acp_backend``), whatever ``agent.acp_backend`` picks, so the
    organization sign-in serves them while the policy leaves it selectable.
    """
    from kiro_crew.acp_backends import ACP_BACKEND_KAS, selectable_backends

    return ACP_BACKEND_KAS in selectable_backends()


def _status(settling: bool, snapshot: dict[str, Any] | None = None) -> dict[str, Any] | str:
    """The row's body, or the code of why it cannot be known. Blocking.

    *settling* is :func:`mint_kas_idp.writes_settling` and *snapshot* is
    :func:`mint_kas_idp.row_snapshot`, both read by the caller on the event
    loop, which is where they change.
    """
    from kiro_crew.connections import mint_kas_idp
    from kiro_crew.mcp_grant_kas import persistence_enabled

    config = _read_config()
    if config is None:
        return {"state": "not_configured"}
    if isinstance(config, str):
        # The file itself, not its block: setup could not write it either.
        return "org_config_unreadable"
    if "invalid" in config:
        return {"state": "invalid_config"}
    body: dict[str, Any] = {
        "issuer": config["issuer"],
        "host": urlsplit(config["issuer"]).hostname or "",
        "name": config["name"],
        "clientId": config["clientId"],
    }
    if not _kas_selectable():
        # Only a Kiro Agent engine reads the block, and a start is refused.
        body["state"] = "needs_kas"
        return body
    if not persistence_enabled():
        body["state"] = "unavailable"
        return body
    row = mint_kas_idp.row_view(config, snapshot)
    if row["state"] in ("starting", "waiting"):
        body["state"] = "signing_in"
        if "oauthUrl" in row:
            body["oauthUrl"] = row["oauthUrl"]
        if "attempt" in row:
            body["attempt"] = row["attempt"]
        return body
    if settling:
        # A secret write a sign-out gave up on may still save the sign-in.
        return "org_sign_in_settling"
    saved = mint_kas_idp.session_state(config)
    if saved is None:
        # Unknown is not signed out: offering a new sign-in would write to a
        # vault that cannot be read.
        return "org_vault_unreadable"
    body["state"] = "signed_in" if saved == "signed_in" else "signed_out"
    if saved == "expired":
        # The engine could not renew the sign-in and saved that it ended.
        body["reason"] = "expired"
    elif saved != "signed_in" and row["state"] in ("failed", "expired"):
        body["reason"] = row.get("reason") or row["state"]
    return body


#: Serializes the row's start, sign-out and setup in this gateway. Start and
#: sign-out write no ``mcp.json``, so they never take its file lock, which needs a
#: writable settings folder (a read-only, admin-provisioned mount is the usual
#: setup for an organization); setup takes this one first, then the file lock.
_org_lock = LoopBoundLock()


def _get_org_lock() -> LoopBoundLock:
    return _org_lock


_UNKNOWN = {
    "org_config_unreadable": "the MCP config could not be read",
    "org_vault_unreadable": "the MCP sign-in vault could not be read",
    "org_sign_in_settling": "a sign-in may still be being saved",
    "org_previous_sign_in_kept": "the previous organization's sign-in could not be removed",
}


async def _status_response() -> web.Response:
    """The row as a response: 503 while whether it is signed in cannot be known."""
    from kiro_crew.connections import mint_kas_idp

    body = await asyncio.to_thread(
        _status, mint_kas_idp.writes_settling(), mint_kas_idp.row_snapshot()
    )
    if isinstance(body, str):
        return web.json_response({"error": _UNKNOWN[body], "code": body}, status=503)
    return web.json_response(body)


async def _confirmed(
    request: web.Request,
) -> tuple[Any, web.Response | None, dict[str, Any]]:
    """The current setup, a refusal when the request names another one, and the body.

    The row sends the issuer and client ID it showed, so an action confirmed for
    one organization never runs against another set up since (from another tab
    or by hand): that answers 409 ``org_changed``. The setup is returned as
    :func:`_read_config` reads it, so a caller still handles none or an invalid one.
    """
    body, err = await read_bounded_json(request)
    if err is not None:
        return None, err, {}
    assert body is not None
    config = await asyncio.to_thread(_read_config)
    if not isinstance(config, dict) or "invalid" in config:
        return config, None, body
    if (body.get("issuer"), body.get("clientId")) != (config["issuer"], config["clientId"]):
        return (
            config,
            web.json_response(
                {"error": "the organization set up has changed", "code": "org_changed"}, status=409
            ),
            body,
        )
    return config, None, body


async def _owner(request: web.Request, op: str) -> web.Response | None:
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    return await require_owner_dashboard_request(request, op)


async def api_mcp_org_sign_in_status(request: web.Request) -> web.Response:
    """GET /api/mcp/org-sign-in: the organization sign-in row."""
    denied = await _owner(request, "mcp org sign-in status")
    if denied is not None:
        return denied
    return await _status_response()


async def api_mcp_org_sign_in_start(request: web.Request) -> web.Response:
    """POST /api/mcp/org-sign-in/start: start the organization sign-in."""
    from kiro_crew.connections import mint_kas_idp
    from kiro_crew.mcp_grant_kas import persistence_enabled

    denied = await _owner(request, "mcp org sign-in start")
    if denied is not None:
        return denied
    # Under the org sign-in lock, which setup also takes: a setup between the check and the
    # start would hand the engine another organization than the row is bound to.
    async with _get_org_lock():
        config, refused, _body = await _confirmed(request)
        if refused is not None:
            return refused
        if not isinstance(config, dict) or "invalid" in config:
            return web.json_response(
                {"error": "no organization is set up", "code": "org_not_configured"}, status=409
            )
        if not await asyncio.to_thread(persistence_enabled):
            return web.json_response(
                {"error": "MCP sign-in saving is off", "code": "org_sign_in_unavailable"},
                status=409,
            )
        # The sign-in runs on a KAS engine of its own, so only where the deployment's
        # backend policy leaves Kiro Agent selectable.
        if not _kas_selectable():
            return web.json_response(
                {"error": "chats do not run on Kiro Agent", "code": "org_sign_in_needs_kas"},
                status=409,
            )
        # Unknown presence (an unreadable vault, or a cancel's write still settling)
        # answers as the row does: no sign-in starts against it.
        if mint_kas_idp.writes_settling() or (
            await asyncio.to_thread(mint_kas_idp.session_state, config) is None
        ):
            return await _status_response()
        await mint_kas_idp.start(config)
    logger.info("Organization sign-in for MCP started from the MCP Servers page")
    return await _status_response()


async def api_mcp_org_sign_in_sign_out(request: web.Request) -> web.Response:
    """POST /api/mcp/org-sign-in/sign-out: end a sign-in and remove the saved one."""
    from kiro_crew.connections import mint_kas_idp

    denied = await _owner(request, "mcp org sign-out")
    if denied is not None:
        return denied
    # Under the org sign-in lock, as a start: a setup and start for another
    # organization cannot slip between this check and the cancel.
    async with _get_org_lock():
        config, refused, body = await _confirmed(request)
        if refused is not None:
            return refused
        # Cancel ends the attempt the row showed, and nothing else: not a later
        # attempt another tab started, and never a saved sign-in, which only the
        # confirmed Sign out removes (the attempt may have saved it between polls).
        if body.get("cancel") is True:
            row = mint_kas_idp.row_snapshot()
            if row.get("state") in ("starting", "waiting") and row.get("token") == body.get(
                "attempt"
            ):
                if not await mint_kas_idp.cancel():
                    return web.json_response(
                        {"error": _UNKNOWN["org_sign_in_settling"], "code": "org_sign_in_settling"},
                        status=503,
                    )
            return await _status_response()
        if not await mint_kas_idp.cancel():
            # A secret write the engine sent is still running and may yet save the
            # sign-in again; removing it now would report a sign-out that does not hold.
            return web.json_response(
                {"error": "a sign-in is still being saved", "code": "org_sign_out_busy"},
                status=503,
            )
        if isinstance(config, dict) and "invalid" not in config:
            removed = await asyncio.to_thread(mint_kas_idp.forget_session, config)
            if removed is None:
                return web.json_response(
                    {"error": "the sign-in could not be removed", "code": "org_sign_out_failed"},
                    status=500,
                )
    logger.info("Organization sign-out for MCP from the MCP Servers page")
    return await _status_response()


def _text(value: Any) -> str:
    """*value* when it is a string, else ``""``: how a missing field compares."""
    return value if isinstance(value, str) else ""


def _merged_block(current: Any, issuer: str, client_id: str, name: Any) -> dict[str, Any]:
    """The ``identityProvider`` block setup writes: *current*'s other fields kept.

    A field the form does not show (the authorization or token endpoint, or one a
    newer client wrote) belongs to the issuer it was set for, so it is kept
    only while the issuer stays the same. An empty name removes the name; no name
    (``None``: the form sends it only when it was edited) keeps the stored one as
    the file has it, so a form opened before another tab's rename cannot put the
    old name back.
    """
    kept = dict(current) if isinstance(current, dict) and current.get("issuer") == issuer else {}
    kept.update({"issuer": issuer, "clientId": client_id})
    if isinstance(name, str) and name.strip():
        kept["name"] = name.strip()
    elif name is not None:
        kept.pop("name", None)
    return kept


async def api_mcp_org_sign_in_setup(request: web.Request) -> web.Response:
    """POST /api/mcp/org-sign-in/setup: write the ``identityProvider`` block."""
    from kiro_crew import mcp_grant_kas
    from kiro_crew.connections import mint_kas_idp
    from kiro_crew.dashboard.handlers import mcp as _mcp

    denied = await _owner(request, "mcp org sign-in setup")
    if denied is not None:
        return denied
    body, err = await read_bounded_json(request)
    if err is not None:
        return err
    assert body is not None
    issuer, client_id, name = body.get("issuer"), body.get("clientId"), body.get("name")
    refusal = mint_kas_idp.validate_setup(issuer, client_id, name)
    if refusal:
        return web.json_response({"error": refusal, "code": refusal}, status=400)
    assert isinstance(issuer, str) and isinstance(client_id, str)
    async with _get_org_lock(), _mcp._get_mcp_lock():
        loaded = await asyncio.to_thread(_mcp._load_config_or_refusal, _mcp._global_mcp_json())
        if isinstance(loaded, web.Response):
            return loaded
        # The form names the setup it was opened on (none: empty strings); a
        # working one saved since, from another tab or by hand, is never
        # overwritten by it. A block that needs fixing is the form's to replace.
        was_field = body.get("was")
        was: dict[str, Any] = was_field if isinstance(was_field, dict) else {}
        current = mint_kas_idp.read_config(loaded)
        if (
            isinstance(current, dict)
            and "invalid" not in current
            and (_text(was.get("issuer")), _text(was.get("clientId")))
            != (current["issuer"], current["clientId"])
        ):
            return web.json_response(
                {"error": "the organization set up has changed", "code": "org_changed"},
                status=409,
            )
        # The write below refuses a commented file; refuse it before the cancel,
        # so a save that cannot land does not end a running sign-in.
        try:
            await asyncio.to_thread(_mcp._refuse_commented_config, _mcp._global_mcp_json())
        except UnicodeDecodeError:
            return _mcp._mcp_config_corrupt()
        # The answer after the write reads the vault, and the new organization's
        # entry in it: one that cannot be read (or decrypted, after a key
        # replacement) refuses here, before anything changes, not after the save.
        target = {"issuer": issuer.strip(), "clientId": client_id.strip()}
        if (
            await asyncio.to_thread(mcp_grant_kas.kas_vault_names) is None
            or await asyncio.to_thread(mint_kas_idp.session_state, target) is None
        ):
            return web.json_response(
                {"error": _UNKNOWN["org_vault_unreadable"], "code": "org_vault_unreadable"},
                status=503,
            )
        # A sign-in running for the old setup would save under the old key, so it
        # ends first, and nothing is written while a secret write it sent may still
        # land. Under the lock, so a start for the new setup cannot land before it.
        if not await mint_kas_idp.cancel():
            return web.json_response(
                {"error": _UNKNOWN["org_sign_in_settling"], "code": "org_sign_in_settling"},
                status=503,
            )
        # Another issuer or client ID replaces the organization: the old one's
        # saved sign-in goes first, so no engine keeps a sign-in nothing shows.
        # When it cannot be removed the switch is refused and nothing is written:
        # after the write, no row would name the old sign-in any more.
        if (
            isinstance(current, dict)
            and "invalid" not in current
            and (current["issuer"], current["clientId"]) != (issuer.strip(), client_id.strip())
            and await asyncio.to_thread(mint_kas_idp.forget_session, current) is None
        ):
            logger.warning(
                "Organization for MCP sign-in not changed: the previous one's sign-in"
                " could not be removed"
            )
            return web.json_response(
                {
                    "error": _UNKNOWN["org_previous_sign_in_kept"],
                    "code": "org_previous_sign_in_kept",
                },
                status=503,
            )
        loaded["identityProvider"] = _merged_block(
            loaded.get("identityProvider"), issuer.strip(), client_id.strip(), name
        )
        try:
            await _mcp._offload_config_write(_mcp._write_mcp_json, loaded)
        except web.HTTPException:
            raise
        except OSError:
            return _mcp._mcp_write_failed("mcp org sign-in setup")
    logger.info("Organization for MCP sign-in set up from the MCP Servers page")
    return await _status_response()
