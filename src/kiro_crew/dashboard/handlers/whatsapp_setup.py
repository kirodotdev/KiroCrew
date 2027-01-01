"""Dashboard endpoints for the WhatsApp channel setup flow."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Dict

from aiohttp import web

from kiro_crew.config.loader import (
    ConfigReadError,
    ConfigWriteRefused,
    KiroCrewConfig,
    PendingEditBlocksSave,
    update_config_locked,
)
from kiro_crew.dashboard.channel_config_read import run_channel_read
from kiro_crew.dashboard.channel_folders import (
    channel_restart_required,
    clean_session_folder,
    ensure_channel_folder,
    folder_id_for_name,
    stored_folder_name,
)
from kiro_crew.dashboard.channel_overlay import (
    overlay_owned_key,
    overlay_owned_response,
    overlay_value,
)
from kiro_crew.dashboard.handlers.agents import _get_config_lock
from kiro_crew.dashboard.handlers.core import _hot_apply_after_write
from kiro_crew.dashboard.handlers.messaging import _channel_sdk_status, is_direct_local_request
from kiro_crew.whatsapp.jids import USER_SERVER

logger = logging.getLogger(__name__)

#: What people type between the digits of a phone number besides spaces. A dot is
#: left out: a JSON number such as ``447700900000.0`` would turn into another number.
_WA_ID_SEPARATORS = str.maketrans("", "", "-()")


def _live_client(request: web.Request) -> Any:
    """The running WhatsAppClient, or None (channel disabled/not started)."""
    state = request.app.get("state")
    transports = getattr(state, "channel_transports", {}) or {}
    transport = transports.get("whatsapp")
    return getattr(transport, "client", None)


async def whatsapp_config_get(request: web.Request) -> web.Response:
    """GET /api/whatsapp/config: status + policy (the channel has no secrets)."""
    # A channel's settings are the owner's: only the owner or a teammate reads them.
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    owner_denied = await require_owner_for_dashboard_caller(request, "whatsapp.config.read")
    if owner_denied is not None:
        return owner_denied

    def _read() -> "tuple[Any, tuple[bool, bool, str]]":
        # One thread hop for both filesystem reads: the config, and the SDK
        # probe (find_spec plus the PEP 668 marker check).
        return KiroCrewConfig.load().whatsapp, _channel_sdk_status("whatsapp")

    wa, (sdk_installed, sdk_supported, sdk_command) = await run_channel_read(_read)
    state = request.app.get("state")
    client = _live_client(request)
    return web.json_response(
        {
            "configured": bool(wa.enabled and getattr(state, "whatsapp_connected", False)),
            "connected": bool(getattr(state, "whatsapp_connected", False)),
            "connect_error": str(getattr(state, "whatsapp_connect_error", ""))[:120],
            # Whether connect_error describes a failure or a step still to take
            # (the pairing instruction); written beside it by the gateway.
            "connect_failed": bool(getattr(state, "whatsapp_connect_failed", False)),
            "state": str(getattr(client, "state", "unpaired")),
            "read_only": not is_direct_local_request(request),
            "enabled": bool(wa.enabled),
            "dm_policy": wa.dm_policy,
            "allowed_wa_ids": [str(u) for u in wa.allowed_wa_ids],
            "groups": list(wa.groups),
            "session_folder": wa.session_folder,
            # The shared optional-SDK card's fields (see _channel_sdk_status).
            # When neonize is missing the panel shows the card -- whose command
            # names THIS gateway's interpreter -- and hides the restart note
            # (MISSING_EXTRA_STATUS) the gateway leaves in connect_error.
            "sdk_installed": sdk_installed,
            "sdk_install_supported": sdk_supported,
            "sdk_install_command": sdk_command,
        }
    )


def _clean_wa_ids(raw: list) -> list[str]:
    """Each typed number in the form the config loader keeps: digits only.

    The loader drops every entry that is not all digits, so a number stored with
    its ``+``, with spaces or dashes, or as a ``<number>@s.whatsapp.net`` JID
    would admit nobody. Raises ``ValueError`` naming an entry that is still not a
    number once those are removed.
    """
    out: list[str] = []
    for item in raw:
        typed = str(item).strip()
        if not typed:
            continue
        number = typed
        if number.lower().endswith(f"@{USER_SERVER}"):
            number = number[: -len(USER_SERVER) - 1]
        number = "".join(number.removeprefix("+").split()).translate(_WA_ID_SEPARATORS)
        if not (number.isascii() and number.isdigit()):
            raise ValueError(
                f"invalid WhatsApp number: {typed} (digits with the country code, "
                "such as 447700900000)"
            )
        if number not in out:
            out.append(number)
    return out


def _whatsapp_folder_name(folders: list[dict]) -> str | None:
    """The lower-cased name of the folder stamped for WhatsApp, else ``None``."""
    return next(
        (
            str(f.get("name", "")).strip().lower()
            for f in folders
            if str(f.get("channel", "")).lower() == "whatsapp"
        ),
        None,
    )


async def whatsapp_config_save(request: web.Request) -> web.Response:
    """PUT /api/whatsapp/config: persist policy fields (config-lock serialized)."""
    # A channel connection's writes are the owner's, from this machine's browser too.
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    owner_denied = await require_owner_for_dashboard_caller(request, "whatsapp.config.update")
    if owner_denied is not None:
        return owner_denied
    if not is_direct_local_request(request):
        return web.json_response(
            {
                "error": "read-only from remote sessions (local machine only)",
                "code": "remote_read_only",
            },
            status=403,
        )
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "body must be an object", "code": "body_not_object"}, status=400
        )
    if "enabled" in body and not isinstance(body["enabled"], bool):
        return web.json_response(
            {"error": "enabled must be a boolean", "code": "enabled_not_bool"}, status=400
        )
    policies = ("self", "allowlist", "open", "disabled")
    if "dm_policy" in body and body["dm_policy"] not in policies:
        return web.json_response(
            {"error": "invalid dm_policy", "code": "invalid_dm_policy"}, status=400
        )
    if "allowed_wa_ids" in body and not isinstance(body["allowed_wa_ids"], list):
        return web.json_response(
            {"error": "allowed_wa_ids must be a list", "code": "allowed_wa_ids_not_list"},
            status=400,
        )
    if "groups" in body and not isinstance(body["groups"], list):
        return web.json_response(
            {"error": "groups must be a list", "code": "groups_not_list"}, status=400
        )
    # A group's own list is cleaned like the global one; one that is not a list
    # is stored as sent, because the loader reads it as an empty list on purpose.
    try:
        allowed_wa_ids = _clean_wa_ids(body.get("allowed_wa_ids", []))
        groups = [
            (
                {**g, "allowed_wa_ids": _clean_wa_ids(g["allowed_wa_ids"])}
                if isinstance(g.get("allowed_wa_ids"), list)
                else g
            )
            for g in body.get("groups", [])
            if isinstance(g, dict)
        ]
    except ValueError as exc:
        return web.json_response({"error": str(exc), "code": "invalid_wa_id"}, status=400)
    session_folder = ""
    if "session_folder" in body:
        try:
            session_folder = clean_session_folder(body["session_folder"])
        except ValueError as exc:
            return web.json_response(
                {"error": str(exc), "code": "invalid_session_folder"}, status=400
            )
    # 409, nothing written, when config.local.json sets a key this save changes to
    # another value: the overlay would keep its own in force. The access settings
    # (dm_policy, allowed_wa_ids) are not checked here.
    staged = {"enabled": body.get("enabled"), "groups": groups, "session_folder": session_folder}
    owned = await asyncio.to_thread(
        overlay_owned_key,
        "whatsapp",
        {key: value for key, value in staged.items() if key in body},
    )
    if owned:
        return overlay_owned_response(f"whatsapp.{owned}")
    # `update_config_locked` rather than a hand-rolled read plus `atomic_write`:
    # it is documented as the required path for a new config.json mutation, and it
    # supplies the two things a bare write cannot. It holds an advisory lock on a
    # SIDECAR for the whole read-modify-write, so a concurrent settings writer
    # cannot land between this read and this write and lose one of the two edits;
    # and it preserves the file's mode, which matters because config.json can
    # carry other channels' inline credentials and a replacement written under the
    # process umask would publish them to every local user. The in-process lock
    # stays as well: it serializes this handler against the other dashboard
    # writers that still predate the locked primitive.
    stored: Dict[str, Any] = {}

    def _apply(data: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(data.get("whatsapp"), dict):
            data["whatsapp"] = {}
        wa = data["whatsapp"]
        if "enabled" in body:
            wa["enabled"] = bool(body["enabled"])
        if "dm_policy" in body:
            wa["dm_policy"] = str(body["dm_policy"])
        if "allowed_wa_ids" in body:
            wa["allowed_wa_ids"] = allowed_wa_ids
        if "groups" in body:
            wa["groups"] = groups
        if "session_folder" in body:
            wa["session_folder"] = session_folder
        # Read back inside the lock: the folder reconciliation below needs the
        # value that was actually STORED, not the one this request proposed.
        stored.update(wa)
        return data

    async with _get_config_lock():
        try:
            await asyncio.to_thread(lambda: update_config_locked(mutate=_apply))
        except PendingEditBlocksSave:
            # config.json has a change pending owner review: the dashboard chain
            # answers 409 with the code the UI links to the pending card.
            raise
        except ConfigReadError:
            # `on_corrupt="fail"` by default, so a corrupt file raises here rather
            # than being silently reset over the operator's other settings.
            logger.warning("whatsapp: config.json is unreadable", exc_info=True)
            return web.json_response(
                {"error": "config.json is corrupt", "code": "config_corrupt"}, status=500
            )
        except ConfigWriteRefused as exc:
            # The publish floor refused the document and nothing reached disk. The
            # message names env-var keys only, never a value: it is the instruction.
            return web.json_response({"error": str(exc), "code": exc.code}, status=400)
        except OSError:
            # A valid file that could not be written (a read-only folder, a full disk).
            logger.warning("whatsapp: config write failed", exc_info=True)
            return web.json_response(
                {"error": "failed to write config file", "code": "config_write_failed"},
                status=500,
            )
        # Conversations file into the folder the merged config names, so a
        # session_folder config.local.json sets wins over the one stored above.
        pinned, pinned_folder = await asyncio.to_thread(overlay_value, "whatsapp", "session_folder")
        _base_name = stored_folder_name(stored.get("session_folder"))
        _folder_name = stored_folder_name(pinned_folder) if pinned else _base_name
        if _folder_name:
            _state = request.app.get("state")
            if _state is not None:
                relabel = "session_folder" in body
                if pinned and not relabel:
                    # Filing finds the folder by name: when it finds none, the one a
                    # save made under the base name takes the overlay's. A sidebar
                    # rename, or a folder filing already finds, is kept.
                    current = await _state.read_folders(_whatsapp_folder_name)
                    relabel = current == _base_name.lower() and not await folder_id_for_name(
                        _state, "whatsapp", _folder_name
                    )
                await ensure_channel_folder(_state, "whatsapp", _folder_name, relabel=relabel)
    # Answer only after the watcher applied the write: the allow-list is live
    # and, for a connection field, the old client is already unregistered and
    # its reconnect scheduled -- so a QR request that follows this response
    # cannot land on the client being closed.
    await _hot_apply_after_write()
    # Per FIELD, not a blanket True: the schema's `restart=True` marks are the one
    # source of truth (no WhatsApp field carries one). `enabled` and the other
    # connection fields are applied by the gateway restarting the channel in
    # process on the next config reload, so a save that touches them must not ask
    # for a gateway restart either.
    return web.json_response(
        {
            "ok": True,
            "restart_required": channel_restart_required("whatsapp", body.keys()),
        }
    )


async def whatsapp_qr_start(request: web.Request) -> web.Response:
    """POST /api/channels/whatsapp/qr/start (pairing runs on the live client)."""
    # A channel connection's writes are the owner's, from this machine's browser too.
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    owner_denied = await require_owner_for_dashboard_caller(request, "whatsapp.qr.start")
    if owner_denied is not None:
        return owner_denied
    if not is_direct_local_request(request):
        return web.json_response({"error": "local machine only", "code": "local_only"}, status=403)
    client = _live_client(request)
    if client is None:
        return web.json_response(
            {
                "error": "channel not running (enable whatsapp, or wait for it to reconnect)",
                "code": "channel_not_running",
            },
            status=409,
        )
    return web.json_response({"ok": True, "state": client.state})


async def whatsapp_qr_status(request: web.Request) -> web.Response:
    """GET /api/channels/whatsapp/qr/status — current rotating QR as data URL."""
    # A channel's settings are the owner's: only the owner or a teammate reads them.
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    owner_denied = await require_owner_for_dashboard_caller(request, "whatsapp.qr_status.read")
    if owner_denied is not None:
        return owner_denied
    client = _live_client(request)
    if client is None:
        return web.json_response(
            {"state": "disabled", "qr_data_url": None, "qr_expired": False, "detail": ""}
        )
    qr_data_url = None
    codes = list(getattr(client, "latest_qr", []) or [])
    detail = str(getattr(client, "state_detail", ""))[:200]
    # A code is only worth showing while WhatsApp would still accept it. Once
    # the pairing run stops emitting, the last code stays in `latest_qr` for
    # good, so its age is the only thing that tells a live code from a dead one.
    expired = (
        client.state == "pairing"
        and bool(codes)
        and _qr_expired(float(getattr(client, "latest_qr_at", 0.0) or 0.0))
    )
    if expired:
        detail = (
            "the pairing code expired without being scanned; "
            "restart the gateway to get a new code"
        )
    # The rotating code IS the pairing credential: whoever scans it links THEIR
    # phone as a device on the operator's WhatsApp account, with full read and
    # send access to every chat. So it is withheld from anything but a
    # direct-local request, exactly like the three mutating siblings.
    #
    # Only the code is withheld, not the whole response: `state` is what the
    # panel's read-only remote view polls to render its badge, and a 403 here
    # would leave a remote operator unable to see that the channel is connected.
    if client.state == "pairing" and codes and not expired and is_direct_local_request(request):
        qr_data_url = await asyncio.to_thread(_render_qr, codes[-1])
    return web.json_response(
        {
            "state": client.state,
            "qr_data_url": qr_data_url,
            "qr_expired": expired,
            "detail": detail,
        }
    )


# The longest WhatsApp keeps any single pairing code alive: the first code of a
# pairing run is valid for 60s and each later one for 20s. The client hands over
# one code per emission without saying which of the two it is, so the longer
# life is the bound: a live code is never withheld, and a dead one stops being
# served within a minute of its emission instead of never.
_QR_MAX_LIFE_S = 60.0


def _qr_expired(emitted_at: float) -> bool:
    """True once the newest code is older than any code WhatsApp still accepts.
    An unknown emission time (0) is not evidence of expiry."""
    import time

    if not emitted_at:
        return False
    return time.monotonic() - emitted_at > _QR_MAX_LIFE_S


def _render_qr(code: str) -> "str | None":
    """PNG data URL for the newest pairing code.
    segno ships with the whatsapp extra (a neonize dependency); this path is
    only reachable while the channel runs, so the import resolves."""
    import segno

    try:
        return segno.make(code).png_data_uri(scale=6)
    except Exception:
        logger.warning("whatsapp: QR render failed", exc_info=True)
        return None


async def whatsapp_unlink(request: web.Request) -> web.Response:
    """POST /api/channels/whatsapp/unlink: logout, then delete the session DB."""
    # A channel connection's writes are the owner's, from this machine's browser too.
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    owner_denied = await require_owner_for_dashboard_caller(request, "whatsapp.unlink")
    if owner_denied is not None:
        return owner_denied
    if not is_direct_local_request(request):
        return web.json_response({"error": "local machine only", "code": "local_only"}, status=403)
    client = _live_client(request)
    if client is None:
        return web.json_response(
            {"error": "channel not running", "code": "channel_not_running"}, status=409
        )
    try:
        await client.logout()
    except Exception:
        # The store is KEPT on a failed logout, and the call reports the failure.
        # Deleting it anyway is the worst of both outcomes: the device stays linked
        # on WhatsApp's side, still receiving and able to send, while the only
        # credential that could retry the logout or unlink it is gone. The operator
        # would then have to revoke it from their phone, having been told it
        # succeeded.
        logger.warning("whatsapp: logout failed; keeping the session", exc_info=True)
        return web.json_response(
            {
                "error": "could not unlink from WhatsApp; the device is still linked",
                "code": "logout_failed",
            },
            status=502,
        )

    def _remove_session_store() -> None:
        """Delete the store AND its sidecars, off the loop.

        The `-wal` and `-shm` companions are not incidental: SQLite keeps recently
        written pages in the write-ahead log, so removing only `session.db` can
        leave the newest session material on disk after an unlink that reported
        success. They are covered by the same sensitive-path protection for that
        reason, and they have to be covered by the same deletion.
        """
        base = Path(client.db_path)
        for target in (base, Path(f"{base}-wal"), Path(f"{base}-shm")):
            target.unlink(missing_ok=True)

    try:
        # Offloaded: the data home can be a network mount, and an unlink that
        # stalls there would stall the one gateway loop, and with it every session
        # and the liveness heartbeat.
        await asyncio.to_thread(_remove_session_store)
    except OSError:
        # The logout DID succeed, so the device is unlinked and the leftover file
        # is stale rather than live. Reported so the operator can remove it.
        logger.warning("whatsapp: session db delete failed", exc_info=True)
        return web.json_response(
            {
                "ok": True,
                "warning": "unlinked, but the local session file could not be removed",
                "code": "session_file_kept",
            }
        )
    return web.json_response({"ok": True})


async def whatsapp_groups_get(request: web.Request) -> web.Response:
    """GET /api/whatsapp/groups: joined groups for the Settings picker."""
    # A channel's settings are the owner's: only the owner or a teammate reads them.
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    owner_denied = await require_owner_for_dashboard_caller(request, "whatsapp.groups.read")
    if owner_denied is not None:
        return owner_denied
    client = _live_client(request)
    if client is None or not client.is_connected:
        return web.json_response({"groups": []})
    return web.json_response({"groups": await client.list_groups()})


def setup_whatsapp_routes(app: web.Application) -> None:
    """Register the WhatsApp setup routes (mirrors setup_weixin_routes)."""
    app.router.add_get("/api/whatsapp/config", whatsapp_config_get)
    app.router.add_put("/api/whatsapp/config", whatsapp_config_save)
    app.router.add_get("/api/whatsapp/groups", whatsapp_groups_get)
    app.router.add_post("/api/channels/whatsapp/qr/start", whatsapp_qr_start)
    app.router.add_get("/api/channels/whatsapp/qr/status", whatsapp_qr_status)
    app.router.add_post("/api/channels/whatsapp/unlink", whatsapp_unlink)
