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
  conversation is ``u:<user id>`` (a single chat) or a group's chat id.

WeCom keeps one live connection per AI bot. When another connection takes the bot
over, WeCom tells this one ``disconnected_event``: the client stops and does not
reconnect, and this server writes ``status.json`` (``{"state": "taken_over"}``) in
its state folder for the Bots page, until a person restarts it.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
import urllib.parse
from collections import OrderedDict
from collections.abc import Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from kirocrew_channel_kit import files as kit_files
from kirocrew_channel_kit.guard import Guard, Keys, Posting
from kirocrew_channel_kit.harness import (
    add_harness_tools,
    fill_schemas,
    json_env,
    log,
    model_bot,
    read_env_file,
    redactor,
)
from kirocrew_channel_kit.inbox import Inbox, _hears
from kirocrew_channel_kit.posture import PostureGate
from kirocrew_channel_kit.push_queue import PushQueue
from kirocrew_channel_wecom import store as media_store

#: The ``channels`` member this server is, whatever its entry is called.
CHANNEL_MEMBER = "wecom"
REAL_URL = "wss://openws.work.weixin.qq.com"
_TOKEN_NAMES = ("WECOM_BOT_SECRET",)
#: The posture leaf naming the AI bots this channel may sign in as.
BOT_LEAF = "allowed_bot_ids"
#: WeCom's ``chat_type`` on a push: 1 a single chat, 2 a group.
CHAT_SINGLE, CHAT_GROUP = 1, 2
#: A single chat's conversation id is this before the person's user id, so a direct
#: message is told from a group by its id alone (``settings._DM_PREFIX``).
DM_PREFIX = "u:"
#: A reply goes on the message's own req_id only this long after it arrived: WeCom
#: takes replies to a callback for 24 hours (developer.work.weixin.qq.com, document
#: 101463, "回复普通消息"). Each reply is one finished bubble, so its 10-minute
#: stream limit never applies. Later, it is a push to the same chat.
REPLY_WINDOW_S = 23 * 3600.0
#: The most messages kept for a reply; an older one is answered with a push.
_SEEN_MAX = 5000
#: How long a reply waits for WeCom to refuse it before it counts as sent.
REPLY_REFUSAL_WAIT_S = 2.0
#: The reply window's clock; a test moves it on.
_now = time.monotonic
#: The most distinct unheard senders the log names, so an owner can list one.
_UNHEARD_LOG_MAX = 200
#: The state-folder file the Bots page reads when the connection stopped for good.
STATUS_FILE = "status.json"
TAKEN_OVER = "taken_over"
CREDENTIALS_REJECTED = "credentials_rejected"
INSTRUCTIONS = (
    "WeCom (企业微信). A conversation is u:<user id> for a single chat, or a group's "
    "chat id, as the message you got names it. In a group WeCom sends you only the "
    "messages that @mention you. reply_to_message answers one message in its chat; "
    "send_message posts into a chat that has written to this bot before (WeCom delivers "
    "nowhere else). Text is markdown, at most {max_bytes} bytes. "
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


@dataclass
class _Seen:
    """What a callback leaves for the tools: its req_id and chat, and its files."""

    req_id: str
    conversation: str
    at: float
    #: A reply already went on this req_id: the next one is a push.
    used: bool = False


class Chats:
    """The messages this process has seen, for replies.

    shortcut: in memory only, so after a restart a reply goes out as a push; persist
    beside the inbox if that matters. Files are kept in the store (``store.py``),
    which outlives a restart.
    """

    def __init__(self) -> None:
        self.messages: OrderedDict[str, _Seen] = OrderedDict()
        #: One reply at a time per req_id: WeCom's refusal names only the req_id.
        self.locks: dict[str, anyio.Lock] = {}

    def note(self, msgid: str, seen: _Seen) -> None:
        """Keep *seen* for a reply; drop what is past the window, and the oldest past the cap."""
        self.messages[msgid] = seen
        self.messages.move_to_end(msgid)
        while self.messages:
            first, oldest = next(iter(self.messages.items()))
            if len(self.messages) <= _SEEN_MAX and seen.at - oldest.at <= REPLY_WINDOW_S:
                break
            del self.messages[first]
            self.locks.pop(oldest.req_id, None)


def _write_status(state_dir: Path | None, state: str) -> None:
    if state_dir is None:
        return
    path = state_dir / STATUS_FILE
    if not state:
        path.unlink(missing_ok=True)
        return
    # Whole or not at all: the Bots page reads it at any moment.
    part = path.with_suffix(".part")
    part.write_text(json.dumps({"state": state, "at": time.time()}), encoding="utf-8")
    os.replace(part, path)


def chat_of(conversation: str) -> tuple[str, int]:
    """WeCom's ``chatid`` and ``chat_type`` for a conversation id."""
    if conversation.startswith(DM_PREFIX):
        return conversation[len(DM_PREFIX) :], CHAT_SINGLE
    return conversation, CHAT_GROUP


def _text(text: str, max_bytes: int) -> str:
    size = len(text.encode("utf-8"))
    if size > max_bytes:
        raise ToolError(f"WeCom takes at most {max_bytes} bytes of text; this is {size}")
    if not text.strip():
        raise ToolError("text is empty")
    return text


def client_log() -> None:
    """The built-in client's own log lines go to stderr, the host's server.log, each
    with its time: a refusal WeCom sends after a reply's wait ("WeCom stream ACK
    error") is matched to that reply's ``reply_sent`` line by it.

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
    (``owner.host_secret``, empty for none): it vouches for a poll answer under it."""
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
    posture = (
        PostureGate(kit_files.file_gate(env.get("CHANNEL_POSTURE_GATE", ""))) if real else None
    )
    if posture is not None and not posture.admit_account({BOT_LEAF: bot_id}):
        # The administrator's channels.posture.wecom ceiling names the AI bots this
        # channel may sign in as; this one is not among them.
        raise SystemExit("this WeCom bot is not permitted by the channels policy")
    if posture is not None:
        posture.exit_when_account_revoked()
    keys = Keys(json_env(env, "CHANNEL_ACTION_KEYS"), json_env(env, "CHANNEL_EVENT_KEYS"))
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
    allow = {
        str(b): [str(u) for u in users]
        for b, users in json_env(env, "CHANNEL_ALLOW_SENDERS").items()
    }
    hears = [frozenset(users) for users in allow.values()]
    #: Each bot's group list (the host's ``CHANNEL_GROUP_LISTS``): a group's files are
    #: fetched only when a bot that lists it hears the sender. Unset: every group.
    group_lists = (
        {
            str(b): frozenset(map(str, ids))
            for b, ids in json_env(env, "CHANNEL_GROUP_LISTS").items()
        }
        if "CHANNEL_GROUP_LISTS" in env
        else None
    )

    def takes_files(conversation: str, user: str) -> bool:
        if conversation.startswith(DM_PREFIX) or group_lists is None:
            return True
        return any(
            conversation in ids and _hears(frozenset(allow.get(bot, ())), {"user_id": user})
            for bot, ids in group_lists.items()
        )

    state_dir = Path(env["CHANNEL_STATE_DIR"]) if env.get("CHANNEL_STATE_DIR") else None
    if state_dir:
        state_dir.mkdir(parents=True, exist_ok=True)
    # A fresh start is the person's answer to a takeover: the mark is cleared.
    _write_status(state_dir, "")
    file_dirs = kit_files.work_dirs(env.get("CHANNEL_WORK_DIRS", ""))
    file_gate = kit_files.file_gate(env.get("CHANNEL_FILE_GATE", ""))
    file_max = int(env.get("CHANNEL_FILE_MAX_BYTES") or kit_files.DEFAULT_MAX_BYTES)
    chats = Chats()
    # The server's own folder, which no Bot writes: an allowed sender's files are
    # fetched into it as each message arrives (WeCom's link lives about 5 minutes).
    store = (
        media_store.MediaStore(
            state_dir / "media",
            file_max,
            int(env.get("WECOM_MEDIA_TOTAL_MAX_BYTES") or media_store.TOTAL_MAX_BYTES),
        )
        if state_dir
        else None
    )
    unheard: set[str] = set()
    queue = PushQueue()
    inbox = Inbox(
        CHANNEL_MEMBER,
        env.get("CHANNEL_ACCOUNT", "default"),
        queue.fetch,
        allow,
        state_dir / "inbox.json" if state_dir else None,
        frozenset(),
        log,
        conversations=(
            json_env(env, "CHANNEL_CONVERSATIONS") if "CHANNEL_CONVERSATIONS" in env else None
        ),
    )
    # Ids keep rising across a restart: the queue starts after what the inbox saved.
    queue.next_id = inbox.fetched + 1

    #: One message at a time per chat, in arrival order: the client starts each
    #: callback as its own task, and a file's fetch must not let a later message of
    #: the same chat reach the Bot first. Taken before any await, and anyio's lock
    #: wakes its waiters in the order they came.
    order: dict[str, anyio.Lock] = {}

    async def on_message(m: WeComInbound) -> None:
        key = m.chatid or m.userid
        lock = order.setdefault(key, anyio.Lock())
        async with lock:
            await admit(m)
        if not lock.statistics().tasks_waiting and order.get(key) is lock:
            del order[key]

    async def admit(m: WeComInbound) -> None:
        group = m.chattype != CHAT_TYPE_SINGLE
        if group and m.chattype != "group":
            log("dropped_chat_type")  # neither a single chat nor a group: fail closed
            return
        conversation = m.chatid if group else DM_PREFIX + m.userid
        if not m.userid or not conversation or not m.msgid:
            return
        # The inbox drops a sender no bot hears; it is kept out of the client's
        # redelivery window too, which must not fill with traffic nobody reads.
        if not any(_hears(h, {"user_id": m.userid}) for h in hears):
            # Named once each: WeCom sends a coded id unless the bot's creator is the
            # super admin, and the log is where an owner finds the id to list.
            if m.userid not in unheard and len(unheard) < _UNHEARD_LOG_MAX:
                unheard.add(m.userid)
                log("dropped_sender", user=m.userid)
            return
        if client.already_delivered(m.msgid):
            return
        if m.req_id:
            chats.note(m.msgid, _Seen(m.req_id, conversation, _now()))
        rows = []
        missed = ""
        # A group no bot takes is dropped by the host; its files are never fetched.
        files = m.attachments if takes_files(conversation, m.userid) else []
        for n, (att, aeskey) in enumerate(files[: kit_files.MAX_FILES_PER_MESSAGE]):
            fid = f"{m.msgid}-{n}"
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
                "message_id": m.msgid,
                "text": m.text + missed,
                "files": rows,
                # A single chat is addressed to the bot; WeCom delivers a group
                # message to an AI bot only when it is mentioned.
                "mentions_bot": True,
                "kind": "message",
                "is_bot": False,
                "ts": time.time(),
            }
        )

    async def keep_file(
        fid: str, conversation: str, name: str, mimetype: str, url: str, aeskey: str
    ) -> int | str:
        """Fetch one file into the store: its size when kept, else why not, in plain words."""
        from kiro_crew.wecom.media import WeComMediaError

        if store is None:
            return "this channel has no file store (CHANNEL_STATE_DIR)"
        kept = store
        try:
            data = await _media(url, aeskey, real, file_max, client.proxy)
        except WeComMediaError as exc:
            return str(exc)
        except Exception as exc:  # noqa: BLE001 - any failure must still deliver the message
            return f"the download failed ({type(exc).__name__})"
        meta = {"conversation": conversation, "name": name, "mimetype": mimetype}
        try:
            await anyio.to_thread.run_sync(kept.put, fid, data, meta)
        except (media_store.StoreError, OSError) as exc:
            return str(exc) if isinstance(exc, media_store.StoreError) else "it could not be saved"
        return len(data)

    client = WeComClient(bot_id=bot_id, secret=bot_secret, ws_url=url, on_message=on_message)

    async def sweep_store(kept: media_store.MediaStore) -> None:
        """At start and every hour: an idle store keeps nothing past its time."""
        while True:
            try:
                await anyio.to_thread.run_sync(kept.sweep)
            except OSError as exc:
                log("media_sweep_failed", error=type(exc).__name__)
            await anyio.sleep(media_store.SWEEP_S)

    def on_status(healthy: bool, reason: str) -> None:
        log("wecom_connected" if healthy else "wecom_disconnected", reason=reason)
        if "disconnected_event" in reason:
            # Another connection took this bot over. The client stopped and will not
            # fight it; a person decides, from the Bots page.
            _write_status(state_dir, TAKEN_OVER)
        elif "credentials rejected" in reason:
            # WeCom refused the Bot ID or Secret: the Bots page says so, not "Connected".
            _write_status(state_dir, CREDENTIALS_REJECTED)

    client.on_status = on_status

    @asynccontextmanager
    async def lifespan(_server: Any):  # type: ignore[no-untyped-def]
        async with anyio.create_task_group() as tg:
            await client.start()
            tg.start_soon(inbox.run)
            if store is not None:
                tg.start_soon(sweep_store, store)
            try:
                yield {}
            finally:
                tg.cancel_scope.cancel()
                await client.close()

    schemas: dict[str, tuple[str, frozenset[str]]] = {}
    mcp: MCPServer[Any] = MCPServer(
        "kirocrew-channel-wecom",
        version="0.1.0",
        instructions=INSTRUCTIONS.format(
            max_bytes=WECOM_MAX_REPLY_BYTES, keep_hours=int(media_store.KEEP_S // 3600)
        ),
        lifespan=lifespan,
        middleware=[Guard(keys, schemas, posting)],
    )

    async def push(conversation: str, text: str) -> None:
        chatid, chat_type = chat_of(conversation)
        if not chatid or not await client.send_proactive(chatid, text, chat_type=chat_type):
            raise ToolError(
                "WeCom did not take the message: not connected, refused, or this chat has "
                "not written to the bot yet"
            )

    @mcp.tool(
        description="Post a markdown message into a WeCom chat that has written to this bot before."
    )
    async def send_message(ctx: Context, conversation: str, text: str) -> dict[str, Any]:
        model_bot(keys, ctx)
        await push(conversation, _text(text, WECOM_MAX_REPLY_BYTES))
        return {"conversation": conversation}

    @mcp.tool(description="Answer one WeCom message in its chat.")
    async def reply_to_message(
        ctx: Context, conversation: str, message_id: str, text: str
    ) -> dict[str, Any]:
        model_bot(keys, ctx)
        content = _text(text, WECOM_MAX_REPLY_BYTES)
        seen = chats.messages.get(message_id)
        if (
            seen is None
            or seen.used
            or seen.conversation != conversation
            or _now() - seen.at > REPLY_WINDOW_S
        ):
            # No bubble to answer in (a restart, WeCom closed it, or one reply went
            # on it already): a push reaches the same chat. One reply per req_id,
            # because WeCom's answer names only the req_id: a late refusal of a first
            # reply would otherwise read as the second's and send it twice.
            await push(conversation, content)
            return {"conversation": conversation, "reply_to": message_id, "as": "push"}
        # One finished bubble on the message's own req_id. WeCom answers a refused
        # frame (rate limit, a closed callback) and is not documented to answer an
        # accepted one, so the reply waits a moment for a refusal, one at a time per
        # req_id since the refusal names only that, and a refused one is pushed.
        seen.used = True
        lock = chats.locks.setdefault(seen.req_id, anyio.Lock())
        async with lock:
            stream_id = f"kc-{message_id[-24:]}-{time.time_ns()}"
            if not await client.send_stream(seen.req_id, stream_id, content, finish=True):
                raise ToolError("WeCom is not connected right now")

            def turned_down() -> bool:
                return client.stream_had_rejection(stream_id) or client.stream_is_dead(stream_id)

            with anyio.move_on_after(REPLY_REFUSAL_WAIT_S):
                while not turned_down():
                    await anyio.sleep(0.05)
            refused = turned_down()
        if refused:
            await push(conversation, content)
            return {"conversation": conversation, "reply_to": message_id, "as": "push"}
        # Not refused within the wait: written and not turned down, which WeCom
        # does not confirm further. A later refusal is the client's own log line.
        log("reply_sent", message_id=message_id)
        return {"conversation": conversation, "reply_to": message_id, "as": "reply"}

    def folder_of(bot: str) -> Path:
        folder = file_dirs.get(bot)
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
        folder = folder_of(bot)
        if file_gate is None:
            raise ToolError("no file check is configured (CHANNEL_FILE_GATE), so no uploads")
        gate = file_gate

        def read() -> tuple[Path, bytes]:
            # A relative path is the work dir's; an absolute one stays as it is. The
            # host's file gate decides what may leave (outbox, workspace, no secret).
            return kit_files.gated_read(gate, bot, folder / path, file_max)

        try:
            target, data = await anyio.to_thread.run_sync(read)
        except kit_files.FileError as exc:
            raise ToolError(str(exc)) from None
        try:
            media_id = await client.upload_media(data, "file", target.name)
        except WeComUploadError as exc:
            raise ToolError(str(exc)) from None
        chatid, chat_type = chat_of(conversation)
        if not chatid or not await client.send_file_proactive(
            chatid, media_id, chat_type=chat_type
        ):
            raise ToolError("WeCom did not take the file message")
        log("file_upload", size=len(data))
        return {"name": target.name, "size": len(data), "conversation": conversation}

    @mcp.tool(
        description="Download a file a person posted (the id on its (file) line) into your work "
        f"dir's received/ folder; returns the local path. At most {file_max} bytes. A file is "
        f"kept for {int(media_store.KEEP_S // 3600)} hours after its message arrived."
    )
    async def download_file(ctx: Context, file_id: str) -> dict[str, Any]:
        bot = model_bot(keys, ctx)
        folder = folder_of(bot)
        found = await anyio.to_thread.run_sync(store.get, file_id) if store else None
        if found is None:
            raise ToolError(
                f"no file {file_id!r}: it is not from a message this server kept, or it was "
                f"deleted {int(media_store.KEEP_S // 3600)} hours after it arrived"
            )
        meta, data = found
        conversation = str(meta.get("conversation") or "")
        if posting.conversation_ok is not None and not await posting.conversation_ok(conversation):
            raise ToolError("this file is not in a conversation the policy allows")
        name = f"{kit_files.safe_name(file_id)}-{kit_files.safe_name(str(meta.get('name') or ''))}"
        try:
            got = await anyio.to_thread.run_sync(
                kit_files.write_received, folder, name, data, file_max
            )
        except kit_files.FileError as exc:
            raise ToolError(str(exc)) from None
        log("file_download", size=got["size"])
        return {**got, "file_id": file_id}

    add_harness_tools(mcp, keys, inbox, posting, secret, lambda: bot_id)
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
                blob = await resp.content.read(cap + 1)
    except aiohttp.ClientError as exc:
        raise WeComMediaError(f"media download failed: {type(exc).__name__}") from None
    if len(blob) > cap:
        raise WeComMediaError(f"media object exceeds {cap} bytes")
    return await anyio.to_thread.run_sync(decrypt_media, blob, key)
