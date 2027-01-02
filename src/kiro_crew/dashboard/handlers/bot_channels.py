"""A Bot's channel connections: ``/api/members/{slug}/channels``.

The Bots page's Channels section reads and writes these while a chat app's
channel-server Feature Preview is on (``slack_v2``, or ``wecom_v2`` for WeCom; each
with ``mcp_events``, which it requires); a chat app is offered only under its own. One writer for what it shows: the PUT and
DELETE here are the only code that writes a Bots-page entry under
``channel_servers.servers`` (:mod:`kiro_crew.bot_channels` builds it) and its tokens
in the vault.

Gates, in order: app tokens are refused; only the owner reads or writes; a write
must come from the machine running the gateway, as every channel settings panel's
save does (a remote or tunnelled session cannot plant a chat app token); the
``member`` named must be the one Bot the slug belongs to; a new connection is refused
for a Bot whose chat runs on a harness that cannot mount the connection's tools
(``bot_grant.chat_harness_without_tools``). A read never returns a token. A change is applied to the running host at once
(``channel_host.boot.apply_config``): only the server of a changed entry restarts.
While no host runs (the switch was off at the gateway's start) a change waits for
a gateway restart, and the read says per connection whether it still waits.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Any

from aiohttp import web

from kiro_crew import bot_channels
from kiro_crew import members as members_mod
from kiro_crew.channel_host.settings import valid_name
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.dashboard.origin import is_direct_local_request
from kiro_crew.members import MemberSlugError

logger = logging.getLogger(__name__)


def _refuse(code: str, error: str, status: int = 400) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=status)


async def _gate(request: web.Request, operation: str, *, write: bool) -> web.Response | None:
    # Through the members facade, which owns the members handler family.
    from kiro_crew.dashboard.handlers.members import _deny_app_caller

    denied = await _deny_app_caller(request, "members.channels")
    if denied is not None:
        return denied
    denied = await require_owner_dashboard_request(request, operation)
    if denied is not None:
        return denied
    if write and not is_direct_local_request(request):
        return _refuse(
            "local_only",
            "a channel connection is set up on the machine running Kiro Crew",
            403,
        )
    return None


def _resolve_bot(cfg: KiroCrewConfig, slug: str, member: object) -> tuple[str, web.Response | None]:
    """The Bot name *member* names for *slug*, or a refusal."""
    from kiro_crew.dashboard.handlers.members import _member_names_for_slug

    try:
        members_mod.validate_slug(slug)
    except MemberSlugError:
        return "", _refuse("invalid_member_slug", "invalid member slug")
    if not members_mod.is_dispatchable_member_name(member):
        return "", _refuse("missing_member", "member is required")
    assert isinstance(member, str)
    names = _member_names_for_slug(cfg, slug)
    if member not in names:
        return "", _refuse("unknown_member", "no such Bot", 404)
    if len(names) > 1:
        return "", _refuse("ambiguous_member_slug", "two Bots share this slug", 409)
    return member, None


def _preview_on(cfg: KiroCrewConfig, kind: str) -> bool:
    """Whether *kind*'s servers' Feature Preview is on (``app_previews.preview_for``)."""
    from kiro_crew.channel_host.app_previews import preview_for
    from kiro_crew.channel_host.boot import PREVIEW_NAME
    from kiro_crew.edition_locks import preview_on

    return preview_on(preview_for(kind, PREVIEW_NAME), cfg)


#: The Feature Preview that moves a Bot's connections onto their own Channels tab.
#: While it is on, a save may list no sender: the connection then hears nobody.
CHANNELS_TAB_PREVIEW = "bot_channels_tab"


def _slack_relay(cfg: KiroCrewConfig) -> bool:
    """Whether ``slack.transport`` is ``relay``: a Slack entry then takes no token."""
    from kiro_crew.config.sections_slack import SLACK_TRANSPORT_RELAY

    return getattr(getattr(cfg, "slack", None), "transport", "") == SLACK_TRANSPORT_RELAY


def _bot_label(cfg: Any, bot: str) -> str:
    """The name the Bots page shows for Bot *bot*: its display name, else its name."""
    agent = (getattr(cfg, "agents", None) or {}).get(bot)
    return str(getattr(agent, "display_name", "") or bot)


def _payload(cfg: KiroCrewConfig, slug: str, bot: str) -> dict[str, Any]:
    from kiro_crew.channel_host.boot import (
        STATE_DIRNAME,
        config_applied,
        config_denied,
        config_held,
        config_held_by,
        config_shared,
        host_running,
        server_listening,
    )
    from kiro_crew.channel_host.proof_channel import proves_live
    from kiro_crew.config.paths import data_home
    from kiro_crew.dashboard.slack_shared_access import bot_sender_views

    servers = getattr(getattr(cfg, "channel_servers", None), "servers", {}) or {}
    connections = bot_channels.connections_for(
        servers,
        bot,
        slug,
        data_home() / STATE_DIRNAME,
        config_applied(),
        config_denied(),
        config_shared(),
        server_listening,
        config_held(),
        config_held_by(),
        relay=_slack_relay(cfg),
        saved_on=getattr(getattr(cfg, "channel_servers", None), "slack_listen_rules", False)
        is True,
    )
    for row in connections:
        if row["channel_type"] == "slack":
            row["senders"] = bot_sender_views(row["allow_senders"], row.get("owner_id") or "")
        if row.get("held_by"):
            row["held_by"] = _bot_label(cfg, row["held_by"])

    return {
        "preview": any(_preview_on(cfg, kind) for kind in bot_channels.CHANNEL_TYPES),
        # Whether a host runs: a save and a connection restart apply at once then.
        # Without one only a restart of Kiro Crew starts a connection.
        "live": host_running(),
        "proves_live": proves_live(),
        # Only the chat apps whose own preview is on.
        "channel_types": sorted(k for k in bot_channels.CHANNEL_TYPES if _preview_on(cfg, k)),
        "connections": connections,
        # "relay" or "socket": the Slack form asks for tokens only over Socket Mode.
        "slack_transport": "relay" if _slack_relay(cfg) else "socket",
        # What the owner field offers on a button: the built-in Slack's saved
        # owner id, when there is one. The route is the owner's only.
        "saved_owner_id": _saved_owner_id(cfg),
        # The harness this Bot chats on when it cannot mount a connection's tools
        # ("" when it can): a new connection is then refused (:func:`_no_tools_refusal`).
        "no_tools_harness": (no_tools := _no_tools_harness(cfg, bot)),
        # The harnesses it could switch to that can (only when it cannot).
        "reply_harnesses": _reply_harnesses(cfg) if no_tools else [],
    }


def _reply_harnesses(cfg: KiroCrewConfig) -> list[str]:
    from kiro_crew.channel_host.bot_grant import reply_harness_labels

    try:
        return reply_harness_labels(cfg)
    except Exception:  # noqa: BLE001 - the row then names no harness
        logger.warning("bot channels: harness list unreadable", exc_info=True)
        return []


def _no_tools_harness(cfg: KiroCrewConfig, bot: str) -> str:
    """The readable name of the harness *bot* chats on when it mounts no channel
    tools, else "". Blocking; an unreadable harness refuses nothing here."""
    from kiro_crew.channel_host.bot_grant import chat_harness_without_tools
    from kiro_crew.crewmate_harness import harness_label

    try:
        stored = chat_harness_without_tools(cfg, bot)
    except Exception:  # noqa: BLE001 - the chat's own start reports an unreadable harness
        logger.warning("bot channels: harness of %s unreadable", bot, exc_info=True)
        return ""
    return harness_label(stored) if stored else ""


def _no_tools_refusal(cfg: KiroCrewConfig, bot: str) -> web.Response | None:
    """A refusal when *bot*'s chat could hear a connection and never answer it. Blocking."""
    harness = _no_tools_harness(cfg, bot)
    if not harness:
        return None
    return web.json_response(
        {
            "error": f"this Bot chats on {harness}, which cannot use a connection's tools, "
            "so it could read messages and never reply; pick another harness in its "
            "settings first",
            "code": "harness_without_channel_tools",
            "harness": harness,
        },
        status=409,
    )


def _saved_owner_id(cfg: KiroCrewConfig) -> str:
    """The saved ``KIROCREW_OWNER_ID`` when it is a Slack member id, else "". Blocking."""
    from kiro_crew.config.loader import CRED_OWNER_ID
    from kiro_crew.config.sections_slack import is_slack_user_id

    try:
        # propagate=False: a dashboard read must not re-seed os.environ.
        value = cfg.load_credentials(propagate=False).get(CRED_OWNER_ID, "")
    except Exception:  # noqa: BLE001 - a prefill that fails leaves the field empty
        logger.debug("bot channels: could not read the saved owner id", exc_info=True)
        return ""
    value = str(value or "").strip()
    return value if is_slack_user_id(value) else ""


async def api_bot_channels_get(request: web.Request) -> web.Response:
    """GET /api/members/{slug}/channels?member=<name> — the Bot's connections."""
    denied = await _gate(request, "members.channels.read", write=False)
    if denied is not None:
        return denied
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    slug = request.match_info["slug"]
    bot, refused = _resolve_bot(cfg, slug, request.query.get("member", ""))
    if refused is not None:
        return refused
    return web.json_response(await asyncio.to_thread(_payload, cfg, slug, bot))


def _seen_entry(value: object) -> str:
    """The entry name a request says it was read from, "" when it names none."""
    return value if isinstance(value, str) and valid_name(value) else ""


def _mutate_entry(
    kind: str,
    slug: str,
    build: Callable[[object], dict[str, Any]] | None,
    cfg: KiroCrewConfig,
    *,
    creating: bool,
    wecom_bot_id: str = "",
    seen: str = "",
):
    """The ``update_config_locked`` mutation that sets (*build*) or drops Bot *slug*'s
    *kind* entry, found under the lock (``bot_channels.own_entry``). A typed WeCom
    Bot ID names the entry (``bot_channels.entry_name``): another one replaces the old
    entry with a new one, which starts from its own state.

    *build* gets the entry being edited (``None`` on a create) and returns the new
    one, so a kept token's reference is read under the config lock. Refuses
    (``ChannelRequestError``) to touch an entry the Bots page did not write, and a
    create over an existing entry of that name, and (*wecom_bot_id*) a WeCom Bot ID
    another entry signs in as, against the entries as they are under the lock.
    """

    def mutate(data: dict) -> dict:
        section = data.get("channel_servers")
        if not isinstance(section, dict):
            section = {}
        servers = section.get("servers")
        if not isinstance(servers, dict):
            servers = {}
        old = bot_channels.own_entry(servers, kind, slug)
        if not creating and (not seen or seen != old):
            # An edit or remove names the connection it was read from: one another save
            # replaced since (a new Bot ID), or a request naming none, is never applied
            # to the one there now.
            raise bot_channels.ChannelRequestError(
                "not_found", "this connection changed since it was opened; reload the page"
            )
        server = (
            bot_channels.entry_name(kind, slug, wecom_bot_id)
            if wecom_bot_id
            else old or bot_channels.server_name(kind, slug)
        )
        # Only this Bot's own entry (found by its grant) is edited or removed: any other
        # entry under the name this save writes, hand-written or another Bot's, is
        # refused, never taken over.
        occupant = servers.get(server) if server != old else None
        if occupant is not None:
            managed = isinstance(occupant, dict)
            if not managed or occupant.get("managed_by") != bot_channels.MANAGED_BY:
                raise bot_channels.ChannelRequestError(
                    "not_managed", "this connection was written by hand; edit it in config.json"
                )
            raise bot_channels.ChannelRequestError(
                "exists", "another connection already has this name"
            )
        current = servers.get(old) if old else None
        if build is None:
            if current is None:
                raise bot_channels.ChannelRequestError("not_found", "no such connection")
            servers.pop(old)
        else:
            if creating != (current is None):
                raise bot_channels.ChannelRequestError(
                    "exists" if creating else "not_found",
                    "this Bot already has this connection" if creating else "no such connection",
                )
            if old and old != server:
                servers.pop(old)
            servers[server] = build(current)
            if wecom_bot_id:
                from kiro_crew.channel_host.app_previews import SAME_BOT_TWICE, wecom_bot_user

                if holder := wecom_bot_user(servers, wecom_bot_id, server):
                    # One WeCom bot id, one Bot: the refusal names the Bot that has it.
                    other = bot_channels.grant_bot(servers.get(holder))
                    raise bot_channels.ChannelRequestError(
                        SAME_BOT_TWICE,
                        "another Bot's WeCom connection uses this Bot ID",
                        # A hand-written entry that names no Bot is named by its entry.
                        {"refused_bot": _bot_label(cfg, other) if other else holder},
                    )
            # Asked under the config lock, against the other Bots' entries as they
            # are now. The host asks again at its start: this is only the early word.
            from kiro_crew.channel_host.boot import config_applied, config_shared

            bot_channels.refuse_shared_claims(
                servers, server, config_shared().get(server), config_applied(), cfg
            )
        section["servers"] = servers
        data["channel_servers"] = section
        return data

    return mutate


async def _drop_unpublished(vault: Any, names: set[str]) -> None:
    """Delete the names this save stored before its write was refused or failed.

    Each is new to this save (its own ``rev``), so no entry, running server or
    other save references it. One that fails stays, unreferenced, and is logged.
    """
    for name in sorted(names):
        try:
            await vault.delete(name)
        except OSError:
            logger.warning("bot channels: could not drop vault item %s", name)


async def _write_config(mutate) -> web.Response | None:
    from kiro_crew.config.loader import ConfigReadError, ConfigWriteRefused, update_config_locked
    from kiro_crew.dashboard.chat_utils import run_config_write

    try:
        await run_config_write(update_config_locked, mutate=mutate)
    except bot_channels.ChannelRequestError as exc:
        if exc.detail:
            # A clash on a shared connection: the dialog names the Bot and channel.
            return web.json_response(
                {
                    "error": str(exc),
                    "code": exc.code,
                    "refused_bot": exc.detail.get("refused_bot", ""),
                    "refused_conversation": exc.detail.get("refused_conversation", ""),
                },
                status=409,
            )
        return _refuse(exc.code, str(exc), 409)
    except ConfigWriteRefused as exc:
        # Nothing was written (a change made outside Kiro Crew awaits review, say);
        # the caller then drops the tokens this save stored.
        return _refuse(exc.code, str(exc), 409)
    except ConfigReadError:
        return _refuse("config_corrupt", "config.json could not be read", 500)
    except OSError:
        logger.warning("bot channels: config write failed", exc_info=True)
        return _refuse("config_write_failed", "config.json could not be written", 500)
    return None


async def api_bot_channel_put(request: web.Request) -> web.Response:
    """PUT /api/members/{slug}/channels/{kind} — add or edit one connection.

    Body ``{"member", "create": bool, "tokens": {<id>: <value>},
    "allow_senders": [<user id>, ...], "add_senders": [<user id>, ...],
    "add_conversations": [<id>, ...], "remove_conversations": [<id>, ...],
    "owner_id": <member id or "">}``; ``allow_senders`` left out on an edit keeps the
    stored list, and ``add_senders`` are appended to it under the config lock, as the
    conversation edits are. While the ``bot_channels_tab`` Feature Preview is on, the
    sender list may be empty (:data:`CHANNELS_TAB_PREVIEW`). With
    ``slack.transport: relay`` a Slack save needs no token and at least one channel
    id (:func:`kiro_crew.bot_channels.parse_request`). The typed tokens go to the vault under
    this save's own names first, then the entry to ``config.json`` with
    ``secret://`` references; an edit that leaves a token out keeps the stored one.
    A refused or failed write drops this save's names. A written one deletes no
    token: the one it replaces stays in the vault (Settings > Secrets lists it),
    since a server the host has not replaced yet resolves the reference it runs on
    at every respawn, and a hand-written entry may reference it too. The written
    entry is then applied to the running host (:func:`_apply`).
    shortcut: a replaced token is left for the owner to delete; upgrade to a
    cleanup serialized with every config and vault writer once one exists.
    """
    import secrets as secrets_mod

    from kiro_crew.config.paths import data_home
    from kiro_crew.secrets import SecretVault, items

    denied = await _gate(request, "members.channels.write", write=True)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except ValueError:
        return _refuse("invalid_json", "invalid JSON body")
    if not isinstance(body, dict):
        return _refuse("invalid_json", "invalid JSON body")
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    slug = request.match_info["slug"]
    bot, refused = _resolve_bot(cfg, slug, body.get("member", ""))
    if refused is not None:
        return refused
    if not _preview_on(cfg, request.match_info["kind"]):
        return _refuse(
            "preview_off",
            "turn on MCP events and this chat app's preview in Feature previews first",
            409,
        )
    creating = body.get("create") is True
    # A new connection only: an existing one stays editable (a token rotated, the
    # senders narrowed) and removable while its Bot is on such a harness.
    refused = await asyncio.to_thread(_no_tools_refusal, cfg, bot) if creating else None
    if refused is not None:
        return refused
    kind = request.match_info["kind"]
    # Over the relay a Slack entry takes no token (fresh below is then empty) and
    # must list a channel; the transport is read once, for the parse and the build.
    relay = kind == "slack" and _slack_relay(cfg)
    from kiro_crew.edition_locks import preview_on

    nobody_ok = preview_on(CHANNELS_TAB_PREVIEW, cfg)
    try:
        parsed = bot_channels.parse_request(
            kind, body, creating=creating, relay=relay, senders_optional=nobody_ok
        )
        # Vault names stay on the Bot's base name: the entry's own name is found under
        # the config lock, and a new Bot ID gives it another.
        server = bot_channels.server_name(kind, slug)
    except bot_channels.ChannelRequestError as exc:
        return _refuse(exc.code, str(exc))
    # Asked under the config lock (``_mutate_entry``); the tokens stored for it are
    # dropped again when it is refused.
    typed_wecom_bot_id = str(parsed["tokens"].get("bot_id") or "") if kind == "wecom" else ""
    ct = bot_channels.channel_type(kind)
    rev = secrets_mod.token_hex(6)
    now = time.time()
    fresh = {
        field.id: bot_channels.vault_name(server, field, rev)
        for field in ct.secrets
        if field.id in parsed["tokens"]
    }
    vault = SecretVault(data_home())
    # The vault first: an entry is never published naming a token not stored yet.
    # These names are new to this save, so storing them changes no running entry.
    try:
        for field_id, name in fresh.items():
            await vault.set_item_with_revision(
                name, items.ITEM_TYPE_SECRET, {items.FIELD_VALUE: parsed["tokens"][field_id]}
            )
    except (OSError, items.ItemError):
        logger.warning("bot channels: vault write failed for %s", server)
        await _drop_unpublished(vault, set(fresh.values()))
        return _refuse("vault_write_failed", "the token could not be saved", 500)

    def build(current: object) -> dict[str, Any]:
        return bot_channels.build_entry(
            kind,
            slug,
            bot,
            parsed,
            now=now,
            rev=rev,
            current=current,
            relay=relay,
            senders_optional=nobody_ok,
        )

    failed = await _write_config(
        _mutate_entry(
            kind,
            slug,
            build,
            cfg,
            creating=creating,
            wecom_bot_id=typed_wecom_bot_id,
            seen=_seen_entry(body.get("entry")),
        )
    )
    if failed is not None:
        await _drop_unpublished(vault, set(fresh.values()))
        return failed
    logger.info("bot channels: %s %s for Bot slug %s", "added" if creating else "saved", kind, slug)
    if await _apply() is False:
        return _refuse(*_NOT_APPLIED)
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    return web.json_response(await asyncio.to_thread(_payload, cfg, slug, bot))


async def api_bot_channel_delete(request: web.Request) -> web.Response:
    """DELETE /api/members/{slug}/channels/{kind}?member=<name> — remove one connection.

    Drops the entry. Its tokens stay in the vault, as an edit's do (see
    :func:`api_bot_channel_put`). Its running server is stopped at once.
    """
    denied = await _gate(request, "members.channels.write", write=True)
    if denied is not None:
        return denied
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    slug = request.match_info["slug"]
    bot, refused = _resolve_bot(cfg, slug, request.query.get("member", ""))
    if refused is not None:
        return refused
    kind = request.match_info["kind"]
    try:
        bot_channels.channel_type(kind)
        bot_channels.server_name(kind, slug)  # a Bot name too long for any entry
    except bot_channels.ChannelRequestError as exc:
        return _refuse(exc.code, str(exc))
    failed = await _write_config(
        _mutate_entry(
            kind, slug, None, cfg, creating=False, seen=_seen_entry(request.query.get("entry"))
        )
    )
    if failed is not None:
        return failed
    logger.info("bot channels: removed %s for Bot slug %s", kind, slug)
    if await _apply() is False:
        return _refuse(*_NOT_APPLIED)
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    return web.json_response(await asyncio.to_thread(_payload, cfg, slug, bot))


#: The answer to a save or a remove whose write landed and whose apply failed, so a
#: removed connection whose server still runs is never reported as gone.
_NOT_APPLIED = (
    "not_applied",
    "saved, but the running connection did not take the change; restart Kiro Crew to apply it",
    500,
)


async def _apply(restart: tuple[str, ...] = ()) -> bool | None:
    """Have the running host run the saved entries now: True when it did, ``None``
    when no host runs, False when it failed.

    The write a save follows with this is already on disk, so a failure is logged
    and the save or remove answers :data:`_NOT_APPLIED`.
    """
    from kiro_crew.channel_host.boot import apply_config

    try:
        return None if await apply_config(restart) is None else True
    except Exception:  # noqa: BLE001 - the saved entry stands; the read says it waits
        logger.warning("bot channels: the saved entries were not applied", exc_info=True)
        return False


async def api_bot_channel_restart(request: web.Request) -> web.Response:
    """POST /api/members/{slug}/channels/restart — restart one connection's server.

    Body ``{"member", "server"}``: *server* is one of the Bot's connections, as the
    read lists it. Its server restarts from the saved entry, and every Bot the
    entry serves is restarted with it; no other server is. Gated as a save is: a
    restart drops the connection for a moment, so only the owner, on this machine.
    """
    denied = await _gate(request, "members.channels.write", write=True)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except ValueError:
        return _refuse("invalid_json", "invalid JSON body")
    if not isinstance(body, dict):
        return _refuse("invalid_json", "invalid JSON body")
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    slug = request.match_info["slug"]
    bot, refused = _resolve_bot(cfg, slug, body.get("member", ""))
    if refused is not None:
        return refused
    server = body.get("server")
    rows = (await asyncio.to_thread(_payload, cfg, slug, bot))["connections"]
    # A row the policy denied at the host's last read is still asked: the apply
    # reads the policy again, and the answer below is from that read.
    row = next((row for row in rows if row["server"] == server and row["valid"]), None)
    if row is None:
        return _refuse("not_found", "no such connection", 404)
    assert isinstance(server, str)
    entry = row["entry"]
    applied = await _apply((entry,))
    if applied is None:
        return _refuse(
            "host_not_running", "restart Kiro Crew once to start its channel connections", 409
        )
    if not applied:
        return _refuse("restart_failed", "the connection could not be restarted", 500)
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    payload = await asyncio.to_thread(_payload, cfg, slug, bot)
    row = next((row for row in payload["connections"] if row["entry"] == entry), None)
    if row is None:
        # Removed meanwhile (another tab's remove won): nothing restarted.
        return _refuse("not_found", "the connection was removed", 404)
    if row["denied"]:
        return _refuse("denied", "the channels policy turns this connection off", 409)
    if row.get("refused"):
        return _refuse(row["refused"], "the shared connection could not be started", 409)
    if row.get("held"):
        # Held back (another entry has its bot, or its preview is off): nothing started.
        return _refuse(row["held"], "the host holds this connection back", 409)
    if row["restart_needed"]:
        # The host says it does not listen, or the Bot has no key file (written
        # when it listens): the server did not come back, on a refused token, say.
        # A key file an earlier start left does not make it read as back.
        logger.warning("bot channels: %s did not come back for Bot slug %s", server, slug)
        return _refuse("not_listening", "the connection did not come back; check its tokens", 502)
    logger.info("bot channels: restarted %s for Bot slug %s", server, slug)
    return web.json_response(payload)


def register(app: web.Application) -> None:
    app.router.add_get("/api/members/{slug}/channels", api_bot_channels_get)
    app.router.add_post("/api/members/{slug}/channels/restart", api_bot_channel_restart)
    app.router.add_put("/api/members/{slug}/channels/{kind}", api_bot_channel_put)
    app.router.add_delete("/api/members/{slug}/channels/{kind}", api_bot_channel_delete)
