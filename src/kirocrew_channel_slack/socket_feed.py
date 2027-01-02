"""Real Slack inbound: Socket Mode envelopes -> a durable journal -> :class:`Inbox`.

Socket Mode has no read position, so this module makes one. Each envelope Slack
pushes is turned into one update row with the next sequence number, appended to
a journal file and fsynced, and only THEN acked to Slack. The inbox reads rows
by sequence number exactly as it reads the fake Slack's ``events.poll``.

* ``kill -9`` before the ack: Slack retries the envelope; the row key (channel
  and message ``ts``) is already in the journal, so the retry is dropped.
* ``kill -9`` while no socket is open: on every ``hello`` (each connect and
  reconnect) the feed reads ``conversations.history`` after the newest ``ts`` it
  holds for each conversation it has seen, through the same key check, so a gap
  is filled and nothing is doubled.

Mentions arrive twice (``message.*`` and ``app_mention``) with the same channel
and ``ts``, so the key check also keeps them single.

The Socket Mode client is the official ``slack_sdk`` one (``builtin`` transport,
no extra dependency); its listeners run on its own threads, hence the lock.

A link that keeps breaking must not turn into a storm of Slack calls. One
backfill runs at a time, reading gaps pinned at each hello. A gap whose read fails
stays saved and is asked once per paced pass; passes are at least 300 s apart.
A deleted thread or an untracked thread missing a read scope loses its gap.
A pass reads conversation gaps and thread
gaps from one list, in the order saved, so a gap that timed out waits behind both.
The opt-in start window is listed once for a hello, from that hello's time; a
listing Slack did not answer is asked again in the next pass, and the pass reads
the gaps it has meanwhile.
An HTTP 429 on a later page retries that page at most three
times after Slack's wait; otherwise it ends reads of that method for the pass.
The other method continues, and the next pass waits as long as Slack asked and
never starts right after the last. A reconnect after a
short-lived session waits, twice as long each time up to a cap, and every
reconnect opens a new client (:meth:`SocketFeed._new_client` says why). A link
that goes a minute without Slack's hello reads unreachable on the Bots page
(:mod:`kirocrew_channel_slack.status`).
"""

from __future__ import annotations

import json
import os
import threading
import time
import traceback
from collections import Counter, OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

from slack_sdk.errors import SlackApiError
from slack_sdk.socket_mode import SocketModeClient
from slack_sdk.socket_mode.client import BaseSocketModeClient
from slack_sdk.socket_mode.request import SocketModeRequest
from slack_sdk.socket_mode.response import SocketModeResponse
from slack_sdk.web import WebClient

from kirocrew_channel_kit.files import file_rows
from kirocrew_channel_kit.owner import open_state, read_state
from kirocrew_channel_slack.names import Names, user_label
from kirocrew_channel_slack.status import UNREACHABLE, UNREACHABLE_AFTER_S

#: Message subtypes that are a person (or bot) saying something new. Edits,
#: deletes, joins and the like are not delivered.
_SAID = frozenset({"", "thread_broadcast", "file_share", "bot_message", "me_message"})
#: Agent-session events (the app's ``agent_view``); the same names as the built-in
#: Slack's ``slack/agent_sessions/session_events.py``.
EVENT_STOPPED = "agent_session_stopped"
EVENT_TITLE = "agent_session_title_changed"
#: Journal rows kept after a compaction, for the key check and the backfill marks.
KEEP_ROWS = 5_000
#: Compact once the journal holds this many rows.
COMPACT_AT = 10_000
#: Backfill reads at most this many messages per conversation per connect.
# shortcut: a gap longer than this is held, not filled: nothing is taken, so the
# mark does not move and nothing is skipped, and the log says backfill_cut. Raise
# it, or keep a durable page position, if outages that long must self-heal.
BACKFILL_MAX = 10_000
#: How far before a hello the backfill mark may sit, for clock skew with Slack.
CLOCK_SKEW_S = 5.0
#: Threads (and roots, which may get a first reply) whose replies are re-read on
#: connect, most recently active first. Each costs one conversations.replies call.
# shortcut: Slack has no "replies since" call, so a thread pushed out of this set
# by newer activity is not re-read; the log says backfill_thread_dropped. Raise
# it, or keep a durable per-thread mark file, if bots work in more threads at once.
BACKFILL_THREADS = 200
#: Seconds between two Web API calls of one backfill, so a pass over every tracked
#: thread stays under Slack's limit for these reads (about 50 a minute per method).
BACKFILL_PACE_S = 1.5
#: Rate-limit waits allowed for one page after the first page of a gap.
PAGE_RATE_LIMIT_WAITS = 3
#: Slack's error for a deleted thread, whose gap is always dropped.
THREAD_GONE = "thread_not_found"
#: The wait after an HTTP 429 that names none, and the longest wait taken from one.
RETRY_AFTER_S = 30.0
RETRY_AFTER_MAX_S = 3600.0
#: Seconds from the end of one backfill to the start of the next, so reconnects
#: that follow each other closely share one: a message sent in between waits at
#: most this long.
BACKFILL_REST_S = 300.0
#: A session that ends sooner than this after it was opened is short-lived.
SHORT_SESSION_S = 60.0
#: The wait before the reconnect that follows one short-lived session. It doubles
#: with each further one in a row, up to the cap; a session that lasts ends the row.
RECONNECT_FIRST_S = 5.0
RECONNECT_CAP_S = 300.0
#: Seconds between two looks at whether the socket is still open.
RECONNECT_POLL_S = 1.0
#: Seconds between two logged socket error tracebacks.
ERROR_TRACE_EVERY_S = 600.0
#: The ``via`` of a relayed envelope the gateway read back from its own file after a
#: restart (``relay_feed``): not read from Slack, so its row is never live.
REPLAY_VIA = "relay-replay"
#: Conversation kinds listed for the start window. Private channels and group DMs
#: need groups:read / mpim:read, which the app may not hold.
SEED_TYPES = "public_channel,im"


def _retry_after(exc: SlackApiError) -> float | None:
    """The seconds Slack asked to wait when *exc* is a rate limit (HTTP 429), else None."""
    resp = exc.response
    if getattr(resp, "status_code", 0) != 429 and resp.get("error") != "ratelimited":
        return None
    raw = str((getattr(resp, "headers", None) or {}).get("Retry-After", "")).strip()
    return min(float(raw), RETRY_AFTER_MAX_S) if raw.isdigit() else RETRY_AFTER_S


class _Client(SocketModeClient):
    """The SDK's client, which never reconnects by itself.

    Its own reconnects are off (``auto_reconnect_enabled``). The one it still
    makes, for Slack's ``disconnect`` message, does nothing here: the feed reads
    that message itself (``SocketFeed._on_raw``) and opens a new client.
    """

    def connect_to_new_endpoint(self, force: bool = False) -> None:
        return None


def _envelope_team(kind: str, payload: dict[str, Any]) -> str:
    """The workspace a Socket Mode envelope came from ("" when it names none)."""
    if kind == "interactive":
        return str((payload.get("team") or {}).get("id") or "")
    return str(payload.get("team_id") or (payload.get("event") or {}).get("team") or "")


def _conversation_kind(conv: dict[str, Any]) -> str:
    """The Slack ``channel_type`` (channel, group, mpim, im) of a conversation object."""
    if conv.get("is_im"):
        return "im"
    if conv.get("is_mpim"):
        return "mpim"
    if conv.get("is_private") or conv.get("is_group"):
        return "group"
    return "channel" if conv.get("is_channel") else ""


def open_append_nofollow(path: Path) -> IO[bytes]:
    """*path* opened to append, owner-only, refusing to follow a link at it.

    The server runs outside the agents' sandbox, and an agent can write in the data
    home: a link it plants at a state path must not turn this write onto a file it
    picked.
    """
    return open_state(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, "ab")


def _is_dm(conversation: str) -> bool:
    """A direct message (Slack ids start with ``D``): ``message.im`` brings every one."""
    return conversation.startswith("D")


def message_update(ev: dict[str, Any], bot_user: str) -> tuple[str, dict[str, Any]] | None:
    """(key, inbox message) for a Slack event, or None when it is not delivered."""
    kind = ev.get("type")
    if kind == "reaction_added":
        item = ev.get("item") or {}
        if item.get("type") != "message":
            return None
        user = str(ev.get("user", ""))
        name = str(ev.get("reaction", ""))
        msg: dict[str, Any] = {
            "kind": "reaction",
            "key": f"reaction:{ev.get('event_ts')}:{user}:{name}",
            "message_id": item.get("ts"),
            "conversation": item.get("channel"),
            "user": user,
            "text": f"(reaction) :{name}: on message {item.get('ts')}",
            "thread": None,
            "mentions_bot": False,
            "ts": float(ev.get("event_ts") or 0),
        }
        return msg["key"], msg
    if kind in (EVENT_STOPPED, EVENT_TITLE):
        channel, thread = str(ev.get("channel") or ""), str(ev.get("thread_ts") or "")
        if not channel:
            return None
        title = str(ev.get("title") or "").strip()
        msg = {
            "kind": "stop" if kind == EVENT_STOPPED else "title",
            "key": f"{kind}:{channel}:{thread}:{ev.get('event_ts')}",
            "message_id": thread or str(ev.get("event_ts") or ""),
            "conversation": channel,
            "user": str(ev.get("user") or ""),
            "text": (
                "(stop) the person pressed Stop" if kind == EVENT_STOPPED else f"(title) {title}"
            ),
            "value": title if kind == EVENT_TITLE else "",
            "thread": thread or None,
            "mentions_bot": False,
            "ts": float(ev.get("event_ts") or 0),
        }
        return msg["key"], msg
    if kind not in ("message", "app_mention"):
        return None
    if str(ev.get("subtype") or "") not in _SAID or ev.get("hidden"):
        return None
    channel, ts = str(ev.get("channel") or ""), str(ev.get("ts") or "")
    if not channel or not ts:
        return None
    text = str(ev.get("text") or "")
    thread = str(ev.get("thread_ts") or "")
    msg = {
        "kind": "message",
        "key": f"message:{channel}:{ts}",
        "message_id": ts,
        "conversation": channel,
        "user": str(ev.get("user") or ev.get("bot_id") or ""),
        # Another app's or bot's post, a post an app made under a person's own id
        # included (it carries the app's id or profile). ``"*"`` hears it too; the
        # gateway bounds how many in a row a thread takes, so two bots on "*"
        # cannot answer each other without end.
        "is_bot": bool(ev.get("bot_id") or ev.get("app_id") or ev.get("bot_profile"))
        or ev.get("subtype") == "bot_message"
        # Slackbot's own post (a reminder) carries none of those marks.
        or ev.get("user") == "USLACKBOT",
        "text": text,
        "thread": thread if thread and thread != ts else None,
        "mentions_bot": bool(bot_user) and f"<@{bot_user}>" in text,
        "ts": float(ts),
        "files": file_rows(ev.get("files")),
        # Slack's own kind of conversation (im, mpim, channel, group). An
        # ``app_mention`` names none; ``take`` fills it from what this feed learned.
        "channel_type": str(ev.get("channel_type") or ""),
    }
    # A person's message carries its author's profile, and a bot's its bot profile:
    # the name needs no lookup (and no users:read scope) then.
    named = user_label(ev.get("user_profile") or {}) or str(
        (ev.get("bot_profile") or {}).get("name") or ""
    )
    if named:
        msg["user_name"] = named
    return msg["key"], msg


def interactive_updates(payload: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """One row per action of a ``block_actions`` payload: the raw ids, no meaning.

    What a click means (an approval, say) is for whoever reads the queue.
    """
    if payload.get("type") != "block_actions":
        return []
    user = str((payload.get("user") or {}).get("id") or "")
    container = payload.get("container") or {}
    channel = str((payload.get("channel") or {}).get("id") or container.get("channel_id") or "")
    message = payload.get("message") or {}
    ts = str(container.get("message_ts") or message.get("ts") or "")
    thread = message.get("thread_ts")
    out: list[tuple[str, dict[str, Any]]] = []
    for act in payload.get("actions") or []:
        action_id = str(act.get("action_id") or "")
        value = act.get("value")
        if value is None and act.get("selected_option"):
            value = (act["selected_option"] or {}).get("value")
        key = f"interactive:{payload.get('trigger_id')}:{action_id}:{act.get('action_ts')}"
        out.append(
            (
                key,
                {
                    "kind": "interactive",
                    "key": key,
                    "message_id": ts,
                    "conversation": channel,
                    "user": user,
                    "text": f"(button) {action_id} {value or ''}".strip(),
                    "action_id": action_id,
                    "value": str(value or ""),
                    "thread": thread if thread and thread != ts else None,
                    "mentions_bot": False,
                    "ts": float(act.get("action_ts") or 0),
                },
            )
        )
    return out


def _cut_torn_tail(journal: Path) -> None:
    """Drop a last line a crash cut mid-write, so the next append starts a fresh line.

    That line's envelope was never acked (the ack follows the fsync), so Slack sends
    it again. Left in place, the next row would be glued onto it and lost on replay.
    """
    with open_state(journal, os.O_RDWR, "r+b") as fh:
        data = fh.read()
        if not data or data.endswith(b"\n"):
            return
        fh.truncate(data.rfind(b"\n") + 1)
        fh.flush()
        os.fsync(fh.fileno())


class SocketFeed:
    def __init__(
        self,
        app_token: str,
        web: WebClient,
        bot_user: str,
        journal: Path | None,
        start_seq: int,
        log: Callable[..., None] = lambda event, /, **kw: None,
        seed_since_s: float = 0,
        team_id: str = "",
        reads: WebClient | None = None,
    ):
        self.web, self.bot_user, self.journal, self.log = web, bot_user, journal, log
        #: The workspace the token signed in to, the one the posture admitted. An
        #: envelope from any other workspace (an app installed in several) is acked
        #: and dropped, never journaled.
        # shortcut: an org-wide Enterprise Grid install sends every workspace's
        # events; admit each by its own posture question if that is needed.
        self.team_id = team_id
        self._lock = threading.Lock()
        self._rollback_size: int | None = None
        self._dir_sync_owed = False
        self._rows: list[dict[str, Any]] = []
        self._keys: OrderedDict[str, None] = OrderedDict()
        #: conversation id -> newest top-level ts held, the backfill start point.
        self.latest: dict[str, str] = {}
        #: (conversation, thread ts) -> newest reply ts held, most recent thread last.
        self.latest_thread: dict[tuple[str, str], str] = {}
        #: The marks as of the last compaction, for rows it dropped. A live arrival
        #: moves ``latest`` but never these, so a reconnect still starts a quiet
        #: conversation from its last journaled message.
        self.kept: dict[str, str] = {}
        self.kept_threads: dict[tuple[str, str], str] = {}
        #: Gaps a backfill has not read yet (in flight, an API error, a cut): where
        #: each must start next time. A live arrival moves the marks above, never these.
        self.gaps: dict[tuple[str, str], str] = {}
        #: The conversation kinds (Slack ``channel_type``: channel, group, mpim) whose
        #: every message the app's subscription brings, learned from live ``message``
        #: events and kept with the marks, and the kind of each conversation seen.
        #: Until a kind is learned, a backfill takes from a conversation of it only
        #: what mentions the bot, as an ``app_mention``-only subscription delivers.
        self.full_types: set[str] = set()
        self.conv_types: dict[str, str] = {}
        #: ``users.info`` and ``conversations.info``, cached: the names a message
        #: carries, and whether a reaction's author is a bot (a reaction event
        #: carries no bot marker of its own).
        self.names = Names(lambda: self.web, log)
        #: user id -> whether Slack said it is a bot. Kept for the feed's life, apart
        #: from the name cache: a name's TTL or eviction must not turn a person
        #: already classified into an unclassified one when Slack then fails.
        self._bot_users: dict[str, bool] = {}
        #: The clock and the wait every bound below is measured with; ``stop`` ends a wait.
        self._clock: Callable[[], float] = time.monotonic
        self._halt = threading.Event()
        self._sleep: Callable[[float], Any] = self._halt.wait
        #: Reconnects: the wait the last short-lived session earned, when the socket
        #: was last opened, what wakes the thread that watches it, and whether
        #: Slack asked for a new connection.
        self._wait, self._opened_at = 0.0, 0.0
        self._wake = threading.Event()
        self._asked = False
        #: Why the current session ended, for the reconnect's log line: (cause,
        #: reason). The reason is Slack's own ``disconnect`` reason, or an error's
        #: type and errno, never a message text.
        self._drop: tuple[str, str] | None = None
        #: When Slack's hello went missing: set at a start and by the first reconnect
        #: of an outage, cleared by each hello. A bare float, so the threads that set
        #: it take no lock and do no I/O; the server's status task reads it.
        self.down_since: float | None = None
        self._socket_args = (app_token, web)
        #: Socket errors seen, and when the next traceback may be logged.
        self._socket_errors, self._trace_due = 0, 0.0
        #: Backfills: whether one runs, whether a pass is owed, and the pin generation.
        self._filling = False
        self._owed = False
        self._pins = 0
        #: The start window still to list, else None: the oldest hello's time and
        #: conversations the feed holds a mark for and has pinned. A gap with no
        #: mark gets the window's start when its own is newer or gone.
        # shortcut: held in memory only, so a restart lists from its own first hello;
        # save it with the marks if a window must not move across a restart.
        self._seed: tuple[float, frozenset[str]] | None = None
        #: When the next call and the next pass may start, and the seconds between calls.
        self._call_due, self._pass_due = 0.0, 0.0
        self.pace_s = BACKFILL_PACE_S
        #: This pass's log counts.
        self._pass: Counter[str] = Counter()
        #: The client for the backfill's reads, when not :attr:`web`: one that does
        #: not retry an HTTP 429 by itself, so this feed controls every wait.
        self.reads = reads
        #: Seconds of history to read, on start, in a conversation the bot is in but
        #: has no mark for. 0 (the default) reads nothing older than this process.
        self.seed_since_s = seed_since_s
        #: (channel, thread) -> the title this server last set; Slack echoes our
        #: own rename as agent_session_title_changed, which is not a person's act.
        self.own_titles: dict[tuple[str, str], str] = {}
        #: Each row this process read from Slack itself (:meth:`take`: off the socket,
        #: an envelope Slack sent again, or Slack's history on a backfill), by
        #: ``update_id``, with its message as it was taken. Kept here only: a row
        #: loaded from the journal is not one, so no file can supply it; nor is a row
        #: whose message changed since.
        self._live: dict[int, str] = {}
        #: Quiet while the journal loads: its old roots are dropped from the thread
        #: set as a matter of course, not lost by this run.
        self._loading = True
        #: The backfill marks as of the last compaction: the rows behind them are gone
        #: from the journal, so a restart reads the marks from here first.
        self.marks_file = journal.with_name(journal.name + ".marks") if journal else None
        self._load_marks()
        if journal and journal.exists():
            _cut_torn_tail(journal)
            for line in read_state(journal).decode("utf-8").splitlines():
                try:
                    self._remember(json.loads(line))
                except (ValueError, KeyError, TypeError):
                    continue  # a line cut by kill -9 mid-write; its envelope was never acked
        self._loading = False
        self.seq = max([start_seq] + [int(r["update_id"]) for r in self._rows])
        #: No app token, no socket: the relay feed (``relay_feed``) hands envelopes in.
        self.client: _Client
        if app_token:
            self.client = self._new_client()

    def _new_client(self) -> _Client:
        """A Socket Mode client with threads of its own, used for one session only.

        CPython 3.12's ``ssl`` leaves a real connection error on the thread that met
        it, and that thread then reads "no data yet" on every later socket as the
        same error. The SDK reads all of a client's sessions on one thread, so a
        client that lost a session closes each new, healthy one within milliseconds.
        """
        app_token, web = self._socket_args
        client = _Client(
            app_token=app_token,
            web_client=web,
            auto_reconnect_enabled=False,
            on_message_listeners=[self._on_raw],
            on_error_listeners=[self._on_socket_error],
        )
        client.socket_mode_request_listeners.append(self._on_request)
        return client

    def _watch(self) -> None:
        """Open a new client whenever the socket is down or Slack asks for one, for
        as long as the feed runs. On a thread of its own: closing a client joins the
        SDK's threads, so it is never done from one of them."""
        while True:
            self._wake.wait(RECONNECT_POLL_S)
            self._wake.clear()
            if self._halt.is_set():
                return
            asked, self._asked = self._asked, False
            if asked or not self.client.is_connected():
                self._reconnect()

    def _reconnect(self) -> None:
        """Replace the client, after the wait its last session earned.

        After a short-lived session (a connect that failed counts as one) the wait
        is twice the last, up to :data:`RECONNECT_CAP_S`; after one that lasted
        there is none. One log line for each.
        """
        if self.down_since is None:
            # Before the wait and the attempt, either of which can last minutes.
            self.down_since = self._clock()
        lived = self._clock() - self._opened_at
        short = lived < SHORT_SESSION_S
        self._wait = min(max(self._wait * 2, RECONNECT_FIRST_S), RECONNECT_CAP_S) if short else 0.0
        # Why the session ended: what was noted for it, else the watch found it closed.
        (cause, reason), self._drop = self._drop or ("session_dead", ""), None
        self.log(
            "socket_reconnect",
            wait_s=self._wait,
            cause=cause,
            reason=reason,
            lived_s=round(lived, 1),
        )
        if self._wait and self._sleep(self._wait):
            return  # stopped meanwhile
        # On a thread that ends with the attempt: an error it meets while it
        # connects must not stay on the thread that makes the next attempt.
        attempt = threading.Thread(target=self._open, name="slack-connect", daemon=True)
        attempt.start()
        attempt.join()

    def _connect(self, client: _Client) -> str:
        """Connect *client*: "" once it is up, else the error Slack or the socket
        gave, logged. The watch tries again after a failure, waiting longer."""
        try:
            client.connect()
        except Exception as exc:  # noqa: BLE001 - the next attempt waits longer
            error = exc.response.get("error") if isinstance(exc, SlackApiError) else None
            failed = str(error or type(exc).__name__)
            self.log("socket_connect_failed", error=failed)
            return failed
        return ""

    def _open(self) -> None:
        new = self._new_client()
        failed = self._connect(new)
        self._opened_at = self._clock()
        with self._lock:
            # The old one is closed only once the new one is up, so a connection
            # Slack asked to replace keeps bringing events until then.
            up = new.is_connected() and not self._halt.is_set()
            if up:
                self.client, new = new, self.client
            elif self.client.is_connected():
                # The replacement Slack asked for failed; the old session still serves.
                self.down_since = None
        new.close()
        # An error the old client met while it was closed says nothing about the
        # new session; a connect that failed is why the next reconnect comes.
        self._drop = None if up else ("connect_failed", failed or (self._drop or ("", ""))[1])

    def _on_socket_error(self, error: Exception) -> None:
        """Log where a socket error was raised: the frames, never its message."""
        now = self._clock()
        errno = getattr(error, "errno", None)
        self._drop = ("socket_error", f"{type(error).__name__} {errno or ''}".strip())
        with self._lock:
            self._socket_errors += 1
            count = self._socket_errors
            if now < self._trace_due:
                return
            self._trace_due = now + ERROR_TRACE_EVERY_S
        self.log(
            "socket_error",
            error=type(error).__name__,
            errno=getattr(error, "errno", None),
            count=count,
            trace=traceback.format_tb(error.__traceback__),
        )

    def _remember(self, row: dict[str, Any]) -> None:
        self._rows.append(row)
        self._keys[row["key"]] = None
        m = row["message"]
        if str(m.get("key", "")).startswith("message:"):
            conv, ts = str(m["conversation"]), str(m["message_id"])
            thread = str(m.get("thread") or "")
            if thread:
                # A thread reply is not in conversations.history; its thread is read
                # with conversations.replies instead.
                where = (conv, thread)
                old = self.latest_thread.pop(where, "0")
                self.latest_thread[where] = ts if float(ts) > float(old) else old
                self._trim_threads()
            else:
                if float(ts) > float(self.latest.get(conv, "0")):
                    self.latest[conv] = ts
                # A root may get its first reply while no socket is open, and a
                # reply is not in conversations.history: track the root as a thread.
                where = (conv, ts)
                self.latest_thread.setdefault(where, ts)
                self._trim_threads()

    def _trim_threads(self) -> None:
        while len(self.latest_thread) > BACKFILL_THREADS:
            conv, thread = next(iter(self.latest_thread))
            self.latest_thread.pop((conv, thread))
            if not self._loading:
                self.log("backfill_thread_dropped", conversation=conv, thread=thread)

    def take(self, key: str, message: dict[str, Any], via: str = "socket") -> bool:
        """Journal one message unless its key was seen. True when it was new.

        *via* (socket, retry, backfill, relay or relay-replay) is kept in the journal
        row, for audits. Every row taken is live for as long as this process runs:
        each caller hands over what it read from Slack itself, over the socket or the
        Web API, and the key check above keeps a message whose row the journal holds
        from being taken again. :data:`REPLAY_VIA` is the one exception: a relayed
        envelope the gateway read back from its own file, not from the relay.
        """
        with self._lock:
            if self.journal and self._rollback_size is not None:
                with open_append_nofollow(self.journal) as fh:
                    fh.truncate(self._rollback_size)
                    fh.flush()
                self._rollback_size = None
            if key in self._keys:
                return False
            if not message.get("channel_type"):
                # Every row kind: a button, a Stop, a reaction and an ``app_mention``
                # name no kind. Known from an earlier message event or the channel
                # list; "" when not, and listening rules then do not hear it (a group
                # DM is told only so).
                known = self.conv_types.get(str(message.get("conversation") or ""), "")
                if known:
                    message = {**message, "channel_type": known}
            row = {"update_id": self.seq + 1, "key": key, "via": via, "message": message}
            if self.journal:
                from kiro_crew.atomic_write import fsync_dir

                # A new file's name is owed a directory sync until one succeeds.
                self._dir_sync_owed = self._dir_sync_owed or not self.journal.exists()
                with open_append_nofollow(self.journal) as fh:
                    size = os.fstat(fh.fileno()).st_size
                    try:
                        fh.write((json.dumps(row) + "\n").encode("utf-8"))
                        fh.flush()
                        os.fsync(fh.fileno())
                        if self._dir_sync_owed:
                            fsync_dir(self.journal.parent)
                            self._dir_sync_owed = False
                    except OSError:
                        self._rollback_size = size
                        try:
                            fh.truncate(size)
                            fh.flush()
                            self._rollback_size = None
                        except OSError:
                            pass  # Preserve the append error if rollback also fails.
                        raise
            self.seq += 1
            self._remember(row)
            if via != REPLAY_VIA:
                self._live[self.seq] = json.dumps(message, sort_keys=True)  # by update_id
            return True

    def _on_request(self, client: BaseSocketModeClient, req: SocketModeRequest) -> None:
        # An envelope Slack sent again is taken like a first delivery: when the ack
        # of the first never reached Slack, this is the only copy. One whose first
        # delivery was journaled has a known key and is not taken.
        self.take_envelope(req.type, req.payload, "retry" if req.retry_attempt else "socket")
        # Acked only after the journal write: a crash before this line makes Slack retry.
        client.send_socket_mode_response(SocketModeResponse(envelope_id=req.envelope_id))

    def take_envelope(self, kind: str, payload: dict[str, Any], via: str) -> None:
        """Journal the rows of one Slack envelope (``events_api`` or ``interactive``)."""
        rows: list[tuple[str, dict[str, Any]]] = []
        if self.team_id and _envelope_team(kind, payload) != self.team_id:
            self.log("socket_event_other_workspace", kind=kind)
            return
        if kind == "events_api":
            event = payload.get("event") or {}
            if event.get("type") == "message":
                self._note_channel_type(
                    str(event.get("channel") or ""), str(event.get("channel_type") or "")
                )
            got = message_update(event, self.bot_user)
            if got is not None and got[1]["kind"] == "reaction":
                got[1]["is_bot"] = self._is_bot_user(str(got[1]["user"]))
            if got is not None and not self._own_title(got[1]):
                rows.append(got)
        elif kind == "interactive":
            rows = interactive_updates(payload)
        for row in rows:
            # Cached names only: the ack must not wait on a lookup.
            new = self.take(row[0], self._with_names(row[1], wait_s=0.0), via)
            self.log("socket_event", kind=row[1]["kind"], new=new, via=via)

    def _own_title(self, msg: dict[str, Any]) -> bool:
        if msg.get("kind") != "title":
            return False
        where = (str(msg["conversation"]), str(msg.get("thread") or ""))
        if self.own_titles.get(where) == msg.get("value"):
            del self.own_titles[where]  # one echo per rename
            return True
        return False

    def _on_raw(self, raw: str) -> None:
        if '"hello"' not in raw and '"disconnect"' not in raw:
            return
        try:
            message = json.loads(raw)
            kind = message.get("type")
        except (ValueError, AttributeError):
            return
        if kind == "disconnect":
            # Slack ends this connection soon and asks for a new one. Its reason
            # is one word (refresh_requested, warning, link_disabled); anything
            # else is left out of the log.
            reason = str(message.get("reason") or "")
            known = reason.replace("_", "").isalnum() and len(reason) <= 40
            self._drop = ("slack_disconnect", reason if known else "")
            self._asked = True
            self._wake.set()
            return
        if kind != "hello":
            return
        # Slack's own word that this connection works.
        self.down_since = None
        # Taken here, on the hello: a live message this connection brings may be
        # journaled before the backfill thread reads its marks.
        hello_at = time.time()
        try:
            self._pin(hello_at)
        except Exception as exc:  # noqa: BLE001 - the receive thread must stay alive
            self.log("backfill_pin_failed", error=type(exc).__name__)
        with self._lock:
            self._owed = True
            if self._seed is None:
                self._seed = self._window(hello_at)
            if self._filling:
                return
            self._filling = True
            try:
                threading.Thread(target=self._fill, name="slack-backfill", daemon=True).start()
            except Exception as exc:  # noqa: BLE001 - a later hello can start a pass
                self._filling = False
                self.log("backfill_crashed", error=type(exc).__name__)

    def _fill(self) -> None:
        """Read one pass, handing any remaining work to a fresh thread after a rest."""
        done = False
        try:
            wait = self._pass_due - self._clock()
            if wait > 0:
                self._sleep(wait)
            with self._lock:
                self._owed = False
                if self._halt.is_set():
                    return
            done = self.backfill(pin=False, seed=False)
        except Exception as exc:  # noqa: BLE001 - a timeout or a TLS error ends this pass only
            self.log("backfill_crashed", error=type(exc).__name__)
        finally:
            self._pass_due = max(self._pass_due, self._clock() + BACKFILL_REST_S)
            with self._lock:
                self._owed = (not done or self._owed) and not self._halt.is_set()
                self._filling = False
                if self._owed:
                    self._filling = True
                    try:
                        threading.Thread(
                            target=self._fill, name="slack-backfill", daemon=True
                        ).start()
                    except Exception as exc:  # noqa: BLE001 - a later hello can start a pass
                        self._filling = False
                        self.log("backfill_crashed", error=type(exc).__name__)

    def _window(self, hello_at: float) -> tuple[float, frozenset[str]]:
        """A hello's start-window request; the caller holds the lock.

        Its time, and the conversations the window leaves alone: those the feed
        holds a mark for and has pinned. Every later hello pins them again, so no
        read and no reconnect makes one of them need the window.
        """
        return (
            hello_at,
            frozenset(c for c, t in self.gaps if not t and (c in self.latest or c in self.kept)),
        )

    def _seed_marks(self, hello_at: float, marked: frozenset[str]) -> bool:
        """Save a start gap for each conversation the bot is in but has no mark for (opt-in).

        The window is measured back from *hello_at*, however late the pass runs.
        *marked* are conversations the feed holds a mark for and has pinned;
        each later hello pins them again, so the window leaves them alone. A gap
        with no mark gets the window's start when its own is newer or gone.
        False, with nothing saved, when Slack does not answer (a timeout, a TLS
        error): the caller asks again.
        """
        start = f"{hello_at - self.seed_since_s:.6f}"
        listed: list[str] = []
        cursor = None
        try:
            while True:
                r = self.web.users_conversations(
                    types=SEED_TYPES, exclude_archived=True, limit=200, cursor=cursor
                )
                for conv in r.get("channels") or []:
                    if str(conv.get("id")) not in marked:
                        listed.append(str(conv.get("id")))
                    kind = _conversation_kind(conv)
                    if kind:
                        # Its kind only, so a seeded channel's history is judged
                        # by what the app subscribes to; no subscription is added.
                        with self._lock:
                            self.conv_types.setdefault(str(conv.get("id")), kind)
                cursor = (r.get("response_metadata") or {}).get("next_cursor")
                if not cursor:
                    break
        except SlackApiError as exc:
            self.log("seed_failed", error=exc.response.get("error"))
        except Exception as exc:  # noqa: BLE001 - a timeout or a TLS error: asked again
            # shortcut: a timeout on a later page saves nothing of the pages before
            # it, and the next pass lists from the first page. Save each page's
            # starts, and keep them out of the next listing, if a bot is in so many
            # conversations that a later page keeps timing out.
            self.log("seed_failed", error=type(exc).__name__)
            return False
        with self._lock:
            for conv in listed:
                # A later hello may have pinned it from a newer message: the older
                # start stands.
                old = self.gaps.get((conv, ""))
                if old is None or float(start) < float(old):
                    self.gaps[(conv, "")] = start
            self._save_marks()
        return True

    def _read_pages(
        self, kind: str, conv: str, oldest: str, call: Callable[..., Any], thread: str = ""
    ) -> list[tuple[str, str]] | None:
        """Take one gap, oldest first. Returns the thread parents it read that have
        replies, which the same backfill reads too, or None when Slack rate-limited
        this method for the pass or the feed stopped.

        A retained gap keeps its saved start regardless of live arrivals and is
        asked once per pass. :meth:`_gap_failed` handles Slack's non-rate-limit errors."""
        where = (conv, thread)
        added, cursor, read = 0, None, 0
        with self._lock:
            pinned = self._pins
        msgs: list[dict[str, Any]] = []
        page_waits = 0
        try:
            while True:
                wait = self._call_due - self._clock()
                if wait > 0:
                    self._sleep(wait)
                if self._halt.is_set():
                    return None
                self._call_due = self._clock() + self.pace_s
                self._pass["calls"] += 1
                try:
                    r = call(cursor)
                except SlackApiError as exc:
                    limited = _retry_after(exc)
                    if limited is None or not cursor or page_waits >= PAGE_RATE_LIMIT_WAITS:
                        raise
                    self._pass["error_ratelimited"] += 1
                    page_waits += 1
                    self._call_due = max(self._call_due, self._clock() + limited)
                    continue
                page_waits = 0
                msgs.extend(r.get("messages") or [])
                read = len(msgs)
                cursor = (r.get("response_metadata") or {}).get("next_cursor")
                if not r.get("has_more") or not cursor:
                    break
                if read >= BACKFILL_MAX:
                    # Taking the newest part would move the mark past the older,
                    # unread part, and the next connect would never read it.
                    self.log("backfill_cut", kind=kind, conversation=conv, read=read)
                    self._keep_gap(where, oldest)
                    return []
        except SlackApiError as exc:
            limited = _retry_after(exc)
            if limited is None:
                self._gap_failed(kind, where, oldest, str(exc.response.get("error") or "failed"))
                return []
            # The limit is for this method only: its remaining reads wait for the
            # next pass, while the other method continues in this pass.
            self._pass["error_ratelimited"] += 1
            self._pass_due = max(self._pass_due, self._clock() + limited)
            self._keep_gap(where, oldest)
            return None
        except Exception as exc:
            # A timeout or a TLS error ends the pass, as the network may be down.
            # Move its gap behind the others so they get a turn on the next pass.
            self._pass[f"error_{type(exc).__name__}"] += 1
            self._keep_gap(where, oldest, last=True)
            raise
        # Taken only once the whole gap is read, oldest first: the restart mark is the
        # newest row journaled, so a crash part way leaves it before what is not yet in.
        # conversations.replies always returns the thread's parent, however old; the
        # mark already covers it, and a parent dropped from the keys would be new.
        msgs = [m for m in msgs if float(m.get("ts") or 0) > float(oldest)]
        msgs.sort(key=lambda m: float(m.get("ts") or 0))
        for ev in msgs:
            got = message_update({**ev, "channel": conv}, self.bot_user)
            if got is not None and not self._subscribed(conv, got[1]):
                continue  # the live subscription would not have brought it
            if got is not None and self.take(got[0], self._with_names(got[1]), via="backfill"):
                added += 1
        self._pass["added"] += added
        found = [
            (conv, str(m["ts"]))
            for m in msgs
            if m.get("reply_count") and str(m.get("thread_ts") or "") == str(m["ts"])
        ]
        with self._lock:
            # A thread found here is saved as a gap from its parent, in the same
            # write that clears this one: a crash before its replies are read must
            # not leave a live reply as the only mark for it.
            for t in found:
                self.gaps.setdefault(t, t[1])
            if (
                self._pins == pinned
                and self.gaps.get(where) is not None
                and float(self.gaps[where]) >= float(oldest)
            ):
                del self.gaps[where]
            if found or where not in self.gaps:
                self._save_marks()
        return found

    def _marks_before(self, cutoff: float) -> tuple[dict[str, str], dict[tuple[str, str], str]]:
        """The newest ``ts`` per conversation and per thread among rows older than *cutoff*.

        A row this connection brought live is newer than its hello, so it cannot move
        a mark past a message sent while no socket was open. A conversation whose
        rows were all compacted away falls back to its kept mark, capped at *cutoff*,
        and one known only from rows newer than *cutoff* is read from *cutoff* on.
        """
        marks: dict[str, str] = {}
        threads: dict[tuple[str, str], str] = {}
        for row in self._rows:
            m = row["message"]
            if not str(m.get("key", "")).startswith("message:"):
                continue
            ts = str(m["message_id"])
            if float(ts) >= cutoff:
                continue
            conv, thread = str(m["conversation"]), str(m.get("thread") or "")
            book: dict[Any, str] = threads if thread else marks  # type: ignore[assignment]
            where: Any = (conv, thread) if thread else conv
            if float(ts) > float(book.get(where, "0")):
                book[where] = ts
            if not thread:
                threads.setdefault((conv, ts), ts)  # a root with no reply seen yet
        cap = f"{cutoff:.6f}"
        # Then a compaction's kept mark, and last any conversation or thread known
        # only from rows newer than the cutoff: read from the cutoff on.
        for book, kept, known in (
            (marks, self.kept, self.latest),
            (threads, self.kept_threads, self.latest_thread),
        ):
            for where, ts in kept.items():
                book.setdefault(where, ts if float(ts) < cutoff else cap)
            for where in known:
                book.setdefault(where, cap)
        threads = {w: threads[w] for w in self.latest_thread if w in threads}
        return marks, threads

    def _pin(self, hello_at: float | None) -> None:
        """Save a hello's starts as gaps before any live arrival can move its marks."""
        with self._lock:
            if hello_at is None:
                marks, threads = dict(self.latest), dict(self.latest_thread)
            else:
                # A little before the hello: Slack's clock and this one differ; a
                # message read twice is dropped by its key.
                marks, threads = self._marks_before(hello_at - CLOCK_SKEW_S)
            # A gap an earlier backfill left unread starts there, not at a newer mark.
            for (conv, thread), start in self.gaps.items():
                book: dict[Any, str] = threads if thread else marks  # type: ignore[assignment]
                key: Any = (conv, thread) if thread else conv
                if float(start) < float(book.get(key, start)) or key not in book:
                    book[key] = start
            for where, start in (
                *(((c, ""), s) for c, s in marks.items()),
                *reversed(list(threads.items())),
            ):
                old = self.gaps.get(where)
                if old is None or float(start) < float(old):
                    self.gaps[where] = start
            self._pins += 1
            self._save_marks()

    def backfill(
        self, hello_at: float | None = None, pin: bool = True, *, seed: bool = True
    ) -> bool:
        """Read the saved gaps in their saved order, conversations and threads alike.

        A thread a history read finds joins the same list. Direct calls pin their
        starts and ask for the start window first; a hello's pass already has both.
        A rate limit skips the remaining gaps of that method for this pass; the
        other method continues. False when a method was limited, the feed stopped,
        or the pass could not list the start window.
        """
        if pin:
            self._pin(hello_at)
        with self._lock:
            if seed and self._seed is None:
                self._seed = self._window(time.time())
            # Taken for this pass: a hello that comes while Slack lists asks again.
            window, self._seed = self._seed, None
        self._pass = Counter()
        began, reads = self._clock(), self.reads or self.web
        #: Every gap this pass held, and those it asked. Each is asked once a pass,
        #: also one that stays saved (a failed read, a cut, a hello during the read)
        #: and a thread a later history read of the pass finds again: the next pass
        #: asks those.
        held: set[tuple[str, str]] = set()
        asked: set[tuple[str, str]] = set()
        limited_methods: set[str] = set()
        listed = True
        try:
            if window is not None and self.seed_since_s > 0:
                listed = False
                try:
                    listed = self._seed_marks(*window)
                finally:
                    if not listed:
                        # The older request stands over any hello's request made
                        # during the listing. The pass still reads its saved gaps.
                        with self._lock:
                            self._seed = window
            while True:
                with self._lock:
                    held.update(self.gaps)
                    gap = next((g for g in self.gaps.items() if g[0] not in asked), None)
                if gap is None:
                    return listed and not limited_methods
                (conv, thread), oldest = gap
                asked.add((conv, thread))
                method = "replies" if thread else "history"
                if method in limited_methods:
                    continue
                if thread:
                    found = self._read_pages(
                        "replies",
                        conv,
                        oldest,
                        lambda cur, c=conv, t=thread, o=oldest: reads.conversations_replies(
                            channel=c, ts=t, oldest=o, limit=200, cursor=cur
                        ),
                        thread,
                    )
                else:
                    found = self._read_pages(
                        "history",
                        conv,
                        oldest,
                        lambda cur, c=conv, o=oldest: reads.conversations_history(
                            channel=c, oldest=o, limit=200, cursor=cur
                        ),
                    )
                if found is None:
                    if self._halt.is_set():
                        return False
                    limited_methods.add(method)
        finally:
            # One line per pass, whatever it read: calls, rows added, each error by name.
            threads = sum(1 for _, thread in held if thread)
            self.log(
                "backfill_pass",
                conversations=len(held) - threads,
                threads=threads,
                secs=round(self._clock() - began, 1),
                **self._pass,
            )

    async def fetch(self, offset: int) -> list[dict[str, Any]]:
        """Rows with ``update_id >= offset``; the inbox has saved every row before it."""
        with self._lock:
            # Rows before *offset* are never asked for again.
            self._live = {i: text for i, text in self._live.items() if i >= offset}
            out = [
                {
                    "update_id": r["update_id"],
                    "message": r["message"],
                    "live": self._live.get(r["update_id"])
                    == json.dumps(r["message"], sort_keys=True),
                }
                for r in self._rows
                if r["update_id"] >= offset
            ]
            if len(self._rows) > COMPACT_AT:
                self._compact(offset)
        return out

    def _note_channel_type(self, conv: str, kind: str) -> None:
        if not conv or not kind or kind == "im":
            return
        with self._lock:
            if kind not in self.full_types or self.conv_types.get(conv) != kind:
                self.full_types.add(kind)
                self.conv_types[conv] = kind
                self._save_marks()

    def _subscribed(self, conv: str, msg: dict[str, Any]) -> bool:
        """Whether the live subscription would have delivered *msg* from *conv*."""
        if _is_dm(conv) or msg.get("mentions_bot"):
            return True
        return self.conv_types.get(conv, "") in self.full_types

    def _is_bot_user(self, user: str) -> bool:
        """Whether *user* is a bot (``users.info``, cached); an error answers yes."""
        if user not in self._bot_users:
            info = self.names.user_info(user)
            if info is None:
                return True  # fail closed: a bot not listed by id is never heard
            self._bot_users[user] = bool(info.get("is_bot")) or user == "USLACKBOT"
        return self._bot_users[user]

    def _with_names(self, msg: dict[str, Any], wait_s: float | None = None) -> dict[str, Any]:
        """*msg* with the sender's and the conversation's names, when known in time.

        For memory and addressing only: every check reads the ids.
        """
        if msg.get("user_name"):
            # Learned for this id's later events that carry no profile (a reaction,
            # a click, a post through the API).
            from kiro_crew.channel_host.deliver import display_name

            self.names.learn(str(msg.get("user") or ""), display_name(msg["user_name"]))
        user = "" if msg.get("user_name") else str(msg.get("user") or "")
        who, where = self.names.names(user, str(msg.get("conversation") or ""), wait_s)
        if who:
            msg["user_name"] = who
        if where:
            msg["conversation_name"] = where
        return msg

    def _gap_failed(self, kind: str, where: tuple[str, str], oldest: str, error: str) -> None:
        """Drop deleted threads and untracked threads denied a read scope.

        Other scope failures keep their start behind the gaps saved at that moment.
        """
        self._pass[f"error_{error}"] += 1
        missing_scope = error == "missing_scope"
        with self._lock:
            drop = error == THREAD_GONE or (
                missing_scope and bool(where[1]) and where not in self.latest_thread
            )
            if drop:
                self.gaps.pop(where, None)
                self._save_marks()
        if drop:
            self.log("backfill_dropped", kind=kind, conversation=where[0], error=error)
        else:
            self._keep_gap(where, oldest, last=missing_scope)

    def _keep_gap(self, where: tuple[str, str], oldest: str, last: bool = False) -> None:
        """Keep a gap's older start; *last* also moves it behind every other gap."""
        with self._lock:
            old = self.gaps.get(where)
            if old is None or float(oldest) < float(old):
                self.gaps[where] = oldest
            elif not last:
                return
            if last:
                self.gaps[where] = self.gaps.pop(where)
            self._save_marks()

    def _load_marks(self) -> None:
        if not self.marks_file or not self.marks_file.exists():
            return
        try:
            data = json.loads(read_state(self.marks_file).decode("utf-8"))
            latest = {str(c): str(t) for c, t in data["latest"].items()}
            threads = {(str(c), str(t)): str(ts) for c, t, ts in data["threads"]}
            gaps = {(str(c), str(t)): str(ts) for c, t, ts in data.get("gaps", [])}
            full_types = {str(t) for t in data.get("full_types", [])}
            conv_types = {str(c): str(t) for c, t in data.get("conv_types", {}).items()}
            for v in (*latest.values(), *threads.values(), *gaps.values()):
                float(v)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.log("marks_unreadable", path=str(self.marks_file))
            return
        self.kept, self.kept_threads = dict(latest), dict(threads)
        self.latest, self.latest_thread = latest, threads
        self.gaps = gaps
        self.full_types, self.conv_types = full_types, conv_types
        self._trim_threads()

    def _save_marks(self) -> None:
        if not self.marks_file:
            return
        data = {
            "latest": self.kept,
            "threads": [[c, t, ts] for (c, t), ts in self.kept_threads.items()],
            "gaps": [[c, t, ts] for (c, t), ts in self.gaps.items()],
            "full_types": sorted(self.full_types),
            "conv_types": self.conv_types,
        }
        from kiro_crew.atomic_write import atomic_write

        atomic_write(self.marks_file, json.dumps(data))

    def _compact(self, offset: int) -> None:
        # The backfill marks outlive the rows dropped here: they are saved first, so
        # a quiet conversation or thread is still re-read after a restart.
        for conv, ts in self.latest.items():
            if float(ts) > float(self.kept.get(conv, "0")):
                self.kept[conv] = ts
        for where, ts in self.latest_thread.items():
            if float(ts) > float(self.kept_threads.get(where, "0")):
                self.kept_threads[where] = ts
        self.kept_threads = {
            w: self.kept_threads[w] for w in self.latest_thread if w in self.kept_threads
        }
        try:
            self._save_marks()
        except OSError as exc:
            # No rows are dropped before their marks are saved; try again later.
            self.log("journal_compact_failed", error=type(exc).__name__)
            return
        keep = [
            r
            for i, r in enumerate(self._rows)
            if r["update_id"] >= offset or i >= len(self._rows) - KEEP_ROWS
        ]
        if self.journal and self._rollback_size is None:
            from kiro_crew.atomic_write import atomic_write, fsync_dir

            try:
                atomic_write(self.journal, "".join(json.dumps(r) + "\n" for r in keep), fsync=True)
            except OSError as exc:
                # The old journal is intact: keep its rows and keys, try again later,
                # never raise into the inbox loop, which would stop the whole server.
                self.log("journal_compact_failed", error=type(exc).__name__)
                return
            # The replacement is already in place: a failed sync is logged only.
            try:
                fsync_dir(self.journal.parent)
            except OSError as exc:
                # The replacement is in place; the next append syncs its name first.
                self._dir_sync_owed = True
                self.log("journal_dir_sync_failed", error=type(exc).__name__)
        self._rows, self._keys = [], OrderedDict()
        for r in keep:
            self._rows.append(r)
            self._keys[r["key"]] = None

    def link_state(self) -> str:
        """What the Bots page says of the link: :data:`UNREACHABLE` once Slack's hello
        has been missing for :data:`UNREACHABLE_AFTER_S`, else ""."""
        since = self.down_since
        late = since is not None and self._clock() - since >= UNREACHABLE_AFTER_S
        # A session Slack asked to replace serves until it closes.
        return UNREACHABLE if late and not self.client.is_connected() else ""

    def start(self) -> None:
        if not self._socket_args[0]:
            return
        # No hello yet: a first connect that never gets one reads unreachable too.
        self.down_since = self._clock()
        # On a thread that ends with the attempt, as each reconnect's: an error the
        # connect meets must not stay on the caller's thread, which the server reuses.
        failed: list[str] = []
        attempt = threading.Thread(
            target=lambda: failed.append(self._connect(self.client)),
            name="slack-connect",
            daemon=True,
        )
        attempt.start()
        attempt.join()
        if failed and failed[0]:
            # The server keeps running: the watch tries again, as after a failed connect.
            self._drop = ("connect_failed", failed[0])
        self._opened_at = self._clock()
        threading.Thread(target=self._watch, name="slack-reconnect", daemon=True).start()

    def stop(self) -> None:
        if not self._socket_args[0]:
            return
        self._halt.set()
        self._wake.set()
        with self._lock:
            client = self.client
        client.close()
