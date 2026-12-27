"""Slack API client abstraction for KiroCrew.

Provides an async interface for Slack Web API operations.
Uses an ABC so tests can swap in a mock without touching Slack.
"""

from __future__ import annotations

import asyncio
import logging
import urllib.parse
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any

import aiohttp
from slack_sdk.errors import SlackClientError
from slack_sdk.http_retry.async_handler import AsyncRetryHandler
from slack_sdk.http_retry.request import HttpRequest
from slack_sdk.http_retry.response import HttpResponse
from slack_sdk.http_retry.state import RetryState
from slack_sdk.web.async_client import AsyncWebClient

from kiro_crew.http_proxy import ProxyUnavailable, resolve_proxy
from kiro_crew.slack.agent_sessions.fence import note_message, turn_muted
from kiro_crew.slack.channel_policy import require_channel
from kiro_crew.slack.team_ids import use_channel_team_store
from kiro_crew.slack.web_api import SlackRelayModeOff, async_web_client, relay_mode

if TYPE_CHECKING:
    from kiro_crew.slack.agent_sessions.status import AgentSessionStatus

logger = logging.getLogger(__name__)

# conversations.list pagination limits
_CONVERSATIONS_LIST_MAX_PAGES = 20  # 20 pages × 1000 = 20k channels max
_CONVERSATIONS_LIST_PAGE_SIZE = 1000

# fetch_history pagination limits: 20 pages × 200 = 4k messages max
_HISTORY_MAX_PAGES = 20
_HISTORY_PAGE_SIZE = 200

# A Slack file fetch is the one outbound request that carries the bot token in
# an ``Authorization`` header, and its URL is not ours: it is whatever
# ``url_private_download`` / ``url_private`` the inbound event envelope carried,
# or ``files.info`` returned for a Slack Connect file.
# So the host is constrained to Slack's own domain, which is the boundary that
# makes attaching the credential safe at all — anything else is a request to
# hand bot-level workspace access to a third party. Suffix-matched rather than
# an exact host set because Slack serves files from several hosts under this
# domain and varies them by install shape (Enterprise Grid included); the
# credential stays inside Slack either way.
_SLACK_FILE_DOMAIN = "slack.com"

# A stalled download holds an ingest slot and a temp file, so a silent peer is cut
# at the idle bound; the total fits ``files._LIMITS``' 50 MiB cap at ~0.7 Mbit/s.
_FILE_DOWNLOAD_TIMEOUT_SECS = 600
_FILE_DOWNLOAD_IDLE_SECS = 60

# Redirect hops ``download_file`` follows by hand. Slack's file and sign-in
# redirects take one or two; more than this is a loop.
_FILE_DOWNLOAD_MAX_REDIRECTS = 3


def _check_slack_file_url(url: str, refusal: str) -> None:
    """Raise ``ValueError(refusal)`` unless *url* may carry the bot token:
    HTTPS, a host inside :data:`_SLACK_FILE_DOMAIN`, and the default port."""
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("invalid Slack file URL") from exc
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not (host == _SLACK_FILE_DOMAIN or host.endswith(f".{_SLACK_FILE_DOMAIN}"))
        or port not in (None, 443)
    ):
        raise ValueError(refusal)


#: Block Kit fields and block types that make SLACK'S OWN SERVERS fetch remote
#: media, which the `unfurl_*` flags do not govern: they suppress previews Slack
#: derives from links in `text`, not media a block names directly.
#:
#: The predicate and the refusal live HERE, at the client seam every outbound
#: Block Kit tree must pass through, rather than only at the dashboard/MCP entry
#: that agents reach: the gateway has ~20 direct `post_blocks` callers, and a
#: check that sits one layer above them is a check each of them can forget. No
#: in-repo caller constructs an image or video block, so nothing legitimate is
#: refused. The `image_url` returned by `get_user_profile` is read-only profile
#: metadata, not an outbound tree, so it is unaffected.
_BLOCK_REMOTE_MEDIA_KEYS = frozenset({"image_url", "thumbnail_url", "video_url"})
_BLOCK_REMOTE_MEDIA_TYPES = frozenset({"image", "video"})

#: Error code shared by the client refusal and the dashboard/MCP 400 response,
#: so a caller sees one name for one rule wherever it is enforced.
BLOCKS_REMOTE_MEDIA_ERROR = "blocks_remote_media_disabled"


def blocks_request_remote_media(blocks: Any) -> bool:
    """Whether a Block Kit tree can make Slack fetch remote media."""
    pending: list[Any] = [blocks]
    while pending:
        obj = pending.pop()
        if isinstance(obj, dict):
            if any(key in _BLOCK_REMOTE_MEDIA_KEYS for key in obj):
                return True
            if obj.get("type") in _BLOCK_REMOTE_MEDIA_TYPES:
                return True
            pending.extend(obj.values())
        elif isinstance(obj, list):
            pending.extend(obj)
    return False


#: Action ids only the gateway's own code-channel messages carry (the wrap-up's
#: Archive button, the hand-off notice's Turn-on button). An agent may not post or
#: edit in a button that wears one: its handler would act on the owner's click as
#: consent to a message the agent wrote.
RESERVED_ACTION_PREFIX = "kc_code_channel_"
#: Error code for that refusal, shared by both agent block paths.
BLOCKS_RESERVED_ACTION_ERROR = "blocks_reserved_action"


def _id_text(value: str) -> str:
    """*value* as an id reads once ANSI escapes and control/format characters go,
    in Unicode compatibility form (NFKC: fullwidth letters as their ASCII ones).

    The agent block paths sanitize after this check (ANSI stripped from keys and
    values), so a key the check saw as ``"action_id\\x1b[0m"`` can be published as
    ``"action_id"``. Matching on this normal form keeps the raw check and the
    published tree in agreement.
    """
    import unicodedata

    from kiro_crew.messaging.display_safety import strip_ansi

    text = unicodedata.normalize("NFKC", strip_ansi(value))
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf")).strip().lower()


def blocks_use_reserved_action(blocks: Any) -> bool:
    """Whether a Block Kit tree carries an action id reserved for the gateway."""
    pending: list[Any] = [blocks]
    while pending:
        obj = pending.pop()
        if isinstance(obj, dict):
            for key, value in obj.items():
                if (
                    isinstance(key, str)
                    and _id_text(key) in ("action_id", "block_id")
                    and isinstance(value, str)
                    and _id_text(value).startswith(RESERVED_ACTION_PREFIX)
                ):
                    return True
            pending.extend(obj.values())
        elif isinstance(obj, list):
            pending.extend(obj)
    return False


def _refuse_remote_media(blocks: Any) -> None:
    """Fail closed on a Block Kit tree that would trigger a server-side fetch."""
    if blocks and blocks_request_remote_media(blocks):
        raise ValueError(BLOCKS_REMOTE_MEDIA_ERROR)


class SlackClientOps(ABC):
    """Core Slack operations needed by KiroCrew."""

    @abstractmethod
    async def post_message(
        self,
        channel: str,
        text: str,
        thread_ts: str | None = None,
    ) -> str:
        """Post a message, return its ts. Implementations must never enable
        Slack link/media unfurls: an unfurl is a zero-click fetch of a URL
        that may be agent-written (see rfc-redaction-explain-and-reveal §5),
        which is why the interface deliberately carries no unfurl parameters."""

    @abstractmethod
    async def post_blocks(
        self,
        channel: str,
        blocks: list[dict],
        text: str,
        thread_ts: str | None = None,
    ) -> str:
        """Post a Block Kit message, return its ts. Same no-unfurl contract
        as :meth:`post_message`."""

    @abstractmethod
    async def update_message(
        self, channel: str, ts: str, text: str = "", blocks: list[dict] | None = None
    ) -> None:
        """Edit an existing message."""

    @abstractmethod
    async def delete_message(self, channel: str, ts: str) -> None:
        """Delete a message."""

    @abstractmethod
    async def add_reaction(
        self, channel: str, ts: str, emoji: str, raise_on_error: bool = False
    ) -> None:
        """Add a reaction to a message.

        Best-effort by default (swallows errors). Pass raise_on_error=True
        when the caller needs to surface failures (e.g. an API route).
        """

    @abstractmethod
    async def remove_reaction(
        self, channel: str, ts: str, emoji: str, raise_on_error: bool = False
    ) -> None:
        """Remove a reaction from a message. See add_reaction for raise_on_error."""

    async def add_pin(self, channel: str, ts: str) -> None:
        """Pin a message to a channel."""

    async def remove_pin(self, channel: str, ts: str) -> None:
        """Unpin a message from a channel."""

    async def list_pins(self, channel: str) -> list[dict]:
        """List pinned messages in a channel as [{ts, text}, ...]."""
        return []

    async def get_permalink(self, channel: str, ts: str) -> str:
        """A message's permalink (``chat.getPermalink``), or ``""`` when unavailable."""
        return ""

    async def create_canvas(self, channel: str, title: str, markdown: str) -> str:
        """Make a canvas of the app's own, shown as a tab of *channel*; its id."""
        return ""

    async def replace_canvas(self, channel: str, canvas_id: str, markdown: str) -> None:
        """Replace the whole document of a canvas :meth:`create_canvas` made for *channel*."""

    async def set_canvas_read_only(self, channel: str, canvas_id: str) -> None:
        """Lower *channel*'s access to the canvas to read."""

    async def canvas_permalink(self, canvas_id: str) -> str:
        """A canvas's permalink (``files.info``), or ``""`` when unavailable."""
        return ""

    async def file_info(self, file_id: str) -> dict:
        """A file's own entry (``files.info``): name, type and download URL; ``{}`` when unavailable."""
        return {}

    @abstractmethod
    async def upload_file(
        self,
        channel: str,
        thread_ts: str,
        file: str | bytes,
        filename: str,
        title: str,
        initial_comment: str | None = None,
    ) -> None:
        """Upload a file to a Slack thread.

        *file* is a path, or the bytes themselves when the caller has already
        checked them and must not have the path reopened.

        *initial_comment* is an optional message posted with the file as its
        Slack ``initial_comment``; ``None`` (the default) carries no comment, so
        callers that have none (voice replies, the outbox copy) are unchanged.
        """

    @abstractmethod
    async def open_dm(self, user_id: str) -> str:
        """Open a DM channel with a user, return channel ID."""

    @abstractmethod
    async def post_ephemeral(
        self,
        channel: str,
        user_id: str,
        text: str,
        blocks: list[dict] | None = None,
        thread_ts: str | None = None,
    ) -> None:
        """Post an ephemeral message visible only to the specified user."""

    @abstractmethod
    async def views_publish(self, user_id: str, view: dict) -> None:
        """Publish a Home Tab view for a user."""

    async def is_dm(self, channel: str) -> bool:
        """Check if a channel is a 1:1 DM via conversations.info.

        Default implementation uses channel ID prefix heuristic.
        Subclasses should override with the real API call.
        """
        return channel.startswith("D")

    async def views_open(self, trigger_id: str, view: dict) -> None:
        """Open a modal view."""

    async def views_update(self, view_id: str, view: dict) -> None:
        """Update an existing modal view."""

    # ── Streaming API (chat.startStream / appendStream / stopStream) ──

    async def start_stream(
        self,
        channel: str,
        thread_ts: str,
        initial_text: str | None = None,
        team_id: str | None = None,
        user_id: str | None = None,
    ) -> str | None:
        """Start a streaming message. Returns ts or None if unsupported."""
        return None

    async def append_stream(self, channel: str, ts: str, text: str) -> bool:
        """Append text to a streaming message. Returns True on success."""
        return False

    async def stop_stream(
        self,
        channel: str,
        ts: str,
        final_text: str | None = None,
        blocks: list[dict] | None = None,
    ) -> bool:
        """Stop a streaming message. Returns True on success.

        ``blocks`` render at the bottom of the finalized message.
        """
        return False

    async def append_task(
        self,
        channel: str,
        ts: str,
        task_id: str,
        title: str,
        status: str,
        details: str = "",
        output: str = "",
    ) -> bool:
        """Append a task_update chunk to a streaming message. Returns True on success."""
        return False

    async def set_plan_title(self, channel: str, ts: str, title: str) -> bool:
        """Retitle a streaming message's plan (a plan_update chunk). True on success."""
        return False

    async def set_thread_status(self, channel: str, thread_ts: str, status: str) -> bool:
        """Set assistant thread status via assistant.threads.setStatus.

        Pass an empty string to clear the status indicator. Returns True only
        when Slack accepted it -- i.e. this thread shows the bot's native
        status -- so a caller can tell whether another progress signal is needed.
        """
        return False

    async def set_thread_title(self, channel: str, thread_ts: str, title: str) -> None:
        """Set assistant thread title via assistant.threads.setTitle."""

    async def set_session_status(self, channel: str, thread_ts: str | None, status: str) -> bool:
        """Move an agent session to a lifecycle state (``agents.sessions.setStatus``).

        False when agent sessions are not live for this client. No-op default.
        """
        return False

    async def set_suggested_prompts(
        self, channel: str, thread_ts: str, prompts: list[dict[str, str]]
    ) -> None:
        """Set suggested prompts via assistant.threads.setSuggestedPrompts.

        Each prompt is a dict with 'title' (button label) and 'message'
        (text sent when clicked).
        """

    async def fetch_message(self, channel: str, ts: str) -> str | None:
        """Fetch a single message's text by channel and timestamp.

        Returns the message text, or None on failure.
        """
        return None

    async def fetch_message_detail(self, channel: str, ts: str) -> dict[str, str] | None:
        """Fetch a single message's text AND who posted it.

        Returns ``{"text", "user", "bot_id", "bot_name"}`` (missing parts are
        empty strings), or None on failure or when the message has no text.
        ``text`` is extracted exactly as :meth:`fetch_message` extracts it.

        The default asks :meth:`fetch_message` and knows no author, so a client
        that only implements the text fetch still answers here.
        """
        text = await self.fetch_message(channel, ts)
        if not text:
            return None
        return {"text": text, "user": "", "bot_id": "", "bot_name": ""}

    async def probe_channel_history(self, channel: str) -> str | None:
        """Probe whether the bot token can read *channel*'s history.

        Returns the Slack API error code when the read fails with a definite
        API error (e.g. ``missing_scope`` on an install without the
        ``groups:history`` scope, or ``channel_not_found`` when the token
        cannot see the channel), or None when the channel is readable or the
        outcome is undeterminable (transient network failure). Never raises.

        Default returns None (readable) — subclasses override to hit Slack.
        """
        return None

    async def fetch_thread_replies(
        self,
        channel: str,
        thread_ts: str,
        limit: int = 200,
        warn_on_pagination: bool = True,
        *,
        oldest: str | None = None,
        latest: str | None = None,
    ) -> list[dict]:
        """Fetch thread replies. Returns list of message dicts with 'user'/'bot_id' and 'text'.

        *oldest* / *latest* bound the range by ts, both exclusive.
        """
        return []

    async def fetch_history(
        self, channel: str, limit: int, *, thread_ts: str | None = None, oldest: str | None = None
    ) -> list[dict]:
        """The newest *limit* messages no bot posted, newest first; errors raise."""
        raise NotImplementedError

    async def fetch_channel_messages(self, channel: str, *, latest: str, limit: int) -> list[dict]:
        """The channel timeline's newest *limit* messages before *latest* (exclusive),
        bots' included, newest first. A failed read returns ``[]``.

        Default returns empty list -- subclasses override to hit Slack.
        """
        return []

    async def conversations_list(self) -> list[dict]:
        """List channels the bot can see. Each dict has at least ``id`` and ``name``.

        Default returns empty list — subclasses must override to hit Slack API.
        Used by ``ChannelNameResolver`` to populate the channel-name cache.
        """
        return []

    async def download_file(self, url: str, dest: str) -> None:
        """Download a Slack-hosted file to a local path."""
        raise NotImplementedError


# slack_sdk 3.45.0 installs ``AsyncConnectionErrorRetryHandler`` by default,
# which retries once on ``ServerConnectionError``, ``ServerDisconnectedError``
# and ``ClientOSError`` for every method. Those three are raised when the
# connection drops, which can happen AFTER Slack has read the request, so the
# retry resends a non-idempotent call such as ``chat.postMessage`` and the
# message is posted twice. aiohttp raises ``ClientConnectorError`` (a
# ``ClientOSError`` subclass) only when the TCP connection could not be
# established, before any request bytes leave the client, so retrying that one
# cannot duplicate a request Slack already received. This handler keeps exactly
# that retry and drops the rest.
_SLACK_CONNECT_RETRY_COUNT = 1


class _ConnectSetupRetryHandler(AsyncRetryHandler):
    """Retry once, and only when the connection never reached Slack.

    ``ClientConnectorError`` means the connection could not be established, so
    the request was never sent and resending it is safe. Every other
    connection error can arrive after Slack has read the request, so a resend
    of a non-idempotent call would double it.

    It overrides ``can_retry_async``, the public method slack_sdk's client calls
    on every response and every error, and not only the private hook
    ``_can_retry_async`` that slack_sdk's own handlers implement. setup.cfg allows
    slack-sdk >=3.27,<4, and a release that renamed that hook would otherwise
    leave this handler unconsulted, with the base's renamed hook raising
    ``NotImplementedError`` on every call. The private hook is kept as well, for
    a release that renames the public method instead.
    """

    async def can_retry_async(
        self,
        *,
        state: RetryState,
        request: HttpRequest,
        response: HttpResponse | None = None,
        error: Exception | None = None,
    ) -> bool:
        if state.current_attempt >= self.max_retry_count:
            return False
        return isinstance(error, aiohttp.ClientConnectorError)

    async def _can_retry_async(
        self,
        *,
        state: RetryState,
        request: HttpRequest,
        response: HttpResponse | None = None,
        error: Exception | None = None,
    ) -> bool:
        return isinstance(error, aiohttp.ClientConnectorError)


def _record_post(*args: Any, **kwargs: Any) -> None:
    """:func:`sent_log.record_off_loop`, imported on first post.

    Lazy on purpose: the record pulls in the pinned-file append stack, which the
    client's importers (the test conftest included) do not otherwise load.
    """
    from kiro_crew.slack import sent_log

    sent_log.record_off_loop(*args, **kwargs)


def _answered_channel(resp: Any, channel: str) -> str:
    """The conversation Slack posted into: a user id asked for answers as its DM's id."""
    try:
        return str(resp.get("channel") or channel)
    except Exception:
        return channel


def _uploaded_file_id(resp: Any) -> str:
    """The file id in a ``files_upload_v2`` answer, or ``""`` when it names none."""
    try:
        file = resp.get("file")
        if not isinstance(file, dict):
            files = resp.get("files")
            file = files[0] if isinstance(files, list) and files else None
        return str(file.get("id") or "") if isinstance(file, dict) else ""
    except Exception:
        return ""


class RealSlackClient(SlackClientOps):
    """Slack Web API client backed by slack_sdk."""

    #: The ``agents.sessions.*`` driver, attached at boot only when
    #: ``slack.agent_sessions`` is on (``agent_sessions.status.configure``). A class
    #: default so instances built without ``__init__`` read it as off.
    agent_sessions: AgentSessionStatus | None = None

    def __init__(self, bot_token: str, proxy: str | None = None):
        # In relay mode this client calls the relay's answer door on the host
        # token (slack.web_api); *bot_token* is then empty and unused.
        # *proxy* is ``slack.web_api.system_proxy_off_loop``'s answer from a caller
        # on the event loop; ``None`` reads the system proxy settings here.
        self._relay = relay_mode()
        self._web: AsyncWebClient = async_web_client(
            bot_token,
            retry_handlers=[_ConnectSetupRetryHandler(max_retry_count=_SLACK_CONNECT_RETRY_COUNT)],
            proxy=proxy,
        )
        # Channel→workspace team_id cache. Populated ONLY from
        # conversations_info()'s home-workspace answer by
        # ensure_channel_team(), and used to auto-inject team_id into
        # outbound chat.* / reactions.* calls so org-wide (Enterprise Grid)
        # installs route to the correct workspace. The team on an inbound
        # event is the AUTHOR's workspace, which on a Slack Connect shared
        # channel is not the workspace the channel lives in, so it must
        # never feed this cache. Empty for non-org-wide installs —
        # _inject_team becomes a no-op in that case.
        self._channel_team: dict[str, str] = {}
        # The agent child env (KIROCREW_SLACK_TEAM_ID) reads this same store, so
        # there is one channel -> home-workspace answer, not two to keep in step.
        use_channel_team_store(self._channel_team)
        # Channels whose home team could not be resolved this process. One
        # failed lookup must not become one extra API call per inbound
        # message for the rest of the run; a gateway restart clears the set
        # and lets resolution try again.
        self._channel_team_unresolvable: set[str] = set()

    def record_channel_team(self, channel: str, team_id: str) -> None:
        """Cache the workspace team_id for a channel.  Idempotent.

        Only a CANONICAL home-team answer may enter here: outbound calls
        route by the workspace the channel lives in, so this method must be
        fed from :meth:`ensure_channel_team` (conversations_info), never
        from an inbound event's author-side ``team`` field.
        """
        if not (channel and team_id):
            return
        # Lazily create the cache so callers that bypass __init__ (e.g.
        # tests using RealSlackClient.__new__()) don't AttributeError.
        cache = getattr(self, "_channel_team", None)
        if cache is None:
            cache = {}
            self._channel_team = cache
            use_channel_team_store(cache)
        cache[channel] = team_id

    async def ensure_channel_team(self, channel: str, *, retry: bool = False) -> None:
        """Resolve a channel's HOME workspace into the routing cache.

        Inbound handlers call this once per message. conversations_info
        answers with the caller's own ``context_team_id`` for the channel,
        which is the workspace the channel lives in — the value every
        outbound ``team_id`` has to carry on an org-wide install. Recording
        the author's team instead is what flipped shared-channel caches to
        a participant's workspace and demoted replies off streaming with
        ``team_access_not_granted``.

        Best-effort: a channel that cannot be resolved simply stays out of
        the cache, which leaves outbound calls without team_id — the same
        routing Slack does for a cache miss — and lands in
        ``_channel_team_unresolvable`` so the failure costs one lookup per
        process rather than one per message. *retry* looks it up again anyway,
        for a caller that gates access on the answer and must not deny for
        the rest of the run on one transient failure.
        """
        if not channel:
            return
        cache = getattr(self, "_channel_team", None) or {}
        if channel in cache:
            return
        unresolvable = getattr(self, "_channel_team_unresolvable", None)
        if unresolvable is None:
            unresolvable = set()
            self._channel_team_unresolvable = unresolvable
        if channel in unresolvable and not retry:
            return
        try:
            resp = await self._web.conversations_info(channel=channel)
            ch = (
                resp.data.get("channel", {})  # type: ignore[union-attr]
                if hasattr(resp, "data")
                else {}
            )
            home = str(ch.get("context_team_id") or "")
        except Exception:
            logger.info(
                "could not resolve the home workspace of channel %s",
                channel,
                exc_info=True,
            )
            home = ""
        if home:
            self.record_channel_team(channel, home)
            unresolvable.discard(channel)
        else:
            unresolvable.add(channel)

    def _inject_team(self, channel: str, kwargs: dict[str, Any]) -> None:
        """Add team_id to kwargs from cache, if known and not already set.

        No-op for non-Enterprise installs (cache will be empty).  Also a
        no-op when callers bypass ``__init__`` (the cache attr is absent).
        """
        if "team_id" in kwargs:
            return
        cache = getattr(self, "_channel_team", None)
        if cache:
            tid = cache.get(channel)
            if tid:
                kwargs["team_id"] = tid

    async def post_message(
        self,
        channel: str,
        text: str,
        thread_ts: str | None = None,
        reply_broadcast: bool | None = None,
    ) -> str:
        """Post a message with link/media previews always OFF.

        Bot-posted text routinely carries agent-written URLs, and a Slack
        unfurl is a zero-click fetch: Slack requests the URL without anyone
        tapping it, so a URL whose query smuggles conversation data exfiltrates
        on delivery. There is deliberately NO opt-in parameter: every caller of
        this client is reachable from agent-authored content (the send_message
        tool, cron notifications, approval cards), so a flag here would hand a
        prompt-injected agent the one bit it needs to re-enable the fetch. See
        docs/request-for-change/rfc-redaction-explain-and-reveal.md §5.
        """
        require_channel(channel)
        if turn_muted(channel, thread_ts):
            return ""
        kwargs: dict[str, Any] = {"channel": channel, "text": text}
        if thread_ts is not None:
            kwargs["thread_ts"] = thread_ts
        kwargs["unfurl_links"] = False
        kwargs["unfurl_media"] = False
        if reply_broadcast and thread_ts is not None:
            kwargs["reply_broadcast"] = True
        self._inject_team(channel, kwargs)
        resp = await self._web.chat_postMessage(**kwargs)
        note_message(channel, resp["ts"])
        _record_post("message", _answered_channel(resp, channel), resp["ts"], thread_ts=thread_ts)
        return resp["ts"]

    async def post_blocks(
        self,
        channel: str,
        blocks: list[dict],
        text: str,
        thread_ts: str | None = None,
        reply_broadcast: bool | None = None,
    ) -> str:
        """Post Block Kit content with text/link unfurls always OFF.

        A tree naming remote media is refused HERE, not one layer up: the
        `unfurl_*` flags do not govern media a block names directly, and this
        seam is the one every caller passes through. The profile ``image_url``
        returned by :meth:`get_user_profile` is read-only metadata, not outbound
        Block Kit, so it is unaffected.
        """
        _refuse_remote_media(blocks)
        require_channel(channel)
        if turn_muted(channel, thread_ts):
            return ""
        kwargs: dict[str, Any] = {"channel": channel, "blocks": blocks, "text": text}
        if thread_ts is not None:
            kwargs["thread_ts"] = thread_ts
        kwargs["unfurl_links"] = False
        kwargs["unfurl_media"] = False
        if reply_broadcast and thread_ts is not None:
            kwargs["reply_broadcast"] = True
        self._inject_team(channel, kwargs)
        resp = await self._web.chat_postMessage(**kwargs)
        note_message(channel, resp["ts"])
        _record_post("message", _answered_channel(resp, channel), resp["ts"], thread_ts=thread_ts)
        return resp["ts"]

    async def update_message(
        self, channel: str, ts: str, text: str = "", blocks: list[dict] | None = None
    ) -> None:
        # The edit path is the same boundary as the send path: a clean tree
        # posted first and remote media edited in afterwards would otherwise
        # reach Slack's fetchers unchecked.
        #
        # This path sends no unfurl flags, deliberately: chat.update accepts no
        # unfurl_links/unfurl_media argument (nor does chat.postEphemeral), and
        # an unknown argument earns invalid_arg_name, so passing them turns
        # every streamed edit into an API error. The renderer delivers streamed
        # agent text through here, so a URL arriving in a later chunk is edited
        # into a message posted without it; whether Slack unfurls that is a
        # property of their fetchers, established by live check rather than by a
        # flag this code can set. See the messaging spec's preview invariant.
        _refuse_remote_media(blocks)
        # An edit writes new content too, so a channel the policy stopped
        # admitting after the post is refused here as well.
        require_channel(channel)
        if turn_muted(channel, ts=ts):
            return
        kwargs: dict[str, Any] = {"channel": channel, "ts": ts, "text": text}
        if blocks:
            kwargs["blocks"] = blocks
        self._inject_team(channel, kwargs)
        await self._web.chat_update(**kwargs)

    async def delete_message(self, channel: str, ts: str) -> None:
        kwargs: dict[str, Any] = {"channel": channel, "ts": ts}
        self._inject_team(channel, kwargs)
        await self._web.chat_delete(**kwargs)

    async def add_reaction(
        self, channel: str, ts: str, emoji: str, raise_on_error: bool = False
    ) -> None:
        kwargs: dict[str, Any] = {"channel": channel, "name": emoji, "timestamp": ts}
        self._inject_team(channel, kwargs)
        try:
            await self._web.reactions_add(**kwargs)
        except Exception:
            if raise_on_error:
                raise
            # else best-effort: swallow

    async def remove_reaction(
        self, channel: str, ts: str, emoji: str, raise_on_error: bool = False
    ) -> None:
        kwargs: dict[str, Any] = {"channel": channel, "name": emoji, "timestamp": ts}
        self._inject_team(channel, kwargs)
        try:
            await self._web.reactions_remove(**kwargs)
        except Exception:
            if raise_on_error:
                raise
            # else best-effort: swallow

    async def add_pin(self, channel: str, ts: str) -> None:
        kwargs: dict[str, Any] = {"channel": channel, "timestamp": ts}
        self._inject_team(channel, kwargs)
        await self._web.pins_add(**kwargs)

    async def remove_pin(self, channel: str, ts: str) -> None:
        kwargs: dict[str, Any] = {"channel": channel, "timestamp": ts}
        self._inject_team(channel, kwargs)
        await self._web.pins_remove(**kwargs)

    async def list_pins(self, channel: str) -> list[dict]:
        kwargs: dict[str, Any] = {"channel": channel}
        self._inject_team(channel, kwargs)
        resp = await self._web.pins_list(**kwargs)
        items = resp.get("items") or []
        pins: list[dict] = []
        for item in items:
            msg = item.get("message") or {}
            ts = msg.get("ts")
            if ts:
                pins.append({"ts": ts, "text": msg.get("text", "")})
        return pins

    async def get_permalink(self, channel: str, ts: str) -> str:
        kwargs: dict[str, Any] = {"channel": channel, "message_ts": ts}
        self._inject_team(channel, kwargs)
        resp = await self._web.chat_getPermalink(**kwargs)
        return str(resp.get("permalink") or "")

    async def create_canvas(self, channel: str, title: str, markdown: str) -> str:
        """``canvases.create`` with *channel* as the channel it is tabbed in.

        The canvas is the app's own: no canvas a person made is named here.
        """
        require_channel(channel)
        resp = await self._web.canvases_create(
            title=title,
            channel_id=channel,
            document_content={"type": "markdown", "markdown": markdown},
        )
        return str(resp.get("canvas_id") or "")

    async def replace_canvas(self, channel: str, canvas_id: str, markdown: str) -> None:
        """``canvases.edit`` with one ``replace`` of the whole document.

        Only for a canvas :meth:`create_canvas` made: a whole-document replace
        of any other canvas would delete what people wrote in it.
        """
        require_channel(channel)
        await self._web.canvases_edit(
            canvas_id=canvas_id,
            changes=[
                {
                    "operation": "replace",
                    "document_content": {"type": "markdown", "markdown": markdown},
                }
            ],
        )

    async def set_canvas_read_only(self, channel: str, canvas_id: str) -> None:
        """``canvases.access.set``: *channel*'s members read the canvas, only the app edits it."""
        require_channel(channel)
        await self._web.canvases_access_set(
            canvas_id=canvas_id, access_level="read", channel_ids=[channel]
        )

    async def canvas_permalink(self, canvas_id: str) -> str:
        return str((await self.file_info(canvas_id)).get("permalink") or "")

    async def file_info(self, file_id: str) -> dict:
        resp = await self._web.files_info(file=file_id)
        file = resp.get("file")
        return dict(file) if isinstance(file, dict) else {}

    async def views_publish(self, user_id: str, view: dict) -> None:
        await self._web.views_publish(user_id=user_id, view=view)

    async def upload_file(
        self,
        channel: str,
        thread_ts: str,
        file: str | bytes,
        filename: str,
        title: str,
        initial_comment: str | None = None,
    ) -> None:
        require_channel(channel)
        if turn_muted(channel, thread_ts):
            return
        # initial_comment defaults to None, which files_upload_v2 treats as "no
        # comment" -- the same call the comment-less callers (voice replies)
        # rely on. Explicit kwargs, not a dict spread, because the SDK's kwargs
        # are heterogeneously typed (list/bool/str), which mypy cannot check
        # through a single dict[str, str].
        resp = await self._web.files_upload_v2(
            channel=channel,
            thread_ts=thread_ts,
            file=file,
            filename=filename,
            title=title,
            initial_comment=initial_comment,
        )
        # Slack shares an uploaded file into the channel after it answers, so the
        # answer carries the file id and no message ts; the id is what deletes it.
        _record_post("file", channel, "", thread_ts=thread_ts, file_id=_uploaded_file_id(resp))

    async def open_dm(self, user_id: str) -> str:
        resp = await self._web.conversations_open(users=[user_id])
        return resp["channel"]["id"]

    async def post_ephemeral(
        self,
        channel: str,
        user_id: str,
        text: str,
        blocks: list[dict] | None = None,
        thread_ts: str | None = None,
    ) -> None:
        # Every method on this seam that accepts a blocks tree refuses remote
        # media, this one included: Slack's servers fetch media a block names
        # whatever the caller intended, and an ephemeral post reaches those
        # fetchers exactly like a channel post does. A seam where one method out
        # of three checks is a seam callers can route around by accident.
        _refuse_remote_media(blocks)
        require_channel(channel)
        if turn_muted(channel, thread_ts):
            return
        kwargs: dict = {"channel": channel, "user": user_id, "text": text}
        if blocks:
            kwargs["blocks"] = blocks
        if thread_ts:
            kwargs["thread_ts"] = thread_ts
        self._inject_team(channel, kwargs)
        await self._web.chat_postEphemeral(**kwargs)

    async def is_dm(self, channel: str) -> bool:
        """Check if channel is a 1:1 DM via conversations.info API."""
        try:
            kwargs: dict[str, Any] = {"channel": channel}
            self._inject_team(channel, kwargs)
            resp = await self._web.conversations_info(**kwargs)
            ch = resp.data.get("channel", {}) if hasattr(resp, "data") else {}  # type: ignore[union-attr]
            return bool(ch.get("is_im", False))
        except Exception:
            # Fallback to heuristic if API call fails
            return channel.startswith("D")

    async def views_open(self, trigger_id: str, view: dict) -> None:
        await self._web.views_open(trigger_id=trigger_id, view=view)

    async def views_update(self, view_id: str, view: dict) -> None:
        await self._web.views_update(view_id=view_id, view=view)

    async def get_user_info(self, user_id: str) -> dict[str, str]:
        """Look up a user's profile via users.info API."""
        try:
            resp = await self._web.users_info(user=user_id)
            user: dict = resp.get("user", {})
            profile: dict = user.get("profile", {})
            return {
                "id": user_id,
                "name": user.get("name", user_id),
                "real_name": profile.get("real_name") or user.get("name") or user_id,
            }
        except Exception:
            return {"id": user_id, "name": user_id, "real_name": user_id}

    async def get_user_profile(self, user_id: str) -> dict:
        """Look up a user's full Slack profile via users.info API."""
        resp = await self._web.users_info(user=user_id)
        user: dict = resp.get("user", {})
        profile: dict = user.get("profile", {})
        info: dict = {
            "id": user_id,
            "name": user.get("name", user_id),
            "real_name": profile.get("real_name", ""),
            "display_name": profile.get("display_name", ""),
            "title": profile.get("title", ""),
            "status_text": profile.get("status_text", ""),
            "status_emoji": profile.get("status_emoji", ""),
            "timezone": user.get("tz", ""),
            "is_bot": bool(user.get("is_bot")),
            "is_admin": bool(user.get("is_admin")),
            "image_url": profile.get("image_192", ""),
        }
        return {k: v for k, v in info.items() if v is not None and v != ""}

    # ── Streaming API ──

    async def start_stream(
        self,
        channel: str,
        thread_ts: str,
        initial_text: str | None = None,
        team_id: str | None = None,
        user_id: str | None = None,
    ) -> str | None:
        """Start a streaming message via chat.startStream with task plan mode."""
        # Outside the try: a refused channel must not demote to a plain post,
        # which the same check refuses anyway.
        require_channel(channel)
        if turn_muted(channel, thread_ts):
            return None
        try:
            # Resolve this channel's home workspace before reading the cache.
            # Inbound Slack handlers call ensure_channel_team() once per message,
            # so a stream started from a Slack event always finds a warm cache.
            # The dashboard->Slack MIRROR does not: it starts a stream with no
            # inbound event behind it, and this cache is per-process in memory, so
            # a gateway restart -- or a session linked from Slack and then driven
            # only from the dashboard -- leaves the channel unresolved. With
            # neither a cached team nor an explicit team_id, an org-wide install
            # rejects chat.startStream with missing_recipient_team_id and the
            # stream silently demotes to the non-streaming chat.update surface.
            #
            # Resolving the HOME team needs only the channel, which every caller
            # already has, so this is fixed here rather than by threading a
            # team_id (or a linking user) down from each call site. Costs nothing
            # for the inbound callers: ensure_channel_team returns without an API
            # call when the channel is already cached or already known
            # unresolvable, which one inbound message per channel guarantees.
            await self.ensure_channel_team(channel)
            # Again after that await: a policy installed while it ran must hold.
            require_channel(channel)
            body: dict[str, Any] = {
                "channel": channel,
                "task_display_mode": "plan",
            }
            # A Slack Code channel streams TOP-LEVEL (the whole channel is one
            # session), which Slack spells by omitting thread_ts: an empty string
            # is rejected. Every threaded caller passes a real ts, unchanged.
            if thread_ts:
                body["thread_ts"] = thread_ts
            # Workspace routing for org-wide installs.  Prefer the cached
            # home team for this channel — that's the workspace the channel
            # lives in, which is what ``body["team_id"]`` must route to.
            # Fall back to the caller-supplied recipient's team_id only when
            # the home team hasn't been resolved yet.
            cache = getattr(self, "_channel_team", None)
            cached_team = cache.get(channel) if cache else None
            workspace_team = cached_team or team_id
            if workspace_team:
                body["team_id"] = workspace_team
            # An org-wide install rejects startStream with
            # ``missing_recipient_team_id`` when the recipient's workspace is
            # unknown, so fall back to the channel's cached team: for a channel
            # message the recipient's workspace IS the channel's workspace.
            # Without the fallback every caller that does not thread an explicit
            # team_id (the renderer transport path) is rejected on each turn and
            # silently demoted to the non-streaming chat.update surface.
            recipient_team = team_id or cached_team
            if recipient_team:
                body["recipient_team_id"] = recipient_team
            if user_id:
                body["recipient_user_id"] = user_id
            chunks: list[dict[str, Any]] = []
            if initial_text:
                chunks.append({"type": "markdown_text", "text": initial_text})
            if chunks:
                body["chunks"] = chunks
            resp = await self._web.api_call("chat.startStream", json=body)
            note_message(channel, resp.get("ts"))
            _record_post(
                "stream",
                _answered_channel(resp, channel),
                resp.get("ts") or "",
                thread_ts=thread_ts,
            )
            return resp.get("ts")
        except Exception as exc:
            # A turn with no originating Slack user -- a subagent run, or a cron
            # job streaming into a channel -- carries user_id="", so the body
            # omits recipient_user_id. On an org-wide (Enterprise Grid) install
            # Slack rejects that with ``missing_recipient_user_id`` (and the
            # team-less variant ``missing_recipient_team_id``); on a
            # single-workspace install the same call streams fine. The caller
            # demotes to chat.update on the None return either way, so this known
            # rejection is routine, not a defect: log one line without a stack
            # trace. Anything else is unexpected and keeps the full traceback.
            code = ""
            try:
                code = str(getattr(exc, "response", {}).get("error", "") or "")
            except Exception:
                code = ""
            if code in ("missing_recipient_user_id", "missing_recipient_team_id"):
                logger.warning("chat.startStream has no recipient (%s); using chat.update", code)
            else:
                logger.warning("chat.startStream failed", exc_info=True)
            return None

    async def append_stream(self, channel: str, ts: str, text: str) -> bool:
        """Append markdown text to a streaming message via chat.appendStream."""
        if turn_muted(channel, ts=ts):
            return False
        try:
            # Each chunk is new content; see update_message.
            require_channel(channel)
            body: dict[str, Any] = {
                "channel": channel,
                "ts": ts,
                "chunks": [{"type": "markdown_text", "text": text}],
            }
            self._inject_team(channel, body)
            await self._web.api_call("chat.appendStream", json=body)
            return True
        except Exception:
            logger.debug("chat.appendStream failed", exc_info=True)
            return False

    async def append_task(
        self,
        channel: str,
        ts: str,
        task_id: str,
        title: str,
        status: str,
        details: str = "",
        output: str = "",
    ) -> bool:
        """Append a task_update chunk to a streaming message."""
        if turn_muted(channel, ts=ts):
            return False
        try:
            # Each chunk is new content; see update_message.
            require_channel(channel)
            task: dict[str, Any] = {
                "type": "task_update",
                "id": task_id,
                "title": title,
                "status": status,
            }
            if details:
                task["details"] = details
            if output:
                task["output"] = output
            body: dict[str, Any] = {"channel": channel, "ts": ts, "chunks": [task]}
            self._inject_team(channel, body)
            await self._web.api_call("chat.appendStream", json=body)
            return True
        except Exception:
            logger.debug("chat.appendStream task_update failed", exc_info=True)
            return False

    async def set_plan_title(self, channel: str, ts: str, title: str) -> bool:
        """Retitle a streaming message's plan with a plan_update chunk."""
        if turn_muted(channel, ts=ts):
            return False
        try:
            require_channel(channel)
            body: dict[str, Any] = {
                "channel": channel,
                "ts": ts,
                "chunks": [{"type": "plan_update", "title": title}],
            }
            self._inject_team(channel, body)
            await self._web.api_call("chat.appendStream", json=body)
            return True
        except Exception:
            logger.debug("chat.appendStream plan_update failed", exc_info=True)
            return False

    async def stop_stream(
        self,
        channel: str,
        ts: str,
        final_text: str | None = None,
        blocks: list[dict] | None = None,
    ) -> bool:
        """Stop a streaming message via chat.stopStream.

        We intentionally do NOT call chat.update after stopping — the streamed
        content already has rich formatting (syntax-highlighted code blocks, etc.)
        that chat.update would downgrade to plain mrkdwn.

        ``blocks`` (e.g. the timing footer) render at the bottom of the finalized
        message. False means Slack did not take them either.
        """
        if turn_muted(channel, ts=ts):
            return False
        try:
            # The same blocks check as every other method here that takes a tree;
            # a refused tree returns False with no call made, so the caller's
            # retry without blocks still closes the stream.
            _refuse_remote_media(blocks)
            # Each chunk is new content; see update_message.
            require_channel(channel)
            body: dict[str, Any] = {"channel": channel, "ts": ts}
            if blocks:
                body["blocks"] = blocks
            self._inject_team(channel, body)
            await self._web.api_call("chat.stopStream", json=body)
            return True
        except Exception:
            logger.debug("chat.stopStream failed", exc_info=True)
            return False

    async def set_thread_status(self, channel: str, thread_ts: str, status: str) -> bool:
        """Set the thread's loading status.

        With agent sessions live this drives ``agents.sessions.setStatus`` (the
        text picks the lifecycle state; see ``agent_sessions.status``); otherwise,
        or when that driver hands the call back, ``assistant.threads.setStatus``.

        True when Slack shows it: the agent-session driver handled it, or Slack
        accepted the old call (the SDK raises on an ``ok: false`` answer, e.g. a
        thread that is not an assistant thread, which reads as False). A write a
        native Stop silenced shows nothing, so it reads as False.
        """
        if turn_muted(channel, thread_ts or None):
            return False
        driver = self.agent_sessions
        if driver is not None:
            if await driver.set_text(channel, thread_ts, status):
                return True
            # A Stop can land while the native call is in flight: the old call
            # must not post after it.
            if turn_muted(channel, thread_ts or None):
                return False
        try:
            if status:  # clearing the indicator adds no content
                require_channel(channel)
            await self._web.api_call(
                "assistant.threads.setStatus",
                params={"channel_id": channel, "thread_ts": thread_ts, "status": status},
            )
        except Exception:
            logger.debug("assistant.threads.setStatus failed", exc_info=True)
            return False
        return True

    async def set_thread_title(self, channel: str, thread_ts: str, title: str) -> None:
        """Set the thread's title: ``agents.sessions.rename`` when live, else setTitle.

        Callers pass a session key (``slack:<ts>``) as often as a bare ts; the
        agent-session call needs the bare thread ts and skips a key naming none.
        """
        from kiro_crew.slack.agent_sessions.status import thread_ts_of

        bare = thread_ts_of(thread_ts)
        # Keyed by thread: a Stop silences only its own thread's title, never
        # another thread's in the same channel. A key naming no thread (a
        # single-session DM) addresses the channel, as before.
        if turn_muted(channel, bare):
            return
        driver = self.agent_sessions
        if driver is not None:
            if bare is None or await driver.rename(channel, bare, title):
                return
            if turn_muted(channel, bare):
                return  # a Stop landed during the native call
        try:
            require_channel(channel)  # thread text is content; see update_message
            await self._web.api_call(
                "assistant.threads.setTitle",
                params={"channel_id": channel, "thread_ts": thread_ts, "title": title},
            )
        except Exception:
            logger.debug("assistant.threads.setTitle failed", exc_info=True)

    async def set_session_status(self, channel: str, thread_ts: str | None, status: str) -> bool:
        """``agents.sessions.setStatus`` through the live driver; False when off."""
        if turn_muted(channel, thread_ts):
            return False
        driver = self.agent_sessions
        if driver is None:
            return False
        return await driver.set_status(channel, thread_ts, status)

    async def set_suggested_prompts(
        self, channel: str, thread_ts: str, prompts: list[dict[str, str]]
    ) -> None:
        """Set suggested prompts via assistant.threads.setSuggestedPrompts."""
        if turn_muted(channel, thread_ts):
            return
        try:
            require_channel(channel)  # thread text is content; see update_message
            import json

            await self._web.api_call(
                "assistant.threads.setSuggestedPrompts",
                params={
                    "channel_id": channel,
                    "thread_ts": thread_ts,
                    "prompts": json.dumps(prompts),
                },
            )
        except Exception:
            logger.debug("assistant.threads.setSuggestedPrompts failed", exc_info=True)

    @staticmethod
    def _extract_inline_texts(elements: list[dict[str, Any]]) -> list[str]:
        """Extract text from inline rich_text elements (text, link, user, emoji, channel, usergroup)."""
        texts: list[str] = []
        for element in elements:
            inline_type = element.get("type")
            if inline_type == "text":
                texts.append(element.get("text", ""))
            elif inline_type == "link":
                texts.append(element.get("url", ""))
            elif inline_type == "user":
                texts.append(f'<@{element.get("user_id", "")}>')
            elif inline_type == "emoji":
                texts.append(f':{element.get("name", "")}:')
            elif inline_type == "channel":
                texts.append(f'<#{element.get("channel_id", "")}>')
            elif inline_type == "usergroup":
                texts.append(f'<!subteam^{element.get("usergroup_id", "")}>')
        return [t for t in texts if t]

    async def probe_channel_history(self, channel: str) -> str | None:
        """Capability probe: one ``conversations.history`` call with limit=1.

        The lightest way to prove the installed token's grant can actually
        read the channel — ``conversations.info`` is not a substitute because
        reading a private channel's info needs ``groups:read``, which the same
        stale install may also lack.
        """
        kwargs: dict[str, Any] = {"channel": channel, "limit": 1}
        self._inject_team(channel, kwargs)
        try:
            await self._web.conversations_history(**kwargs)
        except (SlackClientError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
            resp = getattr(exc, "response", None)
            error = ""
            if resp is not None:
                try:
                    error = str(resp.get("error", "") or "")
                except Exception:
                    error = ""
            if error:
                return error
            logger.debug("history probe failed for %s", channel, exc_info=True)
        return None

    async def fetch_message(self, channel: str, ts: str) -> str | None:
        """Fetch a single message's text by channel and timestamp.

        Prefers content extracted from Block Kit ``blocks`` and falls back
        to the top-level ``text`` field when blocks yield nothing.
        """
        message = await self._fetch_single_message(channel, ts)
        return self._message_text(message) if message is not None else None

    async def fetch_message_detail(self, channel: str, ts: str) -> dict[str, str] | None:
        """Fetch a single message's text and author with one history read.

        ``bot_name`` is the posting app's display name (``bot_profile.name``,
        else the legacy ``username``) and is set only for app-posted messages.
        """
        message = await self._fetch_single_message(channel, ts)
        if message is None:
            return None
        text = self._message_text(message)
        if not text:
            return None
        bot_id = str(message.get("bot_id") or "")
        bot_profile = message.get("bot_profile")
        bot_name = ""
        if bot_id:
            if isinstance(bot_profile, dict):
                bot_name = str(bot_profile.get("name") or "")
            bot_name = bot_name or str(message.get("username") or "")
        return {
            "text": text,
            "user": str(message.get("user") or ""),
            "bot_id": bot_id,
            "bot_name": bot_name,
        }

    async def _fetch_single_message(self, channel: str, ts: str) -> dict[str, Any] | None:
        """The raw message at *ts* in *channel*, or None on failure."""
        try:
            kwargs: dict[str, Any] = {
                "channel": channel,
                "oldest": ts,
                "latest": ts,
                "inclusive": True,
                "limit": 1,
            }
            self._inject_team(channel, kwargs)
            resp = await self._web.conversations_history(**kwargs)
            messages: list[dict[str, Any]] = resp.get("messages", [])
            if messages:
                return messages[0]
        except (SlackClientError, aiohttp.ClientError, asyncio.TimeoutError):
            logger.debug("fetch_message failed for %s/%s", channel, ts, exc_info=True)
        return None

    @classmethod
    def _message_text(cls, message: dict[str, Any]) -> str | None:
        """A message's readable text: Block Kit content first, then ``text``."""
        text = message.get("text", "")
        parts: list[str] = []
        for block in message.get("blocks", []):
            block_type = block.get("type")
            if block_type == "section":
                text_obj = block.get("text")
                if text_obj:
                    section_text = text_obj.get("text", "")
                    if section_text:
                        parts.append(section_text)
            elif block_type == "rich_text":
                for rich_text_element in block.get("elements", []):
                    # rich_text_list has children that are each rich_text_section;
                    # rich_text_preformatted and rich_text_quote have inline
                    # elements directly, so the else branch handles them correctly.
                    leaves = (
                        rich_text_element.get("elements", [])
                        if rich_text_element.get("type") == "rich_text_list"
                        else [rich_text_element]
                    )
                    for leaf in leaves:
                        inline_texts = cls._extract_inline_texts(leaf.get("elements", []))
                        if inline_texts:
                            parts.append("".join(inline_texts))
        return "\n".join(parts) or text or None

    async def fetch_thread_replies(
        self,
        channel: str,
        thread_ts: str,
        limit: int = 200,
        warn_on_pagination: bool = True,
        *,
        oldest: str | None = None,
        latest: str | None = None,
    ) -> list[dict]:
        """Fetch parent message + replies via conversations.replies API.

        *oldest* / *latest* bound the range by ts, both exclusive. Unset, they
        are left out, so the request is the same unbounded read as before.
        """
        bounds: dict[str, Any] = {}
        if oldest:
            bounds["oldest"] = oldest
        if latest:
            bounds["latest"] = latest
        try:
            resp = await self._web.conversations_replies(
                channel=channel,
                ts=thread_ts,
                limit=limit,
                **bounds,
            )
            data: dict = resp.data if hasattr(resp, "data") else dict(resp)  # type: ignore[assignment,call-overload]
            messages: list[dict] = data.get("messages", [])
            meta: dict = data.get("response_metadata", {})
            if warn_on_pagination and meta.get("next_cursor"):
                logger.warning(
                    "Thread %s/%s has more messages than limit=%d; import is incomplete",
                    channel,
                    thread_ts,
                    limit,
                )
            return messages
        except (SlackClientError, aiohttp.ClientError, asyncio.TimeoutError):
            logger.debug("fetch_thread_replies failed for %s/%s", channel, thread_ts, exc_info=True)
        return []

    async def fetch_channel_messages(self, channel: str, *, latest: str, limit: int) -> list[dict]:
        """One ``conversations.history`` page before *latest* (exclusive), newest first."""
        kwargs: dict[str, Any] = {"channel": channel, "latest": latest, "limit": limit}
        self._inject_team(channel, kwargs)
        try:
            resp = await self._web.conversations_history(**kwargs)
        except (SlackClientError, aiohttp.ClientError, asyncio.TimeoutError):
            logger.debug("fetch_channel_messages failed for %s", channel, exc_info=True)
            return []
        messages: list[dict] = resp.get("messages", [])
        return messages

    async def fetch_history(
        self, channel: str, limit: int, *, thread_ts: str | None = None, oldest: str | None = None
    ) -> list[dict]:
        """The newest *limit* messages no bot posted, newest first.

        Reads one thread when *thread_ts* is set, else the channel timeline;
        only messages after *oldest* count. Bot posts are dropped before *limit*
        applies, so a run of them cannot hide a reply. Unlike
        ``fetch_thread_replies`` every error raises: a caller waiting for a reply
        must not read one as "none".
        """
        kwargs: dict[str, Any] = {"channel": channel, "limit": _HISTORY_PAGE_SIZE}
        if thread_ts:
            kwargs["ts"] = thread_ts
        if oldest:
            kwargs["oldest"] = oldest
        self._inject_team(channel, kwargs)
        read = self._web.conversations_replies if thread_ts else self._web.conversations_history

        def wanted(m: dict) -> bool:
            # conversations.replies returns the thread's parent whatever oldest says.
            newer = not oldest or float(m.get("ts") or 0) > float(oldest)
            return newer and not (m.get("bot_id") or m.get("subtype") == "bot_message")

        found: dict[str, dict] = {}  # by ts: a repeated parent is kept once
        for _ in range(_HISTORY_MAX_PAGES):
            resp = await read(**kwargs)
            page: list[dict] = resp.get("messages", [])
            found.update((str(m.get("ts")), m) for m in page if wanted(m))
            kwargs["cursor"] = (resp.get("response_metadata") or {}).get("next_cursor")
            # The timeline is newest-first, so it stops once it has enough; a
            # thread is oldest-first, so its newest replies are on the last page.
            if not kwargs["cursor"] or (not thread_ts and len(found) >= limit):
                break
        else:
            raise RuntimeError(
                f"{thread_ts or channel} has more than {_HISTORY_MAX_PAGES} pages to read; "
                "pass a later oldest"
            )
        newest = sorted(found.values(), key=lambda m: float(m.get("ts") or 0), reverse=True)
        return newest[:limit]

    async def conversations_list(self) -> list[dict]:
        """Fetch all public + private channels the bot is a member of.

        Paginates via cursor and returns a flat list of channel dicts. Each
        dict contains ``id``, ``name``, and Slack's standard channel fields.
        """
        out: list[dict] = []
        cursor: str | None = None
        for _ in range(_CONVERSATIONS_LIST_MAX_PAGES):
            try:
                kwargs: dict[str, Any] = {
                    "types": "public_channel,private_channel",
                    "exclude_archived": True,
                    "limit": _CONVERSATIONS_LIST_PAGE_SIZE,
                }
                if cursor:
                    kwargs["cursor"] = cursor
                resp = await self._web.conversations_list(**kwargs)
                data: dict = resp.data if hasattr(resp, "data") else dict(resp)  # type: ignore[assignment,call-overload]
                channels: list[dict] = data.get("channels", [])
                out.extend(channels)
                cursor = data.get("response_metadata", {}).get("next_cursor", "")
                if not cursor:
                    break
            except (SlackClientError, aiohttp.ClientError, asyncio.TimeoutError):
                logger.debug("conversations_list page failed", exc_info=True)
                # Re-raise while nothing has been collected yet: an all-empty
                # result caused by a failing page (e.g. an empty first page that
                # carried a next_cursor, then a later page erroring) must stay a
                # failure, not a successful empty refresh — otherwise the
                # resolver caches [] for an hour and suppresses retries. Once we
                # have channels, keep the partial result instead.
                if not out:
                    raise
                break
        return out

    async def download_file(self, url: str, dest: str) -> None:
        """Download a Slack-hosted file using the bot token for auth.

        The URL comes from the inbound event envelope, not from us, so it is
        validated before the bot token is attached to a request for it: HTTPS,
        a host inside :data:`_SLACK_FILE_DOMAIN`, and the default port.

        Redirects are followed by hand, at most ``_FILE_DOWNLOAD_MAX_REDIRECTS``
        hops, and each hop's target passes the same check before the token is
        sent to it. aiohttp's own redirect handling stays off because it
        replays an explicitly set ``Authorization`` header to any host; a hop
        that leaves Slack is refused with the token never sent to it. When
        Slack answers a redirect with an HTML page (its sign-in page, which is
        where it sends a token that lacks ``files:read``), the error names that
        scope instead of saving the page as the file. Mirrors
        ``discord/client.py::download_attachment``, which guards its
        (credential-free) CDN fetch the same way.

        A failed fetch is a ``ValueError`` naming the status or the error class
        only: the shared ingest logs it and shows it in the chat, and aiohttp's
        own text for both holds the file's URL.
        """
        try:
            await self._fetch_file(url, dest)
        except aiohttp.ClientConnectorCertificateError:
            raise  # as before: its text names the host, the port and the certificate fault
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            if not isinstance(exc, aiohttp.ClientError) and exc.errno is not None:
                raise  # as before: the operating system timed out (the temp file), not the fetch
            # A connect error and an unusable proxy name only a host, a port and the
            # cause: log those here, since the reason below is also shown in the chat.
            if isinstance(exc, (aiohttp.ClientConnectorError, ProxyUnavailable)):
                logger.warning("Slack file download could not connect: %s", exc)
            raise ValueError(
                f"Slack file download transport error ({type(exc).__name__})"
            ) from None

    async def _fetch_file(self, url: str, dest: str) -> None:
        """:meth:`download_file`'s fetch, raising aiohttp's own errors."""
        if getattr(self, "_relay", False):
            # The token here is the relay host token, which must never reach
            # Slack's file host; relay mode carries no files.
            raise SlackRelayModeOff("Slack files are not available in relay mode")
        _check_slack_file_url(url, "refusing non-Slack file URL")

        headers = {"Authorization": f"Bearer {self._web.token}"}
        timeout = aiohttp.ClientTimeout(
            total=_FILE_DOWNLOAD_TIMEOUT_SECS,
            sock_connect=_FILE_DOWNLOAD_IDLE_SECS,
            sock_read=_FILE_DOWNLOAD_IDLE_SECS,
        )
        redirected = False
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for _ in range(_FILE_DOWNLOAD_MAX_REDIRECTS + 1):
                async with session.get(
                    url,
                    headers=headers,
                    allow_redirects=False,
                    proxy=resolve_proxy(url),
                ) as resp:
                    if 300 <= resp.status < 400:
                        location = resp.headers.get("Location", "")
                        if not location:
                            raise ValueError("Slack file redirect has no Location")
                        url = urllib.parse.urljoin(url, location)
                        _check_slack_file_url(
                            url, "refusing Slack file redirect to a non-Slack URL"
                        )
                        redirected = True
                        continue
                    if resp.status >= 400:
                        # Status only: aiohttp's ClientResponseError puts the whole
                        # URL of this hop in its str().
                        raise ValueError(f"Slack file download failed (status {resp.status})")
                    if redirected and resp.content_type == "text/html":
                        logger.warning(
                            "Slack file download was redirected to an HTML page;"
                            " the bot token likely lacks the files:read scope"
                        )
                        raise ValueError(
                            "Slack sent a sign-in page instead of the file: add the"
                            " files:read bot scope to the Slack app and reinstall it"
                        )
                    # Off-loop: a 20 MiB document is ~320 write() calls, and this
                    # runs on the gateway's single event loop.
                    fh = await asyncio.to_thread(open, dest, "wb")
                    try:
                        async for chunk in resp.content.iter_chunked(65536):
                            await asyncio.to_thread(fh.write, chunk)
                    finally:
                        await asyncio.to_thread(fh.close)
                    return
        raise ValueError("too many Slack file redirects")
