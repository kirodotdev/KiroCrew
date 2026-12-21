"""``/v1/crew/bot-messaging/*``: the Bot page's bot messaging, and an installed app's.

Each route acts for the machine owner, bot messaging's one person (``owner``), or
for an installed app in the channels made for it (below), and forwards to a UI-key
tool of the running bot messaging server (``channel_host.bot_messaging``): the
gateway holds that key, no browser does. The answers are the page adapter's shapes
(``website/.../botMessaging/botMessagingApi.ts``):

=====================================  ======================================
``GET  users``                         ``{me, users: {id: {name, kind}}}``
``GET  conversations``                 ``[Conversation]``
``GET  conversations/{id}/messages``   ``[Msg]``, oldest first; each message
                                       says whether the owner has read it
``POST conversations/{id}/messages``   ``{text}`` -> ``Msg``
``POST conversations/{id}/external-messages``  an app only: ``{text, sender_name,
                                       origin}`` -> ``Msg``, 201; 200 for an
                                       origin posted already
``POST conversations/{id}/read``       204
``PUT/DELETE .../messages/{msg}/reactions/{name}``  204
``POST channels``                      ``{name, members, private}`` -> ``Conversation``
``PUT/DELETE .../members/{who}``       204
``PUT  .../bots/{bot}/listen``         ``{mode}`` -> 204
``GET  status``                        ``BotMessagingStatus``
=====================================  ======================================

While the ``bot_messaging`` Feature Preview is off, every route answers 404
``not_found`` to every caller. On, a caller with no app credential passes the owner
gate (``owner_route``), and then the machine owner alone passes
(``is_host_owner_dashboard_request``): a Shared Crew teammate gets 403 ``owner_only``, so
nobody else posts or reads as the owner. A Bot added to or removed from a channel changes which
Bots hold the chat's tools (``BotMessaging.refresh_members``).

An installed app whose grant holds ``bots:chat`` is served the routes of
``APP_ROUTES`` and no other, inside the scope ``crew_api_bot_messaging_app`` holds:
the channels made for it whose members are only the owner and the Bots ticked for
it. It lists and reads only those, makes them with those Bots alone, and posts in
them as ``app:<name>``, never as the owner, so no post of its own gets the owner's
lead and every Bot reads it as untrusted. ``external-messages`` is its relay of a
message from outside this crew: stored with ``sender_kind: external``, the sender's
name and an ``origin``, the Bot's event carries all three, and a repeated ``origin``
posts once. A message row the app reads names its ``origin``, so a bridge that
forwards only the rows with none never sends a relayed message back.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard.crew_api_bot_messaging_app import (
    APP_KEY,
    App,
    AppRefused,
    channel_id,
    in_scope,
    resolve,
)
from kiro_crew.dashboard.crew_api_bot_messaging_routes import (
    APP_ROUTES,
    CHANNELS_PATH,
    CONVERSATIONS_PATH,
    EXTERNAL_PATH,
    LISTEN_PATH,
    MEMBER_PATH,
    MESSAGES_PATH,
    REACTION_PATH,
    READ_PATH,
    STATUS_PATH,
    USERS_PATH,
)
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

logger = logging.getLogger(__name__)

#: ``(method, path) -> audit operation``. The path set is what
#: ``crew_api_auth.OWNER_ONLY_PUBLIC_ROUTES`` lists for this module; an app is served
#: only the ``APP_ROUTES`` of them.
OPERATIONS: Final = {
    ("GET", USERS_PATH): "crew_api.bot_messaging.users.list",
    ("GET", CONVERSATIONS_PATH): "crew_api.bot_messaging.conversations.list",
    ("GET", MESSAGES_PATH): "crew_api.bot_messaging.messages.list",
    ("POST", MESSAGES_PATH): "crew_api.bot_messaging.messages.create",
    ("POST", EXTERNAL_PATH): "crew_api.bot_messaging.external_messages.create",
    ("POST", READ_PATH): "crew_api.bot_messaging.read.mark",
    ("PUT", REACTION_PATH): "crew_api.bot_messaging.reactions.add",
    ("DELETE", REACTION_PATH): "crew_api.bot_messaging.reactions.remove",
    ("POST", CHANNELS_PATH): "crew_api.bot_messaging.channels.create",
    ("PUT", MEMBER_PATH): "crew_api.bot_messaging.members.add",
    ("DELETE", MEMBER_PATH): "crew_api.bot_messaging.members.remove",
    ("PUT", LISTEN_PATH): "crew_api.bot_messaging.listen.set",
    ("GET", STATUS_PATH): "crew_api.bot_messaging.status.read",
}

_CHANNEL_NAME_JUNK = re.compile(r"[^a-z0-9_-]+")
LISTEN_MODES = frozenset({"all", "mentions"})
#: The server's ``common.MAX_ORIGIN`` and ``MAX_SENDER_NAME``.
ORIGIN_MAX = 200
SENDER_NAME_MAX = 80


class _Refused(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code = status, code


def _chat() -> Any:
    from kiro_crew.channel_host import bot_messaging

    chat = bot_messaging.running()
    if chat is None:
        raise _Refused(503, "instance_unavailable", bot_messaging.not_running_message())
    if not chat.running():
        # A start that failed (the child exited before it listened) says so, as
        # the status route does; only a start still under way reads as starting.
        message = chat.install.error or chat.start_error() or "bot messaging is starting"
        raise _Refused(503, "instance_unavailable", message)
    return chat


async def _call(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    from kiro_crew.channel_host.mcp_http import ChannelServerError, ChannelServerUnreachable

    chat = _chat()
    try:
        return dict(await chat.call(tool, args))
    except ChannelServerUnreachable as exc:
        # No answer (a restart broke the request): unavailable, never a refusal
        # of what was asked.
        raise _Refused(503, "instance_unavailable", str(exc)) from None
    except ChannelServerError as exc:
        text = str(exc)
        if text.startswith("no ") or "is not a member" in text:
            raise _Refused(404, "not_found", text) from None
        if text.endswith("exists"):
            raise _Refused(409, "name_taken", text) from None
        raise _Refused(400, "invalid_request", text) from None
    except OSError as exc:
        raise _Refused(503, "instance_unavailable", str(exc)) from None


async def _body(request: web.Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        raise _Refused(400, "invalid_request", "the body must be a JSON object") from None
    if not isinstance(body, dict):
        raise _Refused(400, "invalid_request", "the body must be a JSON object")
    return body


def _owner() -> str:
    from kiro_crew.channel_host import bot_messaging

    return bot_messaging.OWNER


def _ms(ts: Any) -> int:
    return int(float(ts or 0) * 1000)


def _int_id(value: str) -> int:
    return int(value) if value.isascii() and value.isdigit() else 0


def conversation(row: dict[str, Any]) -> dict[str, Any]:
    """A server channel row as the page's ``Conversation``."""
    return {
        "id": row["id"],
        "kind": "channel",
        "name": row["id"],
        "topic": row.get("title") or "",
        "private": bool(row.get("private")),
        "members": [m["id"] for m in row["members"]],
        "unread": int(row.get("unread") or 0),
        "listen": dict(row.get("listen") or {}),
    }


def message(row: dict[str, Any]) -> dict[str, Any]:
    """A server timeline row as the page's ``Msg``.

    A system row carries what happened as data (``event``: its type, who did it,
    to whom), with no text: the page words it in the reader's language. Every
    text gets the scrub the built-in channels give a Bot's post, the owner's too: a
    Bot can write to the chat with its own key past the facade's scrub, and the
    sender name a row carries proves nothing.

    A message row read for a person (``list_messages`` with ``person``) carries
    ``unread``: whether it is another member's message past that person's read
    mark, as of the read that returned the row. The page takes its unread rows
    from it, so they and the rows it shows come from one read.
    """
    from kiro_crew.security.exfil import redact_exfiltration_urls_then_credentials

    text = redact_exfiltration_urls_then_credentials(str(row.get("text") or ""))
    out: dict[str, Any] = {
        "id": _int_id(str(row["message_id"])),
        "by": row["user"],
        "ts": _ms(row["ts"]),
        "text": text,
        "reacts": {r["name"]: list(r["users"]) for r in row.get("reactions") or []},
    }
    if "unread" in row:
        out["unread"] = bool(row["unread"])
    # An app's post says so; one it relayed from outside, who sent it and from where.
    for key, field in (("sender_kind", "senderKind"), ("sender_name", "senderName")):
        if row.get(key):
            out[field] = str(row[key])
    if row.get("origin"):
        out["origin"] = str(row["origin"])
    if row.get("system"):
        # The Crew API's own writes are the owner's.
        by = _owner() if row["user"] == "crew-api" else row["user"]
        out.update(
            by="system",
            system=True,
            text="",
            event={"type": row.get("event", ""), "member": row.get("member", ""), "by": by},
        )
    return out


def _users_now() -> tuple[str, dict[str, dict[str, str]]]:
    """``(me, users)``: the owner, then every Bot the chat can hold. Blocking."""
    from kiro_crew.agent_files import member_label
    from kiro_crew.channel_host import bot_messaging
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.shared_crew.owner import owner_name, owner_named_by_machine

    cfg = KiroCrewConfig.load()
    # A host name (an EC2 private DNS name) is no person's name: the name is left
    # empty, and the page shows its own translated "You" for it.
    me = "" if owner_named_by_machine() else owner_name()
    users = {_owner(): {"name": me or "", "kind": "person"}}
    for slug, name in bot_messaging.bots_of(cfg).items():
        users[slug] = {"name": member_label(name, cfg.agents[name]), "kind": "bot"}
    return _owner(), users


def _app(request: web.Request) -> App | None:
    """The installed app this request is for, or None for the owner."""
    app = request.get(APP_KEY)
    return app if isinstance(app, App) else None


async def _app_channel(channel: str, app: App) -> dict[str, Any]:
    """*app*'s own channel *channel*, or 404 as for one that does not exist."""
    rows = (await _call("list_channels", {}))["channels"]
    row = next((r for r in rows if r["id"] == channel), None)
    if row is None or not in_scope(row, app, _owner()):
        raise _Refused(404, "not_found", f"no channel {channel}")
    return row


async def _users(request: web.Request) -> web.Response:
    me, users = await asyncio.to_thread(_users_now)
    app = _app(request)
    if app is not None:
        # The owner and the Bots ticked for it, and the app itself: no other Bot.
        users = {k: v for k, v in users.items() if k == _owner() or k in app.bots}
        users[app.sender] = {"name": app.name, "kind": "app"}
        me = app.sender
    return web.json_response({"me": me, "users": users})


async def _conversations(request: web.Request) -> web.Response:
    app = _app(request)
    if app is not None:
        rows = (await _call("list_channels", {}))["channels"]
        mine = [r for r in rows if in_scope(r, app, _owner())]
        return web.json_response([conversation(r) for r in mine])
    rows = (await _call("list_channels", {"person": _owner()}))["channels"]
    return web.json_response([conversation(r) for r in rows])


#: Rows one read of a channel's timeline returns; a full page means older ones may
#: be left, read with ``?before=`` the oldest row's id.
TIMELINE_PAGE = 200


async def _messages(request: web.Request) -> web.Response:
    channel = request.match_info["conversation_id"]
    # person: each message row says whether the owner has read it, from the same
    # read as the rows (the channel list's count is an earlier read).
    args: dict[str, Any] = {"conversation": channel, "limit": TIMELINE_PAGE, "person": _owner()}
    app = _app(request)
    if app is not None:
        # The server asks the app's scope in the same read as the rows.
        del args["person"]  # an app is no person: no read mark
        args.update(app.scope(_owner()))
    before = request.query.get("before")
    if before is not None:
        # As through (_read): ASCII digits, at most 18 (an SQLite integer), above 0.
        if not (before.isascii() and before.isdigit()) or len(before) > 18 or int(before) < 1:
            raise _Refused(400, "invalid_request", "before must be a message id")
        args["before"] = int(before)
    rows = (await _call("list_messages", args))["messages"]
    return web.json_response([message(r) for r in rows])


def _text(value: Any, field: str, limit: int | None = None) -> str:
    """*value* as a non-empty string a UTF-8 write takes, else 400 naming *field*."""
    if not isinstance(value, str) or not value.strip():
        raise _Refused(400, "invalid_request", f"{field} must be a non-empty string")
    try:
        # JSON keeps a lone surrogate (half an emoji a client cut), which no
        # UTF-8 write takes: refused here, before anything is announced or posted.
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise _Refused(400, "invalid_request", f"{field} must be valid Unicode") from None
    if limit is not None and len(value) > limit:
        raise _Refused(400, "invalid_request", f"{field} is at most {limit} characters")
    return value


async def _post_as_app(app: App, channel: str, args: dict[str, Any]) -> web.Response:
    # The server asks the app's scope in the post's own transaction.
    posted = await _call("post_as_app", {"conversation": channel, **args, **app.scope(_owner())})
    row = posted.get("message")
    if not isinstance(row, dict):
        raise _Refused(503, "instance_unavailable", "the message was posted but not read back")
    if posted.get("duplicate"):
        return web.json_response(message(row))  # the first post of this origin
    return web.json_response(message(row), status=201)


async def _post_external(request: web.Request) -> web.Response:
    app = _app(request)
    if app is None:
        # APP_ONLY_ROUTES: someone else's words, relayed by an app; the owner's own
        # words go to messages.
        raise _Refused(403, "app_only", "Only an installed app relays outside messages.")
    body = await _body(request)
    text = _text(body.get("text"), "text")
    name = _text(body.get("sender_name"), "sender_name", SENDER_NAME_MAX).strip()
    origin = _text(body.get("origin"), "origin", ORIGIN_MAX)
    if not origin.isprintable():
        raise _Refused(400, "invalid_request", "origin must hold no control characters")
    args = {"text": text, "sender_name": name, "origin": origin}
    return await _post_as_app(app, request.match_info["conversation_id"], args)


async def _post_message(request: web.Request) -> web.Response:
    channel = request.match_info["conversation_id"]
    text = _text((await _body(request)).get("text"), "text")
    app = _app(request)
    if app is not None:
        # As the app, never the owner: no announcement, so no owner lead.
        return await _post_as_app(app, channel, {"text": text})
    chat = _chat()
    # Announced first: the event can reach a Bot before this call returns. The
    # announcement ends with the call, bound to the message id it posted.
    token = chat.expect_owner_post(channel, text)
    posted: dict[str, Any] = {}
    try:
        posted = await _call(
            "post_as_person", {"person": _owner(), "conversation": channel, "text": text}
        )
    finally:
        chat.finish_owner_post(channel, text, token, str(posted.get("message_id") or ""))
    # The post's own answer carries the committed message: no second call, so a
    # restart after the post cannot make a sent message read as unsent.
    row = posted.get("message")
    if not isinstance(row, dict):
        raise _Refused(503, "instance_unavailable", "the message was posted but not read back")
    return web.json_response(message(row), status=201)


async def _read(request: web.Request) -> web.Response:
    raw = request.query.get("through", "")
    # isascii: str.isdigit() also takes digits int() refuses, such as "²".
    if raw and (not (raw.isascii() and raw.isdigit()) or len(raw) > 18 or int(raw) < 1):
        raise _Refused(400, "invalid_request", "through must be a message id")
    args: dict[str, Any] = {
        "person": _owner(),
        "conversation": request.match_info["conversation_id"],
    }
    if raw:
        args["through"] = int(raw)
    await _call("mark_read", args)
    return web.Response(status=204)


def _react(remove: bool) -> Callable[[web.Request], Awaitable[web.Response]]:
    async def handler(request: web.Request) -> web.Response:
        await _call(
            "react_as_person",
            {
                "person": _owner(),
                "conversation": request.match_info["conversation_id"],
                "message_id": request.match_info["message_id"],
                "emoji": request.match_info["name"],
                "remove": remove,
            },
        )
        return web.Response(status=204)

    return handler


async def _resolve(who: list[str], app: App | None = None) -> dict[str, str]:
    """``{id: kind}`` for each of *who*, each Bot made ready on the server; 404 for one unknown.

    Asked before anything is written, so a stale id changes nothing. For *app*, a
    Bot not ticked for it is unknown too.
    """
    chat = _chat()
    _me, users = await asyncio.to_thread(_users_now)
    if app is not None:
        users = {k: v for k, v in users.items() if k == _owner() or k in app.bots}
    missing = [w for w in who if w not in users]
    if missing:
        raise _Refused(404, "not_found", f"no person or Bot {missing[0]!r}")
    kinds = {w: str(users[w]["kind"]) for w in who}
    bots = [w for w in who if kinds[w] == "bot"]
    if bots:
        from kiro_crew.channel_host import bot_messaging
        from kiro_crew.config.loader import KiroCrewConfig

        names = await asyncio.to_thread(lambda: bot_messaging.bots_of(KiroCrewConfig.load()))
        for bot in bots:
            if bot not in names:
                # Deleted between the two config reads: gone, as for an unknown id.
                raise _Refused(404, "not_found", f"no person or Bot {bot!r}")
            try:
                await chat.ensure_bot(bot, names[bot])  # a Bot made since the chat started
            except OSError as exc:
                raise _Refused(503, "instance_unavailable", str(exc)) from None
    return kinds


async def _add(channel: str, who: str, app: App | None = None) -> None:
    kind = (await _resolve([who], app))[who]
    args: dict[str, Any] = {"conversation": channel, "member": who, "kind": kind}
    await _call("add_member", {**args, **(app.scope(_owner()) if app else {})})


async def _create_channel(request: web.Request) -> web.Response:
    body = await _body(request)
    name, members, private = body.get("name"), body.get("members", []), body.get("private", False)
    if not isinstance(name, str) or not isinstance(private, bool):
        raise _Refused(400, "invalid_request", "name must be a string")
    if not isinstance(members, list) or not all(isinstance(m, str) for m in members):
        raise _Refused(400, "invalid_request", "members must be a list of ids")
    # An id starts with a letter or digit (the server's own rule), so a leading
    # "_" or "-" goes too: "_review" is "review", never a refusal read as taken.
    channel = _CHANNEL_NAME_JUNK.sub("-", name.lower()).strip("-_")[:80].strip("-_")
    if not channel:
        raise _Refused(400, "invalid_request", "the name holds no letter or digit")
    app = _app(request)
    if app is not None:
        channel = channel_id(app.name, channel)  # the app's own name space
    # Every member is resolved first: a Bot removed since the dialog loaded refuses
    # the request before the channel takes its name.
    kinds = await _resolve(list(dict.fromkeys([_owner(), *members])), app)
    args: dict[str, Any] = {
        "conversation": channel,
        "private": private,
        "members": [{"member": who, "kind": kind} for who, kind in kinds.items()],
    }
    if app is not None:
        # Made for it and by it: the server lets only it post there.
        args.update(title=name.strip()[:200], **app.scope(_owner()))
    # The channel and its roster in one write: all of it, or nothing and the name free.
    made = await _call("create_channel", args)
    # Committed: from here a failure must not read as "not made", or the retry
    # finds the name taken. The answer carries the channel, and a failed refresh
    # of who holds the tools is logged; the next membership call repairs it.
    try:
        await _chat().refresh_members()
    except Exception:  # noqa: BLE001 - the channel stands; the next refresh repairs the tools
        logger.warning(
            "bot messaging: could not refresh members after a new channel", exc_info=True
        )
    row = made.get("channel")
    if not isinstance(row, dict):
        raise _Refused(503, "instance_unavailable", "the channel was made but not read back")
    return web.json_response(conversation(row), status=201)


async def _add_member(request: web.Request) -> web.Response:
    channel, who = request.match_info["conversation_id"], request.match_info["member"]
    app = _app(request)
    row: dict[str, Any] | None
    if app is not None:
        row = await _app_channel(channel, app)
    else:
        rows = (await _call("list_channels", {}))["channels"]
        row = next((r for r in rows if r["id"] == channel), None)
    if row is None:
        raise _Refused(404, "not_found", f"no channel {channel}")
    if who not in [m["id"] for m in row["members"]]:
        await _add(channel, who, app)
    # Every time, so a retry after a failed refresh repairs who holds the tools.
    await _refresh_after_membership("add")
    return web.Response(status=204)


async def _refresh_after_membership(change: str) -> None:
    """Refresh who holds the tools after a committed membership *change*.

    Committed: from here a failure must not read as "not made", as for a new
    channel (``_create_channel``). It is logged; the next membership call repairs it.
    """
    try:
        await _chat().refresh_members()
    except Exception:  # noqa: BLE001 - the change stands; the next refresh repairs the tools
        logger.warning(
            "bot messaging: could not refresh members after a member %s", change, exc_info=True
        )


async def _remove_member(request: web.Request) -> web.Response:
    channel, who = request.match_info["conversation_id"], request.match_info["member"]
    app = _app(request)
    if app is not None:
        await _app_channel(channel, app)
        if who not in app.bots:
            # The owner stays in an app's channel, and no other Bot is the app's to name.
            raise _Refused(404, "not_found", f"no Bot {who!r} of this app")
    args: dict[str, Any] = {"conversation": channel, "member": who}
    try:
        await _call("remove_member", {**args, **(app.scope(_owner()) if app else {})})
    except _Refused as refused:
        # Out already is done; any other refusal (an app's channel out of its scope,
        # asked in the removal's own transaction) is the caller's answer.
        if refused.status != 404 or "is not a member" not in str(refused):
            raise
    # The Bot's tools follow its channels: out of the last one, it holds them no more.
    await _refresh_after_membership("remove")
    return web.Response(status=204)


async def _listen(request: web.Request) -> web.Response:
    mode = (await _body(request)).get("mode")
    if not isinstance(mode, str) or mode not in LISTEN_MODES:
        raise _Refused(400, "invalid_request", "mode must be all or mentions")
    app = _app(request)
    args: dict[str, Any] = {
        "conversation": request.match_info["conversation_id"],
        "bot": request.match_info["bot"],
        "mode": mode,
    }
    await _call("set_listen_mode", {**args, **(app.scope(_owner()) if app else {})})
    return web.Response(status=204)


async def _status(request: web.Request) -> web.Response:
    from kiro_crew.channel_host import bot_messaging

    chat = bot_messaging.running()
    if chat is None:
        raise _Refused(503, "instance_unavailable", bot_messaging.not_running_message())
    out = chat.status()
    seq = 0
    if chat.running():
        try:
            seq = int((await chat.call("chat_status", {}))["last_seq"])
        except Exception as exc:  # noqa: BLE001 - the status still answers, with the error
            out["last_error"] = out["last_error"] or type(exc).__name__
    # The Bot ids are copied here, on the loop: a membership call can add a Bot
    # (ensure_bot) while the thread reads, and a dict changed mid-iteration raises.
    bots = list(chat.bots)
    members: dict[str, list[str]] = await asyncio.to_thread(
        lambda: {b: bot_messaging.channels_of(chat.state_root, b) for b in bots}
    )
    return web.json_response(
        {
            "server": out["server"],
            "connected": out["connected"],
            "seq": seq,
            # The page's "last delivery N ms": queued to taken by the session.
            "lastDeliveryMs": out.get("latency_ms"),
            "lastDeliveryAt": _ms(out["last_delivery"]) if out["last_delivery"] else None,
            "lastError": out["last_error"],
            "bots": {b: chans for b, chans in members.items() if chans},
            "sessions": [
                {
                    **{k: s[k] for k in ("bot", "channel", "session", "pending")},
                    "lastDeliveryMs": s.get("latency_ms"),
                    "lastDeliveryAt": _ms(s["last_delivery"]) if s["last_delivery"] else None,
                    "lastError": s["last_error"],
                }
                for s in out["sessions"]
            ],
        }
    )


def _handler(
    fn: Callable[[web.Request], Awaitable[web.Response]], method: str, path: str
) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
    served = (method, path) in APP_ROUTES

    async def run(request: web.Request) -> web.Response:
        credential = request.get(CREDENTIAL_KEY)
        if credential is not None and served:
            # A verified app credential the route's scope row admitted: the app in
            # its own channels, never as the owner.
            try:
                request[APP_KEY] = await resolve(credential)
            except AppRefused as refused:
                return contract_error(
                    refused.status, refused.code, str(refused), request_id_for(request)
                )
        elif not is_host_owner_dashboard_request(request):
            # The owner gate also admits a Shared Crew teammate; these routes post and
            # read as the machine owner (owner posts lead as the owner's), so they are
            # the machine owner's alone.
            return contract_error(
                403,
                "owner_only",
                "Only the Crew's owner can use bot messaging.",
                request_id_for(request),
            )
        try:
            if fn is not _status:
                _chat()  # off or starting answers 503 before the body is read
            return await fn(request)
        except _Refused as refused:
            return contract_error(
                refused.status, refused.code, str(refused), request_id_for(request)
            )

    gated = owner_route(
        run, OPERATIONS[(method, path)], app_route=(method, path) if served else None
    )

    async def preview_gate(request: web.Request) -> web.StreamResponse:
        # Off, the routes do not exist for anyone: 404 before any gate, as the
        # repo's other preview-gated Crew API route answers (crew_api_github_commands).
        from kiro_crew.channel_host import bot_messaging

        if not await asyncio.to_thread(bot_messaging.preview_on):
            return contract_error(404, "not_found", "not found", request_id_for(request))
        return await gated(request)

    return preview_gate


_TABLE: Final[list[tuple[str, str, Callable[[web.Request], Awaitable[web.Response]]]]] = [
    ("GET", USERS_PATH, _users),
    ("GET", CONVERSATIONS_PATH, _conversations),
    ("GET", MESSAGES_PATH, _messages),
    ("POST", MESSAGES_PATH, _post_message),
    ("POST", EXTERNAL_PATH, _post_external),
    ("POST", READ_PATH, _read),
    ("PUT", REACTION_PATH, _react(False)),
    ("DELETE", REACTION_PATH, _react(True)),
    ("POST", CHANNELS_PATH, _create_channel),
    ("PUT", MEMBER_PATH, _add_member),
    ("DELETE", MEMBER_PATH, _remove_member),
    ("PUT", LISTEN_PATH, _listen),
    ("GET", STATUS_PATH, _status),
]
#: ``(method, path) -> the owner-gated handler``.
HANDLERS: Final = {(m, p): _handler(fn, m, p) for m, p, fn in _TABLE}


def register(app: web.Application) -> None:
    for (method, path), handler in HANDLERS.items():
        if method == "GET":
            app.router.add_get(path, handler)  # and its HEAD
        else:
            app.router.add_route(method, path, handler)
