"""The Slack settings API: ``GET``/``PUT /api/slack/config`` and token validation."""

from __future__ import annotations

import asyncio
import functools
import os
import re
from typing import TYPE_CHECKING

from aiohttp import web

from kiro_crew.milestones import record_when as record_milestone_when

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.messaging import (
        _SLACK_SECRET_FIELDS,
        _TOKEN_VERIFY_TIMEOUT,
        DashboardState,
        _clean_id_list,
        _hot_apply_after_write,
        _LockedSectionWrite,
        _mask_secret,
        _sel,
        _write_env_or_roll_back,
        channel_restart_required,
        clean_session_folder,
        ensure_channel_folder,
        is_direct_local_request,
        live,
        logger,
        run_to_completion,
        stored_folder_name,
    )


async def _validate_slack_token(key: str, token: str) -> str | None:
    """Check a pasted token against Slack before it is stored.

    Bot tokens are checked with ``auth.test``; app-level tokens with
    ``apps.connections.open`` (the same call the gateway makes at startup, so
    a token that passes here will connect at boot). Returns ``None`` when
    Slack accepts the token, or Slack's error code (e.g. ``invalid_auth``)
    when it rejects it. Network failures propagate to the caller, which
    treats them as "unverifiable" rather than invalid — saves must not be
    blocked by being offline.
    """
    from slack_sdk.errors import SlackApiError
    from slack_sdk.web.async_client import AsyncWebClient

    from kiro_crew.slack.web_api import proxy_kwargs

    # The running channel's proxy rule, so a host that reaches Slack only through
    # the system proxy verifies the token the way the channel will use it. Reading
    # the OS proxy settings blocks, so it runs off the loop.
    proxy = await asyncio.to_thread(proxy_kwargs)
    client = AsyncWebClient(token=token, timeout=_TOKEN_VERIFY_TIMEOUT, **proxy)
    try:
        if key == "SLACK_APP_TOKEN":
            await client.apps_connections_open(app_token=token)
        else:
            await client.auth_test()
        return None
    except SlackApiError as exc:
        try:
            return str(exc.response.get("error", "") or "rejected")[:60]
        except Exception:
            return "rejected"


async def api_slack_config_get(request: web.Request) -> web.Response:
    """GET /api/slack/config — read Slack config + masked secret status."""
    # A channel's settings are the owner's: only the owner or a teammate reads them.
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    owner_denied = await require_owner_for_dashboard_caller(request, "slack.config.read")
    if owner_denied is not None:
        return owner_denied
    from kiro_crew.config.loader import (  # noqa: F811
        CRED_OWNER_ID,
        CRED_SLACK_APP_TOKEN,
        CRED_SLACK_BOT_TOKEN,
        KiroCrewConfig,
    )

    cfg = KiroCrewConfig.load()
    # Off-loop: a secret:// reference is read and decrypted from the vault.
    # propagate=False: a post-boot dashboard read must not re-seed os.environ,
    # or a worker-thread setdefault could restore a credential the live watcher
    # just popped. Boot owns the one propagation.
    creds = await asyncio.to_thread(cfg.load_credentials, propagate=False)
    bot = creds.get(CRED_SLACK_BOT_TOKEN, "")
    app = creds.get(CRED_SLACK_APP_TOKEN, "")
    owner = creds.get(CRED_OWNER_ID, "")
    slack = cfg.slack
    state: DashboardState = request.app["state"]
    # The Slack Code switches, defaults and their effective resolution (with
    # warnings for a default that has gone stale since it was saved).
    from kiro_crew.dashboard.slack_code_settings import code_settings_view

    code_view = await code_settings_view(cfg, state)
    return web.json_response(
        {
            # True only when the socket-mode connect succeeded this session —
            # NOT merely "tokens were present at boot" (see DashboardState).
            "connected": bool(getattr(state, "slack_socket_connected", False)),
            # Short reason from the failed connect attempt ("invalid_auth",
            # a network error class name, or "" when connected / untried).
            "connect_error": str(getattr(state, "slack_connect_error", ""))[:120],
            "configured": bool(bot and app and owner),
            # Remote sessions get a read-only view: config edits (PUT) are
            # loopback-only, so the UI disables all inputs and hides Save.
            "read_only": not is_direct_local_request(request),
            "bot_token_set": bool(bot),
            "app_token_set": bool(app),
            "bot_token_preview": _mask_secret(bot),
            "app_token_preview": _mask_secret(app),
            "owner_id": owner,
            "command": slack.command,
            # allowed_users / open_channels are deliberately NOT exposed: the
            # runtime enforces owner-only access in this build (is_allowed_user
            # ignores both), so surfacing editors would create access rules
            # that are never honored. Re-add when multi-user Slack lands.
            "allowed_enterprise_ids": list(slack.allowed_enterprise_ids),
            # IDs only: the per-channel activation and agent are set in Slack's
            # /kirocrew channels modal, and a save here keeps them (see the PUT).
            "tracking_channels": [
                str(c["channel_id"]) for c in slack.tracking_channels if c.get("channel_id")
            ],
            "reactions_enabled": slack.reactions_enabled,
            "show_thinking": slack.show_thinking,
            "session_folder": slack.session_folder,
            "auto_link_sessions": slack.auto_link_sessions,
            "show_in_session_list": slack.show_in_session_list,
            **code_view,
        }
    )


async def api_slack_config_save(request: web.Request) -> web.Response:
    """PUT /api/slack/config — persist Slack secrets (.env) + config (config.json).

    Token/owner changes are read when Slack connects; the response returns
    ``reconnect_required`` so the UI can offer ``POST /api/slack/reconnect``,
    and ``restart_required`` for ``command`` or a change to the owner the
    gateway already authorizes. Config-only changes take effect on the next
    message.

    Serialized with every other config.json writer via the repository-wide
    ``_get_config_lock()`` (also used by the MCP, memory, and agent
    handlers) — this handler read-modify-writes the shared ``.env`` /
    ``config.json`` stores, so interleaving with ANY other config writer
    (including the Discord and Telegram saves) would silently lose writes.
    """
    # circular import: agents imports from dashboard.handlers at module load
    from kiro_crew.dashboard.handlers.agents import _get_config_lock  # noqa: F811

    async with _get_config_lock():
        # A save is a config.json + credential transaction: a cancelled request
        # (client gone, gateway shutting down) must not abandon it between its
        # phases -- see ``run_to_completion``.
        return await run_to_completion(_slack_config_save_locked(request))


async def _slack_config_save_locked(request: web.Request) -> web.Response:
    """Body of the Slack save; caller holds ``_get_config_lock()``."""
    from kiro_crew.config.loader import (  # noqa: F811
        CRED_OWNER_ID,
        ConfigReadError,
        config_path,
    )
    from kiro_crew.dashboard.slack_code_settings import _overlay_state
    from kiro_crew.slack.tracked_channels import (
        STORED_CHANNEL_ID_MAX,
        TRACKED_CHANNEL_ID_RE,
        TrackingListMalformed,
        apply_tracking_edit,
    )
    from kiro_crew.validation import USER_ID_RE  # noqa: F811

    caller = request.get("user", "dashboard")

    def _deny(msg: str, status: int = 400, *, code: str = "") -> web.Response:
        _sel().log_api_access(
            caller=caller,
            operation="slack.config.update",
            outcome="denied",
            source="dashboard",
            error=msg,
        )
        # ``code`` is optional so the existing denials keep their exact bodies.
        payload: dict[str, str] = {"error": msg}
        if code:
            payload["code"] = code
        return web.json_response(payload, status=status)

    # A channel connection's writes are the owner's, from this machine's browser too.
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    owner_denied = await require_owner_for_dashboard_caller(request, "slack.config.update")
    if owner_denied is not None:
        return owner_denied

    # Remote sessions are read-only: like /reveal, config writes are accepted
    # only from the machine running the gateway, so a remote or tunneled
    # session (even with a valid dashboard token) cannot alter Slack access
    # or plant new tokens.
    if not is_direct_local_request(request):
        return _deny("read-only from remote sessions (local machine only)", status=403)

    try:
        body = await request.json()
    except Exception:
        return _deny("invalid JSON")
    if not isinstance(body, dict):
        return _deny("body must be an object")

    # ── Phase 1: validate everything and stage changes. No writes happen until
    # all validation passes, so a rejected field never leaves partial state
    # (e.g. a token persisted while a bad channel ID 400s). ──

    # Secrets → .env (empty/omitted token = leave unchanged; explicit clear via
    # *_clear flag to avoid accidentally wiping a token on save).
    env_updates: dict[str, str | None] = {}
    for field_name, key in _SLACK_SECRET_FIELDS.items():
        clear_flag = body.get(f"{field_name}_clear")
        if clear_flag is not None and not isinstance(clear_flag, bool):
            return _deny(f"{field_name}_clear must be a boolean")
        if clear_flag is True:
            env_updates[key] = None
            continue
        raw = body.get(field_name)
        if isinstance(raw, str):
            tok = raw.strip()
            if tok.startswith(f"{key}="):  # strip an accidentally pasted env line
                tok = tok[len(key) + 1 :].strip()
            if tok:
                if any(ch.isspace() for ch in tok):
                    return _deny(f"{field_name} must not contain whitespace")
                env_updates[key] = tok

    if "owner_id" in body:
        owner = str(body.get("owner_id", "")).strip()
        if owner and not USER_ID_RE.fullmatch(owner):
            return _deny("owner_id must be a Slack member ID (starts with U or W)")
        # Only stage a real change: the UI sends the field on every save, and
        # staging an unchanged value would flag restart_required on every
        # config-only save.
        current_owner = os.environ.get(CRED_OWNER_ID, "").strip()
        if owner != current_owner:
            env_updates[CRED_OWNER_ID] = owner or None

    # Config → config.json under "slack" (staged, applied only after Phase 1).
    path = config_path()

    def _read_config() -> object:
        # The existence check, the read and the parse share one worker-thread hop
        # (as in feishu_settings.py): a stalled mount must not block the loop on
        # any of them.
        # The read half of this read-modify-write starts from what the load reads.
        from kiro_crew.config.loader import read_config_for_update

        return read_config_for_update(path)

    try:
        data = await asyncio.to_thread(_read_config)
        if not isinstance(data, dict):
            raise ValueError("config.json is not a JSON object")
    except Exception:
        return _deny("config.json is corrupt", status=500)
    if not isinstance(data.get("slack"), dict):
        data["slack"] = {}
    slack_cfg = data["slack"]
    staged: dict[str, object] = {}
    applied: list[str] = []

    if "command" in body:
        cmd = str(body.get("command", "")).strip().lstrip("/").strip()
        if cmd and (len(cmd) > 32 or not all(c.isalnum() or c in "-_" for c in cmd)):
            return _deny("command must be alphanumeric/-/_ and at most 32 chars")
        # Empty input resets to the default rather than silently keeping the
        # old value, so the slash command can be cleared. Stage only on actual
        # change: the UI sends the field on
        # every save, and command is boot-read, so staging an unchanged value
        # would flag restart_required on every save.
        new_cmd = cmd or "kirocrew"
        if new_cmd != slack_cfg.get("command", "kirocrew"):
            staged["command"] = new_cmd
            applied.append("command")

    if "allowed_enterprise_ids" in body:
        try:
            new_ents = _clean_id_list(
                body.get("allowed_enterprise_ids"),
                lambda v: bool(re.fullmatch(r"[ET][A-Z0-9]+", v)),
                "enterprise ID",
            )
        except ValueError as exc:
            return _deny(str(exc))
        # Boot-read field: stage only on actual change (see command above).
        if new_ents != slack_cfg.get("allowed_enterprise_ids", []):
            staged["allowed_enterprise_ids"] = new_ents
            applied.append("allowed_enterprise_ids")

    # Tracked channels arrive as the edit (adds and removes), not the whole list:
    # Slack's /kirocrew channels modal writes the same list live, and each entry
    # carries its activation and agent, so a whole-list save from a page loaded
    # earlier would drop a channel added there since, or reset its settings.
    track_adds: list[str] = []
    track_removes: list[str] = []
    # Adds are channel IDs only. A remove names a stored entry exactly as GET
    # listed it -- not trimmed, not shape-checked -- so it drops that entry and
    # never a different one (a hand-written ``D…`` or space-padded ID included).
    if "tracking_channels_add" in body:
        try:
            track_adds = _clean_id_list(
                body.get("tracking_channels_add"),
                lambda v: bool(TRACKED_CHANNEL_ID_RE.fullmatch(v)),
                "channel ID",
            )
        except ValueError as exc:
            return _deny(f"tracking_channels_add: {exc}")
    if "tracking_channels_remove" in body:
        raw_removes = body.get("tracking_channels_remove")
        if not isinstance(raw_removes, list) or not all(
            isinstance(v, str) and 0 < len(v) <= STORED_CHANNEL_ID_MAX for v in raw_removes
        ):
            return _deny("tracking_channels_remove must be a list of stored channel IDs")
        track_removes = list(raw_removes)
    if track_adds or track_removes:
        # config.local.json deep-merges over config.json, so an edit saved here
        # would report success while the overlay's list stayed in force (a
        # removed channel still writable). Refused instead, like the Slack Code
        # switches the overlay pins.
        overlay = await asyncio.to_thread(_overlay_state, "slack", "tracking_channels")
        if overlay == "pinned":
            return _deny(
                "Tracked channels are set in config.local.json (slack.tracking_channels), "
                "which overrides this setting; change them there",
                status=409,
            )
        if overlay == "unreadable":
            return _deny(
                "config.local.json cannot be read, so whether it sets the tracked "
                "channels (slack.tracking_channels) is unknown; fix the file and try again",
                status=409,
            )

    for key in ("reactions_enabled", "show_thinking", "auto_link_sessions", "show_in_session_list"):
        if key in body:
            val = body.get(key)
            if not isinstance(val, bool):
                return _deny(f"{key} must be a boolean")
            staged[key] = val
            applied.append(key)

    if "session_folder" in body:
        try:
            new_folder = clean_session_folder(body.get("session_folder"))
        except ValueError as exc:
            return _deny(str(exc))
        if new_folder != str(slack_cfg.get("session_folder", "") or ""):
            staged["session_folder"] = new_folder
            applied.append("session_folder")

    # Slack Code: the agent-session / code-channel switches (boot-read, staged
    # only on change) and the code-channel defaults (folder, agent and model are
    # each checked against what exists now, so a saved default always resolves).
    from kiro_crew.dashboard.slack_code_settings import (
        DISPATCH_KEY,
        CodeSettingsError,
        validate_code_settings,
    )

    try:
        code_staged, code_applied = await validate_code_settings(
            body, slack_cfg, state=request.app.get("state"), request=request
        )
    except CodeSettingsError as exc:
        return _deny(str(exc), status=exc.status)
    staged.update(code_staged)
    applied.extend(code_applied)
    # Helper agents turned on by a first enable (not named in the body) were
    # decided on the snapshot; the write re-decides on the document it lands on,
    # so a value stored since (a `kirocrew config set` while a token verifies)
    # is kept, an explicit off included.
    follows_enable = DISPATCH_KEY in code_staged and DISPATCH_KEY not in body
    turned_on: list[bool] = []

    def _unless_stored(section: dict) -> None:
        if DISPATCH_KEY not in section:
            section[DISPATCH_KEY] = True
            turned_on.append(True)

    if follows_enable:
        staged.pop(DISPATCH_KEY)

    track_moved: list[bool] = []

    def _finalize(section: dict) -> None:
        if follows_enable:
            _unless_stored(section)
        if track_adds or track_removes:
            if apply_tracking_edit(section, track_adds, track_removes):
                track_moved.append(True)

    # ── Phase 1.5: verify newly pasted tokens against Slack before storing.
    # A token Slack rejects (invalid_auth etc.) fails the save right here,
    # where the user can act on it — instead of being stored and silently
    # failing at the next gateway startup. Network failure is NOT a rejection:
    # the save proceeds with a warning so being offline never blocks config.
    verify_warning = ""
    for field_name, key in _SLACK_SECRET_FIELDS.items():
        pending_tok = env_updates.get(key)
        if not pending_tok:
            continue  # cleared or unchanged — nothing to verify
        try:
            slack_err = await _validate_slack_token(key, pending_tok)
        except Exception:
            verify_warning = "Slack was unreachable, so the token was saved without verification."
            continue
        if slack_err:
            return _deny(f"{field_name} rejected by Slack ({slack_err})")

    # ── Phase 2: commit. All validation passed, so writes are safe. Config
    # first, then .env, with the config rolled back if the .env write fails --
    # the same two-file transaction as the Teams, Webex and WeCom saves. The
    # config write is the one that can still be refused after validation (the
    # file may have gone corrupt between the snapshot and the locked reread),
    # and a refusal must not leave a credential already committed to .env
    # beside config the caller was told did not save. ──
    _cfg_write = _LockedSectionWrite(
        path,
        "slack",
        staged,
        merge_nested=("code_channel_defaults",),
        finalize=_finalize,
    )
    writes_config = bool(staged or track_adds or track_removes)
    # Hold the live-config watcher for the whole config+credential transaction:
    # the two files commit separately and a failed .env write rolls the config
    # back, so nothing between here and the end of the block may be applied to
    # the running gateway (a widened allow-list must never go live on a save
    # that then fails). The release wakes the watcher on the committed state.
    with live.hold():
        if writes_config:
            slack_cfg.update(staged)
            # Through ``update_config_locked``: it holds the advisory lock on the
            # sidecar ``<path>.lock`` across the whole read-modify-write, so a
            # writer in ANOTHER PROCESS cannot land between our read and our
            # write, and the staged keys are merged into the file as re-read
            # inside that lock. The helper drains its worker, so a cancellation
            # arriving mid-write cannot release the config lock while the thread
            # is still replacing the file.
            try:
                await _cfg_write.commit()
            except ConfigReadError:
                return _deny("config.json is corrupt", status=500)
            except OSError:
                # Full disk, read-only storage: the atomic write left the file as
                # it was, so this is a refusal the caller can report and retry.
                logger.warning("slack config save: config.json write failed", exc_info=True)
                return _deny("failed to write config file", status=500, code="config_write_failed")
            except TrackingListMalformed:
                return _deny(
                    "slack.tracking_channels in config.json is not a list; fix it there first",
                    status=409,
                )
            if follows_enable and not turned_on:
                applied.remove(DISPATCH_KEY)
            if track_moved:
                applied.append("tracking_channels")
        if env_updates:
            # A failed .env write undoes the config commit above, so a refused
            # save changes nothing (see _write_env_or_roll_back).
            rollback = functools.partial(_cfg_write.rollback, "Slack") if writes_config else None
            await _write_env_or_roll_back(env_updates, rollback)
            # A Slack credential write that changes what an open owner-claim
            # window pinned closes it: a new token may name another workspace.
            _claim = getattr(request.app.get("state"), "slack_owner_claim", None)
            if _claim is not None:
                _claim.recheck_soon("credential_write")

    # Create the configured session folder now, on this user-initiated save,
    # so the reconcile path never has to write the folder store. Best-effort:
    # a failure leaves conversations unfiled until the next save.
    _folder_name = stored_folder_name(slack_cfg.get("session_folder"))
    if _folder_name:
        _state = request.app.get("state")
        if _state is not None:
            await ensure_channel_folder(
                _state,
                "slack",
                _folder_name,
                relabel="session_folder" in staged,
            )

    _sel().log_api_access(
        caller=caller,
        operation="slack.config.update",
        outcome="ok",
        source="dashboard",
        resources=",".join(applied + list(env_updates.keys())),
    )
    # The "Slack connected" milestone, after a save that succeeded and only when
    # Slack is now set up. The check runs off the loop and reads no token value.
    record_milestone_when("slack", "channel_connected:slack")
    if code_applied or env_updates:
        # A switch flip or a new bot token changes what the drift probe compares.
        from kiro_crew.dashboard.slack_code_settings import reset_status_cache

        reset_status_cache()
    # Every slack.* field is applied live, including ``slack.command`` (the
    # gateway answers every manifest-registered /kirocrew name, so this only
    # renames what help shows) and the enterprise allow-list, which the
    # gateway re-reads through its validated reader on a config change. A token write, or a first owner ID, is applied by
    # POST /api/slack/reconnect; replacing the owner the gateway authorizes needs a
    # restart (Reconnect refuses it: work was admitted under that owner).
    # Answer only once the watcher has applied the write: a narrowed allow-list
    # is in force before the caller sees "saved", not one poll interval later.
    await _hot_apply_after_write()
    if "show_in_session_list" in staged:
        # The person's list reads the stamp from the next slot list; send it now
        # that the watcher has applied the write, so the rows leave or return
        # with the save rather than at the next unrelated push.
        _list_state = request.app.get("state")
        if _list_state is not None and hasattr(_list_state, "push_slots_update"):
            _list_state.push_slots_update()
    gateway_owner = str(getattr(request.app.get("state"), "owner_id", "") or "")
    owner_written = CRED_OWNER_ID in env_updates
    saved_owner = env_updates.get(CRED_OWNER_ID) or ""
    owner_needs_restart = owner_written and bool(gateway_owner) and saved_owner != gateway_owner
    return web.json_response(
        {
            "ok": True,
            "restart_required": channel_restart_required("slack", staged.keys())
            or owner_needs_restart,
            # An owner change makes Reconnect refuse, so it is never offered then.
            "reconnect_required": not owner_needs_restart
            and (
                any(key != CRED_OWNER_ID for key in env_updates)
                or (owner_written and not gateway_owner and bool(saved_owner))
            ),
            "verify_warning": verify_warning,
        }
    )


async def save_code_channel_dispatch(
    state: "DashboardState | None", *, value: bool, caller: str, source: str
) -> str:
    """Write ``slack.code_channel_dispatch`` the way the Settings card's save does.

    The same path, piece for piece: serialized on ``_get_config_lock()``, run to
    completion, validated by :func:`validate_code_settings` (so a value
    ``config.local.json`` overrides, or an overlay that cannot be read, is refused
    exactly as the card's PUT refuses it), merged into ``config.json`` by
    ``_LockedSectionWrite`` under ``live.hold()``, SEL-logged as
    ``slack.config.update`` and hot-applied before it returns. Used by the code
    channel's "Turn on hand-off" button; there is no other store.

    Returns ``""`` on success (including a value already saved), else the refusal.
    """
    from kiro_crew.dashboard.handlers.agents import _get_config_lock  # noqa: F811

    async with _get_config_lock():
        return await run_to_completion(
            _save_code_channel_dispatch_locked(state, value=value, caller=caller, source=source)
        )


async def _save_code_channel_dispatch_locked(
    state: "DashboardState | None", *, value: bool, caller: str, source: str
) -> str:
    """Body of :func:`save_code_channel_dispatch`; caller holds ``_get_config_lock()``."""
    from kiro_crew.config.loader import ConfigReadError, config_path  # noqa: F811
    from kiro_crew.dashboard.slack_code_settings import (
        DISPATCH_KEY,
        CodeSettingsError,
        reset_status_cache,
        validate_code_settings,
    )

    def _deny(msg: str) -> str:
        _sel().log_api_access(
            caller=caller,
            operation="slack.config.update",
            outcome="denied",
            source=source,
            resources=DISPATCH_KEY,
            error=msg,
        )
        return msg

    path = config_path()

    def _read() -> dict:
        # The read half of this read-modify-write starts from what the load reads,
        # as the Settings card's save does (fails closed on a torn file).
        from kiro_crew.config.loader import read_config_for_update

        return read_config_for_update(path)

    try:
        data = await asyncio.to_thread(_read)
    except Exception:
        return _deny("config.json is corrupt")
    raw_slack = data.get("slack")
    slack_cfg: dict = raw_slack if isinstance(raw_slack, dict) else {}
    try:
        staged, applied = await validate_code_settings(
            {DISPATCH_KEY: value}, slack_cfg, state=state, request=None
        )
    except CodeSettingsError as exc:
        return _deny(str(exc))
    if staged:
        cfg_write = _LockedSectionWrite(path, "slack", staged)
        with live.hold():
            try:
                await cfg_write.commit()
            except ConfigReadError:
                return _deny("config.json is corrupt")
            except OSError:
                # Full disk, read-only storage: the atomic write left the file as
                # it was, so this is a refusal the caller can report and retry.
                return _deny("config.json could not be written")
    _sel().log_api_access(
        caller=caller,
        operation="slack.config.update",
        outcome="ok",
        source=source,
        resources=",".join(applied) or f"{DISPATCH_KEY} (unchanged)",
    )
    if applied:
        reset_status_cache()
    await _hot_apply_after_write()
    return ""


async def api_slack_manifest_status(request: web.Request) -> web.Response:
    """GET /api/slack/manifest/status — is the installed Slack app current?

    Compares the bot scopes Slack reports for the stored bot token
    (``auth.test``'s ``x-oauth-scopes``) with the manifest the saved Slack Code
    switches render, and names the app so Settings can link its App Manifest
    page. ``?refresh=1`` skips the short cache (the "Check again" button after a
    reinstall). Reads only: no config is written and the token is never echoed.
    Remote sessions may read it — it is the same status the read-only page shows.
    """
    # A channel's settings are the owner's: only the owner or a teammate reads them.
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    owner_denied = await require_owner_for_dashboard_caller(request, "slack.manifest_status.read")
    if owner_denied is not None:
        return owner_denied
    from kiro_crew.config.loader import CRED_SLACK_BOT_TOKEN, KiroCrewConfig  # noqa: F811
    from kiro_crew.dashboard.slack_code_settings import manifest_status

    cfg = KiroCrewConfig.load()
    # A post-boot read: a propagating one could put back a bot token the live
    # watcher just removed from the environment, as every channel reader here avoids.
    creds = await asyncio.to_thread(cfg.load_credentials, propagate=False)
    refresh = request.query.get("refresh", "") in ("1", "true")
    body = await manifest_status(cfg, creds.get(CRED_SLACK_BOT_TOKEN, ""), refresh=refresh)
    return web.json_response(body)


async def api_slack_code_channel_agents(request: web.Request) -> web.Response:
    """GET /api/slack/code-channel-agents?folder=<id or path> — the agents a
    defaults save accepts with that default folder (empty = the auto folder).

    Lets the Slack Code picker follow a folder picked but not saved yet, whose
    project can offer other agents. ``{"agents": null}`` when they cannot be
    listed. Reads only.
    """
    # A channel's settings are the owner's: only the owner or a teammate reads them.
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    owner_denied = await require_owner_for_dashboard_caller(
        request, "slack.code_channel_agents.read"
    )
    if owner_denied is not None:
        return owner_denied
    from kiro_crew.config.sections_slack import CODE_CHANNEL_DEFAULT_MAX
    from kiro_crew.dashboard.slack_code_settings import code_channel_agents

    folder = request.query.get("folder", "")[:CODE_CHANNEL_DEFAULT_MAX]
    agents = await code_channel_agents(request.app["state"], folder)
    return web.json_response({"agents": agents})


async def api_slack_reconnect(request: web.Request) -> web.Response:
    """POST /api/slack/reconnect — re-run the Slack handshake from the saved credentials.

    Applies a credential or owner-ID save without a gateway restart (see
    ``kiro_crew.slack.reconnect``). Direct-local only, like the save: a remote
    session cannot make the gateway adopt credentials. Answers
    ``{connected, connect_error}``, the pair ``GET /api/slack/config`` reads.
    """
    # Deferred: the dashboard handlers load before the Slack stack.
    from kiro_crew.slack.reconnect import CredentialStoreUnreadable

    caller = request.get("user", "dashboard")

    def _deny(msg: str, code: str, status: int) -> web.Response:
        _sel().log_api_access(
            caller=caller,
            operation="slack.reconnect",
            outcome="denied",
            source="dashboard",
            error=code,
        )
        return web.json_response({"error": msg, "code": code}, status=status)

    # A channel connection's writes are the owner's, from this machine's browser too.
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    owner_denied = await require_owner_for_dashboard_caller(request, "slack.reconnect")
    if owner_denied is not None:
        return owner_denied

    if not is_direct_local_request(request):
        return _deny("read-only from remote sessions (local machine only)", "remote_read_only", 403)
    state: DashboardState = request.app["state"]
    reconnect = getattr(state, "slack_reconnect", None)
    if reconnect is None:
        return _deny(
            "this server does not run the Slack connection", "slack_reconnect_unavailable", 503
        )
    try:
        result = await reconnect()
    except CredentialStoreUnreadable:
        return _deny(
            "the saved Slack credentials could not be read", "credential_store_unreadable", 500
        )
    _sel().log_api_access(
        caller=caller,
        operation="slack.reconnect",
        # A refusal leaves a working connection up: connected beside an error.
        outcome="ok" if result.get("connected") and not result.get("connect_error") else "error",
        source="dashboard",
        error=str(result.get("connect_error", "")),
    )
    return web.json_response(
        {
            "connected": bool(result.get("connected")),
            "connect_error": str(result.get("connect_error", ""))[:120],
        }
    )
