"""The UI key's tools: what the Crew API's routes for the Bot page call.

The gateway's routes act for the owner, or for an installed app in a channel it
made; these tools trust the ``person`` and the ``app`` they are given, because only
the UI key reaches them. A tool called with ``app`` acts as ``app:<name>``, never as
a person, and only inside the app's scope, asked in the same transaction as the
write (or the same read): a channel made for it (``create_channel`` with ``app``)
whose members are all in ``allowed``, the owner and the Bots the gateway read from
the app's grant. Anything else is answered as no channel at all. The answers are
the store's own shapes; the gateway maps them to the page's.
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from kirocrew_channel_bot_messaging.common import (
    APP_PREFIX,
    HISTORY_MAX,
    HOME_PREFIX,
    KINDS,
    LISTEN_MODES,
    MAX_NAME,
    MAX_ORIGIN,
    MAX_SENDER_NAME,
    MAX_TITLE,
    READ_ONLY,
    Check,
    Writer,
    checked_text,
    home_id,
    is_home,
    valid_app,
    valid_id,
)
from kirocrew_channel_bot_messaging.guard import AUDIENCE, AUDIENCE_UI
from kirocrew_channel_bot_messaging.store import StoreError


class _AlreadyIn(Exception):
    """Raised inside ``add_member``'s write when the member is in already, as asked:
    the write rolls back and the call succeeds."""


class _AlreadyPosted(Exception):
    """Raised inside ``post_as_app``'s write when its origin was posted already: the
    write rolls back and the call answers the message posted then."""

    def __init__(self, seq: int) -> None:
        super().__init__(seq)
        self.seq = seq


def register(mcp: MCPServer[Any], w: Writer) -> None:
    store = w.store
    ui = {AUDIENCE: AUDIENCE_UI}

    def channel_row(c: dict[str, Any], person: str) -> dict[str, Any]:
        members = store.members(c["id"])
        bots = [m["id"] for m in members if m["kind"] == "bot"]
        row = {
            **c,
            "members": members,
            "listen": {b: store.listen_mode(c["id"], b) for b in bots},
        }
        if c.get("home_of"):
            row["names"] = store.member_names(c["id"])
        if person:
            row["unread"] = store.unread(person, c["id"])
        return row

    def actor(label: str, app: str) -> str:
        """Who an event is by: the app it is made for, else the UI key's label."""
        return APP_PREFIX + valid_app(app) if app else label

    def in_scope(conversation: str, app: str, allowed: list[str] | None) -> Check:
        """Raise unless *conversation* is *app*'s: made for it, every member allowed.

        A no-op without *app* (the owner's call). Run inside a write's transaction,
        so a member added in between is seen by the write it would change."""

        def check() -> None:
            if not app:
                return
            made = store.channel(conversation)
            if made is None or made.get("app") != app:
                raise StoreError(f"no channel {conversation}")
            if any(m["id"] not in (allowed or ()) for m in store.members(conversation)):
                raise StoreError(f"no channel {conversation}")

        return check

    def committed(conversation: str, seq: int) -> dict[str, Any] | None:
        """Message *seq* as committed, as list_messages gives a row: ``ts`` is the
        event's time, not the id. The caller then needs no second read that a
        restart could fail after the post went in."""
        msg = store.message(conversation, seq)
        if msg is None:
            return None
        [row] = store.events_after(seq - 1, 1)
        return {**msg, "system": False, "ts": row.ts}

    @mcp.tool(
        meta=ui,
        description="Crew API only: make a channel, with its first members "
        "([{member, kind}]) in the same write; with app, the installed app it is made for, "
        "by it, with members only from allowed.",
    )
    async def create_channel(
        ctx: Context,
        conversation: str,
        title: str = "",
        private: bool = False,
        members: list[dict[str, str]] | None = None,
        app: str = "",
        allowed: list[str] | None = None,
    ) -> dict[str, Any]:
        label = actor(w.caller(ctx, AUDIENCE_UI), app)
        valid_id(conversation, "conversation")
        if is_home(conversation):
            raise ToolError(f"a channel id cannot start with {HOME_PREFIX!r}")
        roster: dict[str, str] = {}
        for m in members or []:
            member, kind = str(m.get("member", "")), str(m.get("kind", "bot"))
            valid_id(member, "member")
            if kind not in KINDS:
                raise ToolError("kind must be bot or person")
            roster.setdefault(member, kind)
        if app and any(m not in (allowed or ()) for m in roster):
            raise ToolError("an app's channel holds only the members allowed it")

        def check() -> None:
            if store.channel(conversation) is not None:
                raise StoreError(f"channel {conversation} exists")

        data: dict[str, Any] = {"title": title[:MAX_TITLE], "private": bool(private)}
        if app:
            data["app"] = app
        # One transaction: a channel never stands with half its roster, holding
        # its name, after a failure between two writes.
        events = [("channel.created", label, data)] + [
            ("member.added", label, {"member": m, "kind": k}) for m, k in roster.items()
        ]
        try:
            store.append_all(conversation, events, check)
        except StoreError as exc:
            raise ToolError(str(exc)) from None
        w.wake()
        made = store.channel(conversation)
        # The committed channel as list_channels gives it (``person`` for its unread),
        # so the caller needs no second read a restart could fail.
        owner = next((m for m, k in roster.items() if k == "person"), "")
        return {
            "conversation": conversation,
            "channel": channel_row(made, owner) if made is not None else None,
        }

    @mcp.tool(
        meta=ui,
        description="Crew API only: open Bot bot's home channel (home-<bot>), made on first "
        "use unless create is false, and add each of people ([{member, name}]) not in it "
        "yet, in one write. An open with create puts the Bot back when it left (a Bot "
        "deleted and made again under its slug).",
    )
    async def open_home(
        ctx: Context, bot: str, people: list[dict[str, str]] | None = None, create: bool = True
    ) -> dict[str, Any]:
        label = w.caller(ctx, AUDIENCE_UI)
        conversation = home_id(bot)
        joining: dict[str, str] = {}
        for p in people or []:
            member = valid_id(str(p.get("member", "")), "member")
            if member != bot:
                joining.setdefault(member, str(p.get("name") or "")[:MAX_NAME])
        events: list[tuple[str, str, dict[str, Any]]] = []

        def check() -> None:
            # Decided inside the write, so two tabs opening one home channel make it once.
            events.clear()
            made = store.channel(conversation)
            if made is not None and made["home_of"] != bot:
                raise StoreError(f"{conversation} is not {bot}'s home channel")
            if made is None and not create:
                raise StoreError(f"no channel {conversation}")
            if made is None:
                events.append(
                    ("channel.created", label, {"title": "", "private": True, "home_of": bot})
                )
            if create and (made is None or store.member_kind(conversation, bot) != "bot"):
                events.append(("member.added", label, {"member": bot, "kind": "bot"}))
            for member, name in joining.items():
                if made is None or store.member_kind(conversation, member) != "person":
                    data = {"member": member, "kind": "person"}
                    if name:
                        data["name"] = name
                    # A person joins themselves: the gateway admitted them, nobody added them.
                    events.append(("member.added", member, data))

        try:
            store.append_all(conversation, events, check)
        except StoreError as exc:
            raise ToolError(str(exc)) from None
        if events:
            w.wake()
        made = store.channel(conversation)
        person = next(iter(joining), "")
        return {
            "conversation": conversation,
            "channel": channel_row(made, person) if made is not None else None,
        }

    @mcp.tool(
        meta=ui,
        description="Crew API only: add a bot or a person to a channel; with app, by that "
        "app in its own channel, a member of allowed only.",
    )
    async def add_member(
        ctx: Context,
        conversation: str,
        member: str,
        kind: str = "bot",
        app: str = "",
        allowed: list[str] | None = None,
    ) -> dict[str, Any]:
        label = actor(w.caller(ctx, AUDIENCE_UI), app)
        valid_id(member, "member")
        if kind not in KINDS:
            raise ToolError("kind must be bot or person")
        if app and member not in (allowed or ()):
            raise ToolError(f"no person or Bot {member!r}")
        scoped = in_scope(conversation, app, allowed)

        def check() -> None:
            scoped()
            found = store.channel(conversation)
            if found is None:
                raise StoreError(f"no channel {conversation}")
            if found["home_of"]:
                raise StoreError(
                    f"{conversation} is a Bot's home channel: open_home adds its people"
                )
            have = store.member_kind(conversation, member)
            if have == kind:
                raise _AlreadyIn
            if have is not None:
                raise StoreError(f"{member} is already a member of {conversation}")

        # Decided inside the write, so two tabs adding the same Bot both succeed:
        # the second finds it in and writes nothing.
        try:
            w.append(conversation, "member.added", label, {"member": member, "kind": kind}, check)
        except _AlreadyIn:
            pass
        return {"ok": True}

    @mcp.tool(
        meta=ui,
        description="Crew API only: remove a member from a channel; with app, by that app "
        "in its own channel.",
    )
    async def remove_member(
        ctx: Context,
        conversation: str,
        member: str,
        app: str = "",
        allowed: list[str] | None = None,
    ) -> dict[str, Any]:
        label = actor(w.caller(ctx, AUDIENCE_UI), app)
        scoped = in_scope(conversation, app, allowed)

        def check() -> None:
            scoped()
            if store.member_kind(conversation, member) is None:
                raise StoreError(f"{member} is not a member of {conversation}")

        w.append(conversation, "member.removed", label, {"member": member}, check)
        return {"ok": True}

    @mcp.tool(meta=ui, description="Crew API only: post a person's message.")
    async def post_as_person(
        ctx: Context, person: str, conversation: str, text: str
    ) -> dict[str, Any]:
        w.caller(ctx, AUDIENCE_UI)
        posted = w.post(conversation, person, "person", text)
        return {**posted, "message": committed(conversation, int(posted["message_id"]))}

    @mcp.tool(
        meta=ui,
        description="Crew API only: post an installed app's message in a channel made for "
        "it whose members are all in allowed, as app:<app>. With origin, a message from "
        "outside this crew that sender_name sent: posted once per origin in the channel, "
        "a repeat answers the first (duplicate).",
    )
    async def post_as_app(
        ctx: Context,
        app: str,
        conversation: str,
        text: str,
        sender_name: str = "",
        origin: str = "",
        allowed: list[str] | None = None,
    ) -> dict[str, Any]:
        w.caller(ctx, AUDIENCE_UI)
        by = APP_PREFIX + valid_app(app)  # required: without it no scope is asked
        scoped = in_scope(conversation, app, allowed)
        if not text.strip():
            raise ToolError("text is empty")
        if bool(origin) != bool(sender_name.strip()):
            raise ToolError("a message from outside needs both sender_name and origin")
        if len(origin) > MAX_ORIGIN or len(sender_name) > MAX_SENDER_NAME:
            raise ToolError(
                f"origin is at most {MAX_ORIGIN} characters, sender_name {MAX_SENDER_NAME}"
            )
        data: dict[str, Any] = {"text": checked_text(text), "thread": ""}
        if origin:
            data.update(sender_kind="external", sender_name=sender_name.strip(), origin=origin)
        else:
            data["sender_kind"] = "app"

        def check() -> None:
            # Another app's channel, the owner's, or one holding a member not allowed
            # is answered as no channel at all.
            scoped()
            if origin:
                seq = store.by_origin(conversation, origin)
                if seq is not None:
                    raise _AlreadyPosted(seq)

        duplicate = False
        try:
            seq = w.append(conversation, "message.posted", by, data, check)
        except _AlreadyPosted as already:
            seq, duplicate = already.seq, True
        return {
            "message_id": str(seq),
            "conversation": conversation,
            "duplicate": duplicate,
            "message": committed(conversation, seq),
        }

    @mcp.tool(
        meta=ui, description="Crew API only: add (or, with remove, take back) a person's reaction."
    )
    async def react_as_person(
        ctx: Context,
        person: str,
        conversation: str,
        message_id: str,
        emoji: str,
        remove: bool = False,
    ) -> dict[str, Any]:
        w.caller(ctx, AUDIENCE_UI)
        return w.react(conversation, person, "person", message_id, emoji, not remove)

    @mcp.tool(
        meta=ui,
        description="Crew API only: what a bot hears in a channel: all or mentions; with "
        "app, set by that app in its own channel.",
    )
    async def set_listen_mode(
        ctx: Context,
        conversation: str,
        bot: str,
        mode: str,
        app: str = "",
        allowed: list[str] | None = None,
    ) -> dict[str, Any]:
        label = actor(w.caller(ctx, AUDIENCE_UI), app)
        if mode not in LISTEN_MODES:
            raise ToolError("mode must be all or mentions")
        scoped, member = in_scope(conversation, app, allowed), w.must_be(conversation, bot, "bot")

        def check() -> None:
            scoped()
            # By the stored ``home_of``: a channel that only carries the prefix is ordinary.
            if store.home_of(conversation):
                raise StoreError(f"{conversation} is a Bot's home channel: its Bot hears all of it")
            member()

        w.append(conversation, "listen.set", label, {"bot": bot, "mode": mode}, check)
        return {"ok": True}

    @mcp.tool(
        meta=ui,
        description="Crew API only: a person has read a channel up to message through "
        "(the latest when 0 or past it).",
    )
    async def mark_read(
        ctx: Context, person: str, conversation: str, through: int = 0
    ) -> dict[str, Any]:
        w.caller(ctx, AUDIENCE_UI)
        if store.member_kind(conversation, person) != "person":
            raise ToolError(f"{person} is not a member of {conversation}")
        last = store.last_message(conversation)
        # Up to what the reader saw: a message newer than that stays unread.
        store.ack(store.read_key(person, conversation), min(through, last) if through > 0 else last)
        return {"ok": True}

    @mcp.tool(
        meta=ui,
        annotations=READ_ONLY,
        description="Crew API only: every channel, its members and listen modes; with "
        "person, that person's unread count in each.",
    )
    async def list_channels(ctx: Context, person: str = "") -> dict[str, Any]:
        w.caller(ctx, AUDIENCE_UI)
        return {"channels": [channel_row(c, person) for c in store.all_channels()]}

    @mcp.tool(
        meta=ui,
        annotations=READ_ONLY,
        description="Crew API only: a channel's latest messages and membership changes, "
        "oldest first; with before, the ones older than that row; with person, each "
        "message says whether that person has not read it (unread); with app, only in "
        "that app's own channel.",
    )
    async def list_messages(
        ctx: Context,
        conversation: str,
        limit: int = 100,
        before: int = 0,
        person: str = "",
        app: str = "",
        allowed: list[str] | None = None,
    ) -> dict[str, Any]:
        w.caller(ctx, AUDIENCE_UI)
        if app:
            valid_app(app)
        try:
            # With no await before the rows are read, so no write of this process
            # lands between the scope and the read.
            in_scope(conversation, app, allowed)()
        except StoreError as exc:
            raise ToolError(str(exc)) from None
        if store.channel(conversation) is None:
            raise ToolError(f"no channel {conversation}")
        if before < 0:
            raise ToolError("before must be a message id")
        # The read mark is read before the rows: a message that lands in between is
        # in the rows and past the mark, so it is unread. A mark that lands in
        # between leaves its rows unread until the next read, never read early.
        read = store.cursor(store.read_key(person, conversation)) if person else 0
        # before: the page above the oldest row already shown (0: the latest page).
        rows = store.timeline(conversation, max(1, min(limit, HISTORY_MAX)), before or None)
        if person:
            # What Store.unread counts, row by row: another member's message past the mark.
            for row in rows:
                if not row["system"]:
                    row["unread"] = row["user"] != person and int(row["message_id"]) > read
        return {"messages": rows}

    @mcp.tool(
        meta=ui,
        annotations=READ_ONLY,
        description="Crew API only: a channel's members, latest messages and bot cursors.",
    )
    async def channel_status(ctx: Context, conversation: str, limit: int = 20) -> dict[str, Any]:
        w.caller(ctx, AUDIENCE_UI)
        info = store.channel(conversation)
        if info is None:
            raise ToolError(f"no channel {conversation}")
        members = store.members(conversation)
        cursors = store.cursors()
        limit = max(1, min(limit, HISTORY_MAX))
        out: dict[str, Any] = {
            **info,
            "members": members,
            "messages": store.history(conversation, limit),
            "last_seq": store.last_seq(),
            "cursors": {m["id"]: cursors.get(m["id"], 0) for m in members if m["kind"] == "bot"},
        }
        return out

    @mcp.tool(
        meta=ui,
        annotations=READ_ONLY,
        description="Crew API only: the event log's head and each bot's cursor.",
    )
    async def chat_status(ctx: Context) -> dict[str, Any]:
        w.caller(ctx, AUDIENCE_UI)
        # A bot's own row only: a person's read mark (``read:``) and a typed
        # subscription's floor (``<bot>:<name>``, ``events.py``) both hold ':'.
        cursors = {k: v for k, v in store.cursors().items() if ":" not in k}
        return {"last_seq": store.last_seq(), "cursors": cursors}
