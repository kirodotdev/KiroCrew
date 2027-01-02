"""The Slack channel MCP server: one long-lived process per Slack bot account.

Kiro Crew's channel host starts it with the Slack token in its environment and
talks to it over Streamable HTTP on loopback. A bot reaches it through Kiro
Crew's stdio facade with its own action key; Kiro Crew's events shim streams its
SEP-3415 events (``events.py``) with that bot's events key. No bot ever holds the
Slack token.

Environment (all set by the channel host):

* ``SLACK_ENV_FILE``: a ``KEY=value`` file (mode 0600, owner only) holding
  ``SLACK_BOT_TOKEN`` and, for real Slack, ``SLACK_APP_TOKEN``. This process
  reads it; the gateway config then names only a path, never a token.
* ``SLACK_BOT_TOKEN``: the bot token, when no file is named (the fake Slack runs).
  Tokens are read once, then removed from ``os.environ``.
* ``CHANNEL_REAL=1``: talk to real Slack. The Web API base is
  ``https://slack.com/api/`` and inbound is Socket Mode (``socket_feed``), which
  needs ``SLACK_APP_TOKEN`` (``xapp-``, scope ``connections:write``). Off by
  default.
* ``SLACK_API_BASE``: without ``CHANNEL_REAL``, a loopback ``http://`` fake
  Slack, whose ``events.poll`` stands in for Socket Mode.
* ``SLACK_SEED_SINCE_S``: real Slack only, default 0. On start, read this many
  seconds of history in each public channel and DM the bot is in and holds no
  mark for, so a message sent before the first start is not missed.
* ``SLACK_BOT_USER_ID``: the bot's own user id, so its echoes are dropped. Real
  Slack reads it from ``auth.test`` when unset.
* ``CHANNEL_ACCOUNT``, ``CHANNEL_PORT``, ``CHANNEL_STATE_DIR``.
* ``CHANNEL_TYPE``: the ``channels`` policy member the host gates this server by.
  On real Slack it must be ``slack``: an entry named otherwise would be asked of
  another member's policy, outside an administrator's Slack deny and posture.
* ``CHANNEL_ACTION_KEYS`` / ``CHANNEL_EVENT_KEYS``: JSON ``{key: bot}``.
* ``CHANNEL_UI_KEYS``: JSON ``{key: label}``, the host's keys for the dashboard's
  own tools (``channel_list``, ``private_line``); unset, there are none.
* ``CHANNEL_ALLOW_SENDERS``: JSON ``{bot: [slack user id, ...]}``; deny by default.
* ``CHANNEL_CONVERSATIONS``: shared servers, and one entry of several bots one of which
  listening rules read, only; JSON ``{bot: [conversation id, ...]}``;
  an empty list takes conversations no bot lists. Unset leaves admission sender-only.
* ``CHANNEL_LISTEN``: JSON ``{bot: listen}``, the bots read by their Slack listening
  rules (``kiro_crew.channel_host.listening``; set only while
  ``channel_servers.slack_listen_rules`` is on). Such a bot's ``CHANNEL_ALLOW_SENDERS``
  is empty and its ``CHANNEL_CONVERSATIONS`` the rules' placeholder, which routing
  here ignores for it. A value this server cannot read hears nobody; over the relay
  none is read (``unsupported_filter``). Followed threads are kept in
  ``follows.json`` beside the inbox (``follows``).
* ``CHANNEL_WORK_DIRS``: JSON ``{bot: absolute dir}``, each bot's session work dir
  under the workspace root. ``download_file`` writes only to its ``received/``, and
  a relative ``upload_file`` path is read from it. A bot not named gets a refusal.
* ``CHANNEL_FILE_GATE``: JSON ``{argv, env}``, the command that runs Kiro Crew's
  file_send gate (``files.gated_read``). Every upload passes it; unset, uploads are
  refused.
* ``CHANNEL_POSTURE_GATE``: JSON ``{argv, env}``, the command that asks Kiro Crew's
  ``channels.posture`` ceiling for the workspace and organization the token signed
  in to. Real Slack refuses to start without its yes.
* ``CHANNEL_FILE_MAX_BYTES``: cap on one upload or download, default 20 MB.
* ``CHANNEL_SLACK_RELAY_URL`` / ``CHANNEL_SLACK_RELAY_KEY``: set by the host when
  the Crew's Slack runs over the Kiro relay (``kiro_crew.channel_host.slack_relay``).
  With ``CHANNEL_REAL=1``, this server then holds no Slack token and opens no
  Socket Mode: the gateway's loopback door is its Web API base, takes the key as
  its token, sends each call on through the relay's shared app, and serves the
  relayed envelopes as ``events.poll`` (``relay_feed``). Files are off (the relay
  carries none).
"""

from __future__ import annotations

import json
import logging
import time
import urllib.parse
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import anyio
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from slack_sdk.errors import SlackApiError
from slack_sdk.http_retry.builtin_handlers import (
    ConnectionErrorRetryHandler,
    RateLimitErrorRetryHandler,
)
from slack_sdk.web import WebClient

from kiro_crew.channel_host import listening
from kirocrew_channel_kit import files as kit_files
from kirocrew_channel_kit.events import ChannelEvents
from kirocrew_channel_kit.guard import AUDIENCE_HARNESS, Guard, Keys, Posting, request_headers
from kirocrew_channel_kit.harness import (
    _LOG_TIME,
    add_set_posting,
    fill_schemas,
    json_env,
    log,
    model_bot,
)
from kirocrew_channel_kit.harness import read_env_file as _read_env_file
from kirocrew_channel_kit.harness import (
    redactor,
)
from kirocrew_channel_kit.inbox import Inbox, _hears
from kirocrew_channel_kit.posture import PostureGate
from kirocrew_channel_slack import channel_list, private_line
from kirocrew_channel_slack import files as slack_files
from kirocrew_channel_slack import markdown as slack_md
from kirocrew_channel_slack.events import InboxSource
from kirocrew_channel_slack.follows import Follows
from kirocrew_channel_slack.status import keep_status

REAL_BASE = "https://slack.com/api/"
#: agents.sessions.setStatus states the built-in Slack sends
#: (slack/agent_sessions/status.py); Slack's fourth, closed, is not offered.
SESSION_STATUSES = frozenset({"active", "processing", "suspended"})
#: Slack's limit on a session title.
TITLE_MAX = 200
INSTRUCTIONS = (
    "Slack. A conversation is a Slack channel or DM id, as the message you got names it. "
    "A message may name its channel (#name, or @person for a DM) and its sender (a name in "
    "parentheses after the id). Names are for memory and addressing and anyone can change "
    "theirs; the ids decide who someone is and which conversation it is. "
    "Threads exist: reply_in_thread with a top-level message id opens a thread under it. "
    "Text you write outside a tool call reaches no one on Slack: answer a message with "
    "reply_in_thread in its thread (its thread id, else its own message id). A thread is about one topic: post news "
    "about another topic in that topic's own thread or the channel, not where you were asked. "
    "Reactions, edits of your own messages, history and threads exist{search}. "
    "Your messages render standard Markdown: **bold**, headings, lists, [text](url) links, "
    "code blocks and pipe tables show as such; <@U…> mentions and <#C…> channel links work "
    "too. A message past 12,000 characters is posted as several messages. "
    "{session}"
    "{files}"
    "Inbound lines start with (reaction), (button), (stop) or (title) when they are "
    "not a message; (stop) means the person pressed Stop: end the work you are doing. "
    "There are no polls, no scheduled messages and no message deletes here."
)
FILES_HELP = (
    "A person's attached file shows as a (file) line with its id; download_file saves it "
    "in your work dir's received/ folder, and upload_file posts a file from your work dir, "
    "the outbox or the workspace; a file holding a credential is refused. "
)
#: This Slack reaches the bot through the Kiro relay, which carries no file.
RELAY_FILES_HELP = (
    "A person's attached file shows as a (file) line; files cannot be fetched or sent here. "
)
#: The host's relay door (``kiro_crew.channel_host.slack_relay``): address and key.
RELAY_URL_ENV = "CHANNEL_SLACK_RELAY_URL"
RELAY_KEY_ENV = "CHANNEL_SLACK_RELAY_KEY"
#: Web API methods sent as a form body; real Slack reads these only that way.
_FORM_METHODS = frozenset({"conversations.history", "conversations.replies", "search.messages"})
#: Methods that post or rewrite message text; each is sent with unfurls off.
_POST_METHODS = frozenset({"chat.postMessage", "chat.update"})
#: How often a rate-limited (HTTP 429) call is retried after its ``Retry-After``.
_RATE_RETRIES = 3
#: How often a call whose connection dropped is retried, half a second apart.
_CONNECT_RETRIES = 2
#: The errors ``_post`` names for a dropped connection, as slack_sdk's handler retries.
_CONNECTION_ERRORS = frozenset({"URLError", "ConnectionResetError", "RemoteDisconnected"})
#: How long an upload waits for the edit that formats its comment. Short, since a call
#: that outlives the bot's own timeout reads as a failed upload and is sent again.
_COMMENT_EDIT_S = 10.0
# Only the optional edit may stop waiting for an in-flight policy or SDK call.
_COMMENT_EDIT = ContextVar("slack_comment_edit", default=False)
#: Why a further write in one call is refused: the grant or the conversation is gone.
_REVOKED = "Kiro Crew's policy does not let this bot use this channel now"
#: Token names read from ``SLACK_ENV_FILE``; any other line is ignored.
_TOKEN_NAMES = ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN")


def quiet_sdk_log() -> None:
    """``slack_sdk``'s own log: warnings and errors only, each with its time.

    Below that it writes a line for every retry of a rate-limited call and several
    for every reconnect, which a link that keeps breaking turns into the whole log.
    The server logs one line of its own for a reconnect and for a backfill.
    """
    sdk = logging.getLogger("slack_sdk")
    sdk.setLevel(logging.WARNING)
    if not sdk.handlers:
        handler = logging.StreamHandler()  # stderr: the host's server.log
        formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s", _LOG_TIME)
        formatter.converter = time.gmtime
        handler.setFormatter(formatter)
        sdk.addHandler(handler)
        sdk.propagate = False


def web_client(
    base: str, token: str, retries: bool = True, rate_limit: bool = True, timeout: int = 45
) -> WebClient:
    """The official client: it waits out an HTTP 429's ``Retry-After`` and retries,
    and retries a dropped connection twice.

    *retries* False leaves both to the caller, which posts and edits need: they ask
    Kiro Crew's policy again before each resend (``SlackApi.web_call``). *rate_limit*
    False leaves only the 429 to the caller, which the backfill's reads need: its
    first 429 ends the pass (``SocketFeed``).
    """
    handlers: list[Any] = []
    if retries:
        handlers = [ConnectionErrorRetryHandler(max_retry_count=_CONNECT_RETRIES)]
    if retries and rate_limit:
        handlers.append(RateLimitErrorRetryHandler(max_retry_count=_RATE_RETRIES))
    return WebClient(
        token=token, base_url=base.rstrip("/") + "/", timeout=timeout, retry_handlers=handlers
    )


class SlackApi:
    def __init__(self, client: WebClient, post_client: WebClient | None = None):
        self.client = client
        #: The client for posts and edits: no 429 retry of its own (see ``web_call``).
        self.post_client = post_client or client

    def _post(self, method: str, body: dict[str, Any]) -> dict[str, Any]:
        clean = {k: v for k, v in body.items() if v is not None}
        if method in _POST_METHODS:
            # Slack fetches a link it unfurls with no one clicking it, so a URL the
            # bot was talked into posting would carry its query to that host.
            clean.update(unfurl_links=False, unfurl_media=False)
        try:
            if method in _FORM_METHODS:
                r = self.client.api_call(method, data={k: str(v) for k, v in clean.items()})
            else:
                client = self.post_client if method in _POST_METHODS else self.client
                r = client.api_call(method, json=clean)
            return dict(r.data) if isinstance(r.data, dict) else {"ok": False}
        except SlackApiError as exc:
            if exc.response.status_code == 429:
                wait = str(exc.response.headers.get("Retry-After", "1")).strip()
                return {"ok": False, "error": "ratelimited", "retry_after": wait}
            return {"ok": False, "error": exc.response.get("error", "failed")}
        except Exception as exc:  # noqa: BLE001 - network errors become a tool error, never a crash
            return {"ok": False, "error": type(exc).__name__}

    async def web_call(
        self,
        method: str,
        may: Callable[[], Awaitable[bool]] | None = None,
        **body: Any,
    ) -> dict[str, Any]:
        """One Web API call. A post or edit that Slack rate-limits, or whose connection
        drops, is resent here, and only while *may* (Kiro Crew's policy) still says yes."""
        rate, conn = 0, 0
        while True:
            r = await anyio.to_thread.run_sync(
                self._post, method, body, abandon_on_cancel=_COMMENT_EDIT.get()
            )
            error = r.get("error")
            if method not in _POST_METHODS or r.get("ok"):
                break
            if error == "ratelimited" and rate < _RATE_RETRIES:
                rate += 1
                wait = r.get("retry_after", "1")
                # ``isdigit`` alone passes "²" and digit runs ``int`` refuses.
                whole = wait.isascii() and wait.isdigit() and len(wait) <= 18
                await anyio.sleep(min(int(wait) if whole else 1, 120))
            elif error in _CONNECTION_ERRORS and conn < _CONNECT_RETRIES:
                conn += 1
                await anyio.sleep(0.5)
            else:
                break
            if may is not None and not await may():
                raise ToolError(_REVOKED)
        if not r.get("ok"):
            raise ToolError(f"slack {method}: {r.get('error', 'failed')}")
        return r


def read_env_file(path: Path) -> dict[str, str]:
    """Tokens from a ``KEY=value`` file only its owner can read. Values are never logged."""
    return _read_env_file(path, _TOKEN_NAMES)


def _vet_base(base: str, real: bool) -> str:
    """The Web API base to use: real Slack's own, or a loopback fake."""
    if real:
        if base and base.rstrip("/") + "/" != REAL_BASE:
            raise SystemExit(f"CHANNEL_REAL=1 talks to {REAL_BASE} only; unset SLACK_API_BASE")
        return REAL_BASE
    parsed = urllib.parse.urlsplit(base)
    loopback = parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1")
    if not loopback:
        raise SystemExit(
            "SLACK_API_BASE must be a loopback http:// fake Slack unless CHANNEL_REAL=1"
        )
    return base


def _vet_relay_base(base: str) -> str:
    """The relay door's address: the gateway's own, on loopback ``http://`` only."""
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit(f"{RELAY_URL_ENV} must be the gateway's loopback http:// door")
    return base


#: The ``channels`` member this server is, whatever its entry is called.
CHANNEL_MEMBER = "slack"


class ReplyGrants:
    """Where each bot may speak in reply-only mode (``SLACK_REPLY_ONLY=1``).

    A message opens its conversation, thread and message only for the bots that
    hear its sender (``_hears``: ``"*"`` is every person, a bot author only when
    listed), so another bot's sender or an integration's post opens nothing.
    """

    def __init__(
        self,
        allow: Mapping[str, list[str]],
        hears: Callable[[str, dict[str, Any]], bool] | None = None,
    ) -> None:
        self.hears = {bot: frozenset(users) for bot, users in allow.items()}
        #: The server's one hearing answer (``Inbox.hears``), else the lists above.
        self._hears_fn = hears
        self.threads: dict[str, set[tuple[str, str]]] = defaultdict(set)
        self.posts: dict[str, set[tuple[str, str]]] = defaultdict(set)
        self.targets: dict[str, set[tuple[str, str]]] = defaultdict(set)
        self.conversations: dict[str, set[str]] = defaultdict(set)
        self.files: dict[str, set[str]] = defaultdict(set)

    def note(self, data: dict[str, Any]) -> None:
        if data.get("kind", "message") != "message":
            return
        conv = data["conversation_id"]
        try:
            files = [str(f["id"]) for f in json.loads(data.get("files") or "[]")]
        except (ValueError, TypeError, KeyError):
            files = []
        for bot, allowed in self.hears.items():
            if self._hears_fn(bot, data) if self._hears_fn else _hears(allowed, data):
                self.threads[bot].add((conv, data["thread_id"] or data["message_id"]))
                self.targets[bot].add((conv, data["message_id"]))
                self.conversations[bot].add(conv)
                self.files[bot].update(files)

    def own(self, bot: str, conv: str, ts: str) -> None:
        self.posts[bot].add((conv, ts))

    def file_ok(self, bot: str, file_id: str) -> bool:
        return file_id in self.files[bot]

    def allows(self, bot: str, kind: str, conv: str, ts: str) -> bool:
        return {
            "send": conv in self.conversations[bot],
            "reply": (conv, ts) in self.threads[bot] or conv in self.conversations[bot],
            "edit": (conv, ts) in self.posts[bot],
            "react": (conv, ts) in self.targets[bot] or (conv, ts) in self.posts[bot],
        }[kind]


def _listen_rules(
    env: Mapping[str, str], relay: bool, bots: set[str]
) -> dict[str, listening.ListenRules]:
    """The bots ``CHANNEL_LISTEN`` reads by listening rules; a bot whose value does not
    parse is left out, and hears nobody by its empty sender list."""
    raw = json_env(env, "CHANNEL_LISTEN") if env.get("CHANNEL_LISTEN") else {}
    if raw and relay:
        log("listen_refused", reason="unsupported_filter")
        return {}
    out: dict[str, listening.ListenRules] = {}
    for bot, value in raw.items():
        try:
            if str(bot) in bots:
                out[str(bot)] = listening.parse(value)
        except listening.ListenError:
            log("listen_refused", bot=str(bot), reason="invalid_listen")
    return out


def _router(
    conversations: Mapping[str, Any], rules: Mapping[str, listening.ListenRules]
) -> Callable[[dict[str, Any]], list[str]] | None:
    """On a shared server (*conversations* set), the bots that take an event's
    conversation, each read in its own shape (``listening.route``)."""
    if not conversations:
        return None
    claimed = {
        str(bot): listening.claims([str(c) for c in ids], rules.get(str(bot)))
        for bot, ids in conversations.items()
    }

    def route(data: dict[str, Any]) -> list[str]:
        conversation = str(data.get("conversation_id") or "")
        # As ``ServerSpec.direct``: a group DM goes to the DM taker once rules are in.
        direct = listening.place(data) in (listening.DM, listening.GROUP_DM)
        return listening.route(claimed, conversation, direct)

    return route


def create_server(env: Mapping[str, str], secret: bytes = b"") -> MCPServer[Any]:
    """The server for *env*. *secret* is what this process handed the host
    (``owner.host_secret``, empty for none): it vouches for each events answer under it."""
    real = env.get("CHANNEL_REAL") == "1"
    if real and env.get("CHANNEL_TYPE") != CHANNEL_MEMBER:
        # The host gates and posture-checks an entry by its channel_type; a real
        # Slack server under any other member would escape the Slack policy.
        raise SystemExit(
            f"this server speaks Slack: set channel_type to {CHANNEL_MEMBER!r} in its entry"
        )
    relay = bool(env.get(RELAY_URL_ENV))
    if relay and not real:
        raise SystemExit(f"{RELAY_URL_ENV} is for a real Slack entry (CHANNEL_REAL=1)")
    if relay:
        # The relay's shared app holds the Slack token; this server holds only the
        # door's key, which reaches the channels its bots claim and nothing else.
        tokens = {n: "" for n in _TOKEN_NAMES}
        token = env.get(RELAY_KEY_ENV, "")
        if not token:
            raise SystemExit(f"{RELAY_KEY_ENV} is not set")
        base = _vet_relay_base(env[RELAY_URL_ENV])
    else:
        tokens = {n: env.get(n, "") for n in _TOKEN_NAMES}
        if env.get("SLACK_ENV_FILE"):
            tokens.update(read_env_file(Path(env["SLACK_ENV_FILE"])))
        token = tokens["SLACK_BOT_TOKEN"]
        if not token:
            raise SystemExit("SLACK_BOT_TOKEN is not set (env or SLACK_ENV_FILE)")
        if real and not tokens["SLACK_APP_TOKEN"]:
            raise SystemExit("CHANNEL_REAL=1 needs SLACK_APP_TOKEN (xapp-, connections:write)")
        base = _vet_base(env.get("SLACK_API_BASE", ""), real)
    client = web_client(base, token)
    api = SlackApi(client, web_client(base, token, retries=False))
    share_client = web_client(base, token, rate_limit=False, timeout=int(slack_files.SHARE_WAIT_S))
    try:
        auth = client.auth_test()
    except SlackApiError as exc:
        raise SystemExit(f"slack auth.test: {exc.response.get('error')}") from None
    posture = (
        PostureGate(kit_files.file_gate(env.get("CHANNEL_POSTURE_GATE", ""))) if real else None
    )
    if posture is not None and not posture.admit_account(
        {
            "allowed_team_ids": str(auth.get("team_id") or ""),
            "allowed_enterprise_ids": str(auth.get("enterprise_id") or ""),
        }
    ):
        # The administrator's channels.posture.slack ceiling names the workspaces
        # and organizations this channel may sign in to; this token's is not one.
        raise SystemExit("this Slack workspace is not permitted by the channels policy")
    if posture is not None:
        posture.exit_when_account_revoked()
    bot_user = env.get("SLACK_BOT_USER_ID", "") or str(auth.get("user_id") or "")
    workspace = str(auth.get("enterprise_id") or auth.get("team_id") or "")
    # The scopes the install really holds, as the built-in Slack reads them
    # (slack/scope_probe.py): auth.test's x-oauth-scopes header.
    headers = {str(k).lower(): str(v) for k, v in (auth.headers or {}).items()}
    scopes = frozenset(s.strip() for s in headers.get("x-oauth-scopes", "").split(",") if s.strip())
    keys = Keys(
        json_env(env, "CHANNEL_ACTION_KEYS"),
        json_env(env, "CHANNEL_EVENT_KEYS"),
        json_env(env, "CHANNEL_UI_KEYS"),
    )
    posting = Posting(
        redactor(real, "Slack"),
        # Every conversation a bot names on real Slack is asked of the posture's
        # allowed_channel_ids, as the built-in Slack asks of each read and write.
        (
            (
                lambda conv: anyio.to_thread.run_sync(
                    posture.conversation, conv, abandon_on_cancel=_COMMENT_EDIT.get()
                )
            )
            if posture is not None
            else None
        ),
    )
    allow = {
        str(b): [str(u) for u in users]
        for b, users in json_env(env, "CHANNEL_ALLOW_SENDERS").items()
    }
    state_dir = Path(env["CHANNEL_STATE_DIR"]) if env.get("CHANNEL_STATE_DIR") else None
    if state_dir:
        state_dir.mkdir(parents=True, exist_ok=True)
    # The app's own posts: under its user id, or under its bot id when Slack names
    # no user. ``"*"`` hears every other bot, so both are dropped.
    own = frozenset(u for u in (bot_user, str(auth.get("bot_id") or "")) if u)
    feed: Any = None
    # Reply-only mode (SLACK_REPLY_ONLY=1): the bot sees every message from an
    # allowed person and decides itself whether to speak, but only where a person
    # spoke: in a conversation or thread it got a message from, editing only what it
    # posted and reacting only on those messages or its own.
    reply_only = env.get("SLACK_REPLY_ONLY") == "1"
    rules = _listen_rules(env, relay, set(allow))
    follows = Follows(state_dir / "follows.json" if state_dir else None, log=log)
    #: On a shared server with a bot read by rules, the bots an event's conversation
    #: goes to; None elsewhere.
    router = _router(json_env(env, "CHANNEL_CONVERSATIONS"), rules) if rules else None

    def settle(data: dict[str, Any]) -> dict[str, Any]:
        """*data* with the conversation kind it will be read by everywhere: its own, or
        for a row that named none (an ``app_mention`` first in a conversation) what
        this feed has learned of it since, from the typed copy. The queue keeps the
        result (the Inbox's *fill*), so the routing here, the follow marks and the
        gateway's delivery and Stop gates all read one kind.

        shortcut: a mention that reaches the queue before its typed copy in a
        conversation never seen reads as no kind (``listening.decide``: heard where the
        rules name the id, else a knock), and the typed copy, a duplicate, is not taken
        again; a later mention is typed."""
        learned = getattr(feed, "conv_types", None)
        if data.get("channel_kind") or not isinstance(learned, dict):
            return data
        return {**data, "channel_kind": learned.get(data.get("conversation_id"), "")}

    def hears(bot: str, data: dict[str, Any]) -> bool:
        """The one answer to whether *bot* hears *data* (``listening.hears``): on a
        shared server only a bot the conversation goes to, so the queue, the reply-only
        grants and the follow marks never see another bot's conversation."""
        # The kind the queue settled and kept (``settle``, the Inbox's *fill*), even an
        # empty one: looked up again here, a typed copy learned since would let a poll
        # judge a kept event by another kind than its admission did.
        if router is not None and bot not in router(data):
            return False
        return (
            listening.hears(
                frozenset(allow.get(bot, ())),
                rules.get(bot),
                data,
                lambda conv, thread, at: follows.followed(bot, conv, thread, at),
                lambda conv, thread, user: follows.participant(bot, conv, thread, user),
            )
            == listening.DELIVER
        )

    def note_follows(data: dict[str, Any]) -> None:
        """Mark the threads a delivered message opens or joins, before the inbox saves it."""
        if data.get("kind", "message") != "message":
            return
        conv = str(data.get("conversation_id") or "")
        key = str(data.get("thread_id") or data.get("message_id") or "")
        user = str(data.get("user_id") or "")
        for bot in rules:
            if not hears(bot, data):
                continue
            if data.get("is_mention") == "true" or listening.place(data) == listening.DM:
                follows.mark(bot, conv, key, listening.event_time(data), user)
            else:
                follows.wrote(bot, conv, key, user, listening.event_time(data))

    # shortcut: kept in memory and rebuilt from the inbox's pending messages, so
    # after a restart the bot cannot edit or react on posts it made before it;
    # persist beside the inbox if that matters.
    grants = ReplyGrants(allow, hears) if rules else ReplyGrants(allow)
    file_dirs = kit_files.work_dirs(env.get("CHANNEL_WORK_DIRS", ""))
    file_gate = kit_files.file_gate(env.get("CHANNEL_FILE_GATE", ""))
    file_max = int(env.get("CHANNEL_FILE_MAX_BYTES") or kit_files.DEFAULT_MAX_BYTES)
    file_hosts = frozenset(
        {slack_files.SLACK_FILE_HOST}
        if real
        else {urllib.parse.urlsplit(base).hostname or "127.0.0.1"}
    )

    def _check(bot: str, kind: str, conv: str, ts: str) -> None:
        if reply_only and not grants.allows(bot, kind, conv, ts):
            raise ToolError(
                f"not allowed here: this bot may {kind} only in a conversation a person "
                "it hears wrote in, on its own posts or on such a person's message"
            )

    async def fetch(offset: int) -> list[dict[str, Any]]:
        if feed is not None:
            return list(await feed.fetch(offset))
        try:
            r = await api.web_call("events.poll", offset=offset, timeout_s=20)
        except ToolError:
            await anyio.sleep(1.0)
            return []
        # The fake Slack's answer to this process, as a socket envelope is.
        return [{**u, "live": True} for u in r.get("updates") or []]

    inbox = Inbox(
        "slack",
        env.get("CHANNEL_ACCOUNT", "default"),
        fetch,
        allow,
        state_dir / "inbox.json" if state_dir else None,
        own,
        log,
        on_event=lambda event: (note_follows(event["data"]), grants.note(event["data"])),
        # Over the relay the queue waits for the gateway's workspace gate: the
        # messages restored just above would otherwise start a turn before it ran.
        held=relay,
        conversations=(
            json_env(env, "CHANNEL_CONVERSATIONS") if "CHANNEL_CONVERSATIONS" in env else None
        ),
        bot_hears=hears if rules else None,
        route=router,
        fill=settle if rules else None,
    )
    if relay:
        from kirocrew_channel_slack.relay_feed import RelayFeed

        feed = RelayFeed(
            api.web_call,
            client,
            bot_user,
            state_dir / "socket-journal.jsonl" if state_dir else None,
            inbox.fetched,
            log,
            str(auth.get("team_id") or ""),
            inbox.admit,
        )
    elif real:
        from kirocrew_channel_slack.socket_feed import SocketFeed

        feed = SocketFeed(
            tokens["SLACK_APP_TOKEN"],
            client,
            bot_user,
            state_dir / "socket-journal.jsonl" if state_dir else None,
            inbox.fetched,
            log,
            float(env.get("SLACK_SEED_SINCE_S") or 0),
            str(auth.get("team_id") or ""),
            web_client(base, token, rate_limit=False),
        )

    @asynccontextmanager
    async def lifespan(_server: Any):  # type: ignore[no-untyped-def]
        async with anyio.create_task_group() as tg:
            if state_dir is not None:
                # Before anything listens, so this start's word replaces an earlier run's.
                await tg.start(keep_status, None if relay else feed, state_dir, log)
            if feed is not None:
                await anyio.to_thread.run_sync(feed.start)
            if relay:
                tg.start_soon(feed.pump)
            tg.start_soon(inbox.run)
            try:
                yield {}
            finally:
                tg.cancel_scope.cancel()
                if feed is not None:
                    feed.stop()

    def events_bot(ctx: Any) -> str | None:
        who = keys.lookup(request_headers(ctx))
        return who[0] if who is not None and who[1] == AUDIENCE_HARNESS else None

    # The host believes ``live`` and ``workspace`` only with this: a MAC under the
    # secret this process handed it, over the request's own nonce and each answer.
    from kiro_crew.channel_host.shim import frame_mac

    def sign(nonce: str, n: int, method: str, params: dict[str, Any]) -> str:
        return frame_mac(secret, nonce, n, method, params)

    schemas: dict[str, tuple[str, frozenset[str]]] = {}
    mcp: MCPServer[Any] = MCPServer(
        "kirocrew-channel-slack",
        version="0.1.0",
        instructions=INSTRUCTIONS.format(
            search="" if real else ", and search",
            files=RELAY_FILES_HELP if relay else FILES_HELP,
            session=(
                "This is a Slack agent app: set_session_status shows working, waiting or "
                "idle on the thread, and can rename it. "
                if "assistant:write" in scopes
                else ""
            ),
        ),
        lifespan=lifespan,
        middleware=[Guard(keys, schemas, posting)],
        # The workspace is the organization, else the team, this token signed in to.
        extensions=[
            ChannelEvents(InboxSource(inbox, workspace), events_bot, sign if secret else None)
        ],
    )

    def bot_of(ctx: Context) -> str:
        return model_bot(keys, ctx)

    async def write(bot: str, method: str, body: dict[str, Any], **where: Any) -> dict[str, Any]:
        """One post or edit; a block Slack refuses is sent again as its text alone."""

        def may() -> Awaitable[bool]:
            return posting.may_write(bot, where["channel"])

        try:
            return await api.web_call(method, may, **where, **body)
        except ToolError as exc:
            if (
                not body.get("blocks")
                or str(exc).rsplit(": ", 1)[-1] not in slack_md.BLOCK_REFUSALS
            ):
                raise
            if not await posting.may_write(bot, where["channel"]):
                raise ToolError(_REVOKED) from None
            # An edit clears the refused message's old blocks; a new post has none.
            cleared = {"blocks": []} if method == "chat.update" else {}
            return await api.web_call(method, may, **where, text=body["text"], **cleared)

    def own(bot: str, conversation: str, ts: str, thread_id: str | None) -> None:
        """The Bot posted message *ts*: it may edit and react on it, and under listening
        rules its thread (*thread_id*, else the post's own) is followed from Slack's own
        time for it."""
        grants.own(bot, conversation, ts)
        if bot in rules:
            try:
                at = float(ts)
            except ValueError:
                at = time.time()
            follows.mark(bot, conversation, thread_id or ts, at)

    async def post(
        bot: str, conversation: str, text: str, fmt: str, thread_id: str | None = None
    ) -> list[str]:
        """Post *text*, cut into several messages when it passes the block cap."""
        try:
            parts = slack_md.bodies(text, fmt)
        except ValueError as exc:
            raise ToolError(str(exc)) from None
        ids: list[str] = []
        for body in parts:
            if ids and not await posting.may_write(bot, conversation):
                # Kiro Crew revoked posting while the earlier parts were in flight.
                raise ToolError(
                    f"{_REVOKED}; parts 1-{len(ids)} of {len(parts)} were posted first "
                    f"(message_ids {', '.join(ids)})"
                )
            try:
                r = await write(
                    bot, "chat.postMessage", body, channel=conversation, thread_ts=thread_id
                )
            except ToolError as exc:
                if not ids:
                    raise
                # The parts already posted stay; say which, so a retry sends only the rest.
                raise ToolError(
                    f"{exc}; parts 1-{len(ids)} of {len(parts)} were posted first "
                    f"(message_ids {', '.join(ids)})"
                ) from None
            ids.append(str(r.get("ts")))
            own(bot, conversation, ids[-1], thread_id)
        return ids

    fmt_help = (
        " format: markdown (default; standard Markdown, tables render) or mrkdwn "
        "(Slack's classic text)."
    )

    @mcp.tool(
        description="Post a new top-level message in a Slack conversation."
        + (" Only where a person wrote." if reply_only else "")
        + fmt_help
    )
    async def send_message(
        ctx: Context, conversation: str, text: str, format: str = slack_md.FORMAT_MARKDOWN
    ) -> dict[str, Any]:
        bot = bot_of(ctx)
        _check(bot, "send", conversation, "")
        ids = await post(bot, conversation, text, format)
        out: dict[str, Any] = {"message_id": ids[0], "conversation": conversation}
        if len(ids) > 1:
            out["message_ids"] = ids
        return out

    @mcp.tool(
        description="Reply in a Slack thread. thread_id is the id of the thread's top-level message; "
        "passing a top-level message that has no thread yet opens one under it." + fmt_help
    )
    async def reply_in_thread(
        ctx: Context,
        conversation: str,
        thread_id: str,
        text: str,
        format: str = slack_md.FORMAT_MARKDOWN,
    ) -> dict[str, Any]:
        bot = bot_of(ctx)
        _check(bot, "reply", conversation, thread_id)
        ids = await post(bot, conversation, text, format, thread_id)
        out: dict[str, Any] = {
            "message_id": ids[0],
            "conversation": conversation,
            "thread_id": thread_id,
        }
        if len(ids) > 1:
            out["message_ids"] = ids
        return out

    @mcp.tool(description="Edit a message this bot posted." + fmt_help)
    async def update_message(
        ctx: Context,
        conversation: str,
        message_id: str,
        text: str,
        format: str = slack_md.FORMAT_MARKDOWN,
    ) -> dict[str, Any]:
        bot = bot_of(ctx)
        _check(bot, "edit", conversation, message_id)
        try:
            body = slack_md.update_body(text, format)
        except ValueError as exc:
            raise ToolError(str(exc)) from None
        await write(bot, "chat.update", body, channel=conversation, ts=message_id)
        return {"ok": True}

    @mcp.tool(
        description="Add an emoji reaction to a message. emoji is the name without colons, e.g. 'eyes'."
    )
    async def add_reaction(
        ctx: Context, conversation: str, message_id: str, emoji: str
    ) -> dict[str, Any]:
        _check(bot_of(ctx), "react", conversation, message_id)
        await api.web_call(
            "reactions.add", channel=conversation, timestamp=message_id, name=emoji.strip(":")
        )
        return {"ok": True}

    @mcp.tool(
        description="Read the latest top-level messages of a Slack conversation, newest first."
    )
    async def read_history(ctx: Context, conversation: str, limit: int = 20) -> dict[str, Any]:
        bot_of(ctx)
        r = await api.web_call(
            "conversations.history", channel=conversation, limit=max(1, min(limit, 200))
        )
        return {"messages": private_line.without_lines(r.get("messages", []))}

    @mcp.tool(description="Read the messages of one Slack thread, oldest first.")
    async def read_thread(
        ctx: Context, conversation: str, thread_id: str, limit: int = 50
    ) -> dict[str, Any]:
        bot_of(ctx)
        r = await api.web_call(
            "conversations.replies",
            channel=conversation,
            ts=thread_id,
            limit=max(1, min(limit, 200)),
        )
        return {"messages": private_line.without_lines(r.get("messages", []))}

    def folder_of(bot: str) -> Path:
        folder = file_dirs.get(bot)
        if folder is None:
            raise ToolError("this bot has no work dir (CHANNEL_WORK_DIRS), so no file tools")
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    async def format_comment(
        bot: str, conversation: str, message_id: str, body: dict[str, Any]
    ) -> None:
        """Edit an upload's comment, posted as text, into its ``markdown`` block.

        ``files.completeUploadExternal`` takes ``blocks`` but fails on a ``markdown`` one
        (slackapi/python-slack-sdk#1756) with ``internal_error``, after which the file may
        or may not be up, so the block is never sent there. The upload has already succeeded.
        """
        error = "timeout"
        with anyio.move_on_after(_COMMENT_EDIT_S):
            token = _COMMENT_EDIT.set(True)
            try:
                if not await posting.may_write(bot, conversation):
                    raise ToolError(_REVOKED)
                await api.web_call(
                    "chat.update",
                    lambda: posting.may_write(bot, conversation),
                    channel=conversation,
                    ts=message_id,
                    **body,
                )
                return
            except ToolError as exc:
                error = str(exc)
            finally:
                _COMMENT_EDIT.reset(token)
        log("file_comment_edit_unconfirmed", conversation=conversation, error=error)

    @mcp.tool(
        description="Upload a file into a Slack conversation, or into a thread when thread_id "
        "is given. path is relative to your work dir, or absolute under the outbox or the "
        f"workspace. Kiro Crew's file_send check runs first; at most {file_max} bytes. "
        "comment is the post's text, standard Markdown up to 12,000 characters. "
        "message_id is the post's id, for update_message; null means the file was posted but "
        "Slack did not give the id in time, so its comment shows as plain text; do not upload "
        "it again."
    )
    async def upload_file(
        ctx: Context,
        conversation: str,
        path: str,
        thread_id: str = "",
        title: str = "",
        comment: str = "",
    ) -> dict[str, Any]:
        bot = bot_of(ctx)
        folder = folder_of(bot)
        if file_gate is None:
            raise ToolError("no file check is configured (CHANNEL_FILE_GATE), so no uploads")
        _check(bot, "reply" if thread_id else "send", conversation, thread_id)
        body = slack_md.update_body(comment, slack_md.FORMAT_MARKDOWN) if comment else {}

        def run() -> dict[str, Any]:
            return slack_files.upload(
                client,
                file_gate,
                bot,
                folder,
                file_max,
                conversation,
                path,
                thread_id,
                title,
                body.get("text", ""),
            )

        try:
            r = await anyio.to_thread.run_sync(run)
        except slack_files.FileError as exc:
            raise ToolError(str(exc)) from None
        except SlackApiError as exc:
            raise ToolError(f"slack files upload: {exc.response.get('error', 'failed')}") from None
        log("file_upload", conversation=conversation, size=r["size"])
        if r["message_id"] is None and r["file_id"]:
            r["message_id"] = await slack_files.wait_share_ts(
                share_client, r["file_id"], conversation, thread_id
            )
        if r["message_id"]:
            own(bot, conversation, r["message_id"], thread_id)
            if body.get("blocks"):
                await format_comment(bot, conversation, r["message_id"], body)
        return r

    @mcp.tool(
        description="Download a file a person posted (the id on its (file) line) into your "
        f"work dir's received/ folder; returns the local path. At most {file_max} bytes."
    )
    async def download_file(ctx: Context, file_id: str) -> dict[str, Any]:
        bot = bot_of(ctx)
        folder = folder_of(bot)
        if reply_only and not grants.file_ok(bot, file_id):
            raise ToolError("not allowed here: only a file a person posted to this bot")

        def run() -> dict[str, Any]:
            return slack_files.download(
                client,
                token,
                folder,
                file_max,
                file_id,
                file_hosts,
                posture.conversation if posture is not None else None,
            )

        try:
            r = await anyio.to_thread.run_sync(run)
        except slack_files.FileError as exc:
            raise ToolError(str(exc)) from None
        except SlackApiError as exc:
            raise ToolError(f"slack files.info: {exc.response.get('error', 'failed')}") from None
        except OSError as exc:  # the file host refused or the connection dropped
            raise ToolError(f"download failed: {type(exc).__name__}") from None
        log("file_download", file_id=file_id, size=r["size"])
        return r

    async def search(ctx: Context, query: str, limit: int = 20) -> dict[str, Any]:
        bot_of(ctx)
        r = await api.web_call("search.messages", query=query, count=max(1, min(limit, 100)))
        matches = (r.get("messages") or {}).get("matches", [])
        return {"messages": private_line.without_lines(matches)}

    async def set_session_status(
        ctx: Context, conversation: str, thread_id: str, status: str, title: str = ""
    ) -> dict[str, Any]:
        bot_of(ctx)
        if status not in SESSION_STATUSES:
            raise ToolError(f"status must be one of {', '.join(sorted(SESSION_STATUSES))}")
        where = {"channel_id": conversation}
        if thread_id:
            where["thread_ts"] = thread_id
        await api.web_call("agents.sessions.setStatus", **where, status=status)
        title = title.strip()[:TITLE_MAX]
        if title:
            if feed is not None:
                feed.own_titles[(conversation, thread_id)] = title
            await api.web_call("agents.sessions.rename", **where, title=title)
        return {"ok": True}

    if "assistant:write" in scopes:
        # agents.sessions.* need assistant:write; an install without it gets no tool
        # that would always fail.
        mcp.tool(
            description="Show this Slack agent session's state and, optionally, rename it. "
            "status: processing (working; Slack shows Stop), suspended (waiting on a "
            "person) or active (idle). thread_id is the session's thread; empty for a DM's "
            "own session."
        )(set_session_status)

    if not real:
        # Real Slack refuses search.messages for a bot token (it needs a user
        # token with search:read), so the bot is not shown a tool that always fails.
        mcp.tool(description="Search Slack messages the workspace lets this bot search.")(search)

    add_set_posting(mcp, keys, posting)
    channel_list.register(mcp, keys, client, relay, posture)
    private_line.register(mcp, keys, api.web_call)

    if relay:
        # The relay carries no file: no tool that would always fail.
        mcp.remove_tool("upload_file")
        mcp.remove_tool("download_file")

    fill_schemas(mcp, schemas)
    return mcp
