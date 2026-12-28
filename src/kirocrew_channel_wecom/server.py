"""The WeCom (企业微信) channel MCP server: one long-lived process per AI bot.

On the channel kit (docs/system-specs/modules/channel-host.md). The long connection
is the built-in WeCom channel's own client (``kiro_crew.wecom.client``): its
subscribe, ping, reconnect back-off, stop on a takeover, upload handshake and media
decrypt. No bot ever holds the bot's secret.

Environment (all set by the channel host):

* ``WECOM_ENV_FILE``: a ``KEY=value`` file (mode 0600, owner only) holding
  ``WECOM_BOT_SECRET``; or ``WECOM_BOT_SECRET`` itself (a fake run).
  ``WECOM_BOT_ID`` is the AI bot's id, not a secret.
* ``CHANNEL_REAL=1``: talk to real WeCom (``wss://openws.work.weixin.qq.com``).
  Without it, ``WECOM_WS_URL`` must be a loopback ``ws://`` fake.
* ``CHANNEL_TYPE``: on real WeCom it must be ``wecom``.
* The ``CHANNEL_*`` set, as for the Slack server; senders are WeCom user ids, and a
  conversation is ``u:<user id>`` (a one-to-one chat) or a group's chat id.
  ``CHANNEL_GROUP_LISTS`` is each bot's group list: a group no bot lists, or a
  sender the entry does not list (by id, or ``*`` in a listed group), is refused
  before anything is fetched or queued, and so is a sender past a cap
  (:mod:`kirocrew_channel_wecom.limits`). The host gives each group a session of
  its own, whose facade holds that group's own key (``CHANNEL_GROUP_KEYS``,
  ``kiro_crew.channel_host.group_keys``): a call under it may use that group alone,
  and a call under the Bot's own key (its own chat) one-to-one chats alone, whatever
  header it sends. A group's files are kept in its own folder under
  ``CHANNEL_GROUP_ROOT``.

WeCom keeps one live connection per AI bot. When another connection takes the bot
over, WeCom tells this one ``disconnected_event``: the client stops and does not
reconnect, and this server writes ``status.json`` (``{"state": "taken_over"}``) in
its state folder for the Bots page, until a person restarts it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import sys
import time
import urllib.parse
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from kirocrew_channel_kit import files as kit_files
from kirocrew_channel_kit.guard import Guard, Keys, Posting, request_headers
from kirocrew_channel_kit.harness import (
    add_set_posting,
    events_extension,
    fill_schemas,
    json_env,
    log,
    model_bot,
    read_env_file,
    redactor,
)
from kirocrew_channel_kit.inbox import Inbox
from kirocrew_channel_kit.posture import PostureGate
from kirocrew_channel_kit.push_queue import PushQueue
from kirocrew_channel_wecom import store as media_store
from kirocrew_channel_wecom.events import InboxSource
from kirocrew_channel_wecom.limits import GroupLimits

#: The ``channels`` member this server is, whatever its entry is called.
CHANNEL_MEMBER = "wecom"
REAL_URL = "wss://openws.work.weixin.qq.com"
_TOKEN_NAMES = ("WECOM_BOT_SECRET",)
#: The posture leaf naming the AI bots this channel may sign in as.
BOT_LEAF = "allowed_bot_ids"
#: A single chat's conversation id is this before the person's user id, so a direct
#: message is told from a group by its id alone (``settings._DM_PREFIX``).
DM_PREFIX = "u:"
#: WeCom's ``chat_type`` on a push.
CHAT_SINGLE, CHAT_GROUP = 1, 2
#: The state-folder file holding the group caps' counts.
LIMITS_FILE = "group-limits.json"
#: The most distinct unheard senders the log names, so an owner can list one.
_UNHEARD_LOG_MAX = 200
#: The state-folder file the Bots page reads: why the connection stopped, and the
#: last senders it refused.
STATUS_FILE = "status.json"
#: Which Bot ID the state folder belongs to (``{"bot_id_tag": ...}``), written at the
#: first start, before any message or refused sender is kept.
ACCOUNT_FILE = "account.json"
#: The most refused senders ``status.json`` names, newest last, so an owner who
#: does not know their WeCom id finds it on the Bots page after one message.
REFUSED_SHOWN = 5
#: How long a failed status write waits before it is tried again.
STATUS_RETRY_S = 1.0
#: How stale the newest refused sender's time may get before a repeat writes it again.
REFUSED_REWRITE_S = 60.0
#: A WeCom user id, as ``kiro_crew.bot_channels`` takes it; anything else is never
#: written for the page.
_USER_ID = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")
TAKEN_OVER = "taken_over"
CREDENTIALS_REJECTED = "credentials_rejected"
UNREACHABLE = "unreachable"
#: Until WeCom answers the first subscribe of this start.
CONNECTING = "connecting"
#: The saved inbox cannot be read, so no id is handed out yet.
INBOX_UNREADABLE = "inbox_unreadable"
#: The entry's state folder holds another Bot ID's inbox: its Bot ID was changed in
#: place, and the host's cursor and queue for this entry are that Bot ID's.
BOT_ID_CHANGED = "bot_id_changed"
#: How long the server waits before it reads an unreadable inbox again.
INBOX_RETRY_S = 5.0
#: The longest one file's fetch and decrypt may take.
FETCH_LIMIT_S = 120.0
#: What a write says when Kiro Crew's grant or policy went while the call ran.
NOT_ALLOWED_NOW = "not allowed now: Kiro Crew's policy stopped this bot from posting here"
#: What download_file says of a file it no longer holds.
NO_LONGER_HERE = "This file is no longer here. Ask the sender to send it again."
#: How long the reconnect must keep failing before the Bots page says WeCom cannot be
#: reached: a short drop that heals on its own changes nothing there.
UNREACHABLE_AFTER_S = 60.0
INSTRUCTIONS = (
    "WeCom (企业微信). A conversation is u:<user id> for a one-to-one chat, or a group's "
    "chat id, as the message you got names it; a group's session uses that group alone, "
    "and the Bot's own chat its one-to-one chats alone. In a group WeCom sends you only "
    "the messages that @mention the bot. send_message posts into a chat that has written "
    "to this bot before (WeCom delivers nowhere else); WeCom confirms each one. Text is markdown, "
    "at most {max_bytes} bytes. "
    "A person's attached file shows as a (file) line with its id; download_file saves "
    "it in your work dir's received/ folder, for {keep_hours} hours after the message. A "
    "(file not fetched) line names a file that could not be kept, and why. upload_file "
    "posts one file from your work dir, the outbox or the workspace as its own message; "
    "a file holding a credential is refused. "
    "There are no edits, reactions, threads or history here."
)


def _vet_url(url: str, real: bool) -> str:
    if real:
        if url and url.rstrip("/") != REAL_URL:
            raise SystemExit(f"CHANNEL_REAL=1 talks to {REAL_URL} only; unset WECOM_WS_URL")
        return REAL_URL
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "ws" or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("WECOM_WS_URL must be a loopback ws:// fake unless CHANNEL_REAL=1")
    return url


def file_id(msgid: str, n: int) -> str:
    """The handle of a message's *n*th file: 24 characters whatever WeCom's message id,
    so the store, the line the Bot reads and the lookup use the same one."""
    return hashlib.sha256(f"{msgid}\0{n}".encode("utf-8")).hexdigest()[:24]


class InboxUnreadable(Exception):
    """This connection's saved inbox exists and cannot be read."""


class BotIdChanged(Exception):
    """This entry's state belongs to another Bot ID: it needs a new entry name."""


def _kept_refused(
    state_dir: Path | None, named: Callable[[str], bool]
) -> list[dict[str, Any]] | None:
    """The refused senders an earlier run of this entry wrote, less any *named* now and
    any that is not an id of WeCom's shape with a time; ``None`` when the file is there
    and cannot be read, so the caller reads it again before writing over it."""
    if state_dir is None:
        return []
    try:
        raw = json.loads((state_dir / STATUS_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except OSError:
        # Locked or denied for now (a Windows sharing violation): read again later.
        return None
    except ValueError:
        # Broken for good (cut short, not UTF-8, edited by hand): it keeps nothing,
        # and the next write replaces it.
        return []
    rows = raw.get("refused_senders") if isinstance(raw, dict) else None
    return [
        {"id": r["id"], "at": float(r["at"])}
        for r in (rows if isinstance(rows, list) else [])
        if isinstance(r, dict)
        and isinstance(r.get("id"), str)
        and _USER_ID.fullmatch(r["id"])
        and not named(r["id"])
        and isinstance(r.get("at"), (int, float))
        and not isinstance(r.get("at"), bool)
    ][-REFUSED_SHOWN:]


def _write_status(
    state_dir: Path | None, state: str, refused: list[dict[str, Any]] | None = None
) -> None:
    """Write *state* and the *refused* senders, each ``{"id", "at"}`` (an id and when it
    last wrote, never a message's text). Raises ``OSError`` when the file could not be
    replaced, so the caller tries again.

    Always a whole file, never a delete: on Windows a delete (or a rename) fails while
    the Bots page has the file open, and the helper below retries a rename only.
    """
    if state_dir is None:
        return
    path = state_dir / STATUS_FILE
    from kiro_crew.atomic_write import atomic_write

    # Whole or not at all: the Bots page reads it at any moment. A random temp made
    # with O_EXCL and renamed over the file (the rename retried on Windows): a link
    # planted at the path or at a fixed temp name is replaced, never written through.
    body = {"state": state, "at": time.time(), "refused_senders": list(refused or [])}
    atomic_write(path, json.dumps(body))


def scope_of(ctx: Any, group_keys: Mapping[str, tuple[str, str]]) -> str:
    """The one group the calling session may use, from the key the call carries (a
    group's own key, ``CHANNEL_GROUP_KEYS``), never from a header; ``""`` for the
    Bot's own key, which reaches one-to-one chats only."""
    headers = request_headers(ctx)
    raw = (headers.get("authorization") or headers.get("Authorization") or "") if headers else ""
    found = group_keys.get(raw.removeprefix("Bearer ").strip())
    return found[1] if found is not None else ""


def chat_of(conversation: str, scope: str, listed: Callable[[str], bool]) -> tuple[str, int]:
    """WeCom's ``chatid`` and ``chat_type`` for *conversation*, as a session of *scope*
    may use it: a group's session its own group, while the bot lists it (*listed*);
    the Bot's own chat (no scope) its one-to-one chats. Anything else is refused."""
    if scope:
        if conversation != scope or conversation.startswith(DM_PREFIX) or not listed(scope):
            raise ToolError(f"this session may only use the WeCom group {scope}")
        return scope, CHAT_GROUP
    if not conversation.startswith(DM_PREFIX) or len(conversation) == len(DM_PREFIX):
        raise ToolError(
            "this chat takes one-to-one chats (u:<user id>) only; a group has a session "
            "of its own"
        )
    return conversation[len(DM_PREFIX) :], CHAT_SINGLE


def _text(text: str, max_bytes: int) -> str:
    size = len(text.encode("utf-8"))
    if size > max_bytes:
        raise ToolError(f"WeCom takes at most {max_bytes} bytes of text; this is {size}")
    if not text.strip():
        raise ToolError("text is empty")
    return text


def client_log() -> None:
    """The built-in client's own log lines go to stderr, the host's server.log, each
    with its time.

    Process-wide, so only the server's own process entry (``__main__``) calls it.
    """
    logger = logging.getLogger("kiro_crew.wecom")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
        logger.propagate = False


def create_server(env: Mapping[str, str], secret: bytes = b"") -> MCPServer[Any]:
    """The server for *env*. *secret* is what this process handed the host
    (``owner.host_secret``, empty for none): it vouches for each events answer under it."""
    from kiro_crew.wecom.client import (
        CHAT_TYPE_SINGLE,
        WECOM_MAX_REPLY_BYTES,
        WeComClient,
        WeComInbound,
    )
    from kiro_crew.wecom.media_upload import WeComUploadError

    real = env.get("CHANNEL_REAL") == "1"
    if real and env.get("CHANNEL_TYPE") != CHANNEL_MEMBER:
        # The host gates and posture-checks an entry by its channel_type; a real
        # WeCom server under any other member would escape the WeCom policy.
        raise SystemExit(
            f"this server speaks WeCom: set channel_type to {CHANNEL_MEMBER!r} in its entry"
        )
    tokens = {n: env.get(n, "") for n in _TOKEN_NAMES}
    if env.get("WECOM_ENV_FILE"):
        tokens.update(read_env_file(Path(env["WECOM_ENV_FILE"]), _TOKEN_NAMES))
    bot_secret, bot_id = tokens["WECOM_BOT_SECRET"], env.get("WECOM_BOT_ID", "")
    if not bot_secret or not bot_id:
        raise SystemExit("WECOM_BOT_ID and WECOM_BOT_SECRET must be set (env or WECOM_ENV_FILE)")
    url = _vet_url(env.get("WECOM_WS_URL", ""), real)
    # Real WeCom always asks the policy's posture; a fake run asks it when the host
    # names a gate, so its conversation check runs in tests too.
    posture = (
        PostureGate(kit_files.file_gate(env.get("CHANNEL_POSTURE_GATE", "")))
        if real or env.get("CHANNEL_POSTURE_GATE")
        else None
    )
    if posture is not None and not posture.admit_account({BOT_LEAF: bot_id}):
        # The administrator's channels.posture.wecom ceiling names the AI bots this
        # channel may sign in as; this one is not among them.
        raise SystemExit("this WeCom bot is not permitted by the channels policy")
    if posture is not None and real:
        posture.exit_when_account_revoked()
    #: Each listed group's own key -> ``(bot, group)`` (``CHANNEL_GROUP_KEYS``): a call
    #: under it is that group's session's, and may use that group alone.
    group_keys = {
        str(k): (str(v[0]), str(v[1]))
        for k, v in json_env(env, "CHANNEL_GROUP_KEYS").items()
        if isinstance(v, list) and len(v) == 2
    }
    action = json_env(env, "CHANNEL_ACTION_KEYS")
    keys = Keys(
        {**action, **{k: bot for k, (bot, _g) in group_keys.items() if k not in action}},
        json_env(env, "CHANNEL_EVENT_KEYS"),
    )
    posting = Posting(
        redactor(real, "WeCom"),
        # Every chat a bot names on real WeCom is asked of the posture's
        # allowed_channel_ids.
        (
            (lambda conv: anyio.to_thread.run_sync(posture.conversation, conv))
            if posture is not None
            else None
        ),
    )
    # Senders by id: "*" never admits a one-to-one chat, live or restored from the
    # inbox after a restart, so it is kept apart (``everyone``) for listed groups.
    raw_allow = json_env(env, "CHANNEL_ALLOW_SENDERS")
    allow = {str(b): [str(u) for u in users if str(u) != "*"] for b, users in raw_allow.items()}
    #: ``*`` in the list: everyone in a group the Bot lists, as on Slack.
    everyone = any("*" in [str(u) for u in users] for users in raw_allow.values())
    if len(set(allow) | {str(b) for b in json_env(env, "CHANNEL_ACTION_KEYS").values()}) > 1:
        # One Bot per WeCom AI bot: with two, one Bot's named sender would reach the
        # other through its "*", and both would share one inbox and one file store.
        raise SystemExit("a WeCom entry serves one Bot: give each Bot its own WeCom AI bot")

    def named(user: str) -> bool:
        """Whether a bot lists *user* by id: a chat needs that, and ``*`` never admits
        a sender here."""
        return any(user in users for users in allow.values())

    groups = {str(g) for ids in json_env(env, "CHANNEL_GROUP_LISTS").values() for g in ids}

    def listed(group: str) -> bool:
        return group in groups

    def hears(allowed: frozenset[str], data: Mapping[str, Any]) -> bool:
        """A sender listed by id; or, under ``*``, anyone in a listed group, never in a
        one-to-one chat. Asked of each event the inbox keeps, a restored one too."""
        conversation = str(data.get("conversation_id") or "")
        return data.get("user_id") in allowed or (
            everyone and not conversation.startswith(DM_PREFIX) and listed(conversation)
        )

    state_dir = Path(env["CHANNEL_STATE_DIR"]) if env.get("CHANNEL_STATE_DIR") else None
    if state_dir:
        state_dir.mkdir(parents=True, exist_ok=True)
    # A fresh start is the person's answer to a takeover: the mark is cleared. The
    # refused senders stay (an Add restarts the server), less any listed now. A
    # failure here is retried by the first state the server shows.
    kept_refused = _kept_refused(state_dir, named)
    if kept_refused is not None:
        try:
            # Not signed in yet: "Connected" waits for WeCom's answer.
            _write_status(state_dir, CONNECTING, kept_refused)
        except OSError as exc:
            log("status_write_failed", reason=type(exc).__name__)
    file_dirs = kit_files.work_dirs(env.get("CHANNEL_WORK_DIRS", ""))
    file_gate = kit_files.file_gate(env.get("CHANNEL_FILE_GATE", ""))
    file_max = int(env.get("CHANNEL_FILE_MAX_BYTES") or kit_files.DEFAULT_MAX_BYTES)
    # One entry per WeCom bot id (``bot_channels.entry_name``): its state folder and the
    # host's cursor are that bot id's own. The inbox file is named by the bot id too, so
    # a hand-written entry that changes its bot id never hands one bot's messages to
    # another (``bot_channels.bot_id_tag``, the same hash).
    bot_id_tag = hashlib.sha256(bot_id.encode("utf-8")).hexdigest()[:8]
    inbox_file = state_dir / f"inbox-{bot_id_tag}.json" if state_dir else None
    # This process's own memory, never the disk: an allowed sender's files are
    # fetched into it as each message arrives (WeCom's link lives about 5 minutes).
    store = media_store.MemoryStore(file_max)
    unheard: set[str] = set()
    #: Unlisted groups named in the log, and senders whose cap hit was logged.
    unlisted: set[str] = set()
    capped: set[str] = set()
    limits = GroupLimits(state_dir / LIMITS_FILE) if state_dir else None
    group_root = Path(env["CHANNEL_GROUP_ROOT"]) if env.get("CHANNEL_GROUP_ROOT") else None
    queue = PushQueue()
    inbox = Inbox(
        CHANNEL_MEMBER,
        env.get("CHANNEL_ACCOUNT", "default"),
        queue.fetch,
        allow,
        inbox_file,
        frozenset(),
        log,
        conversations=(
            json_env(env, "CHANNEL_CONVERSATIONS") if "CHANNEL_CONVERSATIONS" in env else None
        ),
        # Held and unread until ``read_inbox`` reads it: a file that exists and cannot
        # be read is never taken for an empty inbox, nor written over.
        held=True,
        defer_load=True,
        hears=hears,
    )

    def bind_account(folder: Path) -> None:
        """Hold the start when *folder* belongs to another Bot ID (its account file, or
        another Bot ID's inbox): the host's cursor and queue for this entry count that
        Bot ID's messages, so this one's first ones would read as taken. A folder that
        names none is bound to this Bot ID first."""
        from kiro_crew.atomic_write import atomic_write

        path = folder / ACCOUNT_FILE
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))["bot_id_tag"]
        except FileNotFoundError:
            saved = None
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise InboxUnreadable("account") from exc
        other_inbox = any(p.name != f"inbox-{bot_id_tag}.json" for p in folder.glob("inbox-*.json"))
        if other_inbox or (saved is not None and saved != bot_id_tag):
            raise BotIdChanged(folder.name)
        if saved is None:
            try:
                atomic_write(path, json.dumps({"bot_id_tag": bot_id_tag}))
            except OSError as exc:
                raise InboxUnreadable("account") from exc

    def read_inbox() -> None:
        """Read the saved inbox and number from above it. Raises :class:`InboxUnreadable`
        while it cannot be read (``start_when_ready``); nothing is shown or acked before."""
        if state_dir is not None:
            bind_account(state_dir)
        try:
            if inbox_file is not None and inbox_file.exists():
                # A saved inbox always holds its highest id: without one it is not
                # read as 0, which would number new messages below the host's cursor.
                fetched = json.loads(inbox_file.read_text(encoding="utf-8"))["fetched"]
                if isinstance(fetched, bool) or not isinstance(fetched, int) or fetched < 0:
                    raise ValueError("no highest id")
            inbox.load()
        except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
            raise InboxUnreadable("inbox") from exc
        queue.next_id = inbox.fetched + 1

    #: Whether the saved inbox was read, so ids are handed out from above it.
    ready = {"inbox": False}
    try:
        read_inbox()
        ready["inbox"] = True
        inbox.admit(True)
    except (InboxUnreadable, BotIdChanged):
        pass  # held: nothing is shown or acked until it is read (``start_when_ready``)

    #: One message at a time per chat, in arrival order: the client starts each
    #: callback as its own task, and a file's fetch must not let a later message of
    #: the same chat reach the Bot first. Taken before any await, and anyio's lock
    #: wakes its waiters in the order they came. Each entry counts the callbacks that
    #: hold or wait on it and is dropped only when none does.
    order: dict[str, tuple[anyio.Lock, int]] = {}

    async def on_message(m: WeComInbound) -> None:
        key = m.chatid or m.userid
        lock, users = order.get(key, (anyio.Lock(), 0))
        order[key] = (lock, users + 1)
        try:
            async with lock:
                await admit(m)
        finally:
            lock, users = order[key]
            if users == 1:
                del order[key]
            else:
                order[key] = (lock, users - 1)

    async def admit(m: WeComInbound) -> None:
        group = m.chattype == "group"
        if m.chattype != CHAT_TYPE_SINGLE and not group:
            # Neither a single chat nor a group: fail closed, before anything is kept.
            log("dropped_chat_type")
            return
        if group and (not m.chatid or not listed(m.chatid)):
            # A group no bot lists: nothing in it is fetched, kept or queued. Its id
            # is logged once, never its text, so an owner can list it.
            if m.chatid and m.chatid not in unlisted and len(unlisted) < _UNHEARD_LOG_MAX:
                unlisted.add(m.chatid)
                log("dropped_unlisted_group", group=m.chatid)
            return
        conversation = m.chatid if group else DM_PREFIX + m.userid
        # A callback with no msgid is still a message: its request id names it, as the
        # built-in channel's dispatcher takes it.
        msgid = m.msgid or (f"req-{m.req_id}" if m.req_id else "")
        if not m.userid or not msgid:
            return
        # A one-to-one chat needs the sender listed by id; a listed group, that or
        # ``*``. The client's redelivery window is kept free of traffic nobody reads.
        if not (named(m.userid) or (group and everyone)):
            # Named once each: WeCom sends a coded id unless the bot's creator is the
            # super admin, and the log is where an owner finds the id to list.
            if m.userid not in unheard and len(unheard) < _UNHEARD_LOG_MAX:
                unheard.add(m.userid)
                log("dropped_sender", user=m.userid)
            # Named on the Bots page only for a chat the policy allows: a chat the
            # administrator excluded is never offered for Add.
            if posting.conversation_ok is None or await posting.conversation_ok(conversation):
                show_refused(m.userid)
            return
        if posting.conversation_ok is not None and not await posting.conversation_ok(conversation):
            # The administrator's posture refuses this chat: nothing from it is kept.
            log("dropped_by_policy")
            return
        if client.already_delivered(msgid):
            return
        if group and limits is not None:
            hit = await anyio.to_thread.run_sync(limits.take, m.userid)
            if hit is not None:
                # Past a cap: the Bot stays silent, and the log says so once a hit.
                if m.userid not in capped:
                    capped.add(m.userid)
                    log("dropped_group_limit", user=m.userid, limit=hit)
                return
            capped.discard(m.userid)
        rows = []
        missed = ""
        for n, (att, aeskey) in enumerate(m.attachments[: kit_files.MAX_FILES_PER_MESSAGE]):
            fid = file_id(msgid, n)
            name = kit_files.safe_name(att.name)
            kept = await keep_file(fid, conversation, name, att.mimetype, att.url, aeskey)
            if isinstance(kept, str):
                # The message still arrives; the Bot reads which file is missing and why.
                missed += f"\n(file not fetched) {name}: {kept}"
                log("file_not_fetched", reason=kept)
            else:
                # The size kept: WeCom's own may be missing.
                rows.append({"id": fid, "name": name, "mimetype": att.mimetype, "size": kept})
        queue.add(
            {
                "user": m.userid,
                "conversation": conversation,
                "thread": "",
                "message_id": msgid,
                "text": m.text + missed,
                "files": rows,
                # A single chat is addressed to the bot; WeCom hands the bot a group's
                # message only when it @mentions the bot.
                "mentions_bot": True,
                "kind": "message",
                "is_bot": False,
                "ts": time.time(),
            }
        )

    async def keep_file(
        fid: str, conversation: str, name: str, mimetype: str, url: str, aeskey: str
    ) -> int | str:
        """Fetch one file into memory: its size when kept, else why not, in plain words."""
        from kiro_crew.wecom.media import WeComMediaError

        try:
            # One fetch-and-decrypt at a time for the whole server, so memory holds at
            # most one download besides what is kept; each is bounded in time, so a
            # download that hangs holds the other chats up by that much at most.
            async with fetching:
                with anyio.fail_after(FETCH_LIMIT_S):
                    data = await _media(url, aeskey, real, file_max, client.proxy)
        except TimeoutError:
            return "the download took too long"
        except WeComMediaError as exc:
            return str(exc)
        except Exception as exc:  # noqa: BLE001 - any failure must still deliver the message
            return f"the download failed ({type(exc).__name__})"
        meta = {"conversation": conversation, "name": name, "mimetype": mimetype}
        try:
            store.put(fid, data, meta)
        except media_store.StoreError as exc:
            return str(exc)
        return len(data)

    fetching = anyio.Lock()
    client = WeComClient(bot_id=bot_id, secret=bot_secret, ws_url=url, on_message=on_message)

    #: The state status.json holds now, and the pending "cannot reach" mark.
    shown = {"state": ""}
    #: The last refused senders status.json names, oldest first: ``{"id", "at"}``.
    refused: list[dict[str, Any]] = kept_refused or []
    #: The earlier run's file could not be read at the start: it is read again before
    #: the first write, so its senders are kept, not written over.
    unread = {"refused": kept_refused is None}
    unreachable_mark: list[asyncio.TimerHandle] = []

    #: A status write that failed and waits for its retry (``persist``).
    retrying: list[asyncio.TimerHandle] = []

    def persist() -> None:
        """Write what the page should show now; a failed write is tried again, so the
        page never keeps a state the server has left."""
        retrying.clear()

        def again_later() -> None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            retrying.append(loop.call_later(STATUS_RETRY_S, persist))

        if unread["refused"]:
            again = _kept_refused(state_dir, named)
            if again is None:
                # The ids an earlier run kept are still unread: never written over.
                log("status_unreadable")
                again_later()
                return
            unread["refused"] = False
            ids = {r["id"] for r in refused}
            refused[:0] = [r for r in again if r["id"] not in ids]
            del refused[:-REFUSED_SHOWN]
        try:
            _write_status(state_dir, shown["state"], refused)
        except OSError as exc:
            log("status_write_failed", reason=type(exc).__name__)
            again_later()

    def show(state: str) -> None:
        for handle in unreachable_mark:
            handle.cancel()
        unreachable_mark.clear()
        shown["state"] = state
        if not retrying:
            persist()

    def show_refused(user: str) -> None:
        """Name *user* on the Bots page: the one way an owner learns their own id."""
        if not _USER_ID.fullmatch(user):
            return
        now = time.time()
        last = refused[-1] if refused else None
        if last is not None and last["id"] == user and now - last["at"] < REFUSED_REWRITE_S:
            return
        # The newest last: a repeat moves up, so the person who just wrote stays.
        refused[:] = [r for r in refused if r["id"] != user]
        refused.append({"id": user, "at": now})
        del refused[:-REFUSED_SHOWN]
        if not retrying:
            persist()

    #: What a minute of failed attempts may replace: nothing, or an earlier refused
    #: Secret, which later attempts failing on the network no longer explain.
    replaceable = ("", CONNECTING, CREDENTIALS_REJECTED)

    def mark_unreachable() -> None:
        unreachable_mark.clear()
        # A takeover says more than "cannot reach": it stays.
        if shown["state"] in replaceable:
            show(UNREACHABLE)

    def arm_unreachable() -> None:
        """Start the minute's wait, unless it runs or a takeover already says why not."""
        if not unreachable_mark and shown["state"] in replaceable:
            unreachable_mark.append(
                asyncio.get_running_loop().call_later(UNREACHABLE_AFTER_S, mark_unreachable)
            )

    def on_subscribe_answer(accepted: bool) -> None:
        # WeCom's own word on each subscribe, not the client's "healthy", which the
        # built-in channel reads when the subscribe is sent.
        log("wecom_subscribed" if accepted else "wecom_refused")
        if accepted:
            # Signed in: whatever the page said (a past refusal included) is over.
            show("")
        else:
            # The Bots page says so, not "Connected". It stays the reason until a
            # later answer, or a minute of attempts with none (``arm_unreachable``).
            show(CREDENTIALS_REJECTED)
            arm_unreachable()

    def on_status(healthy: bool, reason: str) -> None:
        # Called on the client's loop; the client reports each change once.
        log("wecom_connected" if healthy else "wecom_disconnected", reason=reason)
        if "disconnected_event" in reason:
            # Another connection took this bot over. The client stopped and will not
            # fight it; a person decides, from the Bots page.
            show(TAKEN_OVER)
        elif not healthy:
            arm_unreachable()

    client.on_status = on_status
    client.on_subscribe_answer = on_subscribe_answer

    async def expire_files() -> None:
        """An idle server releases each file at its time too, not only on a read."""
        while True:
            left = store.seconds_left()
            await anyio.sleep(3600.0 if left is None else min(left, 3600.0))
            store.expire()

    async def start_when_ready(tg: Any) -> None:
        """Sign in and run the inbox once the saved inbox is read: until then nothing is
        taken in, and the Bots page says why. Tried again, never skipped."""
        while not ready["inbox"]:
            try:
                await anyio.to_thread.run_sync(read_inbox)
                ready["inbox"] = True
                inbox.admit(True)
            except BotIdChanged:
                # Never signed in: only a new entry name (or the Bots page's own save,
                # which makes one) ends it.
                log("bot_id_changed")
                show(BOT_ID_CHANGED)
                return
            except InboxUnreadable:
                log("inbox_unreadable")
                if shown["state"] != INBOX_UNREADABLE:
                    show(INBOX_UNREADABLE)
                await anyio.sleep(INBOX_RETRY_S)
        # "Connecting" until WeCom answers the first subscribe; a start that never
        # signs in reads "cannot reach" after a minute.
        show(CONNECTING)
        arm_unreachable()
        await client.start()
        tg.start_soon(inbox.run)

    @asynccontextmanager
    async def lifespan(_server: Any):  # type: ignore[no-untyped-def]
        async with anyio.create_task_group() as tg:
            tg.start_soon(expire_files)
            tg.start_soon(start_when_ready, tg)
            try:
                yield {}
            finally:
                # Closed before the scope is cancelled: an await inside a cancelled
                # scope raises, and that would replace whatever ended the lifespan.
                with anyio.CancelScope(shield=True):
                    await client.close()
                tg.cancel_scope.cancel()

    schemas: dict[str, tuple[str, frozenset[str]]] = {}
    mcp: MCPServer[Any] = MCPServer(
        "kirocrew-channel-wecom",
        version="0.1.0",
        instructions=INSTRUCTIONS.format(
            max_bytes=WECOM_MAX_REPLY_BYTES, keep_hours=int(media_store.KEEP_S // 3600)
        ),
        lifespan=lifespan,
        middleware=[Guard(keys, schemas, posting)],
        # The account each event names is the AI bot's Bot ID.
        extensions=[events_extension(InboxSource(inbox, bot_id), keys, secret)],
    )

    def target_of(ctx: Context, conversation: str) -> tuple[str, int]:
        return chat_of(conversation, scope_of(ctx, group_keys), listed)

    async def push(target: tuple[str, int], text: str) -> None:
        # Every message is a push WeCom confirms: its own req_id, its own answer.
        chatid, chat_type = target
        if not await client.send_proactive(chatid, text, chat_type=chat_type):
            # The client answers False for a refusal and for a lost confirmation alike.
            raise ToolError(
                "WeCom did not confirm the message: it was refused, the bot is not "
                "connected, or the confirmation was lost. It may still have arrived; "
                "do not send it again unless the person says it did not"
            )

    @mcp.tool(
        description="Post a markdown message into this session's WeCom chat, one that has "
        "written to this bot before. An error means WeCom did not confirm it, not that it "
        "was lost."
    )
    async def send_message(ctx: Context, conversation: str, text: str) -> dict[str, Any]:
        bot = model_bot(keys, ctx)
        body = _text(text, WECOM_MAX_REPLY_BYTES)
        target = target_of(ctx, conversation)
        # The Guard asked at dispatch; the grant may have gone during its policy wait.
        if not await posting.may_write(bot, conversation):
            raise ToolError(NOT_ALLOWED_NOW)
        await push(target, body)
        return {"conversation": conversation}

    def folder_of(bot: str, ctx: Context) -> Path:
        """The Bot's work dir; a group's session has the group's own folder instead
        (``group_sessions.group_folder``), so its files never sit beside the Bot's."""
        from kiro_crew.channel_host.group_sessions import group_folder

        scope = scope_of(ctx, group_keys)
        if scope and group_root is None:
            raise ToolError("this server has no group folder (CHANNEL_GROUP_ROOT)")
        folder = (
            group_folder(group_root, bot, scope) if scope and group_root else file_dirs.get(bot)
        )
        if folder is None:
            raise ToolError("this bot has no work dir (CHANNEL_WORK_DIRS), so no file tools")
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    @mcp.tool(
        description="Upload one file into a WeCom chat that has written to this bot before; it "
        "arrives as its own message. path is relative to your work dir, or absolute under the "
        f"outbox or the workspace. Kiro Crew's file_send check runs first; at most {file_max} "
        "bytes."
    )
    async def upload_file(ctx: Context, conversation: str, path: str) -> dict[str, Any]:
        bot = model_bot(keys, ctx)
        folder = folder_of(bot, ctx)
        if scope_of(ctx, group_keys):
            try:
                # A group's session posts only what is in its own folder: never another
                # chat's files from the Bot's work dir, the outbox or the workspace.
                kit_files.inside(folder, path)
            except kit_files.FileError:
                raise ToolError(
                    "a WeCom group's session uploads only from its own folder"
                ) from None
        if file_gate is None:
            raise ToolError("no file check is configured (CHANNEL_FILE_GATE), so no uploads")
        gate = file_gate
        # Before any byte leaves: a chat outside this session's scope is refused here.
        chatid, chat_type = target_of(ctx, conversation)

        def read() -> tuple[Path, bytes]:
            # A relative path is the work dir's; an absolute one stays as it is. The
            # host's file gate decides what may leave (outbox, workspace, no secret).
            return kit_files.gated_read(gate, bot, folder / path, file_max)

        try:
            target, data = await anyio.to_thread.run_sync(read)
        except kit_files.FileError as exc:
            raise ToolError(str(exc)) from None
        if scope_of(ctx, group_keys) and not target.resolve().is_relative_to(folder.resolve()):
            # The file the gate read, not only the path asked for: a link changed
            # since cannot take a group's upload outside its folder.
            raise ToolError("a WeCom group's session uploads only from its own folder")
        # The Guard asked at dispatch; the host may have revoked the grant since. Asked
        # again before any byte leaves, and before the uploaded file is posted.
        if not await posting.may_write(bot, conversation):
            raise ToolError(NOT_ALLOWED_NOW)
        try:
            media_id = await client.upload_media(data, "file", target.name)
        except WeComUploadError as exc:
            raise ToolError(str(exc)) from None
        if not await posting.may_write(bot, conversation):
            raise ToolError(NOT_ALLOWED_NOW)
        if not await client.send_file_proactive(chatid, media_id, chat_type=chat_type):
            raise ToolError(
                "WeCom did not confirm the file message; it may still have arrived, so do "
                "not send it again unless the person says it did not"
            )
        log("file_upload", size=len(data))
        return {"name": target.name, "size": len(data), "conversation": conversation}

    @mcp.tool(
        description="Download a file a person posted (the id on its (file) line) into your work "
        f"dir's received/ folder; returns the local path. At most {file_max} bytes. A file is "
        f"kept in memory for {int(media_store.KEEP_S // 3600)} hours after its message "
        "arrived, and not across a restart. In a group, name the group as conversation."
    )
    async def download_file(ctx: Context, file_id: str, conversation: str = "") -> dict[str, Any]:
        bot = model_bot(keys, ctx)
        folder = folder_of(bot, ctx)
        found = store.get(file_id)
        kept_in = str(found[0].get("conversation") or "") if found is not None else ""
        try:
            # Only a file of a chat this session may use, and of the one it names (a
            # group's session names its group): another's reads as gone.
            target_of(ctx, kept_in)
            if conversation and conversation != kept_in:
                found = None
        except ToolError:
            found = None
        conversation = kept_in
        if found is None:
            # Gone at a restart, after its hours, pushed out by newer files, or never here.
            raise ToolError(NO_LONGER_HERE)
        meta, data = found
        # The grant and the policy, asked again before the bytes reach the work dir.
        if not await posting.may_write(bot, conversation):
            raise ToolError("this file is not in a conversation the policy allows now")
        name = f"{kit_files.safe_name(file_id)}-{kit_files.safe_name(str(meta.get('name') or ''))}"
        try:
            got = await anyio.to_thread.run_sync(
                kit_files.write_received, folder, name, data, file_max
            )
        except kit_files.FileError as exc:
            raise ToolError(str(exc)) from None
        log("file_download", size=got["size"])
        return {**got, "file_id": file_id}

    add_set_posting(mcp, keys, posting)
    fill_schemas(mcp, schemas)
    return mcp


async def _media(url: str, aeskey: str, real: bool, max_bytes: int, proxy: str | None) -> bytes:
    """The decrypted media object at *url*, at most about *max_bytes*.

    Real WeCom names no stable media host, so the built-in channel's
    ``download_media`` vets it: https on 443 only, every address the name resolves
    to public (no loopback, private or metadata address), the connection pinned to
    the vetted address, no redirect followed, the size capped while reading, then
    decrypted. A fake is on loopback, which that vet refuses, so a fake run reads it
    under the same rules but the address one and decrypts with the same function.
    """
    import aiohttp

    from kiro_crew.wecom.media import (
        WeComMediaError,
        decode_aes_key,
        decrypt_media,
        download_media,
    )

    # The ciphertext is padded to a 32-byte block: a plaintext of max_bytes fits.
    cap = max_bytes + 32
    if real:
        async with aiohttp.ClientSession() as session:
            return await download_media(session, url, aeskey, proxy=proxy, max_bytes=cap)
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost"):
        raise WeComMediaError("a fake WeCom serves media on loopback only")
    key = decode_aes_key(aeskey)
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, allow_redirects=False) as resp:
                if resp.status != 200:
                    raise WeComMediaError(f"media download returned HTTP {resp.status}")
                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.content.iter_chunked(64 * 1024):
                    total += len(chunk)
                    if total > cap:
                        break
                    chunks.append(chunk)
                blob = b"".join(chunks)
    except aiohttp.ClientError as exc:
        raise WeComMediaError(f"media download failed: {type(exc).__name__}") from None
    if total > cap:
        raise WeComMediaError(f"media object exceeds {cap} bytes")
    return await anyio.to_thread.run_sync(decrypt_media, blob, key)
