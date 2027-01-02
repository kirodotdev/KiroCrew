"""Bots' Slack channel servers over the Kiro relay (``slack.transport: relay``).

In relay mode the Crew holds no Slack token, and neither does a Bot's channel
server: the relay's one shared Slack app serves every Bot, so each Bot speaks
under that app's one name. A Slack entry (``channel_type`` ``slack`` with
``CHANNEL_REAL=1``) then runs with no Socket Mode and no token of its own:

* Inbound: the relay's Slack door (:class:`~kiro_crew.slack.relay_inbound.SlackRelayDoor`)
  hands an event from a channel a Bot claims to :meth:`BotRelay.take`, which
  journals the envelope, as Slack sent it, before the relay is answered. The
  server reads it from there and turns it into its own rows. A channel no Bot
  claims goes to the built-in Slack as before.
* Both ways through one door this gateway serves on ``127.0.0.1``, in the Slack
  Web API's shape: the server polls it (``events.poll``, the fake Slack's own
  inbound call) and posts through it. The door knows each server by a random key
  of its own, sends only calls on channels that server claims, and makes them
  through the relay client the built-in Slack uses, on the relay host token,
  which stays in this process.

A channel is claimed by the conversations its Bots list (``allow_conversations``).
An empty list, which means every conversation on a Bot's own app, claims none
here: the shared app is in the built-in Slack's channels too.

A row is ``live`` (the owner's message may be named so) only when this gateway
took it from the relay itself in this run: a row read back from the journal file,
which an agent can write in the data home, never is.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import secrets
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qsl

from kiro_crew.channel_host.private_line import without_lines
from kiro_crew.channel_host.settings import ServerSpec
from kiro_crew.owner_only_files import ensure_directory

logger = logging.getLogger(__name__)

#: The server's environment names for the door (``CHANNEL_`` keys are the host's own).
URL_ENV = "CHANNEL_SLACK_RELAY_URL"
KEY_ENV = "CHANNEL_SLACK_RELAY_KEY"
#: An entry's own Slack app settings, which relay mode does not use: dropped before
#: the vault is read, so the Bot's tokens never reach the server's environment.
DIRECT_ENV = frozenset(
    {
        "SLACK_BOT_TOKEN",
        "SLACK_APP_TOKEN",
        "SLACK_ENV_FILE",
        "SLACK_API_BASE",
        # The Rust build reads no relay door: the Python server serves relay mode.
        "SLACK_RUST_SERVER",
    }
)
#: The ``error`` of a call on a channel the calling server does not claim.
NOT_CLAIMED = "channel_not_claimed_by_this_bot"
#: Calls that name no channel; the relay checks them against one bound to this Crew.
_NO_CHANNEL = frozenset({"auth.test", "users.info"})
#: The longest one ``events.poll`` waits for a row.
POLL_WAIT_MAX_S = 20.0
#: The largest request body the door reads.
MAX_BODY = 1 << 20
#: Rows the server has taken are dropped from the journal once it holds this many.
COMPACT_AT = 2_000
#: Rows one server may leave untaken (it is down, say). Past it a relayed event is
#: refused, so the relay has Slack send it again, and nothing taken is dropped.
MAX_PENDING = 10_000
#: The ``error`` of a call made before the relayed workspace passed the gate.
NOT_ADMITTED = "relay_workspace_not_admitted"


class JournalFull(OSError):
    """A server's journal has reached its pending or total retained row cap."""


def relay_entry(spec: ServerSpec) -> bool:
    """Whether *spec* talks to real Slack, so relay mode serves it."""
    return spec.policy_member == "slack" and spec.env.get("CHANNEL_REAL") == "1"


def lacks_own_app(spec: ServerSpec) -> bool:
    """Whether real-Slack *spec* has no own app to run on outside relay mode: no
    ``SLACK_ENV_FILE`` and not both tokens, as an entry saved over the relay."""
    return (
        relay_entry(spec)
        and not spec.env.get("SLACK_ENV_FILE")
        and not (spec.env.get("SLACK_BOT_TOKEN") and spec.env.get("SLACK_APP_TOKEN"))
    )


def relay_carries(conversation: str) -> bool:
    """Whether the relay carries *conversation*: any id but a direct message's (``D…``)."""
    return not conversation.startswith("D")


def without_own_app(spec: ServerSpec) -> ServerSpec:
    """*spec* with its own Slack app's settings dropped (:data:`DIRECT_ENV`)."""
    return replace(spec, env={k: v for k, v in spec.env.items() if k not in DIRECT_ENV})


def claims(specs: list[ServerSpec]) -> dict[str, str]:
    """``{channel id: server name}`` from each relay entry's Bots' conversation lists."""
    out: dict[str, str] = {}
    for spec in specs:
        if not relay_entry(spec):
            continue
        for bot in spec.bots:
            if not bot.allow_conversations:
                logger.warning(
                    "channel host: %s/%s lists no conversations, so it gets none over the relay",
                    spec.name,
                    bot.name,
                )
            for conv in bot.allow_conversations:
                if not relay_carries(conv):
                    continue
                owner = out.setdefault(conv, spec.name)
                if owner != spec.name:
                    logger.warning(
                        "channel host: %s is claimed by %s already; %s does not get it",
                        conv,
                        owner,
                        spec.name,
                    )
    return out


def configured_claims(orch: Any) -> dict[str, str]:
    """:func:`claims` from the config, for the start-up time before :class:`BotRelay`
    exists: the relay's Slack door holds those channels (503) until it does."""
    from kiro_crew.channel_host.settings import parse_servers
    from kiro_crew.config.sections_slack import SLACK_TRANSPORT_RELAY

    cfg = getattr(getattr(orch, "_cfg", None), "channel_servers", None)
    if cfg is None or getattr(orch, "_slack_transport", "") != SLACK_TRANSPORT_RELAY:
        return {}
    try:
        return claims(parse_servers(cfg.servers))
    except Exception:  # noqa: BLE001 - an entry the host cannot read claims nothing
        return {}


class RelayJournal:
    """One server's relayed envelopes, appended and fsynced before the relay is answered.

    The server converts and de-duplicates them (``kirocrew_channel_slack.relay_feed``);
    this keeps each until the server has asked past it.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.rows: list[dict[str, Any]] = []
        #: ``update_id``s taken from the relay by this process; never saved.
        self._live: set[int] = set()
        self.changed = asyncio.Event()
        #: One writer at a time: the sequence number, the append and a compaction.
        self._lock = threading.Lock()
        #: The lowest ``update_id`` the server may still ask for.
        self._floor = 1
        #: Undo a failed append before the next write in this process.
        self._rollback_size: int | None = None
        #: New directory entries still owed a sync, including after a failed append.
        self._sync_dirs: list[Path] = []
        self.seq = 0
        self._read_error: OSError | None = None
        try:
            data = _read_nofollow(path) if path.exists() else b""
            if data and not data.endswith(b"\n"):
                # A last line a crash cut mid-write (its event was never answered
                # 2xx): cut, or the next append would be glued onto it and lost.
                _truncate(path, data.rfind(b"\n") + 1)
                data = data[: data.rfind(b"\n") + 1]
        except OSError as exc:
            logger.warning(
                "channel host: relay journal %s cannot be read: %s", path, type(exc).__name__
            )
            self._read_error = exc
            return
        for line in data.splitlines():
            try:
                row = json.loads(line)
                row = {
                    "update_id": int(row["update_id"]),
                    "kind": str(row["kind"]),
                    "body": dict(row["body"]),
                    "channel": str(row.get("channel") or ""),
                }
                self.seq = max(self.seq, row["update_id"])
                if row["kind"] != "seq":
                    self.rows.append(row)
            except (ValueError, KeyError, TypeError):
                continue  # a line cut mid-write: its event was never answered 2xx

    def take(self, kind: str, body: dict[str, Any], channel: str) -> None:
        """Journal one envelope. Blocks (fsync); :class:`JournalFull` past the cap."""
        from kiro_crew.atomic_write import fsync_dir

        with self._lock:
            if self._read_error is not None:
                raise self._read_error
            if self._rollback_size is not None:
                _truncate(self.path, self._rollback_size)
                self._rollback_size = None
            if len(self.rows) >= MAX_PENDING + COMPACT_AT:
                raise JournalFull(f"{self.path.name} holds too many retained rows")
            if sum(1 for r in self.rows if r["update_id"] >= self._floor) >= MAX_PENDING:
                raise JournalFull(f"{self.path.name} holds {MAX_PENDING} rows not taken")
            row = {"update_id": self.seq + 1, "kind": kind, "body": body, "channel": channel}
            if not self.path.exists() and not self._sync_dirs:
                parent = self.path.parent
                self._sync_dirs.append(parent)
                while not parent.exists():
                    parent = parent.parent
                    self._sync_dirs.append(parent)
            ensure_directory(self.path.parent)
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
            # Not followed through a link: an agent can plant one in the data home.
            with os.fdopen(os.open(self.path, flags, 0o600), "ab") as fh:
                size = os.fstat(fh.fileno()).st_size
                try:
                    fh.write((json.dumps(row) + "\n").encode("utf-8"))
                    fh.flush()
                    os.fsync(fh.fileno())
                    for directory in self._sync_dirs:
                        fsync_dir(directory)
                    self._sync_dirs.clear()
                except OSError:
                    self._rollback_size = size
                    raise
            self.seq += 1
            self.rows.append(row)
            self._live.add(self.seq)

    def wake(self) -> None:
        self.changed.set()
        self.changed = asyncio.Event()

    async def fetch(self, offset: int, wait_s: float) -> list[dict[str, Any]]:
        """Rows with ``update_id >= offset``, waiting up to *wait_s* for one."""
        if not any(r["update_id"] >= offset for r in self.rows):
            try:
                await asyncio.wait_for(self.changed.wait(), wait_s)
            except TimeoutError:
                pass
        # Off the loop: the lock may be held across a writer's fsync.
        return await asyncio.to_thread(self._page, offset)

    def _page(self, offset: int) -> list[dict[str, Any]]:
        if self._read_error is not None:
            return []
        self._compact(offset)
        with self._lock:
            return [
                {**r, "live": r["update_id"] in self._live}
                for r in self.rows
                if r["update_id"] >= offset
            ]

    def _compact(self, offset: int) -> None:
        """Drop the rows before *offset*: the server journaled them before asking past them.

        Past :data:`COMPACT_AT` rows only. Keep the newest row and, when dropped
        channels held later rows, a sequence marker so a restart never reuses ids.
        """
        with self._lock:
            self._floor = max(self._floor, min(offset, self.seq + 1))
            if len(self.rows) <= COMPACT_AT or self._rollback_size is not None:
                return
            kept = [r for r in self.rows if r["update_id"] >= offset] or self.rows[-1:]
            if kept == self.rows:
                return
            try:
                self._rewrite(kept)
            except OSError as exc:
                logger.warning(
                    "channel host: relay journal compaction failed: %s", type(exc).__name__
                )
                return
            self.rows = kept
            self._live = {i for i in self._live if i >= offset}

    def _rewrite(self, kept: list[dict[str, Any]]) -> None:
        """Replace the disk rows without losing the sequence of a dropped row."""
        from kiro_crew.atomic_write import atomic_write, fsync_dir

        saved = kept
        if max((r["update_id"] for r in kept), default=0) < self.seq:
            saved = kept + [{"update_id": self.seq, "kind": "seq", "body": {}, "channel": ""}]
        atomic_write(
            self.path,
            "".join(json.dumps(r) + "\n" for r in saved),
            fsync=True,
            restrict_to_owner=True,
        )
        try:
            fsync_dir(self.path.parent)
        except OSError:
            # The replacement already happened; the next append must sync its name.
            self._sync_dirs.append(self.path.parent)


def _truncate(path: Path, size: int) -> None:
    with os.fdopen(os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)), "r+b") as fh:
        fh.truncate(size)
        fh.flush()
        os.fsync(fh.fileno())


def _read_nofollow(path: Path) -> bytes:
    with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as fh:
        return fh.read()


class BotRelay:
    """The door and journals of every relay entry this gateway runs."""

    def __init__(
        self,
        specs: list[ServerSpec],
        state_root: Path,
        client: Callable[[], Any] | None = None,
        admitted: Callable[[str], Awaitable[bool | None]] | None = None,
    ) -> None:
        """*admitted* runs the relayed workspace's gate (the Slack door's own) and says
        whether it passed; None while it could not run yet."""
        self.claims = claims(specs)
        self._admitted = admitted
        names = [s.name for s in specs if relay_entry(s)]
        self.keys = {name: secrets.token_urlsafe(32) for name in names}
        self.journals = {
            name: RelayJournal(state_root / "relay" / f"{name}.jsonl") for name in names
        }
        for name, journal in self.journals.items():
            # Keep the sequence from every disk row, even ones this server cannot read.
            kept = [r for r in journal.rows if self.claims.get(r["channel"]) == name]
            if len(kept) != len(journal.rows):
                journal.rows = kept
                try:
                    journal._rewrite(kept)
                except OSError as exc:
                    logger.warning(
                        "channel host: relay journal claim rewrite failed: %s", type(exc).__name__
                    )
        self._make_client = client or _relay_client
        self._web: Any = None
        self._runner: Any = None
        self.port = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/api/"

    def env_for(self, server: str) -> dict[str, str]:
        """The door's address and *server*'s key, for its environment; {} for another."""
        key = self.keys.get(server)
        return {URL_ENV: self.url, KEY_ENV: key} if key else {}

    def claimed(self, channel: str) -> bool:
        return channel in self.claims

    def channel_of(self, server: str) -> str:
        """One channel *server* claims, for a call that names none; "" for none."""
        return next((c for c, s in sorted(self.claims.items()) if s == server), "")

    async def take(self, kind: str, body: dict[str, Any], channel: str) -> None:
        """Journal one relayed Slack body for the server that claims *channel*.

        Raises :class:`JournalFull` (an ``OSError``) at the pending or total retained
        row cap: the caller asks the relay to have Slack send it again.

        A person can forward a private line out of a direct message, and an agent can read
        the journal, so the body is kept without it.
        """
        journal = self.journals[self.claims[channel]]
        await asyncio.to_thread(journal.take, kind, without_lines(body), channel)
        journal.wake()

    def _client(self) -> Any:
        if self._web is None:
            self._web = self._make_client()
            # A 429 or a dropped connection goes back to the server, whose own resend
            # asks Kiro Crew's posting policy again first (``SlackApi.web_call``).
            self._web.retry_handlers = []
        return self._web

    def _server_of(self, header: str) -> str | None:
        scheme, _, key = header.partition(" ")
        if scheme.lower() != "bearer" or not key:
            return None
        # A header's raw byte arrives as a lone surrogate, which a strict encode raises on.
        presented = key.encode("utf-8", "surrogatepass")
        for name, mine in self.keys.items():
            if hmac.compare_digest(presented, mine.encode()):
                return name
        return None

    async def _handle(self, request: Any) -> Any:
        from aiohttp import ClientConnectionError, web
        from slack_sdk.errors import SlackApiError

        server = self._server_of(request.headers.get("Authorization", ""))
        if server is None:
            return web.json_response(
                {"ok": False, "error": "invalid_auth", "code": "invalid_auth"}, status=401
            )
        method = request.match_info["method"]
        raw = await request.read()
        as_json = request.content_type == "application/json"
        try:
            if as_json:
                body = json.loads(raw or b"{}")
            else:
                body = dict(parse_qsl(raw.decode("utf-8")))
        except (ValueError, UnicodeDecodeError):
            body = None
        if not isinstance(body, dict):
            return web.json_response(
                {"ok": False, "error": "invalid_arguments", "code": "invalid_arguments"},
                status=400,
            )
        body.update(request.query)
        if method == "events.poll":
            try:
                offset = int(body.get("offset") or 0)
                wait = min(max(float(body.get("timeout_s") or 0), 0.0), POLL_WAIT_MAX_S)
            except (TypeError, ValueError):
                return web.json_response(
                    {"ok": False, "error": "invalid_arguments", "code": "invalid_arguments"},
                    status=400,
                )
            if self._admitted is not None:
                verdict: bool | None = None
                # A stale mapping is inconclusive (None): try this server's next channel.
                # A refusal (False) is the workspace's and ends the search.
                for claimed in [c for c, s in sorted(self.claims.items()) if s == server]:
                    verdict = await self._admitted(claimed)
                    if verdict is not None:
                        break
                if verdict is not True:
                    return web.json_response({"ok": False, "error": NOT_ADMITTED})
            rows = await self.journals[server].fetch(offset, wait)
            return web.json_response({"ok": True, "updates": rows})
        named = [body[f] for f in ("channel", "channel_id") if f in body]
        channels = [body.get("channel")]
        if method in _NO_CHANNEL and not named and self.channel_of(server):
            # A stale mapping must not keep a Bot with another bound channel offline.
            channels = [c for c, s in sorted(self.claims.items()) if s == server]
        elif not named or any(
            not isinstance(c, str) or self.claims.get(c) != server for c in named
        ):
            logger.info("channel host: %s called %s on a channel it does not claim", server, method)
            return web.json_response({"ok": False, "error": NOT_CLAIMED})
        if (
            method != "auth.test"
            and self._admitted is not None
            and await self._admitted(str(named[0] if named else channels[0])) is not True
        ):
            # No content leaves for a workspace the gate has not passed.
            return web.json_response({"ok": False, "error": NOT_ADMITTED})
        for channel in channels:
            if not named:
                body = {**body, "channel": channel}
            try:
                if as_json:
                    r = await self._client().api_call(method, json=body)
                else:
                    # Sent as it came: Slack reads some methods' arguments from a form only.
                    r = await self._client().api_call(method, data=body)
            except SlackApiError as exc:
                r = exc.response
                data = r.data if isinstance(r.data, dict) else {"ok": False}
                if r.status_code == 429:
                    after = str(r.headers.get("Retry-After", "1"))
                    return web.json_response(
                        {
                            "ok": False,
                            "error": data.get("error", "ratelimited"),
                            "code": "ratelimited",
                        },
                        status=429,
                        headers={"Retry-After": after},
                    )
            except Exception as exc:  # noqa: BLE001 - a relay error is a Slack error to the server
                logger.warning("channel host: relayed %s failed: %s", method, type(exc).__name__)
                error = "relay_call_failed"
                # aiohttp's server timeouts are connection errors too; a timed-out
                # post may already have landed, so leave those non-retryable.
                if isinstance(exc, (ClientConnectionError, ConnectionError)) and not isinstance(
                    exc, TimeoutError
                ):
                    error = "ConnectionResetError"
                return web.json_response({"ok": False, "error": error})
            headers = {
                k: str(v)
                for k, v in (r.headers or {}).items()
                if str(k).lower() == "x-oauth-scopes"
            }
            data = r.data if isinstance(r.data, dict) else {"ok": False}
            if data.get("ok"):
                _record_relayed_post(method, body, data, server)
                break
        return web.json_response(data, headers=headers)

    async def start(self) -> None:
        """Serve the door on a free ``127.0.0.1`` port."""
        from aiohttp import web

        app = web.Application(client_max_size=MAX_BODY)
        app.router.add_post("/api/{method}", self._handle)
        # A stop does not wait out a server's long poll: it asks again after a restart.
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=1.0)
        await runner.setup()
        # Loopback only: the door is for this gateway's own channel servers.
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self._runner = runner
        self.port = int(site._server.sockets[0].getsockname()[1])  # type: ignore[union-attr]

    async def stop(self) -> None:
        if self._runner is not None:
            runner, self._runner = self._runner, None
            await runner.cleanup()


#: Relayed calls that put a new message in a channel, kept in ``slack.sent_log``.
#: Relay mode carries no ``files.*`` method (``slack.web_api.RELAY_METHODS``).
_POST_METHODS = {"chat.postMessage": "message", "chat.startStream": "stream"}


def _record_relayed_post(method: str, body: dict, data: dict, server: str) -> None:
    """Record a post Slack accepted for a Bot's channel server, under ``bot:<server>``."""
    kind = _POST_METHODS.get(method)
    if kind is None:
        return
    from kiro_crew.slack import sent_log

    sent_log.record_off_loop(
        kind,
        # The conversation Slack answered with: a user id asked for is its DM's id.
        str(data.get("channel") or body.get("channel") or ""),
        str(data.get("ts") or ""),
        thread_ts=str(body.get("thread_ts") or ""),
        sender=f"bot:{server}",
    )


def _relay_client() -> Any:
    """The relay mode Slack client (``slack.web_api``): host token, ``RELAY_METHODS``."""
    from kiro_crew.slack.web_api import async_web_client

    # Built on the loop: relay mode reads no system proxy (``system_proxy_off_loop``).
    return async_web_client("", proxy="")
