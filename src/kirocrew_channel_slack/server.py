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
* ``CHANNEL_ALLOW_SENDERS``: JSON ``{bot: [slack user id, ...]}``; deny by default.
* ``CHANNEL_CONVERSATIONS``: shared servers only, JSON ``{bot: [conversation id, ...]}``;
  an empty list takes conversations no bot lists. Unset leaves admission sender-only.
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
import os
import stat
import sys
import time
import urllib.parse
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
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

from kirocrew_channel_kit import files as kit_files
from kirocrew_channel_kit.events import ChannelEvents
from kirocrew_channel_kit.guard import (
    AUDIENCE,
    AUDIENCE_HARNESS,
    AUDIENCE_MODEL,
    Guard,
    Keys,
    Posting,
    request_headers,
)
from kirocrew_channel_kit.inbox import Inbox, _hears
from kirocrew_channel_kit.posture import PostureGate
from kirocrew_channel_slack import files as slack_files
from kirocrew_channel_slack import markdown as slack_md
from kirocrew_channel_slack.events import InboxSource

REAL_BASE = "https://slack.com/api/"
#: agents.sessions.setStatus states the built-in Slack sends
#: (slack/agent_sessions/status.py); Slack's fourth, closed, is not offered.
SESSION_STATUSES = frozenset({"active", "processing", "suspended"})
#: Slack's limit on a session title.
TITLE_MAX = 200
#: The longest card Kiro Crew posts: its JSON blocks, and its fallback text.
CARD_BLOCKS_MAX = 40_000
CARD_TEXT_MAX = 4_000
#: How long a posted card's id stays guarded against the model's edits: twice the
#: hour a card waits for its press, so a card that can still be pressed is never
#: dropped to make room.
CARD_GUARD_SECS = 2 * 3600
#: The most older card ids kept as well, newest first; and the most cards guarded at
#: once, past which a new card is refused rather than an old one dropped.
CARDS_KEPT = 256
CARDS_MAX = 4096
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
#: Methods whose rate-limit and dropped-connection retries ask Kiro Crew's policy
#: again (``SlackApi.web_call``): every post and edit, and a private notice.
_RETRIED_METHODS = _POST_METHODS | {"chat.postEphemeral"}
#: How often a rate-limited (HTTP 429) call is retried after its ``Retry-After``.
_RATE_RETRIES = 3
#: How often a call whose connection dropped is retried, half a second apart.
_CONNECT_RETRIES = 2
#: The errors ``_post`` names for a dropped connection, as slack_sdk's handler retries.
_CONNECTION_ERRORS = frozenset({"URLError", "ConnectionResetError", "RemoteDisconnected"})
#: Why a further write in one call is refused: the grant or the conversation is gone.
_REVOKED = "Kiro Crew's policy does not let this bot use this channel now"
#: Token names read from ``SLACK_ENV_FILE``; any other line is ignored.
_TOKEN_NAMES = ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN")
#: The time on every line of the server's log, in UTC.
_LOG_TIME = "%Y-%m-%dT%H:%M:%SZ"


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
                client = self.post_client if method in _RETRIED_METHODS else self.client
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
            r = await anyio.to_thread.run_sync(lambda: self._post(method, body))
            error = r.get("error")
            if method not in _RETRIED_METHODS or r.get("ok"):
                break
            if error == "ratelimited" and rate < _RATE_RETRIES:
                rate += 1
                wait = r.get("retry_after", "1")
                await anyio.sleep(min(int(wait) if wait.isdigit() else 1, 120))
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
    st = path.stat()
    uid = getattr(os, "getuid", None)  # POSIX only; Windows has no mode bits to check
    if uid is not None and (st.st_mode & (stat.S_IRWXG | stat.S_IRWXO) or st.st_uid != uid()):
        raise SystemExit(f"{path} must be owned by this user with mode 0600")
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and name.strip() in _TOKEN_NAMES:
            out[name.strip()] = value.strip().strip("'\"")
    return out


def _json_env(env: Mapping[str, str], name: str) -> dict[str, Any]:
    raw = env.get(name) or "{}"
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise SystemExit(f"{name} must be a JSON object")
    return value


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


def _redactor(real: bool) -> Callable[[str], str] | None:
    """Kiro Crew's URL and credential scrub for a bot's text, the built-in posts' one.

    It ships in the same package. A real Slack server without it does not start; a
    fake Slack run in a bare environment goes without it.
    """
    try:
        from kiro_crew.security.exfil import redact_exfiltration_urls_then_credentials
    except ImportError:
        if real:
            raise SystemExit("Kiro Crew's text scrub is not importable; refusing real Slack")
        return None
    return redact_exfiltration_urls_then_credentials


#: The ``channels`` member this server is, whatever its entry is called.
CHANNEL_MEMBER = "slack"


class ReplyGrants:
    """Where each bot may speak in reply-only mode (``SLACK_REPLY_ONLY=1``).

    A message opens its conversation, thread and message only for the bots that
    hear its sender (``_hears``: ``"*"`` is every person, a bot author only when
    listed), so another bot's sender or an integration's post opens nothing.
    """

    def __init__(self, allow: Mapping[str, list[str]]) -> None:
        self.hears = {bot: frozenset(users) for bot, users in allow.items()}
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
            if _hears(allowed, data):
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
    keys = Keys(_json_env(env, "CHANNEL_ACTION_KEYS"), _json_env(env, "CHANNEL_EVENT_KEYS"))
    posting = Posting(
        _redactor(real),
        # Every conversation a bot names on real Slack is asked of the posture's
        # allowed_channel_ids, as the built-in Slack asks of each read and write.
        (
            (lambda conv: anyio.to_thread.run_sync(posture.conversation, conv))
            if posture is not None
            else None
        ),
    )
    allow = {
        str(b): [str(u) for u in users]
        for b, users in _json_env(env, "CHANNEL_ALLOW_SENDERS").items()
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
    # shortcut: kept in memory and rebuilt from the inbox's pending messages, so
    # after a restart the bot cannot edit or react on posts it made before it;
    # persist beside the inbox if that matters.
    grants = ReplyGrants(allow)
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

    def log(event: str, /, **fields: Any) -> None:
        # stderr goes to the host's server.log; fields never carry a token or a message text.
        # Positional-only: callers pass details such as ``kind=`` without a clash.
        at = time.strftime(_LOG_TIME, time.gmtime())
        print(json.dumps({"at": at, "event": event, **fields}), file=sys.stderr, flush=True)

    inbox = Inbox(
        "slack",
        env.get("CHANNEL_ACCOUNT", "default"),
        fetch,
        allow,
        state_dir / "inbox.json" if state_dir else None,
        own,
        log,
        on_event=lambda event: grants.note(event["data"]),
        # Over the relay the queue waits for the gateway's workspace gate: the
        # messages restored just above would otherwise start a turn before it ran.
        held=relay,
        conversations=(
            _json_env(env, "CHANNEL_CONVERSATIONS") if "CHANNEL_CONVERSATIONS" in env else None
        ),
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
        who = keys.lookup(ctx.headers)
        if who is None or who[1] != AUDIENCE_MODEL:
            raise ToolError("this caller is not allowed to use this channel")
        return who[0]

    async def may_write(bot: str, conversation: str) -> bool:
        """Kiro Crew's grant and conversation policy, asked again before a further write."""
        if bot not in posting.allowed:
            return False
        if posting.conversation_ok is not None and not await posting.conversation_ok(conversation):
            return False
        # Asked again: set_posting(False) may have landed during the await above.
        return bot in posting.allowed

    async def write(
        bot: str, method: str, body: dict[str, Any], *, text_fallback: bool = True, **where: Any
    ) -> dict[str, Any]:
        """One post or edit; a block Slack refuses is sent again as its text alone,
        unless *text_fallback* is off (a card, whose buttons are the point)."""

        def may() -> Awaitable[bool]:
            return may_write(bot, where["channel"])

        try:
            return await api.web_call(method, may, **where, **body)
        except ToolError as exc:
            if (
                not text_fallback
                or not body.get("blocks")
                or str(exc).rsplit(": ", 1)[-1] not in slack_md.BLOCK_REFUSALS
            ):
                raise
            if not await may_write(bot, where["channel"]):
                raise ToolError(_REVOKED) from None
            # An edit clears the refused message's old blocks; a new post has none.
            cleared = {"blocks": []} if method == "chat.update" else {}
            return await api.web_call(method, may, **where, text=body["text"], **cleared)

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
            if ids and not await may_write(bot, conversation):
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
            grants.own(bot, conversation, ids[-1])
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
        if cards_unknown:
            # Which posts are cards is not known: none of them is edited.
            log("edit_refused_cards_unreadable")
            raise ToolError("edits are off: the server could not read which posts are cards")
        if (conversation, message_id) in cards:
            raise ToolError("a card Kiro Crew posted is redrawn by Kiro Crew only")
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
        return {"messages": r.get("messages", [])}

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
        return {"messages": r.get("messages", [])}

    def folder_of(bot: str) -> Path:
        folder = file_dirs.get(bot)
        if folder is None:
            raise ToolError("this bot has no work dir (CHANNEL_WORK_DIRS), so no file tools")
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    @mcp.tool(
        description="Upload a file into a Slack conversation, or into a thread when thread_id "
        "is given. path is relative to your work dir, or absolute under the outbox or the "
        f"workspace. Kiro Crew's file_send check runs first; at most {file_max} bytes. "
        "message_id is the post's id, for update_message; null means the file was posted but "
        "Slack did not give the id in time, so do not upload it again."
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
                comment,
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
            grants.own(bot, conversation, r["message_id"])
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
        return {"messages": matches}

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

    @mcp.tool(
        meta={AUDIENCE: AUDIENCE_HARNESS},
        description="Kiro Crew only: whether this bot may use the channel now.",
    )
    async def set_posting(ctx: Context, allowed: bool) -> dict[str, Any]:
        who = keys.lookup(ctx.headers)
        if who is None or who[1] != AUDIENCE_HARNESS:
            raise ToolError("posting is set by Kiro Crew, not by the model")
        if allowed:
            posting.allowed.add(who[0])
        else:
            posting.allowed.discard(who[0])
        return {"ok": True}

    #: The cards Kiro Crew posted, as ``(conversation, message id)``: only
    #: ``card_update`` redraws one. Kept in the state folder too, so a server that
    #: respawns while a card waits still refuses the model's edit of it.
    cards_file = state_dir / "cards.json" if state_dir else None
    #: ``(conversation, message id) -> when it was posted`` (wall clock, so it holds
    #: across a respawn).
    cards: dict[tuple[str, str], float] = {}

    def prune_cards(now: float) -> None:
        # Every card young enough to be pressed stays; only older ones are capped.
        young = {k: at for k, at in cards.items() if now - at < CARD_GUARD_SECS}
        old = sorted((at, k) for k, at in cards.items() if k not in young)[-CARDS_KEPT:]
        cards.clear()
        cards.update(young)
        cards.update({k: at for at, k in old})

    #: Set when ``cards.json`` exists but cannot be read as a list of guards: the
    #: registry is incomplete, so every model edit and every new card is refused (and
    #: the file is never written over) until a server starts with a clean load.
    cards_unknown = False
    if cards_file and cards_file.exists():
        try:
            from kirocrew_channel_kit.owner import read_state

            stored = json.loads(read_state(cards_file).decode("utf-8"))
            if not isinstance(stored, list):
                raise ValueError("cards.json is not a list")
            loaded: dict[tuple[str, str], float] = {}
            for row in stored:
                c, t, at = row
                loaded[(str(c), str(t))] = float(at)
            cards.update(loaded)
            prune_cards(time.time())
        except (OSError, ValueError, TypeError):
            cards_unknown = True
            log("cards_unreadable")

    def remember_card(conversation: str, ts: str) -> bool:
        """Guard the card against the model's edits; False when the guard is not on disk."""
        cards[(conversation, ts)] = time.time()
        prune_cards(time.time())
        if not cards_file:
            return True
        from kiro_crew.atomic_write import atomic_write

        try:
            atomic_write(cards_file, json.dumps([[c, t, at] for (c, t), at in cards.items()]))
        except OSError:
            log("cards_unsaved")
            return False
        return True

    async def harness_bot(ctx: Context, conversation: str) -> str:
        """The bot a card call is for, once Kiro Crew's own key and policy allow it.

        Only the events key reaches these tools, and the guard asks the posting
        grant of a model's call only: so it is asked here, as each of the bot's
        own posts is.
        """
        who = keys.lookup(ctx.headers)
        if who is None or who[1] != AUDIENCE_HARNESS:
            raise ToolError("cards are posted by Kiro Crew, not by the model")
        if not await may_write(who[0], conversation):
            raise ToolError(_REVOKED)
        return who[0]

    def card_blocks(blocks: str) -> list[Any]:
        """A card's blocks as Kiro Crew drew them: a JSON list, bounded."""
        if len(blocks) > CARD_BLOCKS_MAX:
            raise ToolError("the card is too large")
        try:
            value = json.loads(blocks)
        except ValueError:
            raise ToolError("blocks must be a JSON list") from None
        if not isinstance(value, list):
            raise ToolError("blocks must be a JSON list")
        return value

    @mcp.tool(
        meta={AUDIENCE: AUDIENCE_HARNESS},
        description="Kiro Crew only: post a card it drew in a thread; answers its message id.",
    )
    async def card_post(
        ctx: Context, conversation: str, thread_id: str, text: str, blocks: str
    ) -> dict[str, Any]:
        bot = await harness_bot(ctx, conversation)
        if cards_unknown:
            # Writing the registry now would drop the guards it could not read.
            log("card_refused_cards_unreadable")
            raise ToolError("no card is posted: the server could not read its card registry")
        prune_cards(time.time())
        if len(cards) >= CARDS_MAX:
            # Refused, never an older guard dropped to make room.
            raise ToolError("too many cards are waiting")
        r = await write(
            bot,
            "chat.postMessage",
            {"text": text[:CARD_TEXT_MAX], "blocks": card_blocks(blocks)},
            # A card Slack refuses is not posted as its text: it would wait with no
            # Save or Cancel, so the refusal reaches Kiro Crew as a failed post.
            text_fallback=False,
            channel=conversation,
            thread_ts=thread_id or None,
        )
        ts = str(r.get("ts") or "")
        # Not one of the bot's own posts: the model never edits a card.
        if ts and not remember_card(conversation, ts):
            # A guard a respawn would forget: the buttons come off and the post
            # fails, so no card waits that the model could rewrite.
            try:
                await write(
                    bot,
                    "chat.update",
                    {"text": text[:CARD_TEXT_MAX], "blocks": []},
                    channel=conversation,
                    ts=ts,
                )
            except ToolError:
                log("card_unwithdrawn")
            raise ToolError("the card could not be guarded, so it was withdrawn")
        return {"message_id": ts}

    @mcp.tool(
        meta={AUDIENCE: AUDIENCE_HARNESS},
        description="Kiro Crew only: redraw a card it posted.",
    )
    async def card_update(
        ctx: Context, conversation: str, message_id: str, text: str, blocks: str
    ) -> dict[str, Any]:
        bot = await harness_bot(ctx, conversation)
        await write(
            bot,
            "chat.update",
            {"text": text[:CARD_TEXT_MAX], "blocks": card_blocks(blocks)},
            channel=conversation,
            ts=message_id,
        )
        return {"ok": True}

    @mcp.tool(
        meta={AUDIENCE: AUDIENCE_HARNESS},
        description="Kiro Crew only: a line only one person in the conversation sees.",
    )
    async def card_notice(
        ctx: Context, conversation: str, user: str, text: str, thread_id: str = ""
    ) -> dict[str, Any]:
        bot = await harness_bot(ctx, conversation)
        await write(
            bot,
            "chat.postEphemeral",
            {"text": text[:CARD_TEXT_MAX]},
            channel=conversation,
            user=user,
            thread_ts=thread_id or None,
        )
        return {"ok": True}

    if relay:
        # The relay carries no file: no tool that would always fail.
        mcp.remove_tool("upload_file")
        mcp.remove_tool("download_file")

    # Pinned SDK: the tool manager holds each registered tool's own argument schema.
    for tool in mcp._tool_manager.list_tools():
        audience = str((tool.meta or {}).get(AUDIENCE) or AUDIENCE_MODEL)
        schemas[tool.name] = (audience, frozenset((tool.parameters or {}).get("properties", {})))
    return mcp
